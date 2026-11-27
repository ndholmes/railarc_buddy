# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""High-throughput CSV GPS track loading, mmap index caching, and interpolation."""

from __future__ import annotations

import array
import atexit
import hashlib
import math
import mmap
import os
import re
import struct
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np

from railarc_buddy.config import default_cache_dir
from railarc_buddy.models import GpsInterpolationResult

DEFAULT_CAMERA_TZ = "Local"
DEFAULT_MAX_GAP_MINUTES = 180

AVAILABLE_CAMERA_TIMEZONES: tuple[str, ...] = (
    "Local",
    "UTC",
    "-10:00 (HST)",
    "-09:00 (AKST)",
    "-08:00 (PST / AKDT)",
    "-07:00 (MST / PDT)",
    "-06:00 (MDT / CST)",
    "-05:00 (CDT / EST)",
    "-04:00 (EDT / AST)",
    "-03:00 (ADT)",
    "+00:00 (UTC / GMT)",
    "+01:00 (CET / BST)",
    "+02:00 (CEST)",
    "+05:30 (IST)",
    "+08:00",
    "+09:00 (JST)",
    "+10:00 (AEST)",
)

_NAMED_FIXED_OFFSETS: dict[str, int] = {
    "UTC": 0,
    "GMT": 0,
    "Z": 0,
    "HST": -10 * 60,
    "AKST": -9 * 60,
    "AKDT": -8 * 60,
    "PST": -8 * 60,
    "PDT": -7 * 60,
    "MST": -7 * 60,
    "MDT": -6 * 60,
    "CST": -6 * 60,
    "CDT": -5 * 60,
    "EST": -5 * 60,
    "EDT": -4 * 60,
    "AST": -4 * 60,
    "ADT": -3 * 60,
    "NST": -(3 * 60 + 30),
    "NDT": -(2 * 60 + 30),
    "BST": 60,
    "CET": 60,
    "CEST": 2 * 60,
    "IST": 5 * 60 + 30,
    "JST": 9 * 60,
    "AEST": 10 * 60,
}

_OFFSET_RE = re.compile(
    r"^(?:UTC)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?(?:\s*\([^)]*\))?$",
    re.IGNORECASE,
)

# Persistent memory-mapped binary index format:
#   Header (32 bytes, little-endian):
#     8s  magic         = b"RBGPS01\0"
#     Q   csv_mtime_ns  = st_mtime_ns of source CSV
#     Q   csv_size      = st_size of source CSV
#     Q   point_count   = number of unique sorted points (N)
#   Body (24 * N bytes, little-endian IEEE 754 float64):
#     timestamps[N], latitudes[N], longitudes[N]
_INDEX_MAGIC = b"RBGPS01\x00"
_INDEX_HEADER = struct.Struct("<8sQQQ")
_FLOAT64_LE = np.dtype("<f8")
_UTF8_BOM = b"\xef\xbb\xbf"


def _parse_iso_timestamp_bytes(raw: bytes) -> float | None:
    try:
        text = raw.decode("utf-8", errors="strict").strip().strip("\"'")
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (UnicodeDecodeError, ValueError):
        return None


def parse_camera_timezone(tz_spec: str) -> timezone | ZoneInfo | None:
    """Parse a camera timezone setting string.

    Returns None for 'Local' (meaning use the OS local timezone), a fixed
    datetime.timezone for 'UTC', abbreviations like 'MDT'/'MST'/'CDT', or
    '+HH:MM'/'-HH:MM' offsets (with optional labels like '-06:00 (MDT / CST)'),
    or a ZoneInfo for IANA names. Raises ValueError if unrecognized.
    """
    spec = (tz_spec or "").strip()
    if not spec or spec.lower() == "local":
        return None
    upper = spec.upper()
    if upper in _NAMED_FIXED_OFFSETS:
        return timezone(timedelta(minutes=_NAMED_FIXED_OFFSETS[upper]))

    match = _OFFSET_RE.match(spec)
    if match:
        sign = 1 if match.group(1) == "+" else -1
        hours = int(match.group(2))
        minutes = int(match.group(3) or "0")
        if hours > 23 or minutes > 59:
            raise ValueError(f"Invalid UTC offset: {tz_spec!r}")
        return timezone(sign * timedelta(hours=hours, minutes=minutes))

    try:
        return ZoneInfo(spec)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone or UTC offset: {tz_spec!r}") from exc


