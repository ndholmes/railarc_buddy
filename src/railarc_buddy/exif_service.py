# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""EXIF date, GPS, and camera metadata extraction using Pillow."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image

from railarc_buddy.models import ExifInfo

# Standard EXIF tag IDs
_TAG_MAKE = 271
_TAG_MODEL = 272
_TAG_DATETIME = 306
_TAG_DATETIME_ORIGINAL = 36867
_TAG_DATETIME_DIGITIZED = 36868
_TAG_OFFSET_TIME = 36880
_TAG_OFFSET_TIME_ORIGINAL = 36881
_TAG_OFFSET_TIME_DIGITIZED = 36882

# GPSInfo IFD tag IDs
_GPS_LAT_REF = 1
_GPS_LAT = 2
_GPS_LON_REF = 3
_GPS_LON = 4

_EXIF_DATETIME_FORMATS = (
    "%Y:%m:%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y:%m:%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)

_EXIF_DATE_ONLY_FORMATS = (
    "%Y:%m:%d",
    "%Y-%m-%d",
)

_OFFSET_RE = re.compile(r"^([+-])\s*(\d{2}):?(\d{2})$")


def _parse_exif_offset(raw: Any) -> timezone | None:
    if not raw:
        return None
    text = str(raw).strip().rstrip("\x00").strip()
    if not text:
        return None
    if text.upper() in {"Z", "UTC"}:
        return timezone.utc
    match = _OFFSET_RE.match(text)
    if not match:
        return None
    sign = 1 if match.group(1) == "+" else -1
    hours = int(match.group(2))
    minutes = int(match.group(3))
    if hours > 23 or minutes > 59:
        return None
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _parse_exif_timestamp(
    raw: Any,
    raw_offset: Any = None,
) -> tuple[date | None, datetime | None]:
    if not raw:
        return None, None
    text = str(raw).strip().rstrip("\x00").strip()
    if not text or text.startswith("0000"):
        return None, None

    tz = _parse_exif_offset(raw_offset)
    prefix = text[:19]
    for fmt in _EXIF_DATETIME_FORMATS:
        try:
            dt = datetime.strptime(prefix, fmt)
            if tz is not None:
                dt = dt.replace(tzinfo=tz)
            return dt.date(), dt
        except ValueError:
            continue

    for fmt in _EXIF_DATE_ONLY_FORMATS:
        try:
            d = datetime.strptime(text[:10], fmt).date()
            return d, None
        except ValueError:
            continue

    return None, None


def _rational_to_float(value: Any) -> float | None:
    try:
        if isinstance(value, tuple) and len(value) == 2:
            num, den = value
            if den == 0:
                return None
            result = float(num) / float(den)
        else:
            result = float(value)
        if math.isnan(result) or math.isinf(result):
            return None
        return result
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _dms_to_decimal(dms: Any, ref: Any) -> float | None:
    if not dms or not isinstance(dms, (tuple, list)) or len(dms) < 3:
        return None
    degrees = _rational_to_float(dms[0])
    minutes = _rational_to_float(dms[1])
    seconds = _rational_to_float(dms[2])
    if degrees is None or minutes is None or seconds is None:
        return None

    decimal = degrees + (minutes / 60.0) + (seconds / 3600.0)
    ref_str = str(ref or "").strip().upper()
    if ref_str in {"S", "W"}:
        decimal = -abs(decimal)
    elif ref_str in {"N", "E"}:
        decimal = abs(decimal)
    return decimal


def extract_exif_info(image_path: Path) -> ExifInfo:
    """Extract capture date, GPS coordinates, and camera model from a JPEG."""
    info = ExifInfo()
    try:
        with Image.open(image_path) as img:
            exif = img.getexif()
            if not exif:
                return info

            # Camera make/model
            make = str(exif.get(_TAG_MAKE, "") or "").strip()
            model = str(exif.get(_TAG_MODEL, "") or "").strip()
            if model:
                if make and not model.lower().startswith(make.lower()):
                    info.camera_model = f"{make} {model}"
                else:
                    info.camera_model = model

            # Sub-IFD for Exif tags (DateTimeOriginal / DateTimeDigitized)
            exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
            date_candidates = (
                (
                    exif_ifd.get(_TAG_DATETIME_ORIGINAL),
                    exif_ifd.get(_TAG_OFFSET_TIME_ORIGINAL),
                    "EXIF DateTimeOriginal",
                ),
                (
                    exif_ifd.get(_TAG_DATETIME_DIGITIZED),
                    exif_ifd.get(_TAG_OFFSET_TIME_DIGITIZED),
                    "EXIF DateTimeDigitized",
                ),
                (
                    exif.get(_TAG_DATETIME),
                    exif_ifd.get(_TAG_OFFSET_TIME),
                    "EXIF DateTime",
                ),
            )
            for raw_date, raw_offset, source_label in date_candidates:
                parsed_date, parsed_dt = _parse_exif_timestamp(raw_date, raw_offset)
                if parsed_date is not None:
                    info.photo_date = parsed_date
                    info.photo_datetime = parsed_dt
                    info.date_source = source_label
                    break

            # GPSInfo IFD
            gps_ifd = exif.get_ifd(ExifTags.IFD.GPSInfo)
            if gps_ifd:
                lat = _dms_to_decimal(
                    gps_ifd.get(_GPS_LAT),
                    gps_ifd.get(_GPS_LAT_REF),
                )
                lon = _dms_to_decimal(
                    gps_ifd.get(_GPS_LON),
                    gps_ifd.get(_GPS_LON_REF),
                )
                if lat is not None and lon is not None:
                    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                        # Guard against cameras writing (0.0, 0.0) when GPS has no fix
                        if not (abs(lat) < 1e-6 and abs(lon) < 1e-6):
                            info.latitude = lat
                            info.longitude = lon
    except Exception:
        # Malformed EXIF or unreadable file should not crash browsing
        return info

    return info
