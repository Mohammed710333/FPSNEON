"""NeonFPS entry point: single-instance mutex, F10 global hotkey, and system tray."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Dict, Optional

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from config import load_config, save_config
from fps_tracker import MetricsTracker
from overlay import OverlayWidget, create_neon_icon

MUTEX_NAME = r"Local\NeonFPS_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
VK_F10 = 0x79
HOTKEY_ID_TOGGLE = 0x4E46


class SingleInstanceGuard:
    """Prevents launching duplicate overlay processes on Windows."""

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.CreateMutexW.restype = wintypes.HANDLE
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL

        self._handle: Optional[int] = self._kernel32.CreateMutexW(None, False, name)
        self.already_running = ctypes.get_last_error() == ERROR_ALREADY_EXISTS

    def release(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    """Receives Windows WM_HOTKEY notifications for F10 with zero polling overhead."""

    def __init__(self, on_trigger) -> None:
        super().__init__()
        self._on_trigger = on_trigger
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self._registered = False

    def register(self) -> bool:
        if not self._registered:
            self._registered = bool(
                self._user32.RegisterHotKey(None, HOTKEY_ID_TOGGLE, MOD_NOREPEAT, VK_F10)
            )
        return self._registered

    def unregister(self) -> None:
        if self._registered:
            self._user32.UnregisterHotKey(None, HOTKEY_ID_TOGGLE)
            self._registered = False

    def nativeEventFilter(self, eventType, message):
        if bytes(eventType) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID_TOGGLE:
                    self._on_trigger()
                    return True, 0
            except (TypeError, ValueError):
                pass
        return False, 0


class NeonFPSApp(QObject):
    """Coordinates overlay, telemetry tracker, tray controls, hotkey, and config."""

    hotkey_pressed = Signal()

    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self._app = app
        self._config = load_config()

        self._tracker = MetricsTracker()
        self._tracker.set_extra_metrics_enabled(self._config.show_extra_metrics)
        self._tracker.start()

        self._overlay = OverlayWidget(self._config)
        self._overlay.position_changed.connect(self._on_overlay_dragged)

        self._corner_actions: Dict[str, QAction] = {}
        self._build_tray()

        self.hotkey_pressed.connect(self.toggle_visibility)
        self._hotkey_filter = GlobalHotkeyFilter(self.hotkey_pressed.emit)
        self._app.installNativeEventFilter(self._hotkey_filter)
        self._hotkey_filter.register()

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(500)
        self._ui_timer.timeout.connect(self._refresh_ui)

        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            primary.availableGeometryChanged.connect(lambda _: self._overlay.apply_position())

        if self._config.visible:
            self._overlay.show()
            self._ui_timer.start()
        else:
            self._overlay.hide()

        self._app.aboutToQuit.connect(self._cleanup)

    def _build_tray(self) -> None:
        icon = create_neon_icon(64)
        self._app.setWindowIcon(icon)

        self._tray = QSystemTrayIcon(icon, self)
        mode_tag = "ETW Live" if self._tracker.etw_active else "DWM Fallback - Run as Admin"
        self._tray.setToolTip(f"NeonFPS ({mode_tag}) - Press F10 to Toggle")

        menu = QMenu()

        status_action = QAction(f"Engine: {mode_tag}", menu)
        status_action.setEnabled(False)
        menu.addAction(status_action)
        menu.addSeparator()

        self._act_visible = QAction("Show Overlay (F10)", menu)
        self._act_visible.setCheckable(True)
        self._act_visible.setChecked(self._config.visible)
        self._act_visible.triggered.connect(self._set_visibility)
        menu.addAction(self._act_visible)

        corner_menu = menu.addMenu("Switch Corner")
        corner_group = QActionGroup(corner_menu)
        corner_group.setExclusive(True)

        corner_labels = [
            ("top-left", "Top-Left"),
            ("top-right", "Top-Right"),
            ("bottom-left", "Bottom-Left"),
            ("bottom-right", "Bottom-Right"),
        ]
        for key, label in corner_labels:
            action = QAction(label, corner_menu)
            action.setCheckable(True)
            action.setChecked(self._config.corner == key)
            action.triggered.connect(lambda checked=False, c=key: self._select_corner(c))
            corner_group.addAction(action)
            corner_menu.addAction(action)
            self._corner_actions[key] = action

        self._act_extra = QAction("Show Extra Metrics (CPU / RAM / GPU)", menu)
        self._act_extra.setCheckable(True)
        self._act_extra.setChecked(self._config.show_extra_metrics)
        self._act_extra.triggered.connect(self._toggle_extra_metrics)
        menu.addAction(self._act_extra)

        self._act_click_through = QAction("Click-Through Mode (Uncheck to Drag)", menu)
        self._act_click_through.setCheckable(True)
        self._act_click_through.setChecked(self._config.click_through)
        self._act_click_through.triggered.connect(self._toggle_click_through)
        menu.addAction(self._act_click_through)

        menu.addSeparator()

        act_exit = QAction("Exit", menu)
        act_exit.triggered.connect(self._app.quit)
        menu.addAction(act_exit)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.toggle_visibility()

    def toggle_visibility(self) -> None:
        self._set_visibility(not self._config.visible)

    def _set_visibility(self, visible: bool) -> None:
        self._config.visible = bool(visible)
        self._act_visible.setChecked(self._config.visible)

        if self._config.visible:
            self._overlay.apply_position()
            self._overlay.show()
            self._refresh_ui()
            self._ui_timer.start()
        else:
            self._ui_timer.stop()
            self._overlay.hide()

        save_config(self._config)

    def _select_corner(self, corner: str) -> None:
        self._overlay.set_corner(corner)
        save_config(self._config)

    def _toggle_extra_metrics(self, enabled: bool) -> None:
        self._tracker.set_extra_metrics_enabled(bool(enabled))
        self._overlay.set_extra_metrics_visible(bool(enabled))
        save_config(self._config)

    def _toggle_click_through(self, enabled: bool) -> None:
        self._overlay.set_click_through(bool(enabled))
        save_config(self._config)

    def _on_overlay_dragged(self, x: int, y: int) -> None:
        self._config.custom_x = x
        self._config.custom_y = y
        save_config(self._config)

    def _refresh_ui(self) -> None:
        if self._overlay.isVisible():
            self._overlay.update_metrics(self._tracker.get_snapshot())

    def _cleanup(self) -> None:
        self._ui_timer.stop()
        self._hotkey_filter.unregister()
        self._app.removeNativeEventFilter(self._hotkey_filter)
        self._tracker.stop()
        self._tray.hide()
        save_config(self._config)


def main() -> int:
    guard = SingleInstanceGuard()
    if guard.already_running:
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("NeonFPS")
    app.setQuitOnLastWindowClosed(False)

    controller = NeonFPSApp(app)
    try:
        return app.exec()
    finally:
        del controller
        guard.release()


if __name__ == "__main__":
    sys.exit(main())
