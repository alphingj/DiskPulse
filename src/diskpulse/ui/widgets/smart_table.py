"""Colour-coded SMART attribute and error-log tables."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from diskpulse.core.models import Severity, SmartReport


class SmartTable(QTableWidget):
    def __init__(self):
        super().__init__(0, 7)
        self.dark = True
        self._report: SmartReport | None = None
        self.setHorizontalHeaderLabels(["ID", "Attribute", "Value", "Worst", "Threshold", "Raw", "Status"])
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (0, 2, 3, 4, 5, 6):
            self.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

    def set_report(self, report: SmartReport | None) -> None:
        self._report = report
        self.setRowCount(0)
        if not report:
            return
        self.setRowCount(len(report.attributes))
        for row, attr in enumerate(report.attributes):
            values = [attr.id, attr.name, attr.value, attr.worst, attr.threshold, attr.raw, attr.severity.value]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column in (0, 2, 3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif column == 6:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if attr.severity == Severity.WARNING:
                    item.setBackground(QColor("#4a3a16" if self.dark else "#fff3cd"))
                    item.setForeground(QColor("#ffe8b0" if self.dark else "#5c4300"))
                elif attr.severity == Severity.CRITICAL:
                    item.setBackground(QColor("#4d2026" if self.dark else "#f8d7da"))
                    item.setForeground(QColor("#ffd6d6" if self.dark else "#6b1a22"))
                self.setItem(row, column, item)
        self.resizeRowsToContents()

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        self.set_report(self._report)
