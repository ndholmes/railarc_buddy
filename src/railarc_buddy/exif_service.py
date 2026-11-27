# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""EXIF date, GPS, and camera metadata extraction using Pillow."""

from __future__ import annotations

import math
from datetime import date, datetime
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

# GPSInfo IFD tag IDs
_GPS_LAT_REF = 1
_GPS_LAT = 2
_GPS_LON_REF = 3
_GPS_LON = 4

_EXIF_DATE_FORMATS = (
    "%Y:%m:%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y:%m:%d",
    "%Y-%m-%d",
)


def _parse_exif_date(raw: Any) -> date | None:
    if not raw:
        return None
    text = str(raw).strip().rstrip("\x00")
    if not text or text.startswith("0000"):
        return None
    for fmt in _EXIF_DATE_FORMATS:
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    return None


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
                (exif_ifd.get(_TAG_DATETIME_ORIGINAL), "EXIF DateTimeOriginal"),
                (exif_ifd.get(_TAG_DATETIME_DIGITIZED), "EXIF DateTimeDigitized"),
                (exif.get(_TAG_DATETIME), "EXIF DateTime"),
            )
            for raw_date, source_label in date_candidates:
                parsed = _parse_exif_date(raw_date)
                if parsed is not None:
                    info.photo_date = parsed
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
