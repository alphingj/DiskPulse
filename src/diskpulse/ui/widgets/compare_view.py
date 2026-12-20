"""Side-by-side workload deltas and SMART score comparison."""
from __future__ import annotations

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)


class CompareView(QWidget):
    def __init__(self):
        super().__init__()
        self.dark = True
        self.summary = QLabel("Select two saved runs to compare matching workloads.")
        self.summary.setObjectName("cardSubtitle")
        self.summary.setWordWrap(True)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Workload", "Run A MB/s", "Run B MB/s", "Δ throughput", "Block size"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.chart = pg.PlotWidget(title="Saved run throughput comparison")
        self.chart.setLabel("left", "MB/s")
        self.chart.showGrid(y=True, alpha=0.15)
        self.chart.setMenuEnabled(False)
        self.chart.setMouseEnabled(False, False)
        self.chart.hideButtons()
        self.chart.setMinimumHeight(220)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(self.summary)
        layout.addWidget(self.table)
        layout.addWidget(self.chart, 1)
        self.set_dark(True)

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        color = "#e8f0f7" if dark else "#14202b"
        muted = "#8ea3b7" if dark else "#5f7387"
        self.chart.setBackground("#111821" if dark else "#ffffff")
        self.chart.setTitle("Saved run throughput comparison", color=color)
        for axis_name in ("left", "bottom"):
            axis = self.chart.getAxis(axis_name)
            axis.setTextPen(color)
            axis.setPen(pg.mkPen(muted))

    def set_comparison(self, comparison: dict) -> None:
        metrics = comparison["metrics"]
        self.summary.setText(
            f"Health score: {comparison['left_score'] or 'N/A'} → {comparison['right_score'] or 'N/A'} · "
            f"{len(metrics)} matching workloads"
        )
        self.table.setRowCount(len(metrics))
        names, left, right = [], [], []
        for row, metric in enumerate(metrics):
            a, b = metric["left"], metric["right"]
            delta = metric["bw_delta_percent"]
            values = [
                metric["name"], f"{a['mb_s']:.2f}", f"{b['mb_s']:.2f}",
                "N/A" if delta is None else f"{delta:+.1f}%", a["phase"]["bs"],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column in (1, 2, 3):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif column == 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
            names.append(metric["name"])
            left.append(a["mb_s"])
            right.append(b["mb_s"])
        self.table.resizeRowsToContents()
        self.chart.clear()
        if metrics:
            ticks = [list(enumerate(names))]
            self.chart.getAxis("bottom").setTicks(ticks)
            x = list(range(len(metrics)))
            self.chart.addItem(pg.BarGraphItem(
                x=[value - 0.2 for value in x], height=left, width=0.38,
                brush="#2dd4bf" if self.dark else "#0f8f7a",
            ))
            self.chart.addItem(pg.BarGraphItem(
                x=[value + 0.2 for value in x], height=right, width=0.38,
                brush="#f5b942" if self.dark else "#b7791f",
            ))
