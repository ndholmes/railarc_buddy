"""Headless PySide6 UI tests for RailARC Buddy."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from PIL import ExifTags, Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from railarc_buddy.config import open_settings
from railarc_buddy.gps_track_service import clear_track_cache
from railarc_buddy.ui.main_window import MainWindow
from railarc_buddy.ui.settings_dialog import SettingsDialog


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_jpeg(
    path: Path,
    date_original: str,
    *,
    offset_original: str | None = None,
    gps_lat: tuple[float, float, float] | None = None,
    gps_lat_ref: str = "N",
    gps_lon: tuple[float, float, float] | None = None,
    gps_lon_ref: str = "W",
) -> None:
    img = Image.new("RGB", (320, 200), color=(200, 90, 30))
    exif = Image.Exif()
    exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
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


def _wait_for_workers(qapp: QApplication, win: MainWindow, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while win._active_workers and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    qapp.processEvents()


def test_main_window_load_rename_advance_and_undo(qapp, tmp_path: Path) -> None:
    first = tmp_path / "IMG_001.JPEG"
    second = tmp_path / "IMG_002.JPG"
    _make_sample_jpeg(first, "2021:10:07 09:15:00")
    _make_sample_jpeg(second, "2021:10:07 09:18:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    win = MainWindow(initial_dir=tmp_path, config_path=conf_file)
    try:
        assert win.counter_label.text() == "1 / 2"
        assert win.filename_label.text() == "IMG_001.JPEG"
        assert win.include_date_check.isChecked()
        assert win.date_edit.date().year() == 2021
        assert win.date_edit.date().month() == 10
        assert win.date_edit.date().day() == 7

        win.mark_edit.setText("bnsf")
        assert win.mark_edit.text() == "BNSF"
        # Enforces max 4 uppercase letters only
        win.mark_edit.setText("csxtx")
        assert win.mark_edit.text() == "CSXT"
        win.mark_edit.setText("up9!")
        assert win.mark_edit.text() == "UP"
        win.mark_edit.setText("bnsf")
        assert win.mark_edit.text() == "BNSF"
        win.number_edit.setText("1234")
        win.city_edit.setText("Omaha")
        win.state_edit.setText("NE")
        win.country_edit.setText("US")

        assert win.preview_label.text() == "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg"
        assert win.rename_btn.isEnabled()

        # Rename with auto-advance enabled
        win.auto_advance_check.setChecked(True)
        win.rename_current_image()

        expected_first = tmp_path / "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg"
        assert expected_first.exists()
        assert not first.exists()

        # Auto-advanced to image 2 and carried over location
        assert win.counter_label.text() == "2 / 2"
        assert win.filename_label.text() == "IMG_002.JPG"
        assert win.city_edit.text() == "Omaha"
        assert win.state_edit.text() == "NE"

        # Same car on photo 2 -> bumps sequence to -001
        win.mark_edit.setText("BNSF")
        win.number_edit.setText("1234")
        assert win.preview_label.text() == "BNSF-1234-Omaha_NE-[7-Oct-2021]-001.jpg"

        # Undo restores first photo
        win.undo_last_rename()
        assert first.exists()
        assert not expected_first.exists()
        assert win.counter_label.text() == "1 / 2"
        assert win.filename_label.text() == "IMG_001.JPEG"
    finally:
        win.close()
        clear_track_cache()

    # Settings persisted to the .conf file (INI format), not registry
    assert conf_file.exists()
    text = conf_file.read_text(encoding="utf-8")
    assert "last_directory" in text


def test_hover_zoom_viewer_renders_all_modes(qapp, tmp_path: Path) -> None:
    photo = tmp_path / "sample.jpg"
    _make_sample_jpeg(photo, "2024:05:10 12:00:00")

    win = MainWindow(initial_dir=tmp_path, config_path=tmp_path / "test.conf")
    try:
        viewer = win.viewer
        viewer.resize(600, 400)
        viewer._hovering = True
        viewer._cursor_pos = QPointF(300, 200)

        for mode in ("loupe", "full", "off"):
            viewer.set_zoom_mode(mode)
            pixmap = QPixmap(viewer.size())
            viewer.render(pixmap)
            assert not pixmap.isNull()
    finally:
        win.close()
        clear_track_cache()


def test_settings_dialog_gps_csv_fields(qapp, tmp_path: Path) -> None:
    csv_path = str(tmp_path / "locations.csv")
    dlg = SettingsDialog(
        api_key="",
        gemini_model="gemini-3.8-flash",
        loupe_diameter=270,
        auto_advance=True,
        gps_csv_enabled=True,
        gps_csv_path=csv_path,
        gps_csv_camera_tz="-06:00",
        gps_csv_max_gap_minutes=90,
    )
    try:
        vals = dlg.values()
        assert vals["gps_csv_enabled"] is True
        assert vals["gps_csv_path"] == csv_path
        assert vals["gps_csv_camera_tz"] == "-06:00"
        assert vals["gps_csv_max_gap_minutes"] == 90
    finally:
        dlg.close()


def test_main_window_csv_gps_fallback_and_exif_priority(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILARC_BUDDY_CACHE", str(tmp_path / "cache"))
    clear_track_cache()
    # Track log around Eldridge / Davenport, IA (41.5799, -90.7729)
    csv_file = tmp_path / "gps_log.csv"
    csv_file.write_text(
        "1795804513,41.5799045,-90.7729583,Unknown,78,195,Unknown\n"
        "1795808684,41.5799065,-90.7728597,Unknown,20,193,Unknown\n",
        encoding="utf-8",
    )

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()

    # Photo 1: No EXIF GPS, timestamp 1795806600 UTC (13:10:00 -06:00) -> inside CSV range
    p1 = photos_dir / "IMG_001.jpg"
    _make_sample_jpeg(p1, "2026:11:27 13:10:00", offset_original="-06:00")

    # Photo 2: Has EXIF GPS (Omaha, NE) -> EXIF must win over CSV
    p2 = photos_dir / "IMG_002.jpg"
    _make_sample_jpeg(
        p2,
        "2026:11:27 13:15:00",
        offset_original="-06:00",
        gps_lat=(41.0, 15.0, 23.4),
        gps_lat_ref="N",
        gps_lon=(95.0, 56.0, 4.2),
        gps_lon_ref="W",
    )

    # Photo 3: No EXIF GPS and timestamp outside CSV range -> falls back to sticky location
    p3 = photos_dir / "IMG_003.jpg"
    _make_sample_jpeg(p3, "2020:01:01 10:00:00", offset_original="-06:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    settings = open_settings(conf_file)
    settings.setValue("gps_csv/enabled", True)
    settings.setValue("gps_csv/path", str(csv_file))
    settings.setValue("gps_csv/camera_tz", "-06:00")
    settings.setValue("gps_csv/max_gap_minutes", 180)
    settings.sync()

    win = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        # Photo 1: interpolated from CSV -> Iowa, US
        _wait_for_workers(qapp, win)
        assert win.gps_status_label.text().startswith("CSV GPS:")
        assert win.apply_gps_btn.text() == "Use CSV GPS"
        assert win.apply_gps_btn.isEnabled()
        assert win.state_edit.text() == "IA"
        assert win.country_edit.text() == "US"
        assert win.city_edit.text() != ""

        # Photo 2: EXIF GPS takes priority -> Omaha, NE
        win.go_next()
        _wait_for_workers(qapp, win)
        assert win.gps_status_label.text().startswith("EXIF GPS:")
        assert win.apply_gps_btn.text() == "Use EXIF GPS"
        assert win.city_edit.text() == "Omaha"
        assert win.state_edit.text() == "NE"

        # Photo 3: outside CSV track -> carries over Omaha, NE from previous photo
        win.go_next()
        _wait_for_workers(qapp, win)
        assert "no CSV match" in win.gps_status_label.text()
        assert win.city_edit.text() == "Omaha"
        assert win.state_edit.text() == "NE"
    finally:
        win.close()
        clear_track_cache()
