"""Optional system tray icon for DiskPulse Pro."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon


class TrayIcon(QSystemTrayIcon):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        icon = QIcon.fromTheme("diskpulse-pro")
        icon_file = Path(__file__).resolve().parent / "icon.svg"
        if icon.isNull() and icon_file.exists():
            icon = QIcon(str(icon_file))
        self.setIcon(icon)
        self.setToolTip("DiskPulse Pro")
        menu = QMenu(window)
        show_action = QAction("Show DiskPulse Pro", window)
        show_action.triggered.connect(self._show_window)
        quit_action = QAction("Quit", window)
        quit_action.triggered.connect(window.close)
        menu.addAction(show_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.setContextMenu(menu)
        self.activated.connect(self._activated)

    def _show_window(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_window()
