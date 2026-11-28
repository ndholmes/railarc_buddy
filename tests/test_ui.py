"""Headless PySide6 UI tests for RailARC Buddy."""

from __future__ import annotations

import gc
import os
import threading
import time
from pathlib import Path

import pytest
from PIL import ExifTags, Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QPointF, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from railarc_buddy.config import open_settings
from railarc_buddy.gps_track_service import clear_track_cache
from railarc_buddy.models import DetectionResult, EquipmentEntry
from railarc_buddy.ui.main_window import MainWindow
from railarc_buddy.ui.settings_dialog import SettingsDialog
from railarc_buddy.ui.xmp_dialog import XmpInspectorDialog
from railarc_buddy.xmp_service import read_railarc_xmp, write_railarc_xmp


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
        assert win.date_precision_combo.currentData() == "day"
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
        win.other_cars_edit.setText("UP 844, TTX 154209")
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

        # Copy previous reporting mark, number & other cars -> fills all three and bumps sequence to -001
        win.copy_prev_equip_btn.click()
        assert win.mark_edit.text() == "BNSF"
        assert win.number_edit.text() == "1234"
        assert win.other_cars_edit.text() == "UP 844, TTX 154209"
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
            if mode == "full":
                assert viewer.zoom_factor == pytest.approx(1.0)
                viewer.set_zoom_factor(0.5)
                assert viewer.zoom_factor == pytest.approx(1.0)
                viewer.set_zoom_factor(2.5)
                assert viewer.zoom_factor == pytest.approx(2.5)
            elif mode == "loupe":
                assert viewer.zoom_factor == pytest.approx(3.5)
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
        xmp_enabled=True,
        contributor_name="Nathan Holmes",
        contributor_user_id="1042",
        image_license="CC-BY-SA-4.0",
    )
    try:
        vals = dlg.values()
        assert vals["gps_csv_enabled"] is True
        assert vals["gps_csv_path"] == csv_path
        assert vals["gps_csv_camera_tz"] == "-06:00"
        assert vals["gps_csv_max_gap_minutes"] == 90
        assert vals["xmp_enabled"] is True
        assert vals["contributor_name"] == "Nathan Holmes"
        assert vals["contributor_user_id"] == "1042"
        assert vals["image_license"] == "CC-BY-SA-4.0"
        assert dlg.image_license_combo.count() == 6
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


