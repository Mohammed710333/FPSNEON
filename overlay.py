"""Frameless glassmorphism overlay widget and programmatic neon tray icon."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QShowEvent,
)
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from config import AppConfig
from fps_tracker import MetricsSnapshot

# Win32 extended window style constants
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

# FPS tier colors
COLOR_GREEN = "#34D399"
COLOR_AMBER = "#FBBF24"
COLOR_RED = "#F87171"
COLOR_TEXT_PRIMARY = "#F1F5F9"
COLOR_TEXT_MUTED = "#94A3B8"
COLOR_DRAG_ACCENT = "#38BDF8"


def _fps_color_hex(fps: float) -> str:
    if fps >= 60.0:
        return COLOR_GREEN
    if fps >= 30.0:
        return COLOR_AMBER
    return COLOR_RED


def _configure_user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8

    get_long = user32.GetWindowLongPtrW if is_64bit else user32.GetWindowLongW
    set_long = user32.SetWindowLongPtrW if is_64bit else user32.SetWindowLongW
    long_ptr = ctypes.c_ssize_t

    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_long.restype = long_ptr

    set_long.argtypes = [wintypes.HWND, ctypes.c_int, long_ptr]
    set_long.restype = long_ptr

    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    return user32, get_long, set_long


_USER32, _GET_WINDOW_LONG, _SET_WINDOW_LONG = _configure_user32()


def create_neon_icon(size: int = 64) -> QIcon:
    """Render a crisp dark-glass neon badge icon for the Windows system tray."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    rect = QRectF(2.0, 2.0, size - 4.0, size - 4.0)
    radius = size * 0.24

    bg = QLinearGradient(0.0, 0.0, float(size), float(size))
    bg.setColorAt(0.0, QColor(15, 23, 42, 255))
    bg.setColorAt(1.0, QColor(9, 13, 24, 255))
    painter.setBrush(bg)

    border_grad = QLinearGradient(0.0, 0.0, float(size), float(size))
    border_grad.setColorAt(0.0, QColor(56, 189, 248, 255))
    border_grad.setColorAt(1.0, QColor(52, 211, 153, 255))
    painter.setPen(QPen(border_grad, max(2.0, size * 0.065)))
    painter.drawRoundedRect(rect, radius, radius)

    font = QFont("Segoe UI", max(8, int(size * 0.30)), QFont.Weight.ExtraBold)
    painter.setFont(font)
    painter.setPen(QColor(52, 211, 153))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "FPS")

    painter.end()
    return QIcon(pixmap)


