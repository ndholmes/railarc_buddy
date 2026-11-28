# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Data models for RailARC Buddy."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path


@dataclass(frozen=True)
class EquipmentEntry:
    """A railroad reporting mark and equipment number pair."""

    reporting_mark: str
    equipment_number: str


@dataclass
class PhotoMetadata:
    """User-editable metadata used to build the roster photo filename and XMP block."""

    reporting_mark: str = ""
    equipment_number: str = ""
    city: str = ""
    state: str = ""
    country: str = ""
    photo_date: date | None = None
    date_precision: str = "day"  # "day", "month", "year", or "unknown"
    other_equipment: list[EquipmentEntry] = field(default_factory=list)
    notes: str = ""
    contributor_name: str = ""
    contributor_user_id: str = ""
    license: str = ""


@dataclass
class ExifInfo:
    """Extracted EXIF date, GPS, and camera metadata from a JPEG."""

    photo_date: date | None = None
    photo_datetime: datetime | None = None
    date_source: str = ""
    latitude: float | None = None
    longitude: float | None = None
    camera_model: str = ""

    @property
    def has_gps(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass
class GpsInterpolationResult:
    """GPS coordinates interpolated from a CSV timestamp/location log."""

    latitude: float
    longitude: float
    exact_match: bool = False
    gap_seconds: float = 0.0
    delta_seconds: float = 0.0


@dataclass
class GeocodeResult:
    """Reverse-geocoded city, state/province, and country."""

    city: str
    state: str
    country: str
    raw_admin1: str = ""


@dataclass
class DetectionResult:
    """Reporting mark and equipment number detected by Gemini."""

    reporting_mark: str
    equipment_number: str
    confidence: str = "medium"
    notes: str = ""
    other_equipment: list[EquipmentEntry] = field(default_factory=list)


@dataclass
class RenameRecord:
    """Record of a completed rename operation to support Undo."""

    old_path: Path
    new_path: Path
    image_index: int
    xmp_modified: bool = False
    original_xmp_payload: bytes | None = None
