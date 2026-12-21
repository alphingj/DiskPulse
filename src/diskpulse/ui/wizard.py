"""First-run guided wizard for DiskPulse Pro."""
from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)


class FirstRunWizard(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Welcome to DiskPulse Pro")
        self.setMinimumSize(560, 360)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._page(
            "Welcome",
            "DiskPulse Pro inspects storage health, runs safe file-based benchmarks, "
            "and exports PDF, JSON, CSV and HTML reports.",
        ))
        self.stack.addWidget(self._page(
            "Safety first",
            "Write benchmarks only run on mounted data partitions. System partitions, "
            "whole disks, swap and read-only filesystems are blocked. Keep backups before testing.",
        ))
        self.stack.addWidget(self._page(
            "Ready",
            "Select a disk in the sidebar, review its SMART health, then run a benchmark "
            "or generate a report. Use Beginner Mode for plain-language verdicts.",
        ))
        self.back_button = QPushButton("Back")
        self.back_button.clicked.connect(self._back)
        self.next_button = QPushButton("Next")
        self.next_button.setObjectName("primaryButton")
        self.next_button.clicked.connect(self._next)
        self.skip_button = QPushButton("Skip")
        self.skip_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(self.skip_button)
        buttons.addStretch(1)
        buttons.addWidget(self.back_button)
        buttons.addWidget(self.next_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.stack, 1)
        layout.addLayout(buttons)
        self._update_buttons()

    @staticmethod
    def _page(title: str, body: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel(title)
        heading.setObjectName("heroTitle")
        text = QLabel(body)
        text.setObjectName("heroVerdict")
        text.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(text)
        layout.addStretch(1)
        return page

    def _update_buttons(self) -> None:
        index = self.stack.currentIndex()
        self.back_button.setEnabled(index > 0)
        self.next_button.setText("Finish" if index == self.stack.count() - 1 else "Next")

    def _back(self) -> None:
        self.stack.setCurrentIndex(max(0, self.stack.currentIndex() - 1))
        self._update_buttons()

    def _next(self) -> None:
        if self.stack.currentIndex() >= self.stack.count() - 1:
            self.accept()
            return
        self.stack.setCurrentIndex(self.stack.currentIndex() + 1)
        self._update_buttons()
