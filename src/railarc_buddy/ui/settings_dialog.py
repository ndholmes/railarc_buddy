# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Settings dialog for Gemini API configuration and filename/viewer preferences."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from railarc_buddy.gemini_service import (
    AVAILABLE_GEMINI_MODELS,
    DEFAULT_GEMINI_MAX_IMAGE_DIM,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_THINKING_LEVEL,
    GEMINI_THINKING_LEVEL_OPTIONS,
    MAX_GEMINI_MAX_IMAGE_DIM,
    MIN_GEMINI_MAX_IMAGE_DIM,
    normalize_max_image_dimension,
    normalize_model_name,
    normalize_thinking_level,
)
from railarc_buddy.gps_track_service import (
    AVAILABLE_CAMERA_TIMEZONES,
    DEFAULT_CAMERA_TZ,
    DEFAULT_MAX_GAP_MINUTES,
    parse_camera_timezone,
)
from railarc_buddy.xmp_service import (
    DEFAULT_IMAGE_LICENSE,
    IMAGE_LICENSE_OPTIONS,
)


class SettingsDialog(QDialog):
    """Configure Gemini API settings, CSV GPS fallback, viewer loupe size, and workflow options."""

    def __init__(
        self,
        *,
        api_key: str,
        gemini_model: str,
        gemini_thinking_level: str = DEFAULT_GEMINI_THINKING_LEVEL,
        gemini_max_image_dimension: int = DEFAULT_GEMINI_MAX_IMAGE_DIM,
        loupe_diameter: int,
        auto_advance: bool,
        gps_csv_enabled: bool = False,
        gps_csv_path: str = "",
        gps_csv_camera_tz: str = DEFAULT_CAMERA_TZ,
        gps_csv_max_gap_minutes: int = DEFAULT_MAX_GAP_MINUTES,
        xmp_enabled: bool = True,
        contributor_name: str = "",
        contributor_user_id: str = "",
        image_license: str = DEFAULT_IMAGE_LICENSE,
        config_file: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("RailARC Buddy Settings")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)

        # --- Gemini group ---
        gemini_group = QGroupBox("Gemini Reporting Mark Detection")
        gemini_form = QFormLayout(gemini_group)

        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit(api_key)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("Leave blank to use GEMINI_API_KEY env var")
        self._toggle_key_btn = QPushButton("Show")
        self._toggle_key_btn.setCheckable(True)
        self._toggle_key_btn.setFixedWidth(56)
        self._toggle_key_btn.toggled.connect(self._on_toggle_key_visibility)
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self._toggle_key_btn)
        gemini_form.addRow("API Key:", key_row)

        env_present = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        env_label = QLabel(
            "Environment variable GEMINI_API_KEY / GOOGLE_API_KEY is detected."
            if env_present
            else "Tip: You can also set the GEMINI_API_KEY environment variable."
        )
        env_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        env_label.setWordWrap(True)
        gemini_form.addRow("", env_label)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        resolved_model = normalize_model_name(gemini_model)
        models = list(AVAILABLE_GEMINI_MODELS)
        if resolved_model not in models:
            models.insert(0, resolved_model)
        self.model_combo.addItems(models)
        self.model_combo.setCurrentText(resolved_model)
        gemini_form.addRow("Model:", self.model_combo)

        self.thinking_level_combo = QComboBox()
        for code, label in GEMINI_THINKING_LEVEL_OPTIONS:
            self.thinking_level_combo.addItem(label, code)
        resolved_thinking = normalize_thinking_level(gemini_thinking_level)
        think_idx = self.thinking_level_combo.findData(resolved_thinking)
        self.thinking_level_combo.setCurrentIndex(think_idx if think_idx >= 0 else 0)
        self.thinking_level_combo.setToolTip(
            "Controls how much hidden reasoning Gemini performs before answering. "
            "Lower levels respond much faster for clear reporting marks."
        )
        gemini_form.addRow("Thinking Level:", self.thinking_level_combo)

        self.gemini_max_dim_spin = QSpinBox()
        self.gemini_max_dim_spin.setRange(MIN_GEMINI_MAX_IMAGE_DIM, MAX_GEMINI_MAX_IMAGE_DIM)
        self.gemini_max_dim_spin.setSingleStep(256)
        self.gemini_max_dim_spin.setSuffix(" px")
        self.gemini_max_dim_spin.setValue(
            normalize_max_image_dimension(gemini_max_image_dimension)
        )
        self.gemini_max_dim_spin.setToolTip(
            "Maximum longest-edge resolution (1024–2048 px) of the JPEG sent to Gemini. "
            "Smaller sizes reduce upload payload and vision processing time."
        )
        gemini_form.addRow("Max Upload Size:", self.gemini_max_dim_spin)

        root.addWidget(gemini_group)

        # --- GPS Track CSV Fallback group ---
        gps_group = QGroupBox("GPS Track CSV Fallback")
        gps_form = QFormLayout(gps_group)

        self.gps_csv_enabled_check = QCheckBox(
            "Interpolate GPS from CSV when photo EXIF has no GPS"
        )
        self.gps_csv_enabled_check.setChecked(gps_csv_enabled)
        gps_form.addRow("", self.gps_csv_enabled_check)

        csv_row = QHBoxLayout()
        self.gps_csv_path_edit = QLineEdit(gps_csv_path)
        self.gps_csv_path_edit.setPlaceholderText("Path to headerless CSV (timestamp, lat, lon, ...)")
        self.gps_csv_path_edit.setClearButtonEnabled(True)
        self._browse_csv_btn = QPushButton("Browse...")
        self._browse_csv_btn.clicked.connect(self._browse_gps_csv)
        csv_row.addWidget(self.gps_csv_path_edit, 1)
        csv_row.addWidget(self._browse_csv_btn)
        gps_form.addRow("CSV File:", csv_row)

        csv_hint = QLabel(
            "Headerless CSV with Unix timestamp (UTC seconds), latitude, longitude in the first 3 columns."
        )
        csv_hint.setStyleSheet("color: #6b7280; font-size: 11px;")
        csv_hint.setWordWrap(True)
        gps_form.addRow("", csv_hint)

        self.gps_csv_tz_combo = QComboBox()
        self.gps_csv_tz_combo.setEditable(True)
        tz_choices = list(AVAILABLE_CAMERA_TIMEZONES)
        resolved_tz = (gps_csv_camera_tz or "").strip() or DEFAULT_CAMERA_TZ
        if resolved_tz not in tz_choices:
            tz_choices.insert(0, resolved_tz)
        self.gps_csv_tz_combo.addItems(tz_choices)
        self.gps_csv_tz_combo.setCurrentText(resolved_tz)
        self.gps_csv_tz_combo.setToolTip(
            "Timezone assumed for camera EXIF timestamps when the photo has no EXIF OffsetTimeOriginal tag. "
            "Use 'Local', 'UTC', an offset like '-06:00', or an IANA zone like 'America/Chicago'."
        )
        gps_form.addRow("Camera Timezone:", self.gps_csv_tz_combo)

        self.gps_csv_max_gap_spin = QSpinBox()
        self.gps_csv_max_gap_spin.setRange(0, 10080)
        self.gps_csv_max_gap_spin.setSingleStep(15)
        self.gps_csv_max_gap_spin.setSuffix(" min")
        self.gps_csv_max_gap_spin.setSpecialValueText("No limit")
        self.gps_csv_max_gap_spin.setValue(max(0, int(gps_csv_max_gap_minutes)))
        self.gps_csv_max_gap_spin.setToolTip(
            "Maximum time gap between bracketing CSV points allowed for interpolation (0 = no limit)."
        )
        gps_form.addRow("Max Track Gap:", self.gps_csv_max_gap_spin)

        root.addWidget(gps_group)

        # --- RailARC XMP Metadata group ---
        xmp_group = QGroupBox("RailARC XMP Metadata")
        xmp_form = QFormLayout(xmp_group)

        self.xmp_enabled_check = QCheckBox(
            "Embed railarc.org XMP metadata block into JPEG on rename"
        )
        self.xmp_enabled_check.setChecked(xmp_enabled)
        xmp_form.addRow("", self.xmp_enabled_check)

        self.contributor_name_edit = QLineEdit(contributor_name)
        self.contributor_name_edit.setPlaceholderText("e.g. Nathan Holmes")
        self.contributor_name_edit.setClearButtonEnabled(True)
        xmp_form.addRow("Contributor Name:", self.contributor_name_edit)

        self.contributor_user_id_edit = QLineEdit(contributor_user_id)
        self.contributor_user_id_edit.setPlaceholderText("e.g. 1042")
        self.contributor_user_id_edit.setClearButtonEnabled(True)
        xmp_form.addRow("Contributor User ID:", self.contributor_user_id_edit)

        self.image_license_combo = QComboBox()
        for code, label in IMAGE_LICENSE_OPTIONS:
            self.image_license_combo.addItem(label, code)
        resolved_license = (image_license or "").strip() or DEFAULT_IMAGE_LICENSE
        lic_idx = self.image_license_combo.findData(resolved_license)
        if lic_idx < 0:
            self.image_license_combo.insertItem(0, resolved_license, resolved_license)
            lic_idx = 0
        self.image_license_combo.setCurrentIndex(lic_idx)
        xmp_form.addRow("Image License:", self.image_license_combo)

        xmp_hint = QLabel(
            "Losslessly embeds equipment, other equipment, location, date, notes, contributor, "
            "and license fields into the JPEG APP1 XMP segment (no image re-compression)."
        )
        xmp_hint.setStyleSheet("color: #6b7280; font-size: 11px;")
        xmp_hint.setWordWrap(True)
        xmp_form.addRow("", xmp_hint)

        root.addWidget(xmp_group)

        # --- Viewer & workflow group ---
        naming_group = QGroupBox("Viewer & Workflow")
        naming_form = QFormLayout(naming_group)

        self.loupe_size_spin = QSpinBox()
        self.loupe_size_spin.setRange(160, 440)
        self.loupe_size_spin.setSingleStep(20)
        self.loupe_size_spin.setSuffix(" px")
        self.loupe_size_spin.setValue(loupe_diameter)
        naming_form.addRow("Hover loupe diameter:", self.loupe_size_spin)

        self.auto_advance_check = QCheckBox("Advance to next photo after renaming")
        self.auto_advance_check.setChecked(auto_advance)
        naming_form.addRow("", self.auto_advance_check)

        root.addWidget(naming_group)

        if config_file:
            path_label = QLabel(f"Settings file: {config_file}")
            path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            path_label.setWordWrap(True)
            path_label.setStyleSheet("color: #6b7280; font-size: 11px;")
            root.addWidget(path_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _on_toggle_key_visibility(self, checked: bool) -> None:
        self.api_key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self._toggle_key_btn.setText("Hide" if checked else "Show")

    def _browse_gps_csv(self) -> None:
        current = self.gps_csv_path_edit.text().strip()
        start_dir = str(Path(current).parent) if current else str(Path.home())
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select GPS Track CSV File",
            start_dir,
            "CSV Files (*.csv);;All Files (*)",
        )
        if chosen:
            self.gps_csv_path_edit.setText(chosen)
            self.gps_csv_enabled_check.setChecked(True)

    def accept(self) -> None:
        tz_text = self.gps_csv_tz_combo.currentText().strip() or DEFAULT_CAMERA_TZ
        try:
            parse_camera_timezone(tz_text)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Camera Timezone", str(exc))
            self.gps_csv_tz_combo.setFocus()
            return
        super().accept()

    def values(self) -> dict[str, object]:
        return {
            "api_key": self.api_key_edit.text().strip(),
            "gemini_model": self.model_combo.currentText().strip() or DEFAULT_GEMINI_MODEL,
            "gemini_thinking_level": str(
                self.thinking_level_combo.currentData() or DEFAULT_GEMINI_THINKING_LEVEL
            ),
            "gemini_max_image_dimension": self.gemini_max_dim_spin.value(),
            "gps_csv_enabled": self.gps_csv_enabled_check.isChecked(),
            "gps_csv_path": self.gps_csv_path_edit.text().strip(),
            "gps_csv_camera_tz": self.gps_csv_tz_combo.currentText().strip() or DEFAULT_CAMERA_TZ,
            "gps_csv_max_gap_minutes": self.gps_csv_max_gap_spin.value(),
            "xmp_enabled": self.xmp_enabled_check.isChecked(),
            "contributor_name": self.contributor_name_edit.text().strip(),
            "contributor_user_id": self.contributor_user_id_edit.text().strip(),
            "image_license": str(
                self.image_license_combo.currentData() or DEFAULT_IMAGE_LICENSE
            ),
            "loupe_diameter": self.loupe_size_spin.value(),
            "auto_advance": self.auto_advance_check.isChecked(),
        }
