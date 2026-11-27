"""Headless PySide6 UI tests for RailARC Buddy."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import ExifTags, Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from railarc_buddy.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_jpeg(path: Path, date_original: str) -> None:
    img = Image.new("RGB", (320, 200), color=(200, 90, 30))
    exif = Image.Exif()
    exif.get_ifd(ExifTags.IFD.Exif)[36867] = date_original
    img.save(path, format="JPEG", exif=exif.tobytes())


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
