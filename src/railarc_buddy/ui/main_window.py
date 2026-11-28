# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Main application window for RailARC Buddy."""

from __future__ import annotations

import time
import warnings
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QDate, QRegularExpression, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QRegularExpressionValidator, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from railarc_buddy import __author__, __license__, __version__
from railarc_buddy.config import open_settings
from railarc_buddy.exif_service import extract_exif_info
from railarc_buddy.gemini_service import (
    DEFAULT_GEMINI_MAX_IMAGE_DIM,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_THINKING_LEVEL,
    close_shared_client,
    format_timing_brief,
    format_timing_detail,
    normalize_max_image_dimension,
    normalize_model_name,
    normalize_thinking_level,
    resolve_api_key,
)
from railarc_buddy.gps_track_service import (
    DEFAULT_CAMERA_TZ,
    DEFAULT_MAX_GAP_MINUTES,
)
from railarc_buddy.models import (
    DetectionResult,
    ExifInfo,
    GeminiTimingEntry,
    GeocodeResult,
    GpsInterpolationResult,
    PhotoMetadata,
    RenameRecord,
)
from railarc_buddy.naming import (
    MONTH_ABBR,
    format_other_equipment,
    list_jpeg_files,
    normalize_reporting_mark,
    parse_existing_filename,
    parse_inexact_date,
    parse_other_equipment,
    resolve_target_path,
)
from railarc_buddy.ui.image_viewer import HoverZoomImageViewer
from railarc_buddy.ui.settings_dialog import SettingsDialog
from railarc_buddy.ui.thumbnail_strip import ThumbnailStripWidget
from railarc_buddy.ui.timing_dialog import GeminiTimingDialog
from railarc_buddy.ui.workers import CsvGeocodeWorker, GeminiWorker, GeocodeWorker
from railarc_buddy.ui.xmp_dialog import XmpInspectorDialog
from railarc_buddy.xmp_service import (
    DEFAULT_IMAGE_LICENSE,
    IMAGE_LICENSE_OPTIONS,
    format_image_license_short,
    is_known_image_license,
    read_railarc_xmp,
    restore_xmp_segment,
    write_railarc_xmp,
)


class _SelectAllLineEdit(QLineEdit):
    """QLineEdit that selects all text on focus-in so the user can type immediately."""

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        if event.reason() == Qt.FocusReason.MouseFocusReason:
            QTimer.singleShot(0, self.selectAll)
        else:
            self.selectAll()


