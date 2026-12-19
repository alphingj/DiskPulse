"""QSS theme loading."""
from pathlib import Path

from PyQt6.QtWidgets import QApplication


def apply_theme(application: QApplication, dark: bool = True) -> None:
    name = "dark.qss" if dark else "light.qss"
    path = Path(__file__).with_name(name)
    application.setStyleSheet(path.read_text(encoding="utf-8"))
