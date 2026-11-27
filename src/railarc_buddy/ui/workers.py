# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Background QThread workers for reverse geocoding and Gemini detection."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from railarc_buddy.gemini_service import detect_reporting_marks
from railarc_buddy.geocode_service import reverse_geocode
from railarc_buddy.gps_track_service import (
    DEFAULT_CAMERA_TZ,
    DEFAULT_MAX_GAP_MINUTES,
    interpolate_gps_from_csv,
)


class GeocodeWorker(QThread):
    """Run reverse_geocoder off the UI thread."""

    finished_geocode = Signal(int, object, object)  # request_id, Path, GeocodeResult | None
    failed_geocode = Signal(int, object, str)  # request_id, Path, error message

    def __init__(
        self,
        request_id: int,
        image_path: Path,
        latitude: float,
        longitude: float,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self.image_path = image_path
        self.latitude = latitude
        self.longitude = longitude

    def run(self) -> None:
        try:
            result = reverse_geocode(self.latitude, self.longitude)
            self.finished_geocode.emit(self.request_id, self.image_path, result)
        except Exception as exc:
            self.failed_geocode.emit(self.request_id, self.image_path, str(exc))


class CsvGeocodeWorker(QThread):
    """Interpolate GPS from a CSV track log and reverse-geocode off the UI thread."""

    # request_id, Path, GpsInterpolationResult | None, GeocodeResult | None
    finished_csv_geocode = Signal(int, object, object, object)
    failed_csv_geocode = Signal(int, object, str)

    def __init__(
        self,
        request_id: int,
        image_path: Path,
        csv_path: Path,
        photo_datetime: datetime,
        *,
        camera_tz: str = DEFAULT_CAMERA_TZ,
        max_gap_minutes: int = DEFAULT_MAX_GAP_MINUTES,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self.image_path = image_path
        self.csv_path = csv_path
        self.photo_datetime = photo_datetime
        self.camera_tz = camera_tz
        self.max_gap_minutes = max_gap_minutes

    def run(self) -> None:
        try:
            interp = interpolate_gps_from_csv(
                self.csv_path,
                self.photo_datetime,
                camera_tz=self.camera_tz,
                max_gap_minutes=self.max_gap_minutes,
            )
            if interp is None:
                self.finished_csv_geocode.emit(self.request_id, self.image_path, None, None)
                return
            geocode = reverse_geocode(interp.latitude, interp.longitude)
            self.finished_csv_geocode.emit(self.request_id, self.image_path, interp, geocode)
        except Exception as exc:
            self.failed_csv_geocode.emit(self.request_id, self.image_path, str(exc))


class GeminiWorker(QThread):
    """Run Gemini reporting-mark detection off the UI thread."""

    finished_detect = Signal(int, object, object)  # request_id, Path, DetectionResult
    failed_detect = Signal(int, object, str)  # request_id, Path, error message

    def __init__(
        self,
        request_id: int,
        image_path: Path,
        api_key: str,
        model: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.request_id = request_id
        self.image_path = image_path
        self.api_key = api_key
        self.model = model

    def run(self) -> None:
        try:
            result = detect_reporting_marks(
                self.image_path,
                api_key=self.api_key,
                model=self.model,
            )
            self.finished_detect.emit(self.request_id, self.image_path, result)
        except Exception as exc:
            self.failed_detect.emit(self.request_id, self.image_path, str(exc))
