"""Colour-coded SMART attribute and error-log tables."""
from __future__ import annotations

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from diskpulse.core.models import Severity, SmartReport


class SmartTable(QTableWidget):
    def __init__(self):
        super().__init__(0, 7)
        self.setHorizontalHeaderLabels(["ID", "Attribute", "Value", "Worst", "Threshold", "Raw", "Status"])
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)

    def set_report(self, report: SmartReport | None) -> None:
        self.setRowCount(0)
        if not report:
            return
        self.setRowCount(len(report.attributes))
        for row, attr in enumerate(report.attributes):
            values = [attr.id, attr.name, attr.value, attr.worst, attr.threshold, attr.raw, attr.severity.value]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if attr.severity == Severity.WARNING:
                    item.setBackground(QColor("#6b511d"))
                    item.setForeground(QColor("#ffffff"))
                elif attr.severity == Severity.CRITICAL:
                    item.setBackground(QColor("#702f35"))
                    item.setForeground(QColor("#ffffff"))
                self.setItem(row, column, item)
        self.resizeRowsToContents()
