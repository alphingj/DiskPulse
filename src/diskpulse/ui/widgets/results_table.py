"""Unified benchmark result table."""
from __future__ import annotations

from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from diskpulse.core.models import BenchmarkResult


class ResultsTable(QTableWidget):
    def __init__(self):
        super().__init__(0, 9)
        self.setHorizontalHeaderLabels(["Workload", "Block", "MB/s", "MiB/s", "Mbit/s", "IOPS", "Avg lat ms", "p99 lat ms", "Engine"])
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

    def set_results(self, results: list[BenchmarkResult]) -> None:
        self.setRowCount(len(results))
        for row, result in enumerate(results):
            values = [result.phase.name, result.phase.bs, f"{result.mb_s:.2f}", f"{result.mib_s:.2f}",
                      f"{result.mbit_s:.1f}", f"{result.iops:.1f}", f"{result.avg_latency_ms:.3f}",
                      f"{result.p99_latency_ms:.3f}", result.engine]
            for column, value in enumerate(values):
                self.setItem(row, column, QTableWidgetItem(str(value)))
