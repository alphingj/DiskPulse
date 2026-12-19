"""Coalesced live throughput and latency plots fed by fio interval logs."""
from __future__ import annotations

import pyqtgraph as pg
from PyQt6.QtWidgets import QHBoxLayout, QWidget

from diskpulse.core.models import Sample


class LiveCharts(QWidget):
    def __init__(self):
        super().__init__()
        self.throughput = pg.PlotWidget(title="Live throughput")
        self.throughput.setLabel("left", "MB/s")
        self.throughput.setLabel("bottom", "Interval", "s")
        self.throughput.showGrid(x=True, y=True, alpha=0.2)
        self.latency = pg.PlotWidget(title="Live completion latency")
        self.latency.setLabel("left", "ms")
        self.latency.setLabel("bottom", "Interval", "s")
        self.latency.showGrid(x=True, y=True, alpha=0.2)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.throughput)
        layout.addWidget(self.latency)
        self.clear()

    def clear(self) -> None:
        self._x: list[float] = []
        self._bw: list[float] = []
        self._lat: list[float] = []
        self.throughput.clear()
        self.latency.clear()
        self._bw_line = self.throughput.plot(pen=pg.mkPen("#2f9bd7", width=2), name="Throughput")
        self._lat_line = self.latency.plot(pen=pg.mkPen("#e8a33d", width=2), name="Latency")

    def add_sample(self, sample: Sample) -> None:
        self._x.append(sample.t_ms / 1000)
        self._bw.append(sample.bw_bytes / 1_000_000)
        self._lat.append(sample.lat_ns / 1_000_000)
        if len(self._x) > 600:
            self._x, self._bw, self._lat = self._x[-600:], self._bw[-600:], self._lat[-600:]
        self._bw_line.setData(self._x, self._bw)
        self._lat_line.setData(self._x, self._lat)

    def set_dark(self, dark: bool) -> None:
        color = "#dce5ed" if dark else "#17212b"
        background = "#151b23" if dark else "#ffffff"
        for chart in (self.throughput, self.latency):
            chart.setBackground(background)
            chart.getAxis("left").setTextPen(color)
            chart.getAxis("bottom").setTextPen(color)
            chart.setTitle(chart.plotItem.titleLabel.text, color=color)
