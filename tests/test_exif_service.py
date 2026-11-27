"""Tests for EXIF date, GPS, and camera metadata extraction."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import ExifTags, Image

from railarc_buddy.exif_service import extract_exif_info


def _write_jpeg_with_exif(
    path: Path,
    *,
    date_original: str | None = None,
    offset_original: str | None = None,
    gps_lat: tuple[float, float, float] | None = None,
    gps_lat_ref: str = "N",
    gps_lon: tuple[float, float, float] | None = None,
    gps_lon_ref: str = "W",
    make: str | None = None,
    model: str | None = None,
) -> None:
    img = Image.new("RGB", (64, 48), color=(30, 80, 140))
    exif = Image.Exif()
    if make:
        exif[271] = make
    if model:
        exif[272] = model
    if date_original or offset_original:
        exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
        if date_original:
            exif_ifd[36867] = date_original
        if offset_original:
            exif_ifd[36881] = offset_original
    if gps_lat is not None and gps_lon is not None:
        gps_ifd = exif.get_ifd(ExifTags.IFD.GPSInfo)
        gps_ifd[1] = gps_lat_ref
        gps_ifd[2] = gps_lat
        gps_ifd[3] = gps_lon_ref
        gps_ifd[4] = gps_lon
    img.save(path, format="JPEG", exif=exif.tobytes())


def test_extract_exif_date_and_gps_omaha(tmp_path: Path) -> None:
    jpg = tmp_path / "roster.JPG"
    # Omaha, NE: ~41.2565 N, 95.9345 W
    _write_jpeg_with_exif(
        jpg,
        date_original="2021:10:07 14:23:05",
        gps_lat=(41.0, 15.0, 23.4),
        gps_lat_ref="N",
        gps_lon=(95.0, 56.0, 4.2),
        gps_lon_ref="W",
        make="Nikon",
        model="Z6 II",
    )

    info = extract_exif_info(jpg)
    assert info.photo_date == date(2021, 10, 7)
    assert info.photo_datetime == datetime(2021, 10, 7, 14, 23, 5)
    assert info.photo_datetime.tzinfo is None
    assert info.date_source == "EXIF DateTimeOriginal"
    assert info.camera_model == "Nikon Z6 II"
    assert info.has_gps
    assert info.latitude == pytest.approx(41.2565, abs=1e-3)
    assert info.longitude == pytest.approx(-95.9345, abs=1e-3)


def test_extract_exif_datetime_with_offset_time(tmp_path: Path) -> None:
    jpg = tmp_path / "offset.jpg"
    _write_jpeg_with_exif(
        jpg,
        date_original="2026:11:27 12:35:13",
        offset_original="-06:00",
    )

    info = extract_exif_info(jpg)
    assert info.photo_date == date(2026, 11, 27)
    assert info.photo_datetime == datetime(
        2026, 11, 27, 12, 35, 13, tzinfo=timezone(timedelta(hours=-6))
    )
    assert not info.has_gps


def test_extract_exif_without_exif_tags(tmp_path: Path) -> None:
    jpg = tmp_path / "plain.jpg"
    Image.new("RGB", (32, 32), color=(10, 10, 10)).save(jpg, format="JPEG")

    info = extract_exif_info(jpg)
    assert info.photo_date is None
    assert info.photo_datetime is None
    assert not info.has_gps
    assert info.camera_model == ""
