# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Virtualized horizontal thumbnail strip with lazy background JPEG decoding."""

from __future__ import annotations

import os
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QImageReader,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from railarc_buddy.naming import parse_existing_filename

_ROLE_PIXMAP = Qt.ItemDataRole.UserRole + 1
_ROLE_RENAMED = Qt.ItemDataRole.UserRole + 2
_ROLE_INDEX_TEXT = Qt.ItemDataRole.UserRole + 3
_ROLE_ACTIVE = Qt.ItemDataRole.UserRole + 4


class _ThumbnailSignals(QObject):
    loaded = Signal(int, int, object, object)  # generation, row, Path, QImage


class _ThumbnailTask(QRunnable):
    """Decode and downscale a JPEG thumbnail off the UI thread."""

    def __init__(
        self,
        generation: int,
        row: int,
        path: Path,
        target_size: QSize,
        signals: _ThumbnailSignals,
    ) -> None:
        super().__init__()
        self.generation = generation
        self.row = row
        self.path = path
        self.target_size = target_size
        self.signals = signals

    def run(self) -> None:
        try:
            reader = QImageReader(str(self.path))
            reader.setAutoTransform(True)
            orig = reader.size()
            if orig.isValid() and orig.width() > 0 and orig.height() > 0:
                scaled = orig.scaled(self.target_size, Qt.AspectRatioMode.KeepAspectRatio)
                if scaled.width() > 0 and scaled.height() > 0:
                    reader.setScaledSize(scaled)
            img = reader.read()
            if not img.isNull():
                if (
                    img.width() > self.target_size.width()
                    or img.height() > self.target_size.height()
                ):
                    img = img.scaled(
                        self.target_size,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                self.signals.loaded.emit(self.generation, self.row, self.path, img)
        except Exception:
            # Unreadable or corrupt image simply stays as placeholder
            pass


class _ThumbnailModel(QAbstractListModel):
    """Virtual list model backing the horizontal thumbnail strip."""

    THUMB_SIZE = QSize(108, 70)
    CACHE_LIMIT = 600

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._paths: list[Path] = []
        self._renamed: list[bool] = []
        self._cache: OrderedDict[Path, QPixmap] = OrderedDict()
        self._pending: set[Path] = set()
        self._generation = 0
        self._loading_enabled = False
        self._active_row = -1

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(min(4, max(2, os.cpu_count() or 2)))

        self._signals = _ThumbnailSignals(self)
        self._signals.loaded.connect(self._on_thumbnail_loaded)

    def set_loading_enabled(self, enabled: bool) -> None:
        self._loading_enabled = enabled

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._paths)

    def set_images(self, paths: list[Path]) -> None:
        self.beginResetModel()
        self._generation += 1
        self._pool.clear()
        self._pending.clear()
        self._cache.clear()
        self._paths = list(paths)
        self._renamed = [parse_existing_filename(p) is not None for p in self._paths]
        self._active_row = -1
        self.endResetModel()

    def set_active_row(self, row: int) -> None:
        if row == self._active_row:
            return
        old_row = self._active_row
        self._active_row = row
        if 0 <= old_row < len(self._paths):
            old_idx = self.index(old_row, 0)
            self.dataChanged.emit(old_idx, old_idx, [_ROLE_ACTIVE])
        if 0 <= row < len(self._paths):
            new_idx = self.index(row, 0)
            self.dataChanged.emit(new_idx, new_idx, [_ROLE_ACTIVE])

    @property
    def active_row(self) -> int:
        return self._active_row

    def update_item_path(self, row: int, new_path: Path) -> None:
        if not (0 <= row < len(self._paths)):
            return
        old_path = self._paths[row]
        self._paths[row] = new_path
        self._renamed[row] = parse_existing_filename(new_path) is not None
        if old_path in self._cache:
            pix = self._cache.pop(old_path)
            self._cache[new_path] = pix
        self._pending.discard(old_path)
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx)

    def path_at(self, row: int) -> Path | None:
        if 0 <= row < len(self._paths):
            return self._paths[row]
        return None

    def is_renamed_at(self, row: int) -> bool:
        if 0 <= row < len(self._renamed):
            return self._renamed[row]
        return False

    def _request_thumbnail(self, row: int, path: Path) -> None:
        if not self._loading_enabled or path in self._pending or path in self._cache:
            return
        self._pending.add(path)
        task = _ThumbnailTask(
            self._generation,
            row,
            path,
            self.THUMB_SIZE,
            self._signals,
        )
        self._pool.start(task)

    def _on_thumbnail_loaded(
        self,
        generation: int,
        row: int,
        path: Path,
        image: QImage,
    ) -> None:
        if generation != self._generation:
            return
        self._pending.discard(path)
        if not (0 <= row < len(self._paths)) or self._paths[row] != path:
            return

        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            return

        self._cache[path] = pixmap
        self._cache.move_to_end(path)
        while len(self._cache) > self.CACHE_LIMIT:
            self._cache.popitem(last=False)

        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx, [_ROLE_PIXMAP])

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if not index.isValid():
            return None
        row = index.row()
        if not (0 <= row < len(self._paths)):
            return None

        path = self._paths[row]
        if role == _ROLE_PIXMAP:
            pix = self._cache.get(path)
            if pix is not None:
                self._cache.move_to_end(path)
                return pix
            self._request_thumbnail(row, path)
            return None
        if role == _ROLE_RENAMED:
            return self._renamed[row]
        if role == _ROLE_INDEX_TEXT:
            return str(row + 1)
        if role == _ROLE_ACTIVE:
            return row == self._active_row
        if role == Qt.ItemDataRole.DisplayRole:
            return path.name
        if role == Qt.ItemDataRole.ToolTipRole:
            suffix = " (Renamed)" if self._renamed[row] else ""
            return f"{row + 1} / {len(self._paths)} — {path.name}{suffix}"
        return None

    def shutdown(self) -> None:
        self._generation += 1
        self._loading_enabled = False
        self._pool.clear()
        self._pool.waitForDone(2000)


