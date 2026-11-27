# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Background QThread workers for reverse geocoding and Gemini detection."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal

from railarc_buddy.gemini_service import detect_reporting_marks
from railarc_buddy.geocode_service import reverse_geocode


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