class MainWindow(QMainWindow):
    """Split-pane railroad roster photo renamer window."""

    def __init__(
        self,
        initial_dir: Path | None = None,
        config_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("RailARC Buddy — Railroad Roster Photo Renamer")
        self.resize(1280, 800)

        self._settings = open_settings(config_path)
        self._api_key: str = str(self._settings.value("gemini/api_key", "") or "")
        self._gemini_model: str = normalize_model_name(
            str(self._settings.value("gemini/model", DEFAULT_GEMINI_MODEL) or "")
        )
        self._gemini_thinking_level: str = normalize_thinking_level(
            str(self._settings.value("gemini/thinking_level", DEFAULT_GEMINI_THINKING_LEVEL) or "")
        )
        self._gemini_max_image_dim: int = normalize_max_image_dimension(
            self._settings.value("gemini/max_image_dimension", DEFAULT_GEMINI_MAX_IMAGE_DIM)
        )
        self._loupe_diameter: int = int(self._settings.value("viewer/loupe_diameter", 270))
        self._show_thumbnails: bool = self._settings.value(
            "viewer/show_thumbnails", False, type=bool
        )
        self._auto_advance: bool = self._settings.value("workflow/auto_advance", True, type=bool)
        self._gps_csv_enabled: bool = self._settings.value("gps_csv/enabled", False, type=bool)
        self._gps_csv_path: str = str(self._settings.value("gps_csv/path", "") or "")
        self._gps_csv_camera_tz: str = (
            str(self._settings.value("gps_csv/camera_tz", DEFAULT_CAMERA_TZ) or "")
            or DEFAULT_CAMERA_TZ
        )
        self._gps_csv_max_gap_minutes: int = int(
            self._settings.value("gps_csv/max_gap_minutes", DEFAULT_MAX_GAP_MINUTES)
        )
        self._xmp_enabled: bool = self._settings.value("xmp/enabled", True, type=bool)
        self._contributor_name: str = str(
            self._settings.value("xmp/contributor_name", "") or ""
        )
        self._contributor_user_id: str = str(
            self._settings.value("xmp/contributor_user_id", "") or ""
        )
        self._image_license: str = (
            str(self._settings.value("xmp/image_license", DEFAULT_IMAGE_LICENSE) or "")
            or DEFAULT_IMAGE_LICENSE
        )

        # Directory & image state
        self._directory: Path | None = None
        self._images: list[Path] = []
        self._current_index: int = -1
        self._current_exif: ExifInfo = ExifInfo()
        self._current_xmp: PhotoMetadata | None = None
        self._current_geocode: GeocodeResult | None = None
        self._current_gps_coords: tuple[float, float] | None = None
        self._current_gps_source: str = ""
        self._last_equipment: tuple[str, str, str] = ("", "", "")
        self._last_location: tuple[str, str, str] = ("", "", "")
        self._last_date: date | None = None
        self._last_date_precision: str = "day"
        self._has_last_date: bool = False
        self._undo_stack: list[RenameRecord] = []

        # Async worker tracking & Gemini prefetch cache
        self._request_counter = 0
        self._active_geocode_request_id = 0
        self._active_gemini_request_id = 0
        self._active_workers: set = set()
        self._geocode_auto_fill: dict[int, bool] = {}
        self._csv_geocode_opts: dict[int, tuple[bool, bool]] = {}
        self._gemini_auto_triggered: dict[int, bool] = {}
        self._gemini_req_meta: dict[int, tuple[float, str, str]] = {}
        self._gemini_timing_log: list[GeminiTimingEntry] = []
        self._gemini_cache: dict[Path, DetectionResult] = {}
        self._gemini_inflight: dict[Path, int] = {}
        self._scrub_gemini_timer = QTimer(self)
        self._scrub_gemini_timer.setSingleShot(True)
        self._scrub_gemini_timer.setInterval(250)
        self._scrub_gemini_timer.timeout.connect(self._on_scrub_gemini_timeout)
        self._updating_fields = False

        self._build_menu()
        self._build_ui()
        self._build_shortcuts()
        self._restore_window_state()
        self._refresh_ui_state()

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop_all_workers)

        if initial_dir and initial_dir.is_dir():
            self.load_directory(initial_dir)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_menu(self) -> None:
        menu_bar = self.menuBar()

        file_menu = menu_bar.addMenu("&File")
        open_action = QAction("&Open Folder...", self)
        open_action.setShortcut(QKeySequence.StandardKey.Open)
        open_action.triggered.connect(self.choose_directory)
        file_menu.addAction(open_action)

        reload_action = QAction("&Refresh Folder", self)
        reload_action.setShortcut(QKeySequence("F5"))
        reload_action.triggered.connect(self.reload_directory)
        file_menu.addAction(reload_action)

        file_menu.addSeparator()

        settings_action = QAction("&Settings...", self)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self.open_settings)
        file_menu.addAction(settings_action)

        file_menu.addSeparator()

        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        edit_menu = menu_bar.addMenu("&Edit")
        self._undo_action = QAction("&Undo Last Rename", self)
        self._undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self._undo_action.setEnabled(False)
        self._undo_action.triggered.connect(self.undo_last_rename)
        edit_menu.addAction(self._undo_action)

        detect_action = QAction("&Detect Reporting Marks (Gemini)", self)
        detect_action.setShortcut(QKeySequence("Ctrl+D"))
        detect_action.triggered.connect(self.run_gemini_detection)
        edit_menu.addAction(detect_action)

        view_menu = menu_bar.addMenu("&View")
        self._toggle_thumbnails_action = QAction("Show &Thumbnail Strip", self)
        self._toggle_thumbnails_action.setCheckable(True)
        self._toggle_thumbnails_action.setChecked(self._show_thumbnails)
        self._toggle_thumbnails_action.setShortcut(QKeySequence("Ctrl+T"))
        self._toggle_thumbnails_action.toggled.connect(self._on_toggle_thumbnails)
        view_menu.addAction(self._toggle_thumbnails_action)

        view_menu.addSeparator()

        self._inspect_xmp_action = QAction("&Inspect RailARC XMP...", self)
        self._inspect_xmp_action.setShortcut(QKeySequence("Ctrl+I"))
        self._inspect_xmp_action.triggered.connect(self.inspect_xmp)
        view_menu.addAction(self._inspect_xmp_action)

        self._gemini_timing_action = QAction("&Gemini Timing Log...", self)
        self._gemini_timing_action.triggered.connect(self.show_gemini_timing_log)
        view_menu.addAction(self._gemini_timing_action)

        help_menu = menu_bar.addMenu("&Help")
        about_action = QAction("&About RailARC Buddy", self)
        about_action.triggered.connect(self.show_about_dialog)
        help_menu.addAction(about_action)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(8)

        # --- Top bar ---
        top_bar = QHBoxLayout()
        self.open_folder_btn = QPushButton("Open Folder...")
        self.open_folder_btn.clicked.connect(self.choose_directory)

        self.folder_label = QLabel("No folder selected")
        self.folder_label.setStyleSheet("color: #6b7280;")
        self.folder_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.counter_label = QLabel("0 / 0")
        self.counter_label.setStyleSheet("font-weight: 600; padding: 0 8px;")

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.clicked.connect(self.open_settings)

        top_bar.addWidget(self.open_folder_btn)
        top_bar.addWidget(self.folder_label, 1)
        top_bar.addWidget(self.counter_label)
        top_bar.addWidget(self.settings_btn)
        outer.addLayout(top_bar)

        # --- Center splitter: Left Image Viewer | Right Metadata Form ---
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        viewer_header = QHBoxLayout()
        self.filename_label = QLabel("—")
        self.filename_label.setStyleSheet("font-weight: 600; font-size: 13px;")
        self.filename_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.renamed_badge = QLabel("RENAMED")
        self.renamed_badge.setStyleSheet(
            "background: #14532d; color: #bbf7d0; font-size: 10px; font-weight: 700; "
            "padding: 2px 6px; border-radius: 4px;"
        )
        self.renamed_badge.setVisible(False)

        self.image_meta_label = QLabel("")
        self.image_meta_label.setStyleSheet("color: #6b7280; font-size: 11px;")

        self.zoom_mode_combo = QComboBox()
        self.zoom_mode_combo.addItem("Hover Loupe", "loupe")
        self.zoom_mode_combo.addItem("Full-Pane Zoom", "full")
        self.zoom_mode_combo.addItem("Zoom Off", "off")
        saved_mode = str(self._settings.value("viewer/zoom_mode", "loupe") or "loupe")
        mode_idx = self.zoom_mode_combo.findData(saved_mode)
        self.zoom_mode_combo.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)
        self.zoom_mode_combo.currentIndexChanged.connect(self._on_zoom_mode_changed)

        viewer_header.addWidget(self.filename_label)
        viewer_header.addWidget(self.renamed_badge)
        viewer_header.addStretch(1)
        viewer_header.addWidget(self.image_meta_label)
        viewer_header.addWidget(self.zoom_mode_combo)
        left_layout.addLayout(viewer_header)

        self.viewer = HoverZoomImageViewer()
        self.viewer.set_loupe_diameter(self._loupe_diameter)
        self.viewer.set_zoom_mode(saved_mode)
        self.viewer.folder_dropped.connect(self.load_directory)
        left_layout.addWidget(self.viewer, 1)

        # Right panel (scrollable so smaller screens never clip fields)
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setMinimumWidth(360)

        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(6, 0, 6, 0)
        right_layout.setSpacing(10)

        # --- Equipment Identification ---
        equip_group = QGroupBox("Equipment")
        equip_form = QFormLayout(equip_group)
        equip_form.setSpacing(8)

        equip_id_row = QHBoxLayout()
        equip_id_row.setSpacing(8)

        self.mark_edit = QLineEdit()
        self.mark_edit.setPlaceholderText("BNSF")
        self.mark_edit.setToolTip("Reporting mark (up to 4 uppercase letters, e.g. BNSF, UP, TTX)")
        self.mark_edit.setMaxLength(4)
        self.mark_edit.setMaximumWidth(90)
        self.mark_edit.setValidator(
            QRegularExpressionValidator(QRegularExpression(r"[A-Za-z]{0,4}"), self.mark_edit)
        )
        self.mark_edit.setClearButtonEnabled(True)
        self.mark_edit.textChanged.connect(self._on_mark_changed)
        self.mark_edit.returnPressed.connect(self._on_enter_pressed)

        number_label = QLabel("Number:")
        self.number_edit = QLineEdit()
        self.number_edit.setPlaceholderText("e.g. 1234")
        self.number_edit.setToolTip("Equipment / road number")
        self.number_edit.setClearButtonEnabled(True)
        self.number_edit.textChanged.connect(self._update_preview)
        self.number_edit.returnPressed.connect(self._on_enter_pressed)

        equip_id_row.addWidget(self.mark_edit)
        equip_id_row.addWidget(number_label)
        equip_id_row.addWidget(self.number_edit, 1)
        equip_form.addRow("Reporting Mark:", equip_id_row)

        self.other_cars_edit = QLineEdit()
        self.other_cars_edit.setPlaceholderText("Optional: e.g. SP 8241, TTX 154209")
        self.other_cars_edit.setToolTip(
            "Comma-separated reporting marks & equipment numbers of other locomotives or cars visible in the photo "
            "(saved in the RailARC XMP block)."
        )
        self.other_cars_edit.setClearButtonEnabled(True)
        self.other_cars_edit.textChanged.connect(self._update_preview)
        self.other_cars_edit.returnPressed.connect(self._on_enter_pressed)
        equip_form.addRow("Other Equipment:", self.other_cars_edit)

        detect_row = QHBoxLayout()
        self.detect_btn = QPushButton("Detect with Gemini (Ctrl+D)")
        self.detect_btn.clicked.connect(self.run_gemini_detection)
        detect_row.addWidget(self.detect_btn)
        equip_form.addRow("", detect_row)

        self.auto_gemini_check = QCheckBox("Auto-detect unrenamed photos with Gemini")
        self.auto_gemini_check.setChecked(False)
        self.auto_gemini_check.setToolTip(
            "Automatically send unrenamed photos to Gemini when loaded. "
            "Already-renamed photos are skipped."
        )
        self.auto_gemini_check.toggled.connect(self._on_auto_gemini_toggled)
        equip_form.addRow("", self.auto_gemini_check)

        self.gemini_status_label = QLabel("")
        self.gemini_status_label.setWordWrap(True)
        self.gemini_status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.gemini_status_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        equip_form.addRow("", self.gemini_status_label)

        right_layout.addWidget(equip_group)

        # --- Location ---
        loc_group = QGroupBox("Location")
        loc_form = QFormLayout(loc_group)
        loc_form.setSpacing(8)

        self.city_edit = QLineEdit()
        self.city_edit.setPlaceholderText("e.g. Omaha")
        self.city_edit.setClearButtonEnabled(True)
        self.city_edit.textChanged.connect(self._update_preview)
        self.city_edit.returnPressed.connect(self._on_enter_pressed)
        loc_form.addRow("City:", self.city_edit)

        region_row = QHBoxLayout()
        region_row.setSpacing(8)

        self.state_edit = QLineEdit()
        self.state_edit.setPlaceholderText("e.g. NE, ON")
        self.state_edit.setClearButtonEnabled(True)
        self.state_edit.textChanged.connect(self._update_preview)
        self.state_edit.returnPressed.connect(self._on_enter_pressed)

        country_label = QLabel("Country:")
        self.country_edit = QLineEdit()
        self.country_edit.setPlaceholderText("US, CA, GB")
        self.country_edit.setToolTip("ISO 3166 2-letter country code (e.g. US, CA, GB, DE)")
        self.country_edit.setClearButtonEnabled(True)
        self.country_edit.setMaximumWidth(100)
        self.country_edit.textChanged.connect(self._on_country_changed)
        self.country_edit.returnPressed.connect(self._on_enter_pressed)

        region_row.addWidget(self.state_edit, 1)
        region_row.addWidget(country_label)
        region_row.addWidget(self.country_edit)
        loc_form.addRow("State / Prov:", region_row)

        gps_row = QHBoxLayout()
        self.gps_status_label = QLabel("No GPS in EXIF")
        self.gps_status_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        self.gps_status_label.setWordWrap(True)
        self.apply_gps_btn = QPushButton("Use EXIF GPS")
        self.apply_gps_btn.setEnabled(False)
        self.apply_gps_btn.clicked.connect(self._apply_cached_geocode)
        gps_row.addWidget(self.gps_status_label, 1)
        gps_row.addWidget(self.apply_gps_btn)
        loc_form.addRow("", gps_row)

        self.lock_location_check = QCheckBox(
            "Lock current location (keep City / State / Country)"
        )
        self.lock_location_check.setToolTip(
            "Preserve the current City / State / Country across subsequent photos. "
            "GPS coordinates and resolved place names are still shown above for reference."
        )
        self.lock_location_check.setChecked(False)
        self.lock_location_check.toggled.connect(self._on_lock_location_toggled)
        loc_form.addRow("", self.lock_location_check)

        self.sticky_location_check = QCheckBox(
            "Carry over location when next photo has no GPS"
        )
        self.sticky_location_check.setChecked(True)
        loc_form.addRow("", self.sticky_location_check)

        right_layout.addWidget(loc_group)

        # --- Date ---
        date_group = QGroupBox("Photo Date")
        date_form = QFormLayout(date_group)
        date_form.setSpacing(8)

        self.date_input_stack = QStackedWidget()

        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("d-MMM-yyyy")
        self.date_edit.setDate(QDate.currentDate())
        self.date_edit.dateChanged.connect(self._on_exact_date_changed)

        self.inexact_date_edit = _SelectAllLineEdit()
        self.inexact_date_edit.setPlaceholderText("e.g. Aug-1987 or 8/1987")
        self.inexact_date_edit.setClearButtonEnabled(True)
        self.inexact_date_edit.textChanged.connect(self._on_inexact_date_changed)
        self.inexact_date_edit.returnPressed.connect(self._on_enter_pressed)

        self.date_input_stack.addWidget(self.date_edit)
        self.date_input_stack.addWidget(self.inexact_date_edit)
        date_form.addRow("Date:", self.date_input_stack)

        self.date_precision_combo = QComboBox()
        self.date_precision_combo.addItem("Exact (Day-Mon-Year)", "day")
        self.date_precision_combo.addItem("Month & Year (Mon-Year)", "month")
        self.date_precision_combo.addItem("Year only (Year)", "year")
        self.date_precision_combo.addItem("Unknown ([unknown])", "unknown")
        self.date_precision_combo.currentIndexChanged.connect(self._on_date_precision_changed)
        date_form.addRow("Precision:", self.date_precision_combo)

        date_status_row = QHBoxLayout()
        self.date_status_label = QLabel("No EXIF date")
        self.date_status_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        self.date_status_label.setWordWrap(True)
        self.apply_exif_date_btn = QPushButton("Use EXIF Date")
        self.apply_exif_date_btn.setEnabled(False)
        self.apply_exif_date_btn.clicked.connect(self._apply_exif_date)
        date_status_row.addWidget(self.date_status_label, 1)
        date_status_row.addWidget(self.apply_exif_date_btn)
        date_form.addRow("", date_status_row)

        self.sticky_date_check = QCheckBox("Carry over date when next photo has no EXIF date")
        self.sticky_date_check.setChecked(True)
        date_form.addRow("", self.sticky_date_check)

        right_layout.addWidget(date_group)

        # --- License (per-photo XMP, defaults from Settings) ---
        license_row = QHBoxLayout()
        license_row.setSpacing(8)
        license_label = QLabel("License:")
        self.license_combo = QComboBox()
        self._rebuild_license_combo(xmp_license="", use_default_placeholder=True)
        self.license_combo.setToolTip(
            "Image license written into RailARC XMP (default set in File → Settings)."
        )
        self.license_combo.currentIndexChanged.connect(self._update_preview)
        license_row.addWidget(license_label)
        license_row.addWidget(self.license_combo, 1)
        right_layout.addLayout(license_row)

        # --- Notes (XMP, collapsible) ---
        notes_container = QWidget()
        notes_outer = QVBoxLayout(notes_container)
        notes_outer.setContentsMargins(0, 0, 0, 0)
        notes_outer.setSpacing(4)

        self.notes_toggle_btn = QToolButton()
        self.notes_toggle_btn.setText("Notes (XMP)")
        self.notes_toggle_btn.setCheckable(True)
        self.notes_toggle_btn.setChecked(False)
        self.notes_toggle_btn.setArrowType(Qt.ArrowType.RightArrow)
        self.notes_toggle_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.notes_toggle_btn.setStyleSheet(
            "QToolButton { border: none; font-weight: 600; padding: 2px 0; }"
        )
        self.notes_toggle_btn.toggled.connect(self._on_notes_toggled)
        notes_outer.addWidget(self.notes_toggle_btn)

        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText(
            "Optional notes saved in RailARC XMP (e.g. paint scheme, train symbol, builder details)"
        )
        self.notes_edit.setFixedHeight(68)
        self.notes_edit.setTabChangesFocus(True)
        self.notes_edit.setVisible(False)
        self.notes_edit.textChanged.connect(self._on_notes_changed)
        notes_outer.addWidget(self.notes_edit)

        right_layout.addWidget(notes_container)

        # --- Output Filename Preview ---
        preview_group = QGroupBox("New Filename Preview")
        preview_layout = QVBoxLayout(preview_group)
        preview_layout.setSpacing(4)

        self.preview_label = QLabel("—")
        self.preview_label.setWordWrap(True)
        self.preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview_label.setStyleSheet(
            "font-family: Consolas, 'JetBrains Mono', 'DejaVu Sans Mono', monospace; "
            "font-size: 12px; font-weight: 600; padding: 8px; "
            "background: #1e293b; color: #e2e8f0; border-radius: 5px;"
        )
        preview_layout.addWidget(self.preview_label)

        self.preview_note_label = QLabel("")
        self.preview_note_label.setWordWrap(True)
        self.preview_note_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        preview_layout.addWidget(self.preview_note_label)

        right_layout.addWidget(preview_group)
        right_layout.addStretch(1)

        right_scroll.setWidget(right_container)

        self.splitter.addWidget(left_panel)
        self.splitter.addWidget(right_scroll)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([840, 400])
        outer.addWidget(self.splitter, 1)

        # --- Collapsible bottom thumbnail strip ---
        self.thumbnail_strip = ThumbnailStripWidget(self)
        self.thumbnail_strip.setVisible(self._show_thumbnails)
        self.thumbnail_strip.image_selected.connect(self._on_thumbnail_selected)
        outer.addWidget(self.thumbnail_strip)

        # --- Bottom navigation & action bar ---
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(8)

        self.prev_btn = QPushButton("◀ Previous")
        self.prev_btn.setToolTip("Previous image (Alt+Left or PgUp)")
        self.prev_btn.clicked.connect(self.go_previous)

        self.next_btn = QPushButton("Next ▶")
        self.next_btn.setToolTip("Next image (Alt+Right or PgDown)")
        self.next_btn.clicked.connect(self.go_next)

        self.copy_prev_btn = QPushButton("Copy Previous Loc/Date")
        self.copy_prev_btn.setToolTip("Copy location and date from the last photo")
        self.copy_prev_btn.clicked.connect(self._copy_previous_context)

        self.copy_prev_equip_btn = QPushButton("Copy Previous Mark/Num")
        self.copy_prev_equip_btn.setToolTip(
            "Copy reporting mark, equipment number, and other equipment from the previous photo"
        )
        self.copy_prev_equip_btn.clicked.connect(self._copy_previous_equipment)

        self.undo_btn = QPushButton("Undo Rename")
        self.undo_btn.setToolTip("Undo the last file rename (Ctrl+Z)")
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self.undo_last_rename)

        self.auto_advance_check = QCheckBox("Auto-advance")
        self.auto_advance_check.setChecked(self._auto_advance)
        self.auto_advance_check.toggled.connect(self._on_auto_advance_toggled)

        self.rename_btn = QPushButton("Rename")
        self.rename_btn.setMinimumWidth(140)
        self.rename_btn.setMinimumHeight(34)
        self.rename_btn.setToolTip("Rename current image (Ctrl+Enter or Enter in a field)")
        self.rename_btn.setStyleSheet(
            "QPushButton { background-color: #2563eb; color: white; font-weight: 700; "
            "border-radius: 5px; padding: 6px 18px; }"
            "QPushButton:hover { background-color: #1d4ed8; }"
            "QPushButton:disabled { background-color: #4b5563; color: #9ca3af; }"
        )
        self.rename_btn.clicked.connect(self.rename_current_image)

        bottom_bar.addWidget(self.prev_btn)
        bottom_bar.addWidget(self.next_btn)
        bottom_bar.addWidget(self.copy_prev_btn)
        bottom_bar.addWidget(self.copy_prev_equip_btn)
        bottom_bar.addStretch(1)
        bottom_bar.addWidget(self.undo_btn)
        bottom_bar.addWidget(self.auto_advance_check)
        bottom_bar.addWidget(self.rename_btn)
        outer.addLayout(bottom_bar)

        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Ready — open a folder of JPEGs to begin.")

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence("Alt+Left"), self, activated=self.go_previous)
        QShortcut(QKeySequence("PgUp"), self, activated=self.go_previous)
        QShortcut(QKeySequence("Alt+Right"), self, activated=self.go_next)
        QShortcut(QKeySequence("PgDown"), self, activated=self.go_next)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.rename_current_image)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self.rename_current_image)

    # ------------------------------------------------------------------
    # Settings & Window Persistence
    # ------------------------------------------------------------------

    def _restore_window_state(self) -> None:
        geom = self._settings.value("window/geometry")
        if geom is not None:
            self.restoreGeometry(geom)
        split_state = self._settings.value("window/splitter")
        if split_state is not None:
            self.splitter.restoreState(split_state)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._scrub_gemini_timer.stop()
        self._settings.setValue("window/geometry", self.saveGeometry())
        self._settings.setValue("window/splitter", self.splitter.saveState())
        self._settings.setValue("viewer/zoom_mode", self.viewer.zoom_mode)
        self._settings.setValue("viewer/show_thumbnails", self._show_thumbnails)
        self._settings.setValue("workflow/auto_advance", self._auto_advance)
        self._settings.sync()

        app = QApplication.instance()
        if app is not None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                try:
                    app.aboutToQuit.disconnect(self._stop_all_workers)
                except Exception:
                    pass

        self.thumbnail_strip.shutdown()
        self._stop_all_workers()

        super().closeEvent(event)

    def _stop_all_workers(self) -> None:
        """Cooperatively cancel and disconnect all in-flight background workers."""
        workers = list(self._active_workers)
        self._active_workers.clear()
        for worker in workers:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                try:
                    worker.finished.disconnect(self._on_worker_finished)
                except Exception:
                    pass
                for sig_name in (
                    "finished_detect",
                    "failed_detect",
                    "finished_geocode",
                    "failed_geocode",
                    "finished_csv_geocode",
                    "failed_csv_geocode",
                ):
                    sig = getattr(worker, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except Exception:
                            pass
            worker.stop(timeout_ms=150)
        close_shared_client()

    def open_settings(self) -> None:
        dlg = SettingsDialog(
            api_key=self._api_key,
            gemini_model=self._gemini_model,
            gemini_thinking_level=self._gemini_thinking_level,
            gemini_max_image_dimension=self._gemini_max_image_dim,
            loupe_diameter=self._loupe_diameter,
            auto_advance=self._auto_advance,
            gps_csv_enabled=self._gps_csv_enabled,
            gps_csv_path=self._gps_csv_path,
            gps_csv_camera_tz=self._gps_csv_camera_tz,
            gps_csv_max_gap_minutes=self._gps_csv_max_gap_minutes,
            xmp_enabled=self._xmp_enabled,
            contributor_name=self._contributor_name,
            contributor_user_id=self._contributor_user_id,
            image_license=self._image_license,
            config_file=self._settings.fileName(),
            parent=self,
        )
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            vals = dlg.values()
            prev_gps_cfg = (
                self._gps_csv_enabled,
                self._gps_csv_path,
                self._gps_csv_camera_tz,
                self._gps_csv_max_gap_minutes,
            )

            prev_api_key = self._api_key
            prev_model = self._gemini_model
            prev_thinking = self._gemini_thinking_level
            prev_max_dim = self._gemini_max_image_dim
            self._api_key = str(vals["api_key"])
            self._gemini_model = str(vals["gemini_model"])
            self._gemini_thinking_level = normalize_thinking_level(
                str(vals["gemini_thinking_level"])
            )
            self._gemini_max_image_dim = normalize_max_image_dimension(
                vals["gemini_max_image_dimension"]
            )
            if self._api_key != prev_api_key:
                close_shared_client()
            if (
                self._gemini_model != prev_model
                or self._gemini_thinking_level != prev_thinking
                or self._gemini_max_image_dim != prev_max_dim
            ):
                self._gemini_cache.clear()
            self._gps_csv_enabled = bool(vals["gps_csv_enabled"])
            self._gps_csv_path = str(vals["gps_csv_path"])
            self._gps_csv_camera_tz = str(vals["gps_csv_camera_tz"])
            self._gps_csv_max_gap_minutes = int(vals["gps_csv_max_gap_minutes"])
            self._xmp_enabled = bool(vals["xmp_enabled"])
            self._contributor_name = str(vals["contributor_name"])
            self._contributor_user_id = str(vals["contributor_user_id"])
            prev_license = self._image_license
            self._image_license = str(vals["image_license"])
            self._loupe_diameter = int(vals["loupe_diameter"])
            self._auto_advance = bool(vals["auto_advance"])

            self._settings.setValue("gemini/api_key", self._api_key)
            self._settings.setValue("gemini/model", self._gemini_model)
            self._settings.setValue("gemini/thinking_level", self._gemini_thinking_level)
            self._settings.setValue("gemini/max_image_dimension", self._gemini_max_image_dim)
            self._settings.setValue("gps_csv/enabled", self._gps_csv_enabled)
            self._settings.setValue("gps_csv/path", self._gps_csv_path)
            self._settings.setValue("gps_csv/camera_tz", self._gps_csv_camera_tz)
            self._settings.setValue("gps_csv/max_gap_minutes", self._gps_csv_max_gap_minutes)
            self._settings.setValue("xmp/enabled", self._xmp_enabled)
            self._settings.setValue("xmp/contributor_name", self._contributor_name)
            self._settings.setValue("xmp/contributor_user_id", self._contributor_user_id)
            self._settings.setValue("xmp/image_license", self._image_license)
            self._settings.setValue("viewer/loupe_diameter", self._loupe_diameter)
            self._settings.setValue("workflow/auto_advance", self._auto_advance)
            self._settings.sync()

            self.viewer.set_loupe_diameter(self._loupe_diameter)
            self.auto_advance_check.setChecked(self._auto_advance)
            if self._image_license != prev_license and not (
                self._current_xmp and self._current_xmp.license
            ):
                current_path = self.current_image_path()
                is_untagged_new = (
                    current_path is not None
                    and self._current_xmp is None
                    and parse_existing_filename(current_path) is None
                )
                if is_untagged_new:
                    self._rebuild_license_combo(xmp_license="", use_default_placeholder=True)

            new_gps_cfg = (
                self._gps_csv_enabled,
                self._gps_csv_path,
                self._gps_csv_camera_tz,
                self._gps_csv_max_gap_minutes,
            )
            current_path = self.current_image_path()
            if (
                new_gps_cfg != prev_gps_cfg
                and current_path is not None
                and not self._current_exif.has_gps
            ):
                self._start_gps_lookup_for_current_image(
                    current_path,
                    parsed_existing=parse_existing_filename(current_path),
                    allow_sticky_fallback=False,
                )

            self._update_preview()
            self.statusBar().showMessage("Settings saved.", 3000)

    def inspect_xmp(self, _checked: bool = False) -> None:
        image_path = self.current_image_path()
        if image_path is None:
            start_dir = (
                str(self._directory)
                if self._directory and self._directory.is_dir()
                else str(self._settings.value("last_directory", str(Path.home())))
            )
            chosen, _ = QFileDialog.getOpenFileName(
                self,
                "Select JPEG Image to Inspect",
                start_dir,
                "JPEG Images (*.jpg *.jpeg *.JPG *.JPEG);;All Files (*)",
            )
            if not chosen:
                return
            image_path = Path(chosen)

        dlg = XmpInspectorDialog(
            image_path=image_path,
            start_dir=self._directory or image_path.parent,
            parent=self,
        )
        dlg.exec()

    def show_gemini_timing_log(self, _checked: bool = False) -> None:
        dlg = GeminiTimingDialog(
            self._gemini_timing_log,
            configured_model=self._gemini_model,
            configured_thinking_level=self._gemini_thinking_level,
            parent=self,
        )
        dlg.exec()

    def show_about_dialog(self) -> None:
        QMessageBox.about(
            self,
            "About RailARC Buddy",
            (
                f"<h3>RailARC Buddy {__version__}</h3>"
                "<p>Cross-platform railroad equipment roster photo renamer.</p>"
                f"<p>Copyright &copy; 2026 {__author__.replace('<', '&lt;').replace('>', '&gt;')}</p>"
                f"<p>Licensed under the GNU General Public License v3.0 or later ({__license__}). "
                "This program comes with ABSOLUTELY NO WARRANTY; see the LICENSE file for details.</p>"
            ),
        )

    # ------------------------------------------------------------------
    # Directory & Image Navigation
    # ------------------------------------------------------------------

    def choose_directory(self) -> None:
        start_dir = (
            str(self._directory)
            if self._directory and self._directory.is_dir()
            else str(self._settings.value("last_directory", str(Path.home())))
        )
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select Railroad Photo Directory",
            start_dir,
        )
        if chosen:
            self.load_directory(Path(chosen))

    def load_directory(self, directory: Path) -> None:
        if not directory.is_dir():
            return
        self._directory = directory
        self._settings.setValue("last_directory", str(directory))
        self._images = list_jpeg_files(directory)
        self._undo_stack.clear()
        self._gemini_cache.clear()
        self._gemini_inflight.clear()
        self._update_undo_controls()

        self.folder_label.setText(str(directory))
        if not self._images:
            self._current_index = -1
            self.thumbnail_strip.set_images([], -1)
            self.viewer.clear(f"No .jpg or .jpeg images found in:\n{directory}")
            self.filename_label.setText("—")
            self.image_meta_label.setText("")
            self.renamed_badge.setVisible(False)
            self.statusBar().showMessage("No JPEG images found in selected folder.")
            self._refresh_ui_state()
            return

        first_unrenamed = next(
            (i for i, path in enumerate(self._images) if parse_existing_filename(path) is None),
            None,
        )
        start_index = first_unrenamed if first_unrenamed is not None else 0
        self.thumbnail_strip.set_images(self._images, start_index)
        self._show_image(start_index)

        total = len(self._images)
        if first_unrenamed is None:
            msg = f"Loaded {total} JPEG image(s) from {directory.name} (all already renamed)."
        elif start_index > 0:
            msg = (
                f"Loaded {total} JPEG image(s) from {directory.name} — "
                f"starting at first unrenamed image ({start_index + 1}/{total})."
            )
        else:
            msg = f"Loaded {total} JPEG image(s) from {directory.name}."
        self.statusBar().showMessage(msg, 4000)

    def reload_directory(self) -> None:
        if not self._directory or not self._directory.is_dir():
            return
        current_path = self.current_image_path()
        self._images = list_jpeg_files(self._directory)
        if not self._images:
            self._current_index = -1
            self.thumbnail_strip.set_images([], -1)
            self.viewer.clear("No .jpg or .jpeg images remain in this folder.")
            self._refresh_ui_state()
            return
        new_idx = (
            self._images.index(current_path)
            if current_path in self._images
            else min(self._current_index, len(self._images) - 1)
        )
        self.thumbnail_strip.set_images(self._images, new_idx)
        self._show_image(new_idx)

    def current_image_path(self) -> Path | None:
        if 0 <= self._current_index < len(self._images):
            return self._images[self._current_index]
        return None

    def _remember_current_context(self) -> None:
        """Save non-empty equipment/location/date so next photo can reuse them if needed."""
        mark = self.mark_edit.text().strip()
        number = self.number_edit.text().strip()
        other = self.other_cars_edit.text().strip()
        if mark or number or other:
            self._last_equipment = (mark, number, other)
            primary = " ".join(p for p in (mark, number) if p)
            summary = f"{primary} (+ {other})" if primary and other else (primary or other)
            self.copy_prev_equip_btn.setToolTip(
                f"Copy reporting mark, equipment number, and other equipment from the previous photo ({summary})"
            )
        city = self.city_edit.text().strip()
        state = self.state_edit.text().strip()
        country = self.country_edit.text().strip()
        if city or state or country:
            self._last_location = (city, state, country)
        precision = self._current_date_precision()
        self._last_date_precision = precision
        self._has_last_date = True
        if precision == "unknown":
            self._last_date = None
        else:
            self._last_date = self._current_parsed_date(precision)

    def go_previous(self) -> None:
        if self._current_index > 0:
            self._remember_current_context()
            self._show_image(self._current_index - 1)

    def go_next(self) -> None:
        if 0 <= self._current_index < len(self._images) - 1:
            self._remember_current_context()
            self._show_image(self._current_index + 1)

    def _on_toggle_thumbnails(self, checked: bool) -> None:
        self._show_thumbnails = checked
        self.thumbnail_strip.setVisible(checked)
        self._settings.setValue("viewer/show_thumbnails", self._show_thumbnails)
        self._settings.sync()
        if checked and self._current_index >= 0:
            self.thumbnail_strip.set_current_index(self._current_index)

    def _on_thumbnail_selected(self, index: int) -> None:
        if 0 <= index < len(self._images) and index != self._current_index:
            self._remember_current_context()
            strip_focused = self.thumbnail_strip.view.hasFocus()
            self._show_image(
                index,
                focus_mark=not strip_focused,
                debounce_gemini=True,
            )

    def _on_scrub_gemini_timeout(self) -> None:
        image_path = self.current_image_path()
        if image_path is None or not self.auto_gemini_check.isChecked():
            return
        if parse_existing_filename(image_path) is not None:
            self._prefetch_next_gemini_image()
            return
        has_xmp_equip = bool(
            self._current_xmp
            and self._current_xmp.reporting_mark
            and self._current_xmp.equipment_number
        )
        if not has_xmp_equip:
            self.run_gemini_detection(interactive=False)
        else:
            self._prefetch_next_gemini_image()

    def _show_image(
        self,
        index: int,
        *,
        focus_mark: bool = True,
        debounce_gemini: bool = False,
    ) -> None:
        self._scrub_gemini_timer.stop()
        self._current_index = index
        image_path = self._images[index]
        self.thumbnail_strip.set_current_index(index)

        self.viewer.load_image(image_path)
        w, h = self.viewer.image_dimensions

        self.filename_label.setText(image_path.name)
        self.counter_label.setText(f"{index + 1} / {len(self._images)}")

        # Extract EXIF synchronously (very fast on local JPEGs)
        self._current_exif = extract_exif_info(image_path)
        self._current_geocode = None
        self._current_gps_coords = None
        self._current_gps_source = ""
        self.apply_gps_btn.setEnabled(False)
        self.gps_status_label.setToolTip("")
        self.gemini_status_label.setToolTip("")

        exif_date_str = (
            f"{self._current_exif.photo_date.day}-"
            f"{MONTH_ABBR[self._current_exif.photo_date.month - 1]}-"
            f"{self._current_exif.photo_date.year}"
            if self._current_exif.photo_date is not None
            else ""
        )
        if exif_date_str:
            self.apply_exif_date_btn.setEnabled(True)
            self.apply_exif_date_btn.setToolTip(f"Restore exact EXIF date ({exif_date_str})")
            self.date_status_label.setToolTip(self._current_exif.date_source)
        else:
            self.apply_exif_date_btn.setEnabled(False)
            self.apply_exif_date_btn.setToolTip("")
            self.date_status_label.setToolTip("")

        meta_bits: list[str] = []
        if w and h:
            meta_bits.append(f"{w}×{h}")
        if self._current_exif.camera_model:
            meta_bits.append(self._current_exif.camera_model)
        self.image_meta_label.setText("  •  ".join(meta_bits))

        # Check for existing RailARC XMP block and/or RailARC Buddy filename
        self._current_xmp = read_railarc_xmp(image_path)
        parsed_existing = parse_existing_filename(image_path)
        self.renamed_badge.setVisible(parsed_existing is not None)

        xmp_meta = self._current_xmp
        saved_meta = xmp_meta or parsed_existing
        has_saved_location = bool(
            (xmp_meta and (xmp_meta.city or xmp_meta.state or xmp_meta.country))
            or (
                parsed_existing
                and (parsed_existing.city or parsed_existing.state or parsed_existing.country)
            )
        )

        location_locked = self.lock_location_check.isChecked()
        can_try_csv_gps = (
            not location_locked
            and not self._current_exif.has_gps
            and self._gps_csv_enabled
            and bool(self._gps_csv_path.strip())
            and self._current_exif.photo_datetime is not None
        )

        self._updating_fields = True
        try:
            self.gemini_status_label.setText("")
            if self.statusBar().currentMessage().startswith("Gemini detected "):
                self.statusBar().clearMessage()
            self.detect_btn.setEnabled(True)
            self.detect_btn.setText("Detect with Gemini (Ctrl+D)")

            mark_val = (
                (xmp_meta.reporting_mark if xmp_meta and xmp_meta.reporting_mark else "")
                or (parsed_existing.reporting_mark if parsed_existing else "")
            )
            num_val = (
                (xmp_meta.equipment_number if xmp_meta and xmp_meta.equipment_number else "")
                or (parsed_existing.equipment_number if parsed_existing else "")
            )
            if mark_val:
                self.mark_edit.setText(mark_val)
            else:
                self.mark_edit.clear()
            if num_val:
                self.number_edit.setText(num_val)
            else:
                self.number_edit.clear()

            if xmp_meta and xmp_meta.other_equipment:
                self.other_cars_edit.setText(format_other_equipment(xmp_meta.other_equipment))
            else:
                self.other_cars_edit.clear()

            if xmp_meta and xmp_meta.notes:
                self.notes_edit.setPlainText(xmp_meta.notes)
                self._set_notes_expanded(True)
            else:
                self.notes_edit.clear()
                self._set_notes_expanded(False)
            self._refresh_notes_toggle_label()

            if xmp_meta and xmp_meta.license:
                self._rebuild_license_combo(
                    xmp_license=xmp_meta.license,
                    use_default_placeholder=False,
                )
            elif xmp_meta is not None or parsed_existing is not None:
                # Already has XMP or renamed filename, but no license was recorded in XMP
                self._rebuild_license_combo(
                    xmp_license="",
                    use_default_placeholder=False,
                )
            else:
                # Fresh unrenamed photo with no XMP yet: show not-in-XMP note + Settings default
                self._rebuild_license_combo(
                    xmp_license="",
                    use_default_placeholder=True,
                )

            # Location initialization
            if location_locked:
                # Preserve current City / State / Country untouched
                pass
            elif xmp_meta and (xmp_meta.city or xmp_meta.state or xmp_meta.country):
                self.city_edit.setText(xmp_meta.city)
                self.state_edit.setText(xmp_meta.state)
                self.country_edit.setText(xmp_meta.country)
            elif parsed_existing and (
                parsed_existing.city or parsed_existing.state or parsed_existing.country
            ):
                self.city_edit.setText(parsed_existing.city)
                self.state_edit.setText(parsed_existing.state)
                self.country_edit.setText(parsed_existing.country)
            elif self._current_exif.has_gps or can_try_csv_gps:
                # Clear while async reverse geocoder (EXIF or CSV) resolves, unless user edits first
                self.city_edit.clear()
                self.state_edit.clear()
                self.country_edit.clear()
            elif self.sticky_location_check.isChecked() and any(self._last_location):
                self.city_edit.setText(self._last_location[0])
                self.state_edit.setText(self._last_location[1])
                self.country_edit.setText(self._last_location[2])
            else:
                self.city_edit.clear()
                self.state_edit.clear()
                self.country_edit.clear()

            # Date initialization
            xmp_has_date = bool(
                xmp_meta
                and (xmp_meta.photo_date is not None or xmp_meta.date_precision == "unknown")
            )
            file_has_date = bool(
                parsed_existing
                and (
                    parsed_existing.photo_date is not None
                    or parsed_existing.date_precision == "unknown"
                )
            )
            if xmp_has_date and xmp_meta is not None:
                if xmp_meta.photo_date is not None:
                    d = xmp_meta.photo_date
                    self.date_edit.setDate(QDate(d.year, d.month, d.day))
                self._set_date_precision(xmp_meta.date_precision)
                if exif_date_str:
                    self.date_status_label.setText(f"From RailARC XMP (EXIF: {exif_date_str})")
                else:
                    self.date_status_label.setText("From RailARC XMP")
            elif file_has_date and parsed_existing is not None:
                if parsed_existing.photo_date is not None:
                    d = parsed_existing.photo_date
                    self.date_edit.setDate(QDate(d.year, d.month, d.day))
                self._set_date_precision(parsed_existing.date_precision)
                if exif_date_str:
                    self.date_status_label.setText(f"From filename (EXIF: {exif_date_str})")
                else:
                    self.date_status_label.setText("Parsed from existing filename")
            elif self._current_exif.photo_date is not None:
                d = self._current_exif.photo_date
                self.date_edit.setDate(QDate(d.year, d.month, d.day))
                self._set_date_precision("day")
                self.date_status_label.setText(f"EXIF Date: {exif_date_str}")
            elif self.sticky_date_check.isChecked() and self._has_last_date:
                if self._last_date is not None:
                    d = self._last_date
                    self.date_edit.setDate(QDate(d.year, d.month, d.day))
                self._set_date_precision(self._last_date_precision)
                self.date_status_label.setText("No EXIF date (carried over)")
            else:
                self._set_date_precision("unknown")
                self.date_status_label.setText("No EXIF date found (set to unknown)")
        finally:
            self._updating_fields = False

        # Trigger background reverse geocoding (EXIF GPS first, optional CSV track fallback)
        # Even when location is locked, resolve coordinates for display without overwriting fields
        self._start_gps_lookup_for_current_image(
            image_path,
            parsed_existing=saved_meta if has_saved_location else None,
            allow_sticky_fallback=(not has_saved_location and not location_locked),
        )

        # Invalidate any prior foreground Gemini request, then auto-detect / prefetch if enabled
        self._request_counter += 1
        self._active_gemini_request_id = self._request_counter
        if self.auto_gemini_check.isChecked():
            has_xmp_equip = bool(xmp_meta and xmp_meta.reporting_mark and xmp_meta.equipment_number)
            if parsed_existing is None and not has_xmp_equip:
                if debounce_gemini and image_path not in self._gemini_cache:
                    self._scrub_gemini_timer.start()
                else:
                    self.run_gemini_detection(interactive=False)
            else:
                self._prefetch_next_gemini_image()

        self._refresh_ui_state()
        self._update_preview()
        if focus_mark:
            self.mark_edit.setFocus()
            self.mark_edit.selectAll()

    def _start_gps_lookup_for_current_image(
        self,
        image_path: Path,
        *,
        parsed_existing: PhotoMetadata | None,
        allow_sticky_fallback: bool,
    ) -> None:
        self._current_geocode = None
        self._current_gps_coords = None
        self._current_gps_source = ""
        self.apply_gps_btn.setEnabled(False)
        self.gps_status_label.setToolTip("")

        auto_fill = parsed_existing is None and not self.lock_location_check.isChecked()

        if self._current_exif.has_gps:
            lat = self._current_exif.latitude
            lon = self._current_exif.longitude
            assert lat is not None and lon is not None
            self._current_gps_coords = (lat, lon)
            self._current_gps_source = "EXIF"
            self.apply_gps_btn.setText("Use EXIF GPS")
            self.gps_status_label.setText(f"EXIF GPS: {lat:.4f}, {lon:.4f} (looking up...)")
            self._start_geocode_worker(image_path, lat, lon, auto_fill=auto_fill)
            return

        if self._gps_csv_enabled and self._gps_csv_path.strip():
            if self._current_exif.photo_datetime is not None:
                self.apply_gps_btn.setText("Use CSV GPS")
                self.gps_status_label.setText("No EXIF GPS — interpolating from CSV...")
                self._start_csv_geocode_worker(
                    image_path,
                    auto_fill=auto_fill,
                    allow_sticky_fallback=(
                        allow_sticky_fallback and not self.lock_location_check.isChecked()
                    ),
                )
            else:
                self.apply_gps_btn.setText("Use EXIF GPS")
                self.gps_status_label.setText("No GPS or timestamp in EXIF (CSV skipped)")
            return

        self.apply_gps_btn.setText("Use EXIF GPS")
        self.gps_status_label.setText("No GPS coordinates in EXIF")

    # ------------------------------------------------------------------
    # Background Workers (Reverse Geocode & Gemini)
    # ------------------------------------------------------------------

    def _register_worker(self, worker) -> None:
        self._active_workers.add(worker)
        worker.finished.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is not None:
            self._active_workers.discard(worker)

    def _start_geocode_worker(
        self,
        image_path: Path,
        lat: float,
        lon: float,
        *,
        auto_fill: bool,
    ) -> None:
        self._request_counter += 1
        req_id = self._request_counter
        self._active_geocode_request_id = req_id

        worker = GeocodeWorker(req_id, image_path, lat, lon)
        self._geocode_auto_fill[req_id] = auto_fill
        worker.finished_geocode.connect(
            self._on_geocode_finished, Qt.ConnectionType.QueuedConnection
        )
        worker.failed_geocode.connect(
            self._on_geocode_failed, Qt.ConnectionType.QueuedConnection
        )
        self._register_worker(worker)
        worker.start()

    def _start_csv_geocode_worker(
        self,
        image_path: Path,
        *,
        auto_fill: bool,
        allow_sticky_fallback: bool,
    ) -> None:
        photo_dt = self._current_exif.photo_datetime
        if photo_dt is None:
            return
        self._request_counter += 1
        req_id = self._request_counter
        self._active_geocode_request_id = req_id

        worker = CsvGeocodeWorker(
            req_id,
            image_path,
            Path(self._gps_csv_path),
            photo_dt,
            camera_tz=self._gps_csv_camera_tz,
            max_gap_minutes=self._gps_csv_max_gap_minutes,
        )
        self._csv_geocode_opts[req_id] = (auto_fill, allow_sticky_fallback)
        worker.finished_csv_geocode.connect(
            self._on_csv_geocode_finished, Qt.ConnectionType.QueuedConnection
        )
        worker.failed_csv_geocode.connect(
            self._on_csv_geocode_failed, Qt.ConnectionType.QueuedConnection
        )
        self._register_worker(worker)
        worker.start()

    def _location_fields_empty(self) -> bool:
        return not (
            self.city_edit.text().strip()
            or self.state_edit.text().strip()
            or self.country_edit.text().strip()
        )

    def _apply_sticky_location_if_empty(self) -> bool:
        if (
            self.sticky_location_check.isChecked()
            and any(self._last_location)
            and self._location_fields_empty()
        ):
            self._updating_fields = True
            try:
                self.city_edit.setText(self._last_location[0])
                self.state_edit.setText(self._last_location[1])
                self.country_edit.setText(self._last_location[2])
            finally:
                self._updating_fields = False
            self._update_preview()
            return True
        return False

    def _on_geocode_finished(
        self,
        request_id: int,
        image_path: Path,
        result: GeocodeResult | None,
        auto_fill: bool | None = None,
    ) -> None:
        stored_auto = self._geocode_auto_fill.pop(request_id, False)
        if auto_fill is None:
            auto_fill = stored_auto
        if request_id != self._active_geocode_request_id:
            return
        if self.current_image_path() != image_path:
            return

        self._current_geocode = result
        lat = self._current_exif.latitude
        lon = self._current_exif.longitude
        coords = f"{lat:.4f}, {lon:.4f}" if lat is not None and lon is not None else ""

        if result is None:
            self.gps_status_label.setText(f"EXIF GPS: {coords} (no match)")
            self.apply_gps_btn.setEnabled(False)
            return

        loc_summary = ", ".join(p for p in (result.city, result.state, result.country) if p)
        self.gps_status_label.setText(f"EXIF GPS: {coords} → {loc_summary}")
        self.apply_gps_btn.setText("Use EXIF GPS")
        self.apply_gps_btn.setEnabled(True)

        # Populate only if not locked and fields are still empty so we don't clobber edits
        if auto_fill and not self.lock_location_check.isChecked() and self._location_fields_empty():
            self._apply_cached_geocode()

    def _on_csv_geocode_finished(
        self,
        request_id: int,
        image_path: Path,
        interp: GpsInterpolationResult | None,
        result: GeocodeResult | None,
        auto_fill: bool | None = None,
        allow_sticky_fallback: bool | None = None,
    ) -> None:
        stored_auto, stored_sticky = self._csv_geocode_opts.pop(request_id, (False, False))
        if auto_fill is None:
            auto_fill = stored_auto
        if allow_sticky_fallback is None:
            allow_sticky_fallback = stored_sticky
        if request_id != self._active_geocode_request_id:
            return
        if self.current_image_path() != image_path:
            return

        if interp is None:
            self._current_geocode = None
            self._current_gps_coords = None
            self._current_gps_source = ""
            self.apply_gps_btn.setEnabled(False)
            if (
                allow_sticky_fallback
                and not self.lock_location_check.isChecked()
                and self._apply_sticky_location_if_empty()
            ):
                self.gps_status_label.setText("No EXIF GPS (no CSV match; carried over)")
            else:
                self.gps_status_label.setText("No EXIF GPS (no match in CSV track)")
            return

        self._current_gps_coords = (interp.latitude, interp.longitude)
        self._current_gps_source = "CSV"
        self._current_geocode = result
        coords = f"{interp.latitude:.4f}, {interp.longitude:.4f}"

        if interp.exact_match:
            self.gps_status_label.setToolTip("Exact timestamp match in CSV track log.")
        else:
            gap_min = interp.gap_seconds / 60.0
            delta_min = interp.delta_seconds / 60.0
            self.gps_status_label.setToolTip(
                f"Interpolated from CSV track (bracketing gap: {gap_min:.1f} min, "
                f"nearest point: {delta_min:.1f} min away)."
            )

        if result is None:
            self.gps_status_label.setText(f"CSV GPS: {coords} (no city match)")
            self.apply_gps_btn.setEnabled(False)
            return

        loc_summary = ", ".join(p for p in (result.city, result.state, result.country) if p)
        self.gps_status_label.setText(f"CSV GPS: {coords} → {loc_summary}")
        self.apply_gps_btn.setText("Use CSV GPS")
        self.apply_gps_btn.setEnabled(True)

        if auto_fill and not self.lock_location_check.isChecked() and self._location_fields_empty():
            self._apply_cached_geocode()

    def _on_geocode_failed(self, request_id: int, image_path: Path, error: str) -> None:
        self._geocode_auto_fill.pop(request_id, None)
        if request_id != self._active_geocode_request_id:
            return
        if self.current_image_path() != image_path:
            return
        self.gps_status_label.setText(f"GPS lookup failed: {error}")

    def _on_csv_geocode_failed(
        self,
        request_id: int,
        image_path: Path,
        error: str,
        allow_sticky_fallback: bool | None = None,
    ) -> None:
        _, stored_sticky = self._csv_geocode_opts.pop(request_id, (False, False))
        if allow_sticky_fallback is None:
            allow_sticky_fallback = stored_sticky
        if request_id != self._active_geocode_request_id:
            return
        if self.current_image_path() != image_path:
            return
        if allow_sticky_fallback:
            self._apply_sticky_location_if_empty()
        self.gps_status_label.setText(f"CSV GPS lookup failed: {error}")

    def _apply_cached_geocode(self) -> None:
        if self._current_geocode is None:
            return
        self._updating_fields = True
        try:
            self.city_edit.setText(self._current_geocode.city)
            self.state_edit.setText(self._current_geocode.state)
            self.country_edit.setText(self._current_geocode.country)
        finally:
            self._updating_fields = False
        self._update_preview()

    def _find_next_unrenamed_image_after(self, index: int) -> Path | None:
        for i in range(index + 1, len(self._images)):
            candidate = self._images[i]
            if parse_existing_filename(candidate) is None:
                return candidate
        return None

    def _start_gemini_worker(
        self,
        image_path: Path,
        *,
        auto_triggered: bool,
        is_active: bool,
    ) -> int:
        self._request_counter += 1
        req_id = self._request_counter
        self._gemini_inflight[image_path] = req_id

        if is_active:
            self._active_gemini_request_id = req_id
            self.detect_btn.setEnabled(False)
            self.detect_btn.setText("Detecting with Gemini...")
            self.gemini_status_label.setStyleSheet("color: #60a5fa; font-size: 11px;")
            self.gemini_status_label.setText(f"Sending image to {self._gemini_model}...")

        worker = GeminiWorker(
            req_id,
            image_path,
            api_key=self._api_key,
            model=self._gemini_model,
            thinking_level=self._gemini_thinking_level,
            max_image_dimension=self._gemini_max_image_dim,
        )
        trigger = "prefetch" if not is_active else ("auto" if auto_triggered else "manual")
        self._gemini_req_meta[req_id] = (time.perf_counter(), trigger, self._gemini_model)
        self._gemini_auto_triggered[req_id] = auto_triggered
        worker.finished_detect.connect(
            self._on_gemini_finished, Qt.ConnectionType.QueuedConnection
        )
        worker.failed_detect.connect(
            self._on_gemini_failed, Qt.ConnectionType.QueuedConnection
        )
        self._register_worker(worker)
        worker.start()
        return req_id

    def _prefetch_next_gemini_image(self) -> None:
        if not self.auto_gemini_check.isChecked():
            return
        if not resolve_api_key(self._api_key):
            return
        next_path = self._find_next_unrenamed_image_after(self._current_index)
        if next_path is None:
            return
        if next_path in self._gemini_cache or next_path in self._gemini_inflight:
            return
        self._start_gemini_worker(next_path, auto_triggered=True, is_active=False)

    def _apply_gemini_result(
        self,
        result: DetectionResult,
        *,
        auto_triggered: bool,
        from_cache: bool = False,
    ) -> None:
        self.detect_btn.setEnabled(True)
        self.detect_btn.setText("Detect with Gemini (Ctrl+D)")

        self._updating_fields = True
        try:
            if result.reporting_mark and (
                not auto_triggered or not self.mark_edit.text().strip()
            ):
                self.mark_edit.setText(result.reporting_mark)
            if result.equipment_number and (
                not auto_triggered or not self.number_edit.text().strip()
            ):
                self.number_edit.setText(result.equipment_number)
            if result.other_equipment and (
                not auto_triggered or not self.other_cars_edit.text().strip()
            ):
                self.other_cars_edit.setText(format_other_equipment(result.other_equipment))
        finally:
            self._updating_fields = False

        self._update_preview()

        conf_colors = {
            "high": "#16a34a",
            "medium": "#d97706",
            "low": "#dc2626",
        }
        color = conf_colors.get(result.confidence, "#6b7280")
        self.gemini_status_label.setStyleSheet(f"color: {color}; font-size: 11px;")
        summary = f"Confidence: {result.confidence}"
        if from_cache:
            summary = f"{summary} (cached)"
        if result.timing is not None:
            summary = f"{summary} · {format_timing_brief(result.timing)}"
            self.gemini_status_label.setToolTip(
                format_timing_detail(result.timing)
                + "\n\nOpen View → Gemini Timing Log... to copy a full report."
            )
        else:
            self.gemini_status_label.setToolTip("")
        if result.notes:
            summary = f"{summary} — {result.notes}"
        self.gemini_status_label.setText(summary)
        self.statusBar().showMessage(
            f"Gemini detected {result.reporting_mark or '?'} {result.equipment_number or '?'}.",
            4000,
        )

    def run_gemini_detection(self, _checked: bool = False, *, interactive: bool = True) -> None:
        image_path = self.current_image_path()
        if image_path is None:
            return

        if not resolve_api_key(self._api_key):
            if interactive:
                QMessageBox.information(
                    self,
                    "Gemini API Key Needed",
                    "Set the GEMINI_API_KEY environment variable or enter your key in "
                    "File → Settings to use automatic reporting-mark detection.",
                )
            else:
                self.gemini_status_label.setStyleSheet("color: #d97706; font-size: 11px;")
                self.gemini_status_label.setText(
                    "Auto-detect skipped: set GEMINI_API_KEY or configure in Settings."
                )
            return

        if not interactive:
            # Instant hit from prefetched cache
            cached = self._gemini_cache.get(image_path)
            if cached is not None:
                self._apply_gemini_result(cached, auto_triggered=True, from_cache=True)
                self._prefetch_next_gemini_image()
                return

            # Promote an already in-flight prefetch worker instead of issuing a duplicate call
            inflight_id = self._gemini_inflight.get(image_path)
            if inflight_id is not None:
                self._active_gemini_request_id = inflight_id
                self.detect_btn.setEnabled(False)
                self.detect_btn.setText("Detecting with Gemini...")
                self.gemini_status_label.setStyleSheet("color: #60a5fa; font-size: 11px;")
                self.gemini_status_label.setText(f"Waiting for {self._gemini_model} result...")
                self._prefetch_next_gemini_image()
                return

        self._start_gemini_worker(
            image_path,
            auto_triggered=not interactive,
            is_active=True,
        )
        if self.auto_gemini_check.isChecked():
            self._prefetch_next_gemini_image()

    def _record_gemini_timing(self, entry: GeminiTimingEntry) -> None:
        self._gemini_timing_log.append(entry)
        if len(self._gemini_timing_log) > 100:
            del self._gemini_timing_log[:-100]

    def _on_gemini_finished(
        self,
        request_id: int,
        image_path: Path,
        result: DetectionResult,
        *,
        auto_triggered: bool | None = None,
    ) -> None:
        stored_auto = self._gemini_auto_triggered.pop(request_id, False)
        if auto_triggered is None:
            auto_triggered = stored_auto
        meta = self._gemini_req_meta.pop(request_id, None)
        if meta is not None:
            started_at, trigger, req_model = meta
            wall_ms = (time.perf_counter() - started_at) * 1000.0
            self._record_gemini_timing(
                GeminiTimingEntry(
                    timestamp=datetime.now().strftime("%H:%M:%S"),
                    filename=image_path.name,
                    trigger=trigger,
                    model=result.timing.model if result.timing else req_model,
                    status="ok",
                    wall_ms=wall_ms,
                    timing=result.timing,
                )
            )
        if self._gemini_inflight.get(image_path) == request_id:
            del self._gemini_inflight[image_path]

        if image_path in self._images:
            self._gemini_cache[image_path] = result

        if request_id != self._active_gemini_request_id:
            return
        if self.current_image_path() != image_path:
            return

        self._apply_gemini_result(result, auto_triggered=auto_triggered, from_cache=False)
        self._prefetch_next_gemini_image()

    def _on_gemini_failed(self, request_id: int, image_path: Path, error: str) -> None:
        self._gemini_auto_triggered.pop(request_id, None)
        meta = self._gemini_req_meta.pop(request_id, None)
        if meta is not None:
            started_at, trigger, req_model = meta
            wall_ms = (time.perf_counter() - started_at) * 1000.0
            safe_error = error.replace(self._api_key, "***") if self._api_key else error
            self._record_gemini_timing(
                GeminiTimingEntry(
                    timestamp=datetime.now().strftime("%H:%M:%S"),
                    filename=image_path.name,
                    trigger=trigger,
                    model=req_model,
                    status="error",
                    wall_ms=wall_ms,
                    error=safe_error[:200],
                )
            )
        if self._gemini_inflight.get(image_path) == request_id:
            del self._gemini_inflight[image_path]

        if request_id != self._active_gemini_request_id:
            return
        if self.current_image_path() != image_path:
            return

        self.detect_btn.setEnabled(True)
        self.detect_btn.setText("Detect with Gemini (Ctrl+D)")
        self.gemini_status_label.setStyleSheet("color: #dc2626; font-size: 11px;")
        self.gemini_status_label.setText(f"Detection failed: {error}")

    # ------------------------------------------------------------------
    # Form Helpers & Filename Preview
    # ------------------------------------------------------------------

    def _on_zoom_mode_changed(self) -> None:
        mode = str(self.zoom_mode_combo.currentData() or "loupe")
        self.viewer.set_zoom_mode(mode)

    def _on_auto_advance_toggled(self, checked: bool) -> None:
        self._auto_advance = checked

    def _set_notes_expanded(self, expanded: bool) -> None:
        self.notes_toggle_btn.blockSignals(True)
        self.notes_toggle_btn.setChecked(expanded)
        self.notes_toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.notes_toggle_btn.blockSignals(False)
        self.notes_edit.setVisible(expanded)

    def _refresh_notes_toggle_label(self) -> None:
        has_notes = bool(self.notes_edit.toPlainText().strip())
        if has_notes and not self.notes_toggle_btn.isChecked():
            self.notes_toggle_btn.setText("Notes (XMP) •")
        else:
            self.notes_toggle_btn.setText("Notes (XMP)")

    def _on_notes_toggled(self, checked: bool) -> None:
        self.notes_toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
        )
        self.notes_edit.setVisible(checked)
        self._refresh_notes_toggle_label()
        if checked and not self._updating_fields:
            self.notes_edit.setFocus()

    def _on_notes_changed(self) -> None:
        self._refresh_notes_toggle_label()
        self._update_preview()

    def _rebuild_license_combo(
        self,
        *,
        xmp_license: str,
        use_default_placeholder: bool,
    ) -> None:
        """Populate the per-photo license dropdown reflecting actual XMP state.

        - Recognized XMP license -> selects the matching standard license.
        - Unrecognized XMP license -> adds & selects a temporary 'Unrecognized in XMP: ...' entry.
        - Missing XMP license on an already-tagged/renamed photo -> selects 'Not Specified'.
        - Fresh unrenamed photo with no XMP -> selects 'Not Specified — default: <Settings default>'
          so the user can see nothing is in XMP yet while still applying their default on Rename.
        """
        raw = (xmp_license or "").strip()
        self.license_combo.blockSignals(True)
        try:
            self.license_combo.clear()
            self.license_combo.addItem("Not Specified", "")

            default_idx = -1
            if use_default_placeholder and self._image_license:
                short = format_image_license_short(self._image_license)
                self.license_combo.addItem(
                    f"Not Specified — default: {short}",
                    self._image_license,
                )
                default_idx = self.license_combo.count() - 1

            for code, label in IMAGE_LICENSE_OPTIONS:
                self.license_combo.addItem(label, code)

            if raw:
                if is_known_image_license(raw):
                    # Select the canonical standard option (skip any default placeholder)
                    for i in range(self.license_combo.count()):
                        if i != default_idx and self.license_combo.itemData(i) == raw:
                            self.license_combo.setCurrentIndex(i)
                            break
                else:
                    self.license_combo.addItem(f"Unrecognized in XMP: {raw}", raw)
                    self.license_combo.setCurrentIndex(self.license_combo.count() - 1)
            elif default_idx >= 0:
                self.license_combo.setCurrentIndex(default_idx)
            else:
                self.license_combo.setCurrentIndex(0)
        finally:
            self.license_combo.blockSignals(False)

    def _on_auto_gemini_toggled(self, checked: bool) -> None:
        if not checked:
            return
        current_path = self.current_image_path()
        if current_path is None:
            return
        if (
            parse_existing_filename(current_path) is None
            and self.detect_btn.isEnabled()
            and not self.mark_edit.text().strip()
            and not self.number_edit.text().strip()
        ):
            self.run_gemini_detection(interactive=False)
        else:
            self._prefetch_next_gemini_image()

    def _on_lock_location_toggled(self, checked: bool) -> None:
        self.sticky_location_check.setEnabled(not checked)
        self.lock_location_check.setStyleSheet(
            "color: #dc2626; font-weight: 700;" if checked else ""
        )

    def _current_date_precision(self) -> str:
        return str(self.date_precision_combo.currentData() or "day")

    def _format_inexact_date_text(self, qd: QDate, precision: str) -> str:
        if precision == "year":
            return f"{qd.year():04d}"
        month = MONTH_ABBR[qd.month() - 1]
        return f"{month}-{qd.year():04d}"

    def _current_parsed_date(self, precision: str) -> date | None:
        if precision == "unknown":
            return None
        if precision in {"month", "year"}:
            return parse_inexact_date(self.inexact_date_edit.text(), precision)
        qd = self.date_edit.date()
        return date(qd.year(), qd.month(), qd.day())

    def _set_date_precision(self, precision: str) -> None:
        idx = self.date_precision_combo.findData(precision)
        if idx < 0:
            idx = 0
            precision = "day"
        self.date_precision_combo.blockSignals(True)
        self.date_precision_combo.setCurrentIndex(idx)
        self.date_precision_combo.blockSignals(False)
        self._apply_date_edit_format(precision)

    def _apply_date_edit_format(self, precision: str) -> None:
        if precision == "unknown":
            self.date_input_stack.setCurrentWidget(self.date_edit)
            self.date_edit.setEnabled(False)
            return
        if precision in {"month", "year"}:
            self.date_input_stack.setCurrentWidget(self.inexact_date_edit)
            self.inexact_date_edit.setEnabled(True)
            self.inexact_date_edit.setPlaceholderText(
                "e.g. Aug-1987 or 8/1987" if precision == "month" else "e.g. 1987"
            )
            self.inexact_date_edit.blockSignals(True)
            self.inexact_date_edit.setText(
                self._format_inexact_date_text(self.date_edit.date(), precision)
            )
            self.inexact_date_edit.blockSignals(False)
            return
        self.date_input_stack.setCurrentWidget(self.date_edit)
        self.date_edit.setEnabled(True)
        self.date_edit.setDisplayFormat("d-MMM-yyyy")
        self.date_edit.setCalendarPopup(True)

    def _on_exact_date_changed(self, qd: QDate) -> None:
        precision = self._current_date_precision()
        if precision in {"month", "year"}:
            self.inexact_date_edit.blockSignals(True)
            self.inexact_date_edit.setText(self._format_inexact_date_text(qd, precision))
            self.inexact_date_edit.blockSignals(False)
        self._update_preview()

    def _on_inexact_date_changed(self, text: str) -> None:
        precision = self._current_date_precision()
        parsed = parse_inexact_date(text, precision)
        if parsed is not None:
            self.date_edit.blockSignals(True)
            self.date_edit.setDate(QDate(parsed.year, parsed.month, parsed.day))
            self.date_edit.blockSignals(False)
        self._update_preview()

    def _on_date_precision_changed(self) -> None:
        precision = self._current_date_precision()
        self._apply_date_edit_format(precision)
        if precision in {"month", "year"} and not self._updating_fields:
            self.inexact_date_edit.setFocus()
            self.inexact_date_edit.selectAll()
        self._update_preview()

    def _apply_exif_date(self) -> None:
        d = self._current_exif.photo_date
        if d is None:
            return
        self._updating_fields = True
        try:
            self.date_edit.setDate(QDate(d.year, d.month, d.day))
            self._set_date_precision("day")
            exif_date_str = f"{d.day}-{MONTH_ABBR[d.month - 1]}-{d.year}"
            self.date_status_label.setText(f"EXIF Date: {exif_date_str}")
        finally:
            self._updating_fields = False
        self._update_preview()

    def _on_mark_changed(self, text: str) -> None:
        cleaned = normalize_reporting_mark(text)
        if text != cleaned:
            cursor = min(self.mark_edit.cursorPosition(), len(cleaned))
            self.mark_edit.blockSignals(True)
            self.mark_edit.setText(cleaned)
            self.mark_edit.setCursorPosition(cursor)
            self.mark_edit.blockSignals(False)
        self._update_preview()

    def _on_country_changed(self, text: str) -> None:
        upper = text.upper()
        if text != upper:
            cursor = self.country_edit.cursorPosition()
            self.country_edit.blockSignals(True)
            self.country_edit.setText(upper)
            self.country_edit.setCursorPosition(cursor)
            self.country_edit.blockSignals(False)
        self._update_preview()

    def _on_enter_pressed(self) -> None:
        if self.rename_btn.isEnabled():
            self.rename_current_image()

    def _copy_previous_equipment(self) -> None:
        if not any(self._last_equipment):
            self.statusBar().showMessage(
                "No previous reporting mark, equipment number, or other equipment to copy yet.",
                3000,
            )
            return
        self._updating_fields = True
        try:
            self.mark_edit.setText(self._last_equipment[0])
            self.number_edit.setText(self._last_equipment[1])
            self.other_cars_edit.setText(self._last_equipment[2])
        finally:
            self._updating_fields = False
        self._update_preview()

    def _copy_previous_context(self) -> None:
        if not any(self._last_location) and not self._has_last_date:
            self.statusBar().showMessage("No previous location or date to copy yet.", 3000)
            return
        self._updating_fields = True
        try:
            if any(self._last_location):
                self.city_edit.setText(self._last_location[0])
                self.state_edit.setText(self._last_location[1])
                self.country_edit.setText(self._last_location[2])
            if self._has_last_date:
                if self._last_date is not None:
                    self.date_edit.setDate(
                        QDate(self._last_date.year, self._last_date.month, self._last_date.day)
                    )
                self._set_date_precision(self._last_date_precision)
        finally:
            self._updating_fields = False
        self._update_preview()

    def current_metadata(self) -> PhotoMetadata:
        date_precision = self._current_date_precision()
        photo_date = self._current_parsed_date(date_precision)
        other_equipment, _ = parse_other_equipment(self.other_cars_edit.text())

        return PhotoMetadata(
            reporting_mark=self.mark_edit.text().strip(),
            equipment_number=self.number_edit.text().strip(),
            city=self.city_edit.text().strip(),
            state=self.state_edit.text().strip(),
            country=self.country_edit.text().strip(),
            photo_date=photo_date,
            date_precision=date_precision,
            other_equipment=other_equipment,
            notes=self.notes_edit.toPlainText().strip(),
            contributor_name=self._contributor_name,
            contributor_user_id=self._contributor_user_id,
            license=str(self.license_combo.currentData() or ""),
        )

    def _update_preview(self) -> None:
        if self._updating_fields:
            return

        current_path = self.current_image_path()
        if current_path is None or self._directory is None:
            self.preview_label.setText("—")
            self.preview_note_label.setText("")
            self.rename_btn.setText("Rename")
            self.rename_btn.setEnabled(False)
            return

        meta = self.current_metadata()
        _, invalid_other = parse_other_equipment(self.other_cars_edit.text())
        if invalid_other:
            self.preview_label.setText("Invalid entry in Other Equipment")
            self.preview_note_label.setText(
                f"Could not parse: {', '.join(invalid_other)} (use 'MARK NUMBER', e.g. SP 8241, TTX 154209)"
            )
            self.rename_btn.setText("Rename")
            self.rename_btn.setEnabled(False)
            return

        if meta.date_precision in {"month", "year"} and meta.photo_date is None:
            if meta.date_precision == "month":
                self.preview_label.setText("Enter month & year (e.g. Aug-1987)")
                self.preview_note_label.setText(
                    "Accepted formats: Aug-1987, Aug 1987, August 1987, 8/1987, 1987-08"
                )
            else:
                self.preview_label.setText("Enter 4-digit year (e.g. 1987)")
                self.preview_note_label.setText("")
            self.rename_btn.setText("Rename")
            self.rename_btn.setEnabled(False)
            return

        if not meta.reporting_mark or not meta.equipment_number:
            self.preview_label.setText("Enter reporting mark and equipment number")
            self.preview_note_label.setText("")
            self.rename_btn.setText("Rename")
            self.rename_btn.setEnabled(False)
            return

        target = resolve_target_path(
            self._directory,
            meta,
            current_path=current_path,
        )
        if target is None:
            self.preview_label.setText("—")
            self.preview_note_label.setText("")
            self.rename_btn.setText("Rename")
            self.rename_btn.setEnabled(False)
            return

        self.preview_label.setText(target.name)

        if target.name == current_path.name:
            if self._xmp_enabled and meta != self._current_xmp:
                self.preview_note_label.setText(
                    "Filename unchanged — click Update XMP to write RailARC metadata."
                )
                self.rename_btn.setText("Update XMP")
                self.rename_btn.setEnabled(True)
            else:
                self.preview_note_label.setText("Current file already has this exact name.")
                self.rename_btn.setText("Rename")
                self.rename_btn.setEnabled(False)
            return

        self.rename_btn.setText("Rename")
        seq_str = target.stem.rsplit("-", 1)[-1]
        if seq_str != "000":
            self.preview_note_label.setText(
                f"Sequence incremented to -{seq_str} to avoid colliding with existing photo(s)."
            )
        else:
            self.preview_note_label.setText("")

        self.rename_btn.setEnabled(True)

    # ------------------------------------------------------------------
    # Rename & Undo
    # ------------------------------------------------------------------

    def rename_current_image(self) -> None:
        current_path = self.current_image_path()
        if current_path is None or self._directory is None:
            return

        _, invalid_other = parse_other_equipment(self.other_cars_edit.text())
        if invalid_other:
            QMessageBox.warning(
                self,
                "Invalid Other Equipment",
                f"Could not parse Other Equipment entries: {', '.join(invalid_other)}\n"
                "Use comma-separated 'MARK NUMBER' pairs (e.g. SP 8241, TTX 154209).",
            )
            self.other_cars_edit.setFocus()
            return

        meta = self.current_metadata()
        if meta.date_precision in {"month", "year"} and meta.photo_date is None:
            QMessageBox.warning(
                self,
                "Invalid Date",
                "Please enter a valid month and year (e.g. Aug-1987) or 4-digit year before renaming.",
            )
            self.inexact_date_edit.setFocus()
            return

        if not meta.reporting_mark or not meta.equipment_number:
            QMessageBox.warning(
                self,
                "Missing Fields",
                "Please enter both Reporting Mark and Equipment Number before renaming.",
            )
            return

        # Re-resolve right before renaming to guarantee no collision
        target = resolve_target_path(
            self._directory,
            meta,
            current_path=current_path,
        )
        if target is None:
            return

        same_name = target.name == current_path.name
        if same_name and not (self._xmp_enabled and meta != self._current_xmp):
            return

        # Safety check: never overwrite a distinct existing file
        if not same_name and target.exists() and target.name.lower() != current_path.name.lower():
            QMessageBox.critical(
                self,
                "Collision Error",
                f"Target file already exists:\n{target.name}",
            )
            return

        if not same_name:
            try:
                current_path.rename(target)
            except OSError as exc:
                QMessageBox.critical(
                    self,
                    "Rename Failed",
                    f"Could not rename file:\n{exc}",
                )
                return

        xmp_modified = False
        original_xmp_payload: bytes | None = None
        if self._xmp_enabled:
            try:
                original_xmp_payload = write_railarc_xmp(target, meta)
                xmp_modified = True
                self._current_xmp = meta
                # Refresh license combo so 'Not in XMP — default: ...' becomes the saved license
                self._rebuild_license_combo(
                    xmp_license=meta.license,
                    use_default_placeholder=False,
                )
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "XMP Write Warning",
                    f"File was saved, but writing RailARC XMP metadata failed:\n{exc}",
                )

        self._remember_current_context()
        self._gemini_cache.pop(current_path, None)
        self._images[self._current_index] = target
        self.thumbnail_strip.update_item_path(self._current_index, target)
        self._undo_stack.append(
            RenameRecord(
                old_path=current_path,
                new_path=target,
                image_index=self._current_index,
                xmp_modified=xmp_modified,
                original_xmp_payload=original_xmp_payload,
            )
        )
        self._update_undo_controls()

        self.filename_label.setText(target.name)
        self.renamed_badge.setVisible(True)
        if same_name:
            self.statusBar().showMessage(f"Updated RailARC XMP in {target.name}", 5000)
        elif xmp_modified:
            self.statusBar().showMessage(
                f"Renamed {current_path.name} → {target.name} (XMP embedded)",
                5000,
            )
        else:
            self.statusBar().showMessage(f"Renamed {current_path.name} → {target.name}", 5000)

        if self._auto_advance and self._current_index < len(self._images) - 1:
            self._show_image(self._current_index + 1)
        else:
            self._update_preview()

    def undo_last_rename(self) -> None:
        if not self._undo_stack:
            return
        record = self._undo_stack.pop()
        self._update_undo_controls()

        if not record.new_path.exists():
            QMessageBox.warning(
                self,
                "Cannot Undo",
                f"File no longer exists:\n{record.new_path.name}",
            )
            return

        same_name = record.old_path.name == record.new_path.name
        if (
            not same_name
            and record.old_path.exists()
            and record.old_path.name.lower() != record.new_path.name.lower()
        ):
            QMessageBox.warning(
                self,
                "Cannot Undo",
                f"Original filename is now occupied:\n{record.old_path.name}",
            )
            return

        if record.xmp_modified:
            try:
                restore_xmp_segment(record.new_path, record.original_xmp_payload)
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    "Undo Failed",
                    f"Could not restore original XMP metadata:\n{exc}",
                )
                return

        if not same_name:
            try:
                record.new_path.rename(record.old_path)
            except OSError as exc:
                QMessageBox.critical(self, "Undo Failed", f"Could not restore filename:\n{exc}")
                return

        if 0 <= record.image_index < len(self._images):
            self._images[record.image_index] = record.old_path
            self.thumbnail_strip.update_item_path(record.image_index, record.old_path)
            self._show_image(record.image_index)
        if same_name:
            self.statusBar().showMessage(f"Undid XMP update on {record.old_path.name}", 5000)
        else:
            self.statusBar().showMessage(
                f"Undid rename: {record.new_path.name} → {record.old_path.name}",
                5000,
            )

    def _update_undo_controls(self) -> None:
        has_undo = bool(self._undo_stack)
        self.undo_btn.setEnabled(has_undo)
        self._undo_action.setEnabled(has_undo)

    def _refresh_ui_state(self) -> None:
        has_images = bool(self._images) and self._current_index >= 0
        self.prev_btn.setEnabled(has_images and self._current_index > 0)
        self.next_btn.setEnabled(has_images and self._current_index < len(self._images) - 1)
        self.detect_btn.setEnabled(has_images)
        self.copy_prev_btn.setEnabled(has_images)
        self.copy_prev_equip_btn.setEnabled(has_images)
        if not has_images:
            self.counter_label.setText("0 / 0")
            self.rename_btn.setEnabled(False)
            self.apply_exif_date_btn.setEnabled(False)
