"""Colour-coded SMART attribute and error-log tables."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from diskpulse.core.glossary import glossary_for
from diskpulse.core.models import Severity, SmartReport
from diskpulse.core.trends import format_delta
from diskpulse.core.vendors import decode_attribute


class SmartTable(QTableWidget):
    def __init__(self):
        super().__init__(0, 8)
        self.dark = True
        self._report: SmartReport | None = None
        self._deltas: dict[int, dict] = {}
        self._vendor = "generic"
        self.setHorizontalHeaderLabels(
            ["ID", "Attribute", "Value", "Worst", "Threshold", "Raw", "Status", "Trend"]
        )
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (0, 2, 3, 4, 5, 6, 7):
            self.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

    def set_report(self, report: SmartReport | None,
                   deltas: dict[int, dict] | None = None,
                   vendor: str = "generic") -> None:
        self._report = report
        self._deltas = deltas or {}
        self._vendor = vendor or "generic"
        self.setRowCount(0)
        if not report:
            return
        self.setRowCount(len(report.attributes))
        for row, attr in enumerate(report.attributes):
            delta_info = self._deltas.get(attr.id)
            trend = "—"
            if delta_info:
                trend = format_delta(int(delta_info.get("delta", 0)), delta_info.get("days"))
            values = [
                attr.id, attr.name, attr.value, attr.worst, attr.threshold,
                attr.raw, attr.severity.value, trend,
            ]
            glossary = glossary_for(attr.id)
            decoded = decode_attribute(self._vendor, attr.id, attr.raw_int, attr.raw)
            tooltip = (
                f"{glossary['name']} ({glossary.get('class', 'informational')}): {glossary['meaning']}\n"
                f"Why: {glossary['why']}\n"
                f"Bad value: {glossary['bad_value']}\n"
                f"Decoded: {decoded.get('interpretation', '')}"
            )
            if delta_info:
                tooltip += f"\nTrend: {trend}"
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(tooltip)
                if column in (0, 2, 3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif column in (6, 7):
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
        self.set_report(self._report, self._deltas, self._vendor)
