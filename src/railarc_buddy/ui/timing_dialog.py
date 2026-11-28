# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Dialog showing copyable Gemini request timing diagnostics for troubleshooting."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from railarc_buddy.gemini_service import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_THINKING_LEVEL,
    format_timing_report,
)
from railarc_buddy.models import GeminiTimingEntry


class GeminiTimingDialog(QDialog):
    """Display per-call Gemini phase timings and token stats with one-click copy."""

    def __init__(
        self,
        entries: list[GeminiTimingEntry],
        *,
        configured_model: str = DEFAULT_GEMINI_MODEL,
        configured_thinking_level: str = DEFAULT_GEMINI_THINKING_LEVEL,
        on_clear: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Gemini Timing Log — RailARC Buddy")
        self.resize(820, 480)

        self._entries = entries
        self._configured_model = configured_model
        self._configured_thinking_level = configured_thinking_level
        self._on_clear = on_clear

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        intro = QLabel(
            "Phase-by-phase timing and token counts for Gemini requests in this session "
            "(no API keys or folder paths are included). Click Copy Report to share."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #6b7280; font-size: 11px;")
        layout.addWidget(intro)

        self.report_edit = QPlainTextEdit()
        self.report_edit.setReadOnly(True)
        self.report_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.report_edit.setStyleSheet(
            "font-family: Consolas, 'JetBrains Mono', 'DejaVu Sans Mono', monospace; "
            "font-size: 11px;"
        )
        layout.addWidget(self.report_edit, 1)

        btn_row = QHBoxLayout()
        self.copy_btn = QPushButton("Copy Report")
        self.copy_btn.clicked.connect(self._copy_report)

        self.clear_btn = QPushButton("Clear Log")
        self.clear_btn.clicked.connect(self._clear_log)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)

        btn_row.addWidget(self.copy_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self.refresh()

    def refresh(self) -> None:
        text = format_timing_report(
            self._entries,
            configured_model=self._configured_model,
            configured_thinking_level=self._configured_thinking_level,
        )
        self.report_edit.setPlainText(text)
        self.clear_btn.setEnabled(bool(self._entries))

    def _copy_report(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.report_edit.toPlainText())
        self.copy_btn.setText("Copied!")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy Report"))

    def _clear_log(self) -> None:
        self._entries.clear()
        if self._on_clear is not None:
            self._on_clear()
        self.refresh()
