# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Background daemon-thread workers for reverse geocoding and Gemini detection."""

from __future__ import annotations

import inspect
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal

from railarc_buddy.gemini_service import (
    DEFAULT_GEMINI_MAX_IMAGE_DIM,
    DEFAULT_GEMINI_THINKING_LEVEL,
    GeminiCancelledError,
    close_shared_client,
    detect_reporting_marks,
)
from railarc_buddy.geocode_service import reverse_geocode
from railarc_buddy.gps_track_service import (
    DEFAULT_CAMERA_TZ,
    DEFAULT_MAX_GAP_MINUTES,
    interpolate_gps_from_csv,
)

# Keeps in-flight worker QObjects alive until their GUI-thread cleanup runs,
# ensuring QObject destruction never happens on a background thread.
_LIVE_WORKERS: set[_BackgroundWorker] = set()


class _BackgroundWorker(QObject):
    """Run blocking work in a Python daemon thread and emit Qt signals safely.

    Using a daemon ``threading.Thread`` instead of ``QThread`` avoids Qt's
    fatal ``QThread: Destroyed while thread is still running`` abort on window
    close / exit without ever invoking unsafe ``QThread.terminate()``.
    """

    finished = Signal()

    def __init__(self, *, name: str, parent=None) -> None:
        super().__init__(parent)
        self._thread_name = name
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.setObjectName(name)
        self.finished.connect(self._on_finished_gui, Qt.ConnectionType.QueuedConnection)

    def start(self) -> None:
        if self._thread is not None:
            return
        _LIVE_WORKERS.add(self)
        self._thread = threading.Thread(
            target=self._run_wrapper,
            name=self._thread_name,
            daemon=True,
        )
        self._thread.start()

    def isRunning(self) -> bool:  # noqa: N802
        return self._thread is not None and self._thread.is_alive()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def request_cancel(self) -> None:
        """Signal cooperative cancellation to the background task."""
        self._cancel_event.set()

    def stop(self, timeout_ms: int = 150) -> bool:
        """Request cooperative cancellation and wait briefly for clean exit.

        Never forcibly terminates the thread. If blocked in network I/O, the
        daemon thread is left to wind down safely or terminate with process exit.
        """
        self.request_cancel()
        if self._thread is not None and self._thread.is_alive() and timeout_ms > 0:
            self._thread.join(timeout=timeout_ms / 1000.0)
        return not self.isRunning()

    def _safe_emit(self, signal: Signal, *args) -> None:
        if self._cancel_event.is_set():
            return
        app = QCoreApplication.instance()
        if app is None or QCoreApplication.closingDown():
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            pass

    def _run_wrapper(self) -> None:
        try:
            if not self._cancel_event.is_set():
                self._execute()
        finally:
            app = QCoreApplication.instance()
            if app is not None and not QCoreApplication.closingDown():
                try:
                    self.finished.emit()
                except RuntimeError:
                    pass

    def _on_finished_gui(self) -> None:
        _LIVE_WORKERS.discard(self)
        self.deleteLater()

    def _execute(self) -> None:
        raise NotImplementedError


class GeocodeWorker(_BackgroundWorker):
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
        super().__init__(name=f"GeocodeWorker-{request_id}", parent=parent)
        self.request_id = request_id
        self.image_path = image_path
        self.latitude = latitude
        self.longitude = longitude

    def _execute(self) -> None:
        try:
            if self.is_cancelled():
                return
            result = reverse_geocode(self.latitude, self.longitude)
            self._safe_emit(self.finished_geocode, self.request_id, self.image_path, result)
        except Exception as exc:
            self._safe_emit(self.failed_geocode, self.request_id, self.image_path, str(exc))


class CsvGeocodeWorker(_BackgroundWorker):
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
        super().__init__(name=f"CsvGeocodeWorker-{request_id}", parent=parent)
        self.request_id = request_id
        self.image_path = image_path
        self.csv_path = csv_path
        self.photo_datetime = photo_datetime
        self.camera_tz = camera_tz
        self.max_gap_minutes = max_gap_minutes

    def _execute(self) -> None:
        try:
            if self.is_cancelled():
                return
            interp = interpolate_gps_from_csv(
                self.csv_path,
                self.photo_datetime,
                camera_tz=self.camera_tz,
                max_gap_minutes=self.max_gap_minutes,
            )
            if self.is_cancelled():
                return
            if interp is None:
                self._safe_emit(
                    self.finished_csv_geocode,
                    self.request_id,
                    self.image_path,
                    None,
                    None,
                )
                return
            geocode = reverse_geocode(interp.latitude, interp.longitude)
            self._safe_emit(
                self.finished_csv_geocode,
                self.request_id,
                self.image_path,
                interp,
                geocode,
            )
        except Exception as exc:
            self._safe_emit(self.failed_csv_geocode, self.request_id, self.image_path, str(exc))


class GeminiWorker(_BackgroundWorker):
    """Run Gemini reporting-mark detection off the UI thread."""

    finished_detect = Signal(int, object, object)  # request_id, Path, DetectionResult
    failed_detect = Signal(int, object, str)  # request_id, Path, error message

    def __init__(
        self,
        request_id: int,
        image_path: Path,
        api_key: str,
        model: str,
        *,
        thinking_level: str = DEFAULT_GEMINI_THINKING_LEVEL,
        max_image_dimension: int = DEFAULT_GEMINI_MAX_IMAGE_DIM,
        parent=None,
    ) -> None:
        super().__init__(name=f"GeminiWorker-{request_id}", parent=parent)
        self.request_id = request_id
        self.image_path = image_path
        self.api_key = api_key
        self.model = model
        self.thinking_level = thinking_level
        self.max_image_dimension = max_image_dimension
        self._client_lock = threading.Lock()
        self._client: object | None = None

    def _on_client_created(self, client: object) -> None:
        close_now = False
        with self._client_lock:
            if self._cancel_event.is_set():
                close_now = True
            else:
                self._client = client
        if close_now:
            self._close_client(client)

    @staticmethod
    def _close_client(client: object) -> None:
        close_shared_client(client)

    def request_cancel(self) -> None:
        super().request_cancel()
        with self._client_lock:
            client = self._client
            self._client = None
        if client is not None:
            self._close_client(client)

    def _execute(self) -> None:
        try:
            if self.is_cancelled():
                return
            kwargs: dict[str, object] = {
                "api_key": self.api_key,
                "model": self.model,
            }
            try:
                params = inspect.signature(detect_reporting_marks).parameters
                accepts_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                )
                if accepts_var_kw or "thinking_level" in params:
                    kwargs["thinking_level"] = self.thinking_level
                if accepts_var_kw or "max_image_dimension" in params:
                    kwargs["max_image_dimension"] = self.max_image_dimension
                if accepts_var_kw or "cancel_event" in params:
                    kwargs["cancel_event"] = self._cancel_event
                if accepts_var_kw or "on_client_created" in params:
                    kwargs["on_client_created"] = self._on_client_created
            except (TypeError, ValueError):
                pass

            result = detect_reporting_marks(self.image_path, **kwargs)
            self._safe_emit(self.finished_detect, self.request_id, self.image_path, result)
        except GeminiCancelledError:
            return
        except Exception as exc:
            self._safe_emit(self.failed_detect, self.request_id, self.image_path, str(exc))
        finally:
            with self._client_lock:
                self._client = None
