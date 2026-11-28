# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Dialog for inspecting the RailARC XMP metadata block of any JPEG image."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from railarc_buddy.naming import format_date_token, format_other_equipment
from railarc_buddy.xmp_service import (
    format_image_license_label,
    read_railarc_xmp,
    read_railarc_xmp_xml,
    read_raw_xmp_xml,
)


class XmpInspectorDialog(QDialog):
    """Inspect parsed RailARC XMP fields and raw XMP XML for any JPEG image."""

    def __init__(
        self,
        image_path: Path | None = None,
        *,
        start_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("RailARC XMP Inspector")
        self.resize(680, 560)

        self._image_path: Path | None = None
        self._start_dir = start_dir or (image_path.parent if image_path else Path.home())

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # Header row: current file path + button to inspect any other JPEG
        header = QHBoxLayout()
        self.file_label = QLabel("No image selected")
        self.file_label.setStyleSheet("font-weight: 600;")
        self.file_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.file_label.setWordWrap(True)

        self.open_btn = QPushButton("Open Image...")
        self.open_btn.clicked.connect(self._choose_image)
        header.addWidget(self.file_label, 1)
        header.addWidget(self.open_btn)
        root.addLayout(header)

        # Parsed RailARC summary box
        summary_group = QGroupBox("Parsed RailARC Metadata")
        summary_form = QFormLayout(summary_group)
        summary_form.setSpacing(4)

        self._field_labels: dict[str, QLabel] = {}
        for key, caption in (
            ("primary", "Primary Equipment:"),
            ("other", "Other Equipment:"),
            ("location", "Location:"),
            ("date", "Photo Date:"),
            ("notes", "Notes:"),
            ("contributor", "Contributor:"),
            ("license", "License:"),
        ):
            lbl = QLabel("—")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._field_labels[key] = lbl
            summary_form.addRow(caption, lbl)
        root.addWidget(summary_group)

        # Tabs: RailARC XMP block vs Full Raw XMP packet
        self.tabs = QTabWidget()

        mono_style = (
            "font-family: Consolas, 'JetBrains Mono', 'DejaVu Sans Mono', monospace; "
            "font-size: 12px;"
        )

        self.railarc_xml_edit = QPlainTextEdit()
        self.railarc_xml_edit.setReadOnly(True)
        self.railarc_xml_edit.setStyleSheet(mono_style)
        self.tabs.addTab(self.railarc_xml_edit, "RailARC XMP")

        self.raw_xml_edit = QPlainTextEdit()
        self.raw_xml_edit.setReadOnly(True)
        self.raw_xml_edit.setStyleSheet(mono_style)
        self.tabs.addTab(self.raw_xml_edit, "Full Raw XMP")

        root.addWidget(self.tabs, 1)

        # Footer buttons
        footer = QHBoxLayout()
        self.copy_btn = QPushButton("Copy XML")
        self.copy_btn.clicked.connect(self._copy_active_xml)
        footer.addWidget(self.copy_btn)
        footer.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        root.addLayout(footer)

        if image_path is not None:
            self.load_image(image_path)

    @property
    def image_path(self) -> Path | None:
        return self._image_path

    def load_image(self, image_path: Path) -> None:
        self._image_path = image_path
        self._start_dir = image_path.parent
        self.file_label.setText(str(image_path))

        meta = read_railarc_xmp(image_path)
        railarc_xml = read_railarc_xmp_xml(image_path)
        raw_xml = read_raw_xmp_xml(image_path)

        if meta is None:
            for lbl in self._field_labels.values():
                lbl.setText("—")
            self.railarc_xml_edit.setPlainText(
                "No RailARC XMP metadata block found in this image."
            )
        else:
            primary = " ".join(p for p in (meta.reporting_mark, meta.equipment_number) if p) or "—"
            other = format_other_equipment(meta.other_equipment) or "—"
            loc = ", ".join(p for p in (meta.city, meta.state, meta.country) if p) or "—"

            date_tok = format_date_token(meta.photo_date, meta.date_precision)
            date_display = f"{date_tok} ({meta.date_precision})" if date_tok else "—"

            contrib_bits: list[str] = []
            if meta.contributor_name:
                contrib_bits.append(meta.contributor_name)
            if meta.contributor_user_id:
                contrib_bits.append(f"ID: {meta.contributor_user_id}")
            contrib = "  •  ".join(contrib_bits) if contrib_bits else "—"

            self._field_labels["primary"].setText(primary)
            self._field_labels["other"].setText(other)
            self._field_labels["location"].setText(loc)
            self._field_labels["date"].setText(date_display)
            self._field_labels["notes"].setText(meta.notes or "—")
            self._field_labels["contributor"].setText(contrib)
            self._field_labels["license"].setText(
                format_image_license_label(meta.license) or "—"
            )

            self.railarc_xml_edit.setPlainText(railarc_xml or "")

        if raw_xml:
            self.raw_xml_edit.setPlainText(raw_xml)
        else:
            self.raw_xml_edit.setPlainText("No XMP metadata packet found in this image.")

        self.copy_btn.setEnabled(bool(railarc_xml or raw_xml))

    def _choose_image(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select JPEG Image to Inspect",
            str(self._start_dir),
            "JPEG Images (*.jpg *.jpeg *.JPG *.JPEG);;All Files (*)",
        )
        if chosen:
            self.load_image(Path(chosen))

    def _copy_active_xml(self) -> None:
        editor = (
            self.railarc_xml_edit
            if self.tabs.currentIndex() == 0
            else self.raw_xml_edit
        )
        text = editor.toPlainText()
        if text:
            QApplication.clipboard().setText(text)