class OverlayWidget(QWidget):
    """Frameless, always-on-top, click-through dark glassmorphism FPS overlay."""

    position_changed = Signal(int, int)

    def __init__(self, config: AppConfig) -> None:
        super().__init__(None)
        self._config = config
        self._click_through = config.click_through
        self._accent_color = QColor(COLOR_GREEN)
        self._dragging = False
        self._drag_offset = QPoint()

        self.setWindowTitle("NeonFPS")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._build_ui()
        self.set_extra_metrics_visible(config.show_extra_metrics)
        self.apply_position()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 14, 10)
        root.setSpacing(6)

        mono_family = "Cascadia Mono"
        ui_family = "Segoe UI"

        top_row = QHBoxLayout()
        top_row.setSpacing(14)

        fps_block = QHBoxLayout()
        fps_block.setSpacing(5)

        self._fps_value = QLabel("--")
        self._fps_value.setFont(QFont(mono_family, 22, QFont.Weight.Bold))
        self._fps_value.setStyleSheet(f"color: {COLOR_GREEN}; background: transparent;")

        self._fps_unit = QLabel("FPS")
        self._fps_unit.setFont(QFont(ui_family, 8, QFont.Weight.Bold))
        self._fps_unit.setStyleSheet(f"color: {COLOR_TEXT_MUTED}; background: transparent;")
        self._fps_unit.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft)

        fps_block.addWidget(self._fps_value)
        fps_block.addWidget(self._fps_unit)
        top_row.addLayout(fps_block)

        low_block = QVBoxLayout()
        low_block.setSpacing(0)
        low_block.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)

        low_title = QLabel("1% LOW")
        low_title.setFont(QFont(ui_family, 7, QFont.Weight.DemiBold))
        low_title.setStyleSheet(f"color: {COLOR_TEXT_MUTED}; background: transparent;")
        low_title.setAlignment(Qt.AlignmentFlag.AlignRight)

        self._low_value = QLabel("--")
        self._low_value.setFont(QFont(mono_family, 11, QFont.Weight.DemiBold))
        self._low_value.setStyleSheet(f"color: {COLOR_TEXT_PRIMARY}; background: transparent;")
        self._low_value.setAlignment(Qt.AlignmentFlag.AlignRight)

        low_block.addWidget(low_title)
        low_block.addWidget(self._low_value)
        top_row.addLayout(low_block)

        self._drag_badge = QLabel("MOVE")
        self._drag_badge.setFont(QFont(ui_family, 7, QFont.Weight.Bold))
        self._drag_badge.setStyleSheet(
            f"color: {COLOR_DRAG_ACCENT};"
            "background-color: rgba(56, 189, 248, 36);"
            "border: 1px solid rgba(56, 189, 248, 120);"
            "border-radius: 4px;"
            "padding: 1px 4px;"
        )
        self._drag_badge.setVisible(not self._click_through)
        top_row.addWidget(self._drag_badge, alignment=Qt.AlignmentFlag.AlignTop)

        root.addLayout(top_row)

        self._divider = QFrame()
        self._divider.setFixedHeight(1)
        self._divider.setStyleSheet("background-color: rgba(255, 255, 255, 26); border: none;")
        root.addWidget(self._divider)

        self._extra_container = QWidget()
        self._extra_container.setStyleSheet("background: transparent;")
        extra_row = QHBoxLayout(self._extra_container)
        extra_row.setContentsMargins(0, 0, 0, 0)
        extra_row.setSpacing(12)

        self._cpu_label = self._make_metric_label(mono_family, "CPU --%")
        self._ram_label = self._make_metric_label(mono_family, "RAM --%")
        self._gpu_label = self._make_metric_label(mono_family, "GPU --%")
        self._gpu_label.setVisible(False)

        extra_row.addWidget(self._cpu_label)
        extra_row.addWidget(self._ram_label)
        extra_row.addWidget(self._gpu_label)
        extra_row.addStretch(1)

        root.addWidget(self._extra_container)

    @staticmethod
    def _make_metric_label(font_family: str, initial_text: str) -> QLabel:
        lbl = QLabel(initial_text)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setFont(QFont(font_family, 9, QFont.Weight.Medium))
        lbl.setStyleSheet(f"color: {COLOR_TEXT_PRIMARY}; background: transparent;")
        return lbl

    def update_metrics(self, snap: MetricsSnapshot) -> None:
        fps_int = int(round(snap.fps))
        low_int = int(round(snap.one_percent_low))

        fps_hex = _fps_color_hex(snap.fps)
        low_hex = _fps_color_hex(snap.one_percent_low)

        self._fps_value.setText(f"{fps_int:>3d}")
        self._fps_value.setStyleSheet(f"color: {fps_hex}; background: transparent;")

        self._low_value.setText(f"{low_int:>3d}")
        self._low_value.setStyleSheet(f"color: {low_hex}; background: transparent;")

        if self._accent_color.name().lower() != fps_hex.lower():
            self._accent_color = QColor(fps_hex)
            self.update()

        if self._extra_container.isVisible():
            self._cpu_label.setText(
                f"<span style='color:{COLOR_TEXT_MUTED};'>CPU</span> {int(round(snap.cpu_percent)):>2d}%"
            )
            self._ram_label.setText(
                f"<span style='color:{COLOR_TEXT_MUTED};'>RAM</span> {int(round(snap.ram_percent)):>2d}%"
            )

            has_gpu = snap.gpu_percent is not None
            if self._gpu_label.isVisible() != has_gpu:
                self._gpu_label.setVisible(has_gpu)
                self._relayout_and_anchor()

            if has_gpu and snap.gpu_percent is not None:
                self._gpu_label.setText(
                    f"<span style='color:{COLOR_TEXT_MUTED};'>GPU</span> {int(round(snap.gpu_percent)):>2d}%"
                )

    def set_extra_metrics_visible(self, visible: bool) -> None:
        self._config.show_extra_metrics = visible
        self._divider.setVisible(visible)
        self._extra_container.setVisible(visible)
        self._relayout_and_anchor()

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = enabled
        self._config.click_through = enabled
        self._drag_badge.setVisible(not enabled)
        self.setCursor(Qt.CursorShape.ArrowCursor if enabled else Qt.CursorShape.OpenHandCursor)
        self._relayout_and_anchor()
        self._apply_win32_styles()
        self.update()

    def set_corner(self, corner: str) -> None:
        self._config.corner = corner
        self._config.custom_x = None
        self._config.custom_y = None
        self.apply_position()

    def apply_position(self) -> None:
        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        bounds = screen.availableGeometry()

        if self._config.custom_x is not None and self._config.custom_y is not None:
            target = self._clamp_to_virtual_desktop(
                QPoint(self._config.custom_x, self._config.custom_y)
            )
            self.move(target)
            return

        margin = self._config.margin
        w, h = self.width(), self.height()
        corner = self._config.corner

        if corner == "top-right":
            x = bounds.right() - w - margin + 1
            y = bounds.top() + margin
        elif corner == "bottom-left":
            x = bounds.left() + margin
            y = bounds.bottom() - h - margin + 1
        elif corner == "bottom-right":
            x = bounds.right() - w - margin + 1
            y = bounds.bottom() - h - margin + 1
        else:
            x = bounds.left() + margin
            y = bounds.top() + margin

        self.move(x, y)

    def _relayout_and_anchor(self) -> None:
        self.adjustSize()
        if self._config.custom_x is None or self._config.custom_y is None:
            self.apply_position()

    def _clamp_to_virtual_desktop(self, pt: QPoint) -> QPoint:
        virtual = QRect()
        for scr in QGuiApplication.screens():
            virtual = virtual.united(scr.availableGeometry())
        if virtual.isNull():
            return pt
        max_x = max(virtual.left(), virtual.right() - self.width() + 1)
        max_y = max(virtual.top(), virtual.bottom() - self.height() + 1)
        return QPoint(
            max(virtual.left(), min(pt.x(), max_x)),
            max(virtual.top(), min(pt.y(), max_y)),
        )

    def _apply_win32_styles(self) -> None:
        hwnd = int(self.winId())
        if not hwnd:
            return
        ex_style = _GET_WINDOW_LONG(hwnd, GWL_EXSTYLE)
        ex_style |= WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if self._click_through:
            ex_style |= WS_EX_TRANSPARENT
        else:
            ex_style &= ~WS_EX_TRANSPARENT

        _SET_WINDOW_LONG(hwnd, GWL_EXSTYLE, ex_style)
        _USER32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._apply_win32_styles()
        self.apply_position()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._click_through and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and not self._click_through:
            target = event.globalPosition().toPoint() - self._drag_offset
            self.move(self._clamp_to_virtual_desktop(target))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            pos = self.pos()
            self._config.custom_x = pos.x()
            self._config.custom_y = pos.y()
            self.position_changed.emit(pos.x(), pos.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = 14.0

        card_path = QPainterPath()
        card_path.addRoundedRect(rect, radius, radius)

        bg_grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        bg_grad.setColorAt(0.0, QColor(18, 24, 38, 212))
        bg_grad.setColorAt(1.0, QColor(10, 13, 22, 232))
        painter.fillPath(card_path, bg_grad)

        painter.save()
        painter.setClipPath(card_path)
        sheen_rect = QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.42)
        sheen_grad = QLinearGradient(sheen_rect.topLeft(), sheen_rect.bottomLeft())
        sheen_grad.setColorAt(0.0, QColor(255, 255, 255, 22))
        sheen_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(sheen_rect, sheen_grad)

        bar_rect = QRectF(rect.left() + 5.0, rect.top() + 11.0, 3.0, rect.height() - 22.0)
        accent = QColor(self._accent_color)
        accent.setAlpha(235)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(bar_rect, 1.5, 1.5)
        painter.restore()

        border_color = (
            QColor(56, 189, 248, 195)
            if not self._click_through
            else QColor(255, 255, 255, 42)
        )
        painter.setPen(QPen(border_color, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(card_path)
        painter.end()
