"""Side-by-side workload deltas and SMART score comparison."""
from __future__ import annotations

import pyqtgraph as pg
from PyQt6.QtWidgets import QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget


class CompareView(QWidget):
    def __init__(self):
        super().__init__()
        self.summary = QLabel("Select two saved runs to compare matching workloads.")
        self.summary.setWordWrap(True)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Workload", "Run A MB/s", "Run B MB/s", "Δ throughput", "Block size"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.chart = pg.PlotWidget(title="Saved run throughput comparison")
        self.chart.setLabel("left", "MB/s")
        self.chart.showGrid(y=True, alpha=0.2)
        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addWidget(self.table)
        layout.addWidget(self.chart, 1)

    def set_dark(self, dark: bool) -> None:
        color = "#dce5ed" if dark else "#17212b"
        self.chart.setBackground("#151b23" if dark else "#ffffff")
        self.chart.getAxis("left").setTextPen(color)
        self.chart.getAxis("bottom").setTextPen(color)
        self.chart.setTitle("Saved run throughput comparison", color=color)

    def set_comparison(self, comparison: dict) -> None:
        metrics = comparison["metrics"]
        self.summary.setText(f"Health score: {comparison['left_score'] or 'N/A'} → {comparison['right_score'] or 'N/A'} · {len(metrics)} matching workloads")
        self.table.setRowCount(len(metrics))
        names, left, right = [], [], []
        for row, metric in enumerate(metrics):
            a, b = metric["left"], metric["right"]
            delta = metric["bw_delta_percent"]
            values = [metric["name"], f"{a['mb_s']:.2f}", f"{b['mb_s']:.2f}",
                      "N/A" if delta is None else f"{delta:+.1f}%", a["phase"]["bs"]]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))
            names.append(metric["name"])
            left.append(a["mb_s"])
            right.append(b["mb_s"])
        self.chart.clear()
        if metrics:
            ticks = [list(enumerate(names))]
            self.chart.getAxis("bottom").setTicks(ticks)
            x = list(range(len(metrics)))
            self.chart.addItem(pg.BarGraphItem(x=[value - 0.2 for value in x], height=left, width=0.38, brush="#2f9bd7"))
            self.chart.addItem(pg.BarGraphItem(x=[value + 0.2 for value in x], height=right, width=0.38, brush="#e8a33d"))
