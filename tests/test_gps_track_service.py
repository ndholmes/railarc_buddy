"""Tests for CSV GPS track loading, mmap index caching, timezone conversion, and interpolation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from railarc_buddy.gps_track_service import (
    GpsTrack,
    clear_track_cache,
    datetime_to_utc_timestamp,
    interpolate_gps_from_csv,
    load_gps_track,
    parse_camera_timezone,
)


@pytest.fixture(autouse=True)
def _isolated_gps_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RAILARC_BUDDY_CACHE", str(tmp_path / "cache"))
    clear_track_cache()
    yield
    clear_track_cache()


def _write_sample_csv(path: Path) -> None:
    # Headerless format with duplicate timestamps and trailing extra columns
    lines = [
        "1795804513,41.5799045,-90.7729583,Unknown,78,195,Unknown",
        "1795804513,41.5799045,-90.7729583,Unknown,78,195,Unknown",
        "1795808684,41.5799065,-90.7728597,Unknown,20,193,Unknown",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_load_headerless_csv_deduplicates_and_interpolates(tmp_path: Path) -> None:
    csv_file = tmp_path / "track.csv"
    _write_sample_csv(csv_file)

    track = GpsTrack.from_csv(csv_file)
    assert len(track) == 2

    # Exact match on duplicate timestamp
    exact = track.interpolate(1795804513)
    assert exact is not None
    assert exact.exact_match
    assert exact.latitude == pytest.approx(41.5799045)
    assert exact.longitude == pytest.approx(-90.7729583)

    # Midpoint interpolation
    mid_ts = (1795804513 + 1795808684) / 2.0
    mid = track.interpolate(mid_ts)
    assert mid is not None
    assert not mid.exact_match
    assert mid.latitude == pytest.approx((41.5799045 + 41.5799065) / 2.0, abs=1e-7)
    assert mid.longitude == pytest.approx((-90.7729583 + -90.7728597) / 2.0, abs=1e-7)
    assert mid.gap_seconds == pytest.approx(4171.0)
    assert mid.delta_seconds == pytest.approx(4171.0 / 2.0)

    # Outside range returns None (no extrapolation)
    assert track.interpolate(1795804512) is None
    assert track.interpolate(1795808685) is None


def test_unsorted_csv_with_duplicates_bom_and_bad_rows(tmp_path: Path) -> None:
    csv_file = tmp_path / "messy.csv"
    # UTF-8 BOM, header row, out-of-order rows, duplicate timestamp (last wins), invalid rows
    content = (
        "\ufefftimestamp,lat,lon\n"
        "2000,42.0,-96.0,extra\n"
        "1000,40.0,-94.0,first\n"
        "bad,row,here\n"
        "1500,0.0,0.0,no_fix\n"
        "1000,41.0,-95.0,updated\n"
    )
    csv_file.write_text(content, encoding="utf-8")

    track = GpsTrack.from_csv(csv_file)
    assert len(track) == 2
    res_start = track.interpolate(1000.0)
    assert res_start is not None
    assert res_start.latitude == pytest.approx(41.0)
    assert res_start.longitude == pytest.approx(-95.0)

    res_mid = track.interpolate(1500.0)
    assert res_mid is not None
    assert res_mid.latitude == pytest.approx(41.5)
    assert res_mid.longitude == pytest.approx(-95.5)


def test_interpolation_respects_max_gap_and_unlimited(tmp_path: Path) -> None:
    csv_file = tmp_path / "track.csv"
    _write_sample_csv(csv_file)

    # Sample gap is 4171s (~69.5 minutes); photo at 1795806600 (2026-11-27 19:10:00 UTC)
    photo_dt = datetime.fromtimestamp(1795806600, tz=timezone.utc)

    # 30-minute limit rejects 69.5-minute gap
    assert interpolate_gps_from_csv(csv_file, photo_dt, max_gap_minutes=30) is None

    # 120-minute limit accepts it
    res = interpolate_gps_from_csv(csv_file, photo_dt, max_gap_minutes=120)
    assert res is not None
    assert res.latitude == pytest.approx(41.5799055, abs=1e-5)

    # 0 = no limit
    res_unlimited = interpolate_gps_from_csv(csv_file, photo_dt, max_gap_minutes=0)
    assert res_unlimited is not None


def test_antimeridian_interpolation() -> None:
    track = GpsTrack(
        timestamps=[100.0, 200.0],
        latitudes=[10.0, 20.0],
        longitudes=[179.0, -179.0],
    )
    mid = track.interpolate(150.0)
    assert mid is not None
    assert mid.latitude == pytest.approx(15.0)
    assert abs(mid.longitude) == pytest.approx(180.0)


def test_timezone_conversion_aware_and_naive() -> None:
    # 1795804513 UTC == 2026-11-27 18:35:13 UTC == 2026-11-27 12:35:13 MDT (-06:00)
    aware_dt = datetime(2026, 11, 27, 12, 35, 13, tzinfo=timezone(timedelta(hours=-6)))
    assert datetime_to_utc_timestamp(aware_dt, camera_tz="UTC") == pytest.approx(1795804513.0)

    naive_dt = datetime(2026, 11, 27, 12, 35, 13)
    assert datetime_to_utc_timestamp(naive_dt, camera_tz="-06:00") == pytest.approx(1795804513.0)
    assert datetime_to_utc_timestamp(naive_dt, camera_tz="MDT") == pytest.approx(1795804513.0)
    assert datetime_to_utc_timestamp(naive_dt, camera_tz="-06:00 (MDT / CST)") == pytest.approx(
        1795804513.0
    )

    with pytest.raises(ValueError):
        parse_camera_timezone("Not/A_Real_Zone")


def test_persistent_mmap_index_reused_without_reparsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_file = tmp_path / "large_like.csv"
    _write_sample_csv(csv_file)

    # First load builds and memory-maps the persistent binary index
    t1 = load_gps_track(csv_file)
    assert len(t1) == 2
    assert t1.is_mmap_backed

    # Simulate a fresh app launch by clearing the in-process cache
    clear_track_cache()

    # Fail loudly if CSV parsing is attempted again on unchanged file
    def _fail_reparse(*args, **kwargs):
        raise AssertionError("from_csv should not be called on a valid mmap cache hit")

    monkeypatch.setattr(GpsTrack, "from_csv", classmethod(_fail_reparse))

    t2 = load_gps_track(csv_file)
    assert len(t2) == 2
    assert t2.is_mmap_backed
    mid = t2.interpolate((1795804513 + 1795808684) / 2.0)
    assert mid is not None
    assert mid.latitude == pytest.approx((41.5799045 + 41.5799065) / 2.0, abs=1e-7)


def test_cache_reloads_when_csv_changes(tmp_path: Path) -> None:
    csv_file = tmp_path / "track.csv"
    csv_file.write_text("1000,41.0,-95.0\n2000,42.0,-96.0\n", encoding="utf-8")

    t1 = load_gps_track(csv_file)
    assert len(t1) == 2

    # Modify file with additional row (changes file size -> rebuilds index cleanly on Windows)
    csv_file.write_text(
        "1000,41.0,-95.0\n2000,42.0,-96.0\n3000,43.0,-97.0\n",
        encoding="utf-8",
    )
    t2 = load_gps_track(csv_file)
    assert len(t2) == 3
    res = t2.interpolate(2500.0)
    assert res is not None
    assert res.latitude == pytest.approx(42.5)


def test_large_csv_100k_rows_mmap_lookup(tmp_path: Path) -> None:
    csv_file = tmp_path / "hundred_k.csv"
    base_ts = 1795000000
    rows = [
        f"{base_ts + i * 10},{40.0 + i * 1e-5:.6f},{-95.0 + i * 1e-5:.6f},Unknown,0,0,Unknown\n"
        for i in range(100_000)
    ]
    csv_file.write_text("".join(rows), encoding="utf-8")

    track = load_gps_track(csv_file)
    assert len(track) == 100_000
    assert track.is_mmap_backed

    # Midpoint between row 50,000 and row 50,001
    res = track.interpolate(base_ts + 50_000 * 10 + 5)
    assert res is not None
    assert res.latitude == pytest.approx(40.0 + 50_000.5 * 1e-5, abs=1e-7)
    assert res.longitude == pytest.approx(-95.0 + 50_000.5 * 1e-5, abs=1e-7)


def test_missing_csv_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_gps_track(tmp_path / "does_not_exist.csv")
