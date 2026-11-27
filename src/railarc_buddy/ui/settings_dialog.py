# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Settings dialog for Gemini API configuration and filename/viewer preferences."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from railarc_buddy.gemini_service import (
    AVAILABLE_GEMINI_MODELS,
    DEFAULT_GEMINI_MODEL,
    normalize_model_name,
)


class SettingsDialog(QDialog):
    """Configure Gemini API settings, viewer loupe size, and workflow options."""

    def __init__(
        self,
        *,
        api_key: str,
        gemini_model: str,
        loupe_diameter: int,
        auto_advance: bool,
        config_file: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("RailARC Buddy Settings")
        self.setMinimumWidth(460)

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

        root.addWidget(gemini_group)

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

    def values(self) -> dict[str, object]:
        return {
            "api_key": self.api_key_edit.text().strip(),
            "gemini_model": self.model_combo.currentText().strip() or DEFAULT_GEMINI_MODEL,
            "loupe_diameter": self.loupe_size_spin.value(),
            "auto_advance": self.auto_advance_check.isChecked(),
        }