def datetime_to_utc_timestamp(dt: datetime, camera_tz: str = DEFAULT_CAMERA_TZ) -> float:
    """Convert a photo's EXIF datetime to UTC epoch seconds.

    If `dt` already carries timezone info (e.g. from EXIF OffsetTimeOriginal),
    that offset is honored directly. Otherwise `camera_tz` is applied (defaulting
    to the system's local timezone).
    """
    if dt.tzinfo is not None:
        return dt.timestamp()
    tz = parse_camera_timezone(camera_tz)
    if tz is None:
        return dt.astimezone().timestamp()
    return dt.replace(tzinfo=tz).timestamp()


class GpsTrack:
    """Sorted, deduplicated compact float64 index of (timestamp, lat, lon) points.

    Backed either by in-memory NumPy arrays or a read-only memory-mapped binary
    index file for near-zero RAM and instant startup on multi-million-row logs.
    """

    def __init__(
        self,
        timestamps: np.ndarray | list[float],
        latitudes: np.ndarray | list[float],
        longitudes: np.ndarray | list[float],
        *,
        _mmap_obj: mmap.mmap | None = None,
        _file_obj: BinaryIO | None = None,
    ) -> None:
        self.timestamps: np.ndarray = np.asarray(timestamps, dtype=_FLOAT64_LE)
        self.latitudes: np.ndarray = np.asarray(latitudes, dtype=_FLOAT64_LE)
        self.longitudes: np.ndarray = np.asarray(longitudes, dtype=_FLOAT64_LE)
        self._mmap_obj = _mmap_obj
        self._file_obj = _file_obj

    def __len__(self) -> int:
        return int(self.timestamps.shape[0])

    @property
    def is_mmap_backed(self) -> bool:
        return self._mmap_obj is not None

    def close(self) -> None:
        """Release any memory-mapped file handles."""
        # Release NumPy views referencing the mmap buffer before closing it
        if self._mmap_obj is not None:
            empty = np.empty(0, dtype=_FLOAT64_LE)
            self.timestamps = empty
            self.latitudes = empty
            self.longitudes = empty
            try:
                self._mmap_obj.close()
            except Exception:
                pass
            self._mmap_obj = None
        if self._file_obj is not None:
            try:
                self._file_obj.close()
            except Exception:
                pass
            self._file_obj = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @classmethod
    def from_csv(cls, csv_path: Path) -> GpsTrack:
        """Stream-parse a headerless CSV (timestamp, lat, lon, ...) into compact float64 arrays.

        Uses fast binary line splitting (only examining the first 3 columns) and
        compact C double arrays (24 bytes/point) so multi-million-row CSVs load
        quickly without Python tuple/object overhead. Deduplicates consecutive
        identical timestamps on the fly and sorts in C via NumPy only if needed.
        """
        ts_buf = array.array("d")
        lat_buf = array.array("d")
        lon_buf = array.array("d")

        append_ts = ts_buf.append
        append_lat = lat_buf.append
        append_lon = lon_buf.append

        prev_ts = -math.inf
        is_sorted = True
        first_line = True

        with csv_path.open("rb", buffering=1024 * 1024) as fh:
            for raw_line in fh:
                if first_line:
                    first_line = False
                    if raw_line.startswith(_UTF8_BOM):
                        raw_line = raw_line[3:]

                parts = raw_line.split(b",", 3)
                if len(parts) < 3:
                    continue

                raw_ts = parts[0]
                raw_lat = parts[1]
                raw_lon = parts[2]

                # Handle optional quotes around fields without slowing down unquoted fast path
                if raw_ts[:1] == b'"' or raw_lat[:1] == b'"' or raw_lon[:1] == b'"':
                    raw_ts = raw_ts.strip().strip(b'"')
                    raw_lat = raw_lat.strip().strip(b'"')
                    raw_lon = raw_lon.strip().strip(b'"')

                try:
                    t = float(raw_ts)
                except ValueError:
                    parsed_iso = _parse_iso_timestamp_bytes(raw_ts)
                    if parsed_iso is None:
                        continue
                    t = parsed_iso

                try:
                    la = float(raw_lat)
                    lo = float(raw_lon)
                except ValueError:
                    continue

                if not (math.isfinite(t) and math.isfinite(la) and math.isfinite(lo)):
                    continue
                if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
                    continue
                if abs(la) < 1e-6 and abs(lo) < 1e-6:
                    continue

                # Handle millisecond Unix timestamps if present (> year 5138 in seconds)
                if abs(t) > 1e11:
                    t /= 1000.0

                if t == prev_ts and ts_buf:
                    # Collapse consecutive duplicate timestamps in place (zero extra RAM)
                    lat_buf[-1] = la
                    lon_buf[-1] = lo
                    continue

                if t < prev_ts:
                    is_sorted = False
                prev_ts = t
                append_ts(t)
                append_lat(la)
                append_lon(lo)

        if not ts_buf:
            empty = np.empty(0, dtype=_FLOAT64_LE)
            return cls(empty, empty, empty)

        ts_arr = np.frombuffer(ts_buf, dtype=np.float64).astype(_FLOAT64_LE, copy=False)
        lat_arr = np.frombuffer(lat_buf, dtype=np.float64).astype(_FLOAT64_LE, copy=False)
        lon_arr = np.frombuffer(lon_buf, dtype=np.float64).astype(_FLOAT64_LE, copy=False)

        if not is_sorted:
            # Stable sort preserves file order for duplicate timestamps
            order = np.argsort(ts_arr, kind="mergesort")
            ts_arr = ts_arr[order]
            lat_arr = lat_arr[order]
            lon_arr = lon_arr[order]

            # Keep last occurrence of any duplicate timestamp (matches chronological update)
            if ts_arr.shape[0] > 1:
                keep = np.empty(ts_arr.shape[0], dtype=bool)
                keep[:-1] = ts_arr[:-1] != ts_arr[1:]
                keep[-1] = True
                if not bool(keep.all()):
                    ts_arr = ts_arr[keep]
                    lat_arr = lat_arr[keep]
                    lon_arr = lon_arr[keep]

        # Copy into standalone NumPy arrays so array.array buffers can be freed
        return cls(
            np.ascontiguousarray(ts_arr, dtype=_FLOAT64_LE),
            np.ascontiguousarray(lat_arr, dtype=_FLOAT64_LE),
            np.ascontiguousarray(lon_arr, dtype=_FLOAT64_LE),
        )

    def write_binary_index(
        self,
        index_path: Path,
        *,
        csv_mtime_ns: int,
        csv_size: int,
    ) -> None:
        """Atomically persist this track to a compact binary file for mmap loading."""
        index_path.parent.mkdir(parents=True, exist_ok=True)
        n = len(self)
        tmp_path = index_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with tmp_path.open("wb", buffering=1024 * 1024) as fh:
                fh.write(_INDEX_HEADER.pack(_INDEX_MAGIC, csv_mtime_ns, csv_size, n))
                if n > 0:
                    fh.write(np.ascontiguousarray(self.timestamps, dtype=_FLOAT64_LE).tobytes())
                    fh.write(np.ascontiguousarray(self.latitudes, dtype=_FLOAT64_LE).tobytes())
                    fh.write(np.ascontiguousarray(self.longitudes, dtype=_FLOAT64_LE).tobytes())
            os.replace(tmp_path, index_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @classmethod
    def open_binary_index(
        cls,
        index_path: Path,
        *,
        expected_mtime_ns: int,
        expected_size: int,
    ) -> GpsTrack | None:
        """Open a cached binary index via read-only mmap if it matches the CSV signature."""
        if not index_path.is_file():
            return None

        fh: BinaryIO | None = None
        mm: mmap.mmap | None = None
        try:
            file_size = index_path.stat().st_size
            if file_size < _INDEX_HEADER.size:
                return None

            fh = index_path.open("rb")
            header_bytes = fh.read(_INDEX_HEADER.size)
            magic, mtime_ns, csv_size, n = _INDEX_HEADER.unpack(header_bytes)
            if (
                magic != _INDEX_MAGIC
                or mtime_ns != expected_mtime_ns
                or csv_size != expected_size
            ):
                fh.close()
                return None

            expected_bytes = _INDEX_HEADER.size + (n * 3 * 8)
            if file_size != expected_bytes:
                fh.close()
                return None

            if n == 0:
                fh.close()
                empty = np.empty(0, dtype=_FLOAT64_LE)
                return cls(empty, empty, empty)

            mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
            offset = _INDEX_HEADER.size
            stride = n * 8
            ts_arr = np.frombuffer(mm, dtype=_FLOAT64_LE, count=n, offset=offset)
            lat_arr = np.frombuffer(mm, dtype=_FLOAT64_LE, count=n, offset=offset + stride)
            lon_arr = np.frombuffer(mm, dtype=_FLOAT64_LE, count=n, offset=offset + 2 * stride)
            return cls(ts_arr, lat_arr, lon_arr, _mmap_obj=mm, _file_obj=fh)
        except Exception:
            if mm is not None:
                try:
                    mm.close()
                except Exception:
                    pass
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass
            return None

    def interpolate(
        self,
        target_ts: float,
        *,
        max_gap_seconds: float | None = None,
    ) -> GpsInterpolationResult | None:
        """Linearly interpolate (lat, lon) at `target_ts` (UTC epoch seconds).

        Returns None if the track is empty, `target_ts` falls outside the
        track's time range, or the bracketing points are farther apart than
        `max_gap_seconds` (when positive).
        """
        n = int(self.timestamps.shape[0])
        if n == 0:
            return None

        idx = int(np.searchsorted(self.timestamps, target_ts, side="left"))

        # Exact timestamp match
        if idx < n and float(self.timestamps[idx]) == target_ts:
            return GpsInterpolationResult(
                latitude=float(self.latitudes[idx]),
                longitude=float(self.longitudes[idx]),
                exact_match=True,
                gap_seconds=0.0,
                delta_seconds=0.0,
            )

        # Outside track bounds — do not extrapolate
        if idx == 0 or idx >= n:
            return None

        t0 = float(self.timestamps[idx - 1])
        t1 = float(self.timestamps[idx])
        gap = t1 - t0
        if gap <= 0.0:
            return GpsInterpolationResult(
                latitude=float(self.latitudes[idx]),
                longitude=float(self.longitudes[idx]),
                exact_match=True,
                gap_seconds=0.0,
                delta_seconds=0.0,
            )

        if max_gap_seconds is not None and max_gap_seconds > 0 and gap > max_gap_seconds:
            return None

        alpha = (target_ts - t0) / gap
        lat0 = float(self.latitudes[idx - 1])
        lat1 = float(self.latitudes[idx])
        lon0 = float(self.longitudes[idx - 1])
        lon1 = float(self.longitudes[idx])

        lat = lat0 + alpha * (lat1 - lat0)

        # Shortest-arc interpolation across the antimeridian (±180° longitude)
        dlon = lon1 - lon0
        if dlon > 180.0:
            dlon -= 360.0
        elif dlon < -180.0:
            dlon += 360.0
        lon = lon0 + alpha * dlon
        if lon > 180.0:
            lon -= 360.0
        elif lon < -180.0:
            lon += 360.0

        delta = min(target_ts - t0, t1 - target_ts)
        return GpsInterpolationResult(
            latitude=lat,
            longitude=lon,
            exact_match=False,
            gap_seconds=gap,
            delta_seconds=delta,
        )


def _index_cache_path(resolved_csv_path: Path, cache_dir: Path | None = None) -> Path:
    base = cache_dir if cache_dir is not None else default_cache_dir()
    digest = hashlib.sha256(str(resolved_csv_path).encode("utf-8")).hexdigest()[:16]
    return base / f"gps-track-{digest}.gpstrack"


_CACHE_LOCK = threading.RLock()
_TRACK_CACHE: dict[Path, tuple[int, int, GpsTrack]] = {}


def clear_track_cache() -> None:
    """Close and clear all in-memory/mmap cached CSV tracks."""
    with _CACHE_LOCK:
        for _, _, track in _TRACK_CACHE.values():
            track.close()
        _TRACK_CACHE.clear()


atexit.register(clear_track_cache)


def load_gps_track(csv_path: Path, *, cache_dir: Path | None = None) -> GpsTrack:
    """Load a GPS CSV track using an in-process + persistent mmap binary cache.

    - First lookup on a new or modified CSV streams the file into compact
      float64 arrays and writes a persistent binary index in the app cache dir.
    - Subsequent lookups and future app sessions open the binary index via
      read-only mmap in <1 ms with minimal RAM even for multi-million-row logs.
    - Automatically rebuilds if the CSV's size or modification time changes.
    """
    resolved = csv_path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"GPS CSV file not found: {csv_path}")

    st = resolved.stat()
    mtime_ns = st.st_mtime_ns
    size = st.st_size

    with _CACHE_LOCK:
        cached = _TRACK_CACHE.get(resolved)
        if cached is not None:
            if cached[0] == mtime_ns and cached[1] == size:
                return cached[2]
            # CSV changed on disk: close stale mmap before rebuilding/replacing index
            cached[2].close()
            del _TRACK_CACHE[resolved]

        index_path = _index_cache_path(resolved, cache_dir=cache_dir)

        # Fast path: reuse valid on-disk binary index via read-only mmap
        mapped = GpsTrack.open_binary_index(
            index_path,
            expected_mtime_ns=mtime_ns,
            expected_size=size,
        )
        if mapped is not None:
            _store_cached_track_locked(resolved, mtime_ns, size, mapped)
            return mapped

        # Build compact float64 index from CSV
        track = GpsTrack.from_csv(resolved)

        # Persist binary index and immediately switch to mmap-backed view to free RAM
        try:
            track.write_binary_index(
                index_path,
                csv_mtime_ns=mtime_ns,
                csv_size=size,
            )
            mapped = GpsTrack.open_binary_index(
                index_path,
                expected_mtime_ns=mtime_ns,
                expected_size=size,
            )
            if mapped is not None:
                track = mapped
        except OSError:
            # If cache dir isn't writable or file is locked by another process,
            # continue cleanly with the compact in-memory float64 arrays.
            pass

        _store_cached_track_locked(resolved, mtime_ns, size, track)
        return track


def _store_cached_track_locked(
    resolved: Path,
    mtime_ns: int,
    size: int,
    track: GpsTrack,
) -> None:
    if len(_TRACK_CACHE) >= 2:
        for old_path, (_, _, old_track) in list(_TRACK_CACHE.items()):
            if old_path != resolved:
                old_track.close()
                del _TRACK_CACHE[old_path]
    _TRACK_CACHE[resolved] = (mtime_ns, size, track)


def interpolate_gps_from_csv(
    csv_path: Path,
    photo_datetime: datetime,
    *,
    camera_tz: str = DEFAULT_CAMERA_TZ,
    max_gap_minutes: int = DEFAULT_MAX_GAP_MINUTES,
    cache_dir: Path | None = None,
) -> GpsInterpolationResult | None:
    """Interpolate a photo's GPS position from a CSV log file."""
    target_ts = datetime_to_utc_timestamp(photo_datetime, camera_tz=camera_tz)
    max_gap_seconds = float(max_gap_minutes * 60) if max_gap_minutes > 0 else None
    with _CACHE_LOCK:
        track = load_gps_track(csv_path, cache_dir=cache_dir)
        return track.interpolate(target_ts, max_gap_seconds=max_gap_seconds)