class _ThumbnailDelegate(QStyledItemDelegate):
    """Paints a compact thumbnail card with selection highlight and renamed badge."""

    ITEM_SIZE = QSize(124, 96)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        return self.ITEM_SIZE

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = option.rect.adjusted(3, 3, -3, -3)
        selected = bool(index.data(_ROLE_ACTIVE))
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        # Card background & border
        bg_color = QColor("#1f2937") if selected else QColor("#181a1f")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg_color)
        painter.drawRoundedRect(rect, 5, 5)

        thumb_rect = QRect(rect.left() + 5, rect.top() + 4, rect.width() - 10, 68)
        pix = index.data(_ROLE_PIXMAP)
        if isinstance(pix, QPixmap) and not pix.isNull():
            scaled_size = pix.size().scaled(
                thumb_rect.size(), Qt.AspectRatioMode.KeepAspectRatio
            )
            tx = thumb_rect.left() + (thumb_rect.width() - scaled_size.width()) // 2
            ty = thumb_rect.top() + (thumb_rect.height() - scaled_size.height()) // 2
            painter.drawPixmap(QRect(tx, ty, scaled_size.width(), scaled_size.height()), pix)
        else:
            painter.setBrush(QColor("#111318"))
            painter.drawRoundedRect(thumb_rect, 3, 3)

        # Index pill (top-left)
        idx_text = str(index.data(_ROLE_INDEX_TEXT) or "")
        small_font = QFont(option.font)
        small_font.setPointSize(7)
        small_font.setBold(True)
        painter.setFont(small_font)
        idx_w = max(18, painter.fontMetrics().horizontalAdvance(idx_text) + 8)
        idx_rect = QRect(thumb_rect.left() + 2, thumb_rect.top() + 2, idx_w, 14)
        painter.setBrush(QColor(15, 18, 24, 190))
        painter.drawRoundedRect(idx_rect, 3, 3)
        painter.setPen(QColor("#e5e7eb"))
        painter.drawText(idx_rect, Qt.AlignmentFlag.AlignCenter, idx_text)

        # Green checkmark badge (top-right) when renamed
        if bool(index.data(_ROLE_RENAMED)):
            badge_rect = QRect(thumb_rect.right() - 15, thumb_rect.top() + 2, 14, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#16a34a"))
            painter.drawEllipse(badge_rect)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "✓")

        # Filename caption along bottom
        caption_font = QFont(option.font)
        caption_font.setPointSize(7)
        painter.setFont(caption_font)
        caption_rect = QRect(rect.left() + 4, thumb_rect.bottom() + 2, rect.width() - 8, 16)
        raw_name = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        elided = painter.fontMetrics().elidedText(
            raw_name, Qt.TextElideMode.ElideMiddle, caption_rect.width()
        )
        painter.setPen(QColor("#f3f4f6") if selected else QColor("#9ca3af"))
        painter.drawText(caption_rect, Qt.AlignmentFlag.AlignCenter, elided)

        # Selection / hover outline
        if selected:
            painter.setPen(QPen(QColor("#3b82f6"), 2.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, 5, 5)
        elif hovered:
            painter.setPen(QPen(QColor("#6b7280"), 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, 5, 5)

        painter.restore()


class _HorizontalListView(QListView):
    """QListView where mouse wheel scrolls horizontally through thumbnails."""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta != 0:
            hbar = self.horizontalScrollBar()
            step = max(40, _ThumbnailDelegate.ITEM_SIZE.width())
            hbar.setValue(hbar.value() - (step if delta > 0 else -step))
            event.accept()
            return
        super().wheelEvent(event)


class ThumbnailStripWidget(QWidget):
    """Collapsible horizontal filmstrip for scrubbing rapidly through a folder."""

    image_selected = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._syncing_selection = False
        self._current_index = -1

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._model = _ThumbnailModel(self)
        self._delegate = _ThumbnailDelegate(self)

        self._view = _HorizontalListView(self)
        self._view.setModel(self._model)
        self._view.setItemDelegate(self._delegate)
        self._view.setViewMode(QListView.ViewMode.IconMode)
        self._view.setFlow(QListView.Flow.LeftToRight)
        self._view.setWrapping(False)
        self._view.setUniformItemSizes(True)
        self._view.setMovement(QListView.Movement.Static)
        self._view.setResizeMode(QListView.ResizeMode.Adjust)
        self._view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._view.setDragEnabled(False)
        self._view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._view.setMouseTracking(True)
        self._view.setStyleSheet(
            "QListView { background: #111318; border: 1px solid #2b313c; border-radius: 5px; }"
        )
        self._view.clicked.connect(self._on_item_clicked)
        self._view.selectionModel().currentChanged.connect(self._on_current_changed)
        layout.addWidget(self._view)

        self.setFixedHeight(118)

    @property
    def view(self) -> QListView:
        return self._view

    @property
    def model(self) -> _ThumbnailModel:
        return self._model

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._model.set_loading_enabled(True)
        if 0 <= self._current_index < self._model.rowCount():
            self._sync_view_to_index(
                self._current_index,
                scroll_hint=QAbstractItemView.ScrollHint.PositionAtCenter,
            )
        self._view.viewport().update()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._model.set_loading_enabled(False)
        super().hideEvent(event)

    def _sync_view_to_index(
        self,
        index: int,
        *,
        scroll_hint: QAbstractItemView.ScrollHint | None = None,
    ) -> None:
        if not (0 <= index < self._model.rowCount()):
            return
        self._syncing_selection = True
        try:
            self._model.set_active_row(index)
            idx = self._model.index(index, 0)
            self._view.selectionModel().setCurrentIndex(
                idx,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Current,
            )
            if scroll_hint is not None and self.isVisible():
                self._view.scrollTo(idx, scroll_hint)
        finally:
            self._syncing_selection = False

    def set_images(self, paths: list[Path], current_index: int = -1) -> None:
        self._syncing_selection = True
        try:
            self._model.set_loading_enabled(self.isVisible())
            self._model.set_images(paths)
            self._current_index = current_index
        finally:
            self._syncing_selection = False

        if 0 <= current_index < len(paths):
            self._sync_view_to_index(
                current_index,
                scroll_hint=QAbstractItemView.ScrollHint.PositionAtCenter,
            )

    def set_current_index(self, index: int) -> None:
        if not (0 <= index < self._model.rowCount()):
            self._current_index = -1
            self._model.set_active_row(-1)
            return
        changed = index != self._current_index
        self._current_index = index
        # Do not scroll if this index is already active (e.g. callback from clicking the strip)
        self._sync_view_to_index(
            index,
            scroll_hint=(
                QAbstractItemView.ScrollHint.EnsureVisible if changed else None
            ),
        )

    def update_item_path(self, index: int, new_path: Path) -> None:
        self._model.update_item_path(index, new_path)

    def _select_row_from_user(self, row: int) -> None:
        if not (0 <= row < self._model.rowCount()):
            return
        if row != self._current_index:
            self._current_index = row
            self._model.set_active_row(row)
            self.image_selected.emit(row)

    def _on_item_clicked(self, index: QModelIndex) -> None:
        if self._syncing_selection or not index.isValid():
            return
        self._select_row_from_user(index.row())

    def _on_current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if self._syncing_selection or not current.isValid():
            return
        self._select_row_from_user(current.row())

    def shutdown(self) -> None:
        self._model.shutdown()