def test_lock_location_preserves_fields_and_shows_resolved_gps(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILARC_BUDDY_CACHE", str(tmp_path / "cache"))
    clear_track_cache()

    csv_file = tmp_path / "gps_log.csv"
    csv_file.write_text(
        "1795804513,41.5799045,-90.7729583,Unknown,78,195,Unknown\n"
        "1795808684,41.5799065,-90.7728597,Unknown,20,193,Unknown\n",
        encoding="utf-8",
    )

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()

    # Photo 1: plain photo where user enters manual location and locks it
    p1 = photos_dir / "IMG_001.jpg"
    _make_sample_jpeg(p1, "2026:11:27 12:00:00", offset_original="-06:00")

    # Photo 2: has EXIF GPS (Omaha, NE) — resolved for preview, but locked fields stay Cheyenne, WY
    p2 = photos_dir / "IMG_002.jpg"
    _make_sample_jpeg(
        p2,
        "2026:11:27 13:10:00",
        offset_original="-06:00",
        gps_lat=(41.0, 15.0, 23.4),
        gps_lat_ref="N",
        gps_lon=(95.0, 56.0, 4.2),
        gps_lon_ref="W",
    )

    # Photo 3: no EXIF GPS, inside CSV range — resolved for preview, but locked fields stay Cheyenne, WY
    p3 = photos_dir / "IMG_003.jpg"
    _make_sample_jpeg(p3, "2026:11:27 13:10:00", offset_original="-06:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    settings = open_settings(conf_file)
    settings.setValue("gps_csv/enabled", True)
    settings.setValue("gps_csv/path", str(csv_file))
    settings.setValue("gps_csv/camera_tz", "-06:00")
    settings.sync()

    win = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        _wait_for_workers(qapp, win)
        assert win.lock_location_check.styleSheet() == ""

        win.city_edit.setText("Cheyenne")
        win.state_edit.setText("WY")
        win.country_edit.setText("US")
        win.lock_location_check.setChecked(True)

        assert not win.sticky_location_check.isEnabled()
        assert "#dc2626" in win.lock_location_check.styleSheet()

        # Navigate to photo 2 (has EXIF GPS): shows resolved Omaha, NE, keeps Cheyenne, WY
        win.go_next()
        _wait_for_workers(qapp, win)
        assert win.gps_status_label.text().startswith("EXIF GPS:")
        assert "Omaha" in win.gps_status_label.text()
        assert "#dc2626" in win.lock_location_check.styleSheet()
        assert win.city_edit.text() == "Cheyenne"
        assert win.state_edit.text() == "WY"
        assert win.country_edit.text() == "US"

        # Navigate to photo 3 (matches CSV GPS): shows resolved IA coords/city, keeps Cheyenne, WY
        win.go_next()
        _wait_for_workers(qapp, win)
        assert win.gps_status_label.text().startswith("CSV GPS:")
        assert "IA" in win.gps_status_label.text()
        assert "#dc2626" in win.lock_location_check.styleSheet()
        assert win.city_edit.text() == "Cheyenne"
        assert win.state_edit.text() == "WY"
        assert win.country_edit.text() == "US"

        # Unchecking clears the warning style and resumes normal GPS auto-fill on subsequent photos
        win.lock_location_check.setChecked(False)
        assert win.sticky_location_check.isEnabled()
        assert win.lock_location_check.styleSheet() == ""
        assert win.city_edit.text() == "Cheyenne"

        win.go_previous()
        _wait_for_workers(qapp, win)
        assert win.gps_status_label.text().startswith("EXIF GPS:")
        assert win.city_edit.text() == "Omaha"
        assert win.state_edit.text() == "NE"
    finally:
        win.close()
        clear_track_cache()


def test_load_directory_starts_on_first_unrenamed_image(qapp, tmp_path: Path) -> None:
    # Naturally sorted order:
    # 0: BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg (renamed)
    # 1: BNSF-5678-Omaha_NE-[7-Oct-2021]-000.jpg (renamed)
    # 2: IMG_001.jpg (unrenamed) <- should start here
    # 3: IMG_002.jpg (unrenamed)
    mixed_dir = tmp_path / "mixed"
    mixed_dir.mkdir()
    _make_sample_jpeg(mixed_dir / "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg", "2021:10:07 09:00:00")
    _make_sample_jpeg(mixed_dir / "BNSF-5678-Omaha_NE-[7-Oct-2021]-000.jpg", "2021:10:07 09:05:00")
    _make_sample_jpeg(mixed_dir / "IMG_001.jpg", "2021:10:07 09:10:00")
    _make_sample_jpeg(mixed_dir / "IMG_002.jpg", "2021:10:07 09:15:00")

    win = MainWindow(initial_dir=mixed_dir, config_path=tmp_path / "test.conf")
    try:
        assert win.counter_label.text() == "3 / 4"
        assert win.filename_label.text() == "IMG_001.jpg"
        assert not win.renamed_badge.isVisibleTo(win)

        # If all files are already renamed, fall back to index 0
        all_renamed_dir = tmp_path / "all_renamed"
        all_renamed_dir.mkdir()
        _make_sample_jpeg(
            all_renamed_dir / "UP-1989-Denver_CO-[8-Oct-2021]-000.jpg",
            "2021:10:08 10:00:00",
        )
        _make_sample_jpeg(
            all_renamed_dir / "UP-1996-Denver_CO-[8-Oct-2021]-000.jpg",
            "2021:10:08 10:05:00",
        )

        win.load_directory(all_renamed_dir)
        assert win.counter_label.text() == "1 / 2"
        assert win.filename_label.text() == "UP-1989-Denver_CO-[8-Oct-2021]-000.jpg"
        assert win.renamed_badge.isVisibleTo(win)
    finally:
        win.close()
        clear_track_cache()


def test_inexact_month_year_and_year_only_dates(qapp, tmp_path: Path) -> None:
    photos_dir = tmp_path / "slides"
    photos_dir.mkdir()
    # Slide scans without EXIF date
    s1 = photos_dir / "SCAN_001.jpg"
    s2 = photos_dir / "SCAN_002.jpg"
    Image.new("RGB", (64, 48), color=(40, 40, 40)).save(s1, format="JPEG")
    Image.new("RGB", (64, 48), color=(40, 40, 40)).save(s2, format="JPEG")

    win = MainWindow(initial_dir=photos_dir, config_path=tmp_path / "test.conf")
    try:
        # Undated slide scan defaults to Unknown ([unknown])
        assert win.date_precision_combo.currentData() == "unknown"
        assert not win.date_edit.isEnabled()

        win.mark_edit.setText("DRGW")
        win.number_edit.setText("5371")
        win.city_edit.setText("Pueblo")
        win.state_edit.setText("CO")
        win.country_edit.setText("US")
        assert win.preview_label.text() == "DRGW-5371-Pueblo_CO-[unknown]-000.jpg"

        # Switch to Month & Year -> switches to free-type line edit and allows typing directly
        month_idx = win.date_precision_combo.findData("month")
        win.date_precision_combo.setCurrentIndex(month_idx)
        assert win.date_input_stack.currentWidget() is win.inexact_date_edit
        assert win.inexact_date_edit.isEnabled()
        assert win.inexact_date_edit.selectedText() == win.inexact_date_edit.text()

        # Type naturally in flexible formats (e.g. "aug 1987" or "8/1987")
        win.inexact_date_edit.setText("aug 1987")
        assert win.preview_label.text() == "DRGW-5371-Pueblo_CO-[Aug-1987]-000.jpg"
        assert win.rename_btn.isEnabled()

        # Partial/invalid input disables rename cleanly until valid
        win.inexact_date_edit.setText("au")
        assert not win.rename_btn.isEnabled()
        win.inexact_date_edit.setText("8/1987")
        assert win.preview_label.text() == "DRGW-5371-Pueblo_CO-[Aug-1987]-000.jpg"
        assert win.rename_btn.isEnabled()

        # Rename photo 1 and auto-advance to photo 2 -> carries over Month & Year precision
        win.auto_advance_check.setChecked(True)
        win.rename_current_image()
        renamed1 = photos_dir / "DRGW-5371-Pueblo_CO-[Aug-1987]-000.jpg"
        assert renamed1.exists()

        assert win.filename_label.text() == "SCAN_002.jpg"
        assert win.date_precision_combo.currentData() == "month"
        assert win.inexact_date_edit.text() == "Aug-1987"
        assert win.date_edit.date().year() == 1987
        assert win.date_edit.date().month() == 8

        # Switch photo 2 to Year only -> free-type year line edit -> [1987]
        year_idx = win.date_precision_combo.findData("year")
        win.date_precision_combo.setCurrentIndex(year_idx)
        assert win.date_input_stack.currentWidget() is win.inexact_date_edit
        assert win.inexact_date_edit.text() == "1987"
        win.mark_edit.setText("DRGW")
        win.number_edit.setText("5372")
        assert win.preview_label.text() == "DRGW-5372-Pueblo_CO-[1987]-000.jpg"

        # Switch photo 2 to Unknown -> [unknown] and disables date_edit
        unknown_idx = win.date_precision_combo.findData("unknown")
        win.date_precision_combo.setCurrentIndex(unknown_idx)
        assert not win.date_edit.isEnabled()
        assert win.preview_label.text() == "DRGW-5372-Pueblo_CO-[unknown]-000.jpg"

        # Rename photo 2 with [unknown], then navigate back & forward to verify round-trip
        win.auto_advance_check.setChecked(False)
        win.rename_current_image()
        renamed2 = photos_dir / "DRGW-5372-Pueblo_CO-[unknown]-000.jpg"
        assert renamed2.exists()

        # Go back to renamed photo 1 -> parses [Aug-1987] with month precision
        win.go_previous()
        assert win.renamed_badge.isVisibleTo(win)
        assert win.date_precision_combo.currentData() == "month"
        assert win.date_input_stack.currentWidget() is win.inexact_date_edit
        assert win.inexact_date_edit.text() == "Aug-1987"
        assert win.date_edit.date().year() == 1987
        assert win.date_edit.date().month() == 8

        # Forward to photo 2 -> parses [unknown] with unknown precision
        win.go_next()
        assert win.renamed_badge.isVisibleTo(win)
        assert win.date_precision_combo.currentData() == "unknown"
        assert not win.date_edit.isEnabled()
        assert not win.apply_exif_date_btn.isEnabled()
    finally:
        win.close()
        clear_track_cache()


def test_use_exif_date_button_restores_exact_exif_date(qapp, tmp_path: Path) -> None:
    photo = tmp_path / "IMG_100.jpg"
    _make_sample_jpeg(photo, "2021:10:07 14:23:05")

    win = MainWindow(initial_dir=tmp_path, config_path=tmp_path / "test.conf")
    try:
        assert win.apply_exif_date_btn.isEnabled()
        assert "7-Oct-2021" in win.date_status_label.text()
        assert win.date_precision_combo.currentData() == "day"
        assert win.date_edit.date() == QDate(2021, 10, 7)

        win.mark_edit.setText("BNSF")
        win.number_edit.setText("1234")

        # User accidentally changes precision and date
        win.date_precision_combo.setCurrentIndex(win.date_precision_combo.findData("month"))
        win.inexact_date_edit.setText("Aug-1987")
        assert win.preview_label.text() == "BNSF-1234-[Aug-1987]-000.jpg"

        # Clicking "Use EXIF Date" restores exact EXIF date & switches back to Exact mode
        win.apply_exif_date_btn.click()
        assert win.date_precision_combo.currentData() == "day"
        assert win.date_input_stack.currentWidget() is win.date_edit
        assert win.date_edit.isEnabled()
        assert win.date_edit.date() == QDate(2021, 10, 7)
        assert win.preview_label.text() == "BNSF-1234-[7-Oct-2021]-000.jpg"
    finally:
        win.close()
        clear_track_cache()


def test_auto_gemini_checkbox_detects_only_unrenamed_photos(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    p_renamed = photos_dir / "UP-1989-Omaha_NE-[7-Oct-2021]-000.jpg"
    p_unrenamed_1 = photos_dir / "IMG_001.jpg"
    p_unrenamed_2 = photos_dir / "IMG_002.jpg"
    p_unrenamed_3 = photos_dir / "IMG_003.jpg"
    _make_sample_jpeg(p_renamed, "2021:10:07 09:00:00")
    _make_sample_jpeg(p_unrenamed_1, "2021:10:07 09:05:00")
    _make_sample_jpeg(p_unrenamed_2, "2021:10:07 09:10:00")
    _make_sample_jpeg(p_unrenamed_3, "2021:10:07 09:15:00")

    called_paths: list[Path] = []

    def _fake_detect(image_path: Path, *, api_key: str = "", model: str = "") -> DetectionResult:
        called_paths.append(image_path)
        num_map = {
            "IMG_001.jpg": "4321",
            "IMG_002.jpg": "9876",
            "IMG_003.jpg": "5555",
        }
        return DetectionResult(
            reporting_mark="BNSF",
            equipment_number=num_map.get(image_path.name, "1111"),
            confidence="high",
            notes="Clear stencil",
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("railarc_buddy.ui.workers.detect_reporting_marks", _fake_detect)

    win = MainWindow(initial_dir=photos_dir, config_path=tmp_path / "test.conf")
    try:
        # Defaults to unchecked and does not auto-send on startup
        assert not win.auto_gemini_check.isChecked()
        assert win.filename_label.text() == "IMG_001.jpg"
        assert called_paths == []

        # Checking the box detects current photo AND prefetches the next unrenamed photo (IMG_002)
        win.auto_gemini_check.setChecked(True)
        _wait_for_workers(qapp, win)
        assert set(called_paths) == {p_unrenamed_1, p_unrenamed_2}
        assert p_unrenamed_3 not in called_paths  # only prefetches 1 ahead
        assert win.mark_edit.text() == "BNSF"
        assert win.number_edit.text() == "4321"
        assert p_unrenamed_2 in win._gemini_cache

        # Stepping to IMG_002 uses cached result immediately (no duplicate call) and prefetches IMG_003
        win.go_next()
        assert win.mark_edit.text() == "BNSF"
        assert win.number_edit.text() == "9876"
        assert "(cached)" in win.gemini_status_label.text()
        _wait_for_workers(qapp, win)
        assert called_paths.count(p_unrenamed_2) == 1
        assert p_unrenamed_3 in called_paths
        assert p_unrenamed_3 in win._gemini_cache

        # Stepping to IMG_003 uses cached result immediately; UP-1989 is already renamed so NOT prefetched
        win.go_next()
        assert win.mark_edit.text() == "BNSF"
        assert win.number_edit.text() == "5555"
        assert "(cached)" in win.gemini_status_label.text()
        _wait_for_workers(qapp, win)
        assert p_renamed not in called_paths

        # Stepping forward to the already-renamed photo does NOT send it and clears
        # any stale "Gemini detected..." status bar message from the prior image
        assert win.statusBar().currentMessage().startswith("Gemini detected ")
        win.go_next()
        _wait_for_workers(qapp, win)
        assert win.filename_label.text() == p_renamed.name
        assert p_renamed not in called_paths
        assert win.statusBar().currentMessage() == ""
        assert win.mark_edit.text() == "UP"
        assert win.number_edit.text() == "1989"

        # Manual Detect button click still works cleanly
        win.detect_btn.click()
        _wait_for_workers(qapp, win)
        assert p_renamed in called_paths
    finally:
        win.close()
        clear_track_cache()


def test_main_window_embeds_reads_updates_and_undoes_railarc_xmp(qapp, tmp_path: Path) -> None:
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    p1 = photos_dir / "IMG_001.jpg"
    p2 = photos_dir / "IMG_002.jpg"
    _make_sample_jpeg(p1, "2021:10:07 09:15:00")
    _make_sample_jpeg(p2, "2021:10:07 09:20:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    settings = open_settings(conf_file)
    settings.setValue("xmp/enabled", True)
    settings.setValue("xmp/contributor_name", "Nathan Holmes")
    settings.setValue("xmp/contributor_user_id", "1042")
    settings.setValue("xmp/image_license", "CC-BY-ND-4.0")
    settings.sync()

    win = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        # Notes section starts collapsed when photo has no notes; license shows Not Specified + default
        assert not win.notes_toggle_btn.isChecked()
        assert not win.notes_edit.isVisibleTo(win)
        assert win.license_combo.currentData() == "CC-BY-ND-4.0"
        assert "Not Specified" in win.license_combo.currentText()

        win.mark_edit.setText("DRGW")
        win.number_edit.setText("5371")
        win.other_cars_edit.setText("SP 8241, TTX 154209")
        win.notes_toggle_btn.setChecked(True)
        assert win.notes_edit.isVisibleTo(win)
        win.notes_edit.setPlainText("Fresh out of Burnham Shops")
        win.city_edit.setText("Pueblo")
        win.state_edit.setText("CO")
        win.country_edit.setText("US")

        # Invalid other_cars disables rename until fixed
        win.other_cars_edit.setText("SP 8241, INVALID")
        assert not win.rename_btn.isEnabled()
        win.other_cars_edit.setText("SP 8241, TTX 154209")
        assert win.rename_btn.isEnabled()

        # Rename photo 1 -> writes lossless RailARC XMP block
        win.auto_advance_check.setChecked(True)
        win.rename_current_image()

        renamed1 = photos_dir / "DRGW-5371-Pueblo_CO-[7-Oct-2021]-000.jpg"
        assert renamed1.exists()
        xmp1 = read_railarc_xmp(renamed1)
        assert xmp1 is not None
        assert xmp1.reporting_mark == "DRGW"
        assert xmp1.equipment_number == "5371"
        assert xmp1.city == "Pueblo"
        assert xmp1.state == "CO"
        assert xmp1.country == "US"
        assert xmp1.contributor_name == "Nathan Holmes"
        assert xmp1.contributor_user_id == "1042"
        assert xmp1.license == "CC-BY-ND-4.0"
        assert xmp1.other_equipment == [
            EquipmentEntry("SP", "8241"),
            EquipmentEntry("TTX", "154209"),
        ]
        assert xmp1.notes == "Fresh out of Burnham Shops"

        # Navigating back reloads Other Cars, Notes, and License from embedded XMP and expands Notes
        win.go_previous()
        assert win.other_cars_edit.text() == "SP 8241, TTX 154209"
        assert win.notes_toggle_btn.isChecked()
        assert win.notes_edit.isVisibleTo(win)
        assert win.notes_edit.toPlainText() == "Fresh out of Burnham Shops"
        assert win.license_combo.currentData() == "CC-BY-ND-4.0"
        assert "Not Specified" not in win.license_combo.currentText()
        assert not win.rename_btn.isEnabled()

        # Editing Other Equipment, Notes, and per-photo License enables "Update XMP"
        win.other_cars_edit.setText("SP 8241")
        win.notes_edit.setPlainText("Updated yard note")
        win.license_combo.setCurrentIndex(win.license_combo.findData("CC-BY-4.0"))
        assert win.rename_btn.text() == "Update XMP"
        assert win.rename_btn.isEnabled()
        win.auto_advance_check.setChecked(False)
        win.rename_current_image()

        xmp_updated = read_railarc_xmp(renamed1)
        assert xmp_updated is not None
        assert xmp_updated.other_equipment == [EquipmentEntry("SP", "8241")]
        assert xmp_updated.notes == "Updated yard note"
        assert xmp_updated.license == "CC-BY-4.0"

        # Undo XMP update restores previous XMP (including previous license); second undo restores original file
        win.undo_last_rename()
        assert win.other_cars_edit.text() == "SP 8241, TTX 154209"
        assert win.notes_edit.toPlainText() == "Fresh out of Burnham Shops"
        assert win.license_combo.currentData() == "CC-BY-ND-4.0"
        win.undo_last_rename()
        assert p1.exists()
        assert not renamed1.exists()
        assert read_railarc_xmp(p1) is None
    finally:
        win.close()
        clear_track_cache()


def test_xmp_inspector_dialog_and_menu_shortcut(qapp, tmp_path: Path) -> None:
    from datetime import date
    from railarc_buddy.models import PhotoMetadata

    jpg_plain = tmp_path / "plain.jpg"
    jpg_tagged = tmp_path / "tagged.jpg"
    _make_sample_jpeg(jpg_plain, "2021:10:07 09:00:00")
    _make_sample_jpeg(jpg_tagged, "2021:10:07 09:05:00")

    write_railarc_xmp(
        jpg_tagged,
        PhotoMetadata(
            reporting_mark="DRGW",
            equipment_number="5371",
            city="Pueblo",
            state="CO",
            country="US",
            photo_date=date(1987, 8, 1),
            date_precision="month",
            other_equipment=[EquipmentEntry("SP", "8241")],
            notes="Morning light at Pueblo yard",
            contributor_name="Nathan Holmes",
            contributor_user_id="1042",
            license="CC-BY-NC-ND-4.0",
        ),
    )

    # Menu action has Ctrl+I shortcut wired
    win = MainWindow(initial_dir=tmp_path, config_path=tmp_path / "test.conf")
    try:
        assert win._inspect_xmp_action.shortcut().toString() == "Ctrl+I"
    finally:
        win.close()
        clear_track_cache()

    dlg = XmpInspectorDialog(image_path=jpg_plain)
    try:
        assert "No RailARC XMP" in dlg.railarc_xml_edit.toPlainText()
        assert not dlg.copy_btn.isEnabled()

        dlg.load_image(jpg_tagged)
        assert dlg.copy_btn.isEnabled()
        assert "DRGW" in dlg.railarc_xml_edit.toPlainText()
        assert "Nathan Holmes" in dlg.railarc_xml_edit.toPlainText()
        assert "8241" in dlg.railarc_xml_edit.toPlainText()
        assert dlg._field_labels["primary"].text() == "DRGW 5371"
        assert dlg._field_labels["other"].text() == "SP 8241"
        assert dlg._field_labels["notes"].text() == "Morning light at Pueblo yard"
        assert "1042" in dlg._field_labels["contributor"].text()
        assert "BY-NC-ND" in dlg._field_labels["license"].text()
    finally:
        dlg.close()


def test_thumbnail_strip_toggle_persistence_selection_and_render(qapp, tmp_path: Path) -> None:
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    for i in range(1, 13):
        _make_sample_jpeg(photos_dir / f"IMG_{i:03d}.jpg", f"2021:10:07 09:{i:02d}:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    win = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        # Defaults to off
        assert win._toggle_thumbnails_action.shortcut().toString() == "Ctrl+T"
        assert not win._toggle_thumbnails_action.isChecked()
        assert not win.thumbnail_strip.isVisibleTo(win)
        assert win.thumbnail_strip.model.rowCount() == 12

        # Turning on via menu action shows the strip and allows thumbnail scrubbing
        win._toggle_thumbnails_action.setChecked(True)
        assert win.thumbnail_strip.isVisibleTo(win)

        # Render strip offscreen and wait briefly for background thumbnail decode
        win.thumbnail_strip.resize(600, 118)
        pixmap = QPixmap(win.thumbnail_strip.size())
        win.thumbnail_strip.render(pixmap)
        assert not pixmap.isNull()
        win.thumbnail_strip.model._pool.waitForDone(3000)
        qapp.processEvents()
        win.thumbnail_strip.render(pixmap)

        # Simulate a real mouse click on thumbnail index 3 (IMG_004.jpg) and verify
        # scrolling does NOT shift highlight onto a different item
        idx3 = win.thumbnail_strip.model.index(3, 0)
        rect3 = win.thumbnail_strip.view.visualRect(idx3)
        click_pt = QPointF(rect3.center())
        scroll_before = win.thumbnail_strip.view.horizontalScrollBar().value()
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            click_pt,
            click_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        release = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            click_pt,
            click_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(win.thumbnail_strip.view.viewport(), press)
        QApplication.sendEvent(win.thumbnail_strip.view.viewport(), release)
        qapp.processEvents()

        assert win.filename_label.text() == "IMG_004.jpg"
        assert win.counter_label.text() == "4 / 12"
        assert win.thumbnail_strip.model.active_row == 3
        assert win.thumbnail_strip.view.currentIndex().row() == 3
        assert win.thumbnail_strip.view.horizontalScrollBar().value() == scroll_before

        # Renaming IMG_004 updates the thumbnail model's renamed badge in place
        win.mark_edit.setText("UP")
        win.number_edit.setText("844")
        win.auto_advance_check.setChecked(False)
        win.rename_current_image()
        assert win.thumbnail_strip.model.is_renamed_at(3)

        # Undo flips renamed badge back off
        win.undo_last_rename()
        assert not win.thumbnail_strip.model.is_renamed_at(3)
    finally:
        win.close()

    # Re-opening with the same .conf restores thumbnail strip as ON
    win2 = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        assert win2._toggle_thumbnails_action.isChecked()
        assert win2.thumbnail_strip.isVisibleTo(win2)
    finally:
        win2.close()
        clear_track_cache()


def test_license_dropdown_notes_missing_and_unrecognized_xmp_licenses(qapp, tmp_path: Path) -> None:
    from datetime import date
    from railarc_buddy.models import PhotoMetadata

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()

    # 1. Already-renamed photo with RailARC XMP that has NO license specified
    p_no_lic = photos_dir / "BNSF-1001-Omaha_NE-[7-Oct-2021]-000.jpg"
    _make_sample_jpeg(p_no_lic, "2021:10:07 09:00:00")
    write_railarc_xmp(
        p_no_lic,
        PhotoMetadata(
            reporting_mark="BNSF",
            equipment_number="1001",
            city="Omaha",
            state="NE",
            country="US",
            photo_date=date(2021, 10, 7),
            license="",
        ),
    )

    # 2. Already-renamed photo with an unrecognized custom license in XMP
    p_custom = photos_dir / "BNSF-1002-Omaha_NE-[7-Oct-2021]-000.jpg"
    _make_sample_jpeg(p_custom, "2021:10:07 09:05:00")
    write_railarc_xmp(
        p_custom,
        PhotoMetadata(
            reporting_mark="BNSF",
            equipment_number="1002",
            city="Omaha",
            state="NE",
            country="US",
            photo_date=date(2021, 10, 7),
            license="Public Domain Custom",
        ),
    )

    # 3. Unrenamed photo with no XMP yet
    p_fresh = photos_dir / "IMG_003.jpg"
    _make_sample_jpeg(p_fresh, "2021:10:07 09:10:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    settings = open_settings(conf_file)
    settings.setValue("xmp/image_license", "CC-BY-SA-4.0")
    settings.sync()

    win = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        # Starts on first unrenamed photo (IMG_003.jpg) -> notes Not Specified + shows Settings default
        assert win.filename_label.text() == "IMG_003.jpg"
        assert "Not Specified" in win.license_combo.currentText()
        assert "CC BY-SA 4.0" in win.license_combo.currentText()
        assert win.license_combo.currentData() == "CC-BY-SA-4.0"

        # Step back to p_custom -> shows Unrecognized in XMP: Public Domain Custom
        win.go_previous()
        assert win.filename_label.text() == p_custom.name
        assert win.license_combo.currentText() == "Unrecognized in XMP: Public Domain Custom"
        assert win.license_combo.currentData() == "Public Domain Custom"

        # Step back to p_no_lic -> shows Not Specified and clears custom item
        win.go_previous()
        assert win.filename_label.text() == p_no_lic.name
        assert win.license_combo.currentText() == "Not Specified"
        assert win.license_combo.currentData() == ""
        assert win.license_combo.findData("Public Domain Custom") == -1
    finally:
        win.close()
        clear_track_cache()


def test_close_window_while_gemini_worker_running(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from railarc_buddy.ui.workers import _LIVE_WORKERS

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    p1 = photos_dir / "IMG_001.jpg"
    _make_sample_jpeg(p1, "2021:10:07 09:00:00")

    started_event = threading.Event()
    unblock_event = threading.Event()
    closed_clients: list[bool] = []
    callback_called = False

    class _FakeClient:
        def close(self) -> None:
            closed_clients.append(True)

    def _blocking_detect(
        image_path: Path,
        *,
        api_key: str = "",
        model: str = "",
        cancel_event: threading.Event | None = None,
        on_client_created=None,
    ) -> DetectionResult:
        if on_client_created is not None:
            on_client_created(_FakeClient())
        started_event.set()
        # Simulate a blocking HTTP call that ignores cancel_event until unblocked
        unblock_event.wait(timeout=10.0)
        return DetectionResult(reporting_mark="BNSF", equipment_number="1234", confidence="high")

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("railarc_buddy.ui.workers.detect_reporting_marks", _blocking_detect)

    win = MainWindow(initial_dir=photos_dir, config_path=tmp_path / "test.conf")
    orig_finished = win._on_gemini_finished

    def _spy_finished(*args, **kwargs) -> None:
        nonlocal callback_called
        callback_called = True
        orig_finished(*args, **kwargs)

    win._on_gemini_finished = _spy_finished  # type: ignore[method-assign]
    win.show()
    worker = None
    try:
        win.run_gemini_detection()

        assert started_event.wait(timeout=5.0), "Worker did not start in time"
        assert len(win._active_workers) == 1
        worker = next(iter(win._active_workers))
        assert worker.isRunning()

        # Closing MainWindow while Gemini is blocked must return promptly without
        # crashing or invoking QThread.terminate()
        t0 = time.monotonic()
        win.close()
        elapsed = time.monotonic() - t0

        assert elapsed < 1.5, f"closeEvent blocked too long: {elapsed:.2f}s"
        assert len(win._active_workers) == 0
        assert worker.is_cancelled()
        assert closed_clients == [True]

        # Destroying MainWindow while the daemon worker is still blocked must not abort
        del win
        gc.collect()
        qapp.processEvents()

        # Once the blocked call eventually returns, it exits cleanly without calling
        # into the closed window and cleans up from _LIVE_WORKERS on the GUI thread
        unblock_event.set()
        deadline = time.monotonic() + 3.0
        while (worker.isRunning() or worker in _LIVE_WORKERS) and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        qapp.processEvents()

        assert not worker.isRunning()
        assert worker not in _LIVE_WORKERS
        assert not callback_called
    finally:
        unblock_event.set()
        clear_track_cache()


def test_gemini_timing_log_display_and_dialog(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from railarc_buddy.models import GeminiTiming
    from railarc_buddy.ui.timing_dialog import GeminiTimingDialog

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    p1 = photos_dir / "IMG_001.jpg"
    _make_sample_jpeg(p1, "2021:10:07 09:00:00")

    def _fake_detect(image_path: Path, *, api_key: str = "", model: str = "") -> DetectionResult:
        return DetectionResult(
            reporting_mark="UP",
            equipment_number="1989",
            confidence="high",
            notes="Clear nose number",
            timing=GeminiTiming(
                model="gemini-3.8-flash",
                import_ms=5.0,
                prep_ms=140.0,
                client_ms=6.0,
                api_ms=6850.0,
                parse_ms=1.0,
                total_ms=7002.0,
                orig_width=4000,
                orig_height=3000,
                upload_width=2048,
                upload_height=1536,
                upload_bytes=280 * 1024,
                prompt_tokens=1100,
                thoughts_tokens=620,
                output_tokens=42,
                total_tokens=1762,
            ),
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("railarc_buddy.ui.workers.detect_reporting_marks", _fake_detect)

    win = MainWindow(initial_dir=photos_dir, config_path=tmp_path / "test.conf")
    try:
        win.run_gemini_detection()
        _wait_for_workers(qapp, win)

        # Inline status line shows brief timing breakdown + tooltip has full detail
        assert "7.00s" in win.gemini_status_label.text()
        assert "prep 0.14s" in win.gemini_status_label.text()
        assert "API 6.85s" in win.gemini_status_label.text()
        assert "think 620 tok" in win.gemini_status_label.text()
        assert "4000x3000 -> 2048x1536" in win.gemini_status_label.toolTip()

        # Timing log recorded the call and GeminiTimingDialog renders a copyable report
        assert len(win._gemini_timing_log) == 1
        dlg = GeminiTimingDialog(win._gemini_timing_log, configured_model=win._gemini_model)
        try:
            report_text = dlg.report_edit.toPlainText()
            assert "IMG_001.jpg" in report_text
            assert "api=6.85s" in report_text
            assert "think=620" in report_text
            assert "test-key" not in report_text
            assert str(photos_dir) not in report_text

            dlg.clear_btn.click()
            assert len(win._gemini_timing_log) == 0
            assert "No Gemini calls recorded" in dlg.report_edit.toPlainText()
        finally:
            dlg.close()
    finally:
        win.close()
        clear_track_cache()


def test_settings_and_main_window_gemini_thinking_level(
    qapp,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dlg = SettingsDialog(
        api_key="",
        gemini_model="gemini-3.8-flash",
        gemini_thinking_level="medium",
        gemini_max_image_dimension=1024,
        loupe_diameter=270,
        auto_advance=True,
    )
    try:
        assert dlg.thinking_level_combo.findData("minimal") == -1
        assert dlg.thinking_level_combo.currentData() == "medium"
        assert dlg.values()["gemini_thinking_level"] == "medium"
        assert dlg.gemini_max_dim_spin.minimum() == 1024
        assert dlg.gemini_max_dim_spin.maximum() == 2048
        assert dlg.values()["gemini_max_image_dimension"] == 1024
        dlg.thinking_level_combo.setCurrentIndex(dlg.thinking_level_combo.findData("high"))
        dlg.gemini_max_dim_spin.setValue(1536)
        assert dlg.values()["gemini_thinking_level"] == "high"
        assert dlg.values()["gemini_max_image_dimension"] == 1536
    finally:
        dlg.close()

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir()
    _make_sample_jpeg(photos_dir / "IMG_001.jpg", "2021:10:07 09:00:00")

    conf_file = tmp_path / "railarc-buddy.conf"
    settings = open_settings(conf_file)
    settings.setValue("gemini/thinking_level", "medium")
    settings.setValue("gemini/max_image_dimension", 1024)
    settings.sync()

    seen_calls: list[tuple[str, int]] = []

    def _fake_detect(
        image_path: Path,
        *,
        api_key: str = "",
        model: str = "",
        thinking_level: str = "",
        max_image_dimension: int = 0,
    ) -> DetectionResult:
        seen_calls.append((thinking_level, max_image_dimension))
        return DetectionResult(reporting_mark="BNSF", equipment_number="1234", confidence="high")

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("railarc_buddy.ui.workers.detect_reporting_marks", _fake_detect)

    win = MainWindow(initial_dir=photos_dir, config_path=conf_file)
    try:
        assert win._gemini_thinking_level == "medium"
        assert win._gemini_max_image_dim == 1024
        win.run_gemini_detection()
        _wait_for_workers(qapp, win)
        assert seen_calls == [("medium", 1024)]
    finally:
        win.close()
        clear_track_cache()
