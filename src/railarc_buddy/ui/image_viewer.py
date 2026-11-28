# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Interactive image viewer with hover magnification loupe and full-pane hover zoom."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QImageReader,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget


class HoverZoomImageViewer(QWidget):
    """Displays a full-frame photo and magnifies the area under the cursor.

    Zoom modes:
        - "loupe": circular magnifying glass centered at cursor over the full image.
        - "full": zooms the entire viewport around the hovered image coordinate.
        - "off": standard fitted image preview without hover zoom.
    """

    zoom_changed = Signal(float)
    folder_dropped = Signal(Path)

    MIN_ZOOM = 1.5
    MIN_FULL_ZOOM = 1.0
    MAX_ZOOM = 12.0
    DEFAULT_ZOOM = 3.5
    DEFAULT_FULL_ZOOM = 1.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(420, 320)

        self._pixmap: QPixmap | None = None
        self._scaled_cache: QPixmap | None = None
        self._scaled_cache_size = (0, 0)
        self._image_rect = QRectF()
        self._image_dimensions: tuple[int, int] = (0, 0)
        self._placeholder_text = (
            "Open a folder of railroad photos (Ctrl+O)\n"
            "or drag and drop a folder here"
        )

        self._zoom_mode = "loupe"
        self._mode_zoom_factors: dict[str, float] = {
            "loupe": self.DEFAULT_ZOOM,
            "full": self.DEFAULT_FULL_ZOOM,
        }
        self._zoom_factor = self.DEFAULT_ZOOM
        self._loupe_diameter = 270
        self._hovering = False
        self._cursor_pos = QPointF()
        self._frozen = False
        self._frozen_pos = QPointF()

    @property
    def zoom_mode(self) -> str:
        return self._zoom_mode

    @property
    def zoom_factor(self) -> float:
        return self._zoom_factor

    @property
    def image_dimensions(self) -> tuple[int, int]:
        return self._image_dimensions

    def _min_zoom_for_mode(self, mode: str) -> float:
        return self.MIN_FULL_ZOOM if mode == "full" else self.MIN_ZOOM

    def _default_zoom_for_mode(self, mode: str) -> float:
        return self.DEFAULT_FULL_ZOOM if mode == "full" else self.DEFAULT_ZOOM

    def set_zoom_mode(self, mode: str) -> None:
        if mode not in {"loupe", "full", "off"}:
            return
        if self._zoom_mode in self._mode_zoom_factors:
            self._mode_zoom_factors[self._zoom_mode] = self._zoom_factor
        self._zoom_mode = mode
        self._frozen = False
        if mode in self._mode_zoom_factors:
            new_zoom = self._mode_zoom_factors[mode]
            if new_zoom != self._zoom_factor:
                self._zoom_factor = new_zoom
                self.zoom_changed.emit(self._zoom_factor)
        self.update()

    def set_zoom_factor(self, factor: float) -> None:
        min_zoom = self._min_zoom_for_mode(self._zoom_mode)
        clamped = max(min_zoom, min(self.MAX_ZOOM, round(factor, 2)))
        if clamped != self._zoom_factor:
            self._zoom_factor = clamped
            if self._zoom_mode in self._mode_zoom_factors:
                self._mode_zoom_factors[self._zoom_mode] = clamped
            self.zoom_changed.emit(self._zoom_factor)
            self.update()

    def set_loupe_diameter(self, diameter: int) -> None:
        self._loupe_diameter = max(140, min(480, diameter))
        self.update()

    def clear(self, message: str | None = None) -> None:
        self._pixmap = None
        self._scaled_cache = None
        self._image_rect = QRectF()
        self._image_dimensions = (0, 0)
        self._frozen = False
        if message is not None:
            self._placeholder_text = message
        self.update()

    def load_image(self, image_path: Path) -> bool:
        """Load a JPEG respecting EXIF orientation."""
        reader = QImageReader(str(image_path))
        reader.setAutoTransform(True)
        qimage: QImage = reader.read()
        if qimage.isNull():
            self.clear(f"Unable to load image:\n{image_path.name}")
            return False

        self._pixmap = QPixmap.fromImage(qimage)
        self._scaled_cache = None
        self._image_dimensions = (self._pixmap.width(), self._pixmap.height())
        self._frozen = False
        self.update()
        return True

    def _compute_image_rect(self) -> QRectF:
        if self._pixmap is None or self._pixmap.isNull():
            return QRectF()

        margin = 10
        avail_w = max(1, self.width() - 2 * margin)
        avail_h = max(1, self.height() - 2 * margin)
        pw = self._pixmap.width()
        ph = self._pixmap.height()
        scale = min(avail_w / pw, avail_h / ph)
        draw_w = pw * scale
        draw_h = ph * scale
        x = (self.width() - draw_w) / 2.0
        y = (self.height() - draw_h) / 2.0
        return QRectF(x, y, draw_w, draw_h)

    def _get_fitted_pixmap(self, target_w: int, target_h: int) -> QPixmap:
        assert self._pixmap is not None
        size_key = (target_w, target_h)
        if self._scaled_cache is None or self._scaled_cache_size != size_key:
            self._scaled_cache = self._pixmap.scaled(
                target_w,
                target_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._scaled_cache_size = size_key
        return self._scaled_cache

    def _active_cursor(self) -> QPointF | None:
        if self._zoom_mode == "off":
            return None
        if self._frozen:
            return self._frozen_pos
        if self._hovering:
            return self._cursor_pos
        return None

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Dark neutral photo viewing canvas
        painter.fillRect(self.rect(), QColor("#181a1f"))

        if self._pixmap is None or self._pixmap.isNull():
            painter.setPen(QColor("#9aa3b2"))
            font = QFont(self.font())
            font.setPointSize(11)
            painter.setFont(font)
            painter.drawText(
                self.rect().adjusted(24, 24, -24, -24),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._placeholder_text,
            )
            return

        self._image_rect = self._compute_image_rect()
        active_pos = self._active_cursor()

        if (
            self._zoom_mode == "full"
            and self._zoom_factor > 1.0
            and active_pos is not None
            and self._image_rect.contains(active_pos)
        ):
            self._paint_full_zoom(painter, active_pos)
        else:
            fitted = self._get_fitted_pixmap(
                max(1, int(round(self._image_rect.width()))),
                max(1, int(round(self._image_rect.height()))),
            )
            painter.drawPixmap(self._image_rect.topLeft(), fitted)

            if (
                self._zoom_mode == "loupe"
                and active_pos is not None
                and self._image_rect.contains(active_pos)
            ):
                self._paint_loupe(painter, active_pos)

        self._paint_hint_badge(painter)

    def _widget_pos_to_image_pos(self, pos: QPointF) -> QPointF:
        assert self._pixmap is not None
        rel_x = (pos.x() - self._image_rect.left()) / max(1.0, self._image_rect.width())
        rel_y = (pos.y() - self._image_rect.top()) / max(1.0, self._image_rect.height())
        rel_x = max(0.0, min(1.0, rel_x))
        rel_y = max(0.0, min(1.0, rel_y))
        return QPointF(rel_x * self._pixmap.width(), rel_y * self._pixmap.height())

    def _paint_loupe(self, painter: QPainter, pos: QPointF) -> None:
        assert self._pixmap is not None
        img_pos = self._widget_pos_to_image_pos(pos)

        diameter = min(self._loupe_diameter, self.width() - 16, self.height() - 16)
        if diameter < 80:
            return
        radius = diameter / 2.0

        # Keep loupe inside widget edges so it's always fully readable
        cx = max(radius + 6, min(self.width() - radius - 6, pos.x()))
        cy = max(radius + 6, min(self.height() - radius - 6, pos.y()))
        loupe_rect = QRectF(cx - radius, cy - radius, diameter, diameter)

        # Compute source region in original full-resolution pixmap.
        # Effective display scale * zoom_factor determines magnified pixel density.
        fit_scale = self._image_rect.width() / max(1.0, float(self._pixmap.width()))
        magnified_scale = fit_scale * self._zoom_factor
        src_w = diameter / magnified_scale
        src_h = diameter / magnified_scale

        src_rect = QRectF(
            img_pos.x() - src_w / 2.0,
            img_pos.y() - src_h / 2.0,
            src_w,
            src_h,
        )

        # Shadow ring
        painter.save()
        shadow_path = QPainterPath()
        shadow_path.addEllipse(loupe_rect.adjusted(-3, -3, 3, 3))
        painter.fillPath(shadow_path, QColor(0, 0, 0, 120))

        # Clipped circular magnified region
        clip_path = QPainterPath()
        clip_path.addEllipse(loupe_rect)
        painter.setClipPath(clip_path)
        painter.fillRect(loupe_rect, QColor("#101216"))
        painter.drawPixmap(loupe_rect, self._pixmap, src_rect)

        # Subtle open-center crosshair so the mark underneath stays clear
        cross_pen = QPen(QColor(255, 255, 255, 110), 1.0)
        painter.setPen(cross_pen)
        gap = 10.0
        arm = 18.0
        painter.drawLine(QPointF(cx - arm, cy), QPointF(cx - gap, cy))
        painter.drawLine(QPointF(cx + gap, cy), QPointF(cx + arm, cy))
        painter.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy - gap))
        painter.drawLine(QPointF(cx, cy + gap), QPointF(cx, cy + arm))
        painter.restore()

        # Crisp border ring (amber when frozen, accent blue when live)
        border_color = QColor("#f59e0b") if self._frozen else QColor("#60a5fa")
        painter.setPen(QPen(border_color, 2.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(loupe_rect)

        # Small magnification label at bottom of loupe
        badge_text = f"{self._zoom_factor:.1f}x" + (" (LOCKED)" if self._frozen else "")
        badge_rect = QRectF(cx - 48, loupe_rect.bottom() - 24, 96, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(15, 18, 24, 195))
        painter.drawRoundedRect(badge_rect, 6, 6)
        painter.setPen(QColor("#f3f4f6"))
        small_font = QFont(self.font())
        small_font.setPointSize(8)
        small_font.setBold(True)
        painter.setFont(small_font)
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)

    def _paint_full_zoom(self, painter: QPainter, pos: QPointF) -> None:
        assert self._pixmap is not None
        img_pos = self._widget_pos_to_image_pos(pos)
        fit_scale = self._image_rect.width() / max(1.0, float(self._pixmap.width()))
        magnified_scale = fit_scale * self._zoom_factor

        target_rect = QRectF(self.rect())
        src_w = target_rect.width() / magnified_scale
        src_h = target_rect.height() / magnified_scale

        # Clamp source rect inside pixmap where possible
        src_x = img_pos.x() - src_w / 2.0
        src_y = img_pos.y() - src_h / 2.0
        if src_w <= self._pixmap.width():
            src_x = max(0.0, min(self._pixmap.width() - src_w, src_x))
        if src_h <= self._pixmap.height():
            src_y = max(0.0, min(self._pixmap.height() - src_h, src_y))

        src_rect = QRectF(src_x, src_y, src_w, src_h)
        painter.drawPixmap(target_rect, self._pixmap, src_rect)

    def _paint_hint_badge(self, painter: QPainter) -> None:
        if self._zoom_mode == "off":
            hint = "Hover zoom off"
        else:
            mode_label = "Loupe" if self._zoom_mode == "loupe" else "Full zoom"
            lock_state = "Locked (click to release)" if self._frozen else "Click to lock"
            hint = f"{mode_label} {self._zoom_factor:.1f}x  |  Wheel: zoom  |  {lock_state}"

        font = QFont(self.font())
        font.setPointSize(8)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text_w = metrics.horizontalAdvance(hint)
        pad_x = 10
        badge_h = 22
        badge_rect = QRect(
            10,
            self.height() - badge_h - 10,
            text_w + 2 * pad_x,
            badge_h,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(15, 18, 24, 180))
        painter.drawRoundedRect(badge_rect, 6, 6)
        painter.setPen(QColor("#d1d5db"))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, hint)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._hovering = True
        self._cursor_pos = event.position()
        if not self._frozen:
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovering = False
        if not self._frozen:
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._pixmap is not None
            and self._zoom_mode != "off"
            and self._image_rect.contains(event.position())
        ):
            self._frozen = not self._frozen
            if self._frozen:
                self._frozen_pos = event.position()
            self.update()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._frozen = False
            self.set_zoom_factor(self._default_zoom_for_mode(self._zoom_mode))
            self.update()
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self._pixmap is None or self._zoom_mode == "off":
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta != 0:
            step = 0.5 if delta > 0 else -0.5
            self.set_zoom_factor(self._zoom_factor + step)
            event.accept()
            return
        super().wheelEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                local = Path(url.toLocalFile())
                if local.is_dir() or local.suffix.lower() in {".jpg", ".jpeg"}:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            local = Path(url.toLocalFile())
            if local.is_dir():
                self.folder_dropped.emit(local)
                event.acceptProposedAction()
                return
            if local.is_file() and local.suffix.lower() in {".jpg", ".jpeg"}:
                self.folder_dropped.emit(local.parent)
                event.acceptProposedAction()
                return
        event.ignore()
