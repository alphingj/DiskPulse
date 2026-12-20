"""Coalesced live throughput and latency plots fed by fio interval logs."""
from __future__ import annotations

import pyqtgraph as pg
from PyQt6.QtWidgets import QHBoxLayout, QWidget

from diskpulse.core.models import Sample


class LiveCharts(QWidget):
    def __init__(self):
        super().__init__()
        self.dark = True
        self.throughput = pg.PlotWidget(title="Throughput")
        self.throughput.setLabel("left", "MB/s")
        self.throughput.setLabel("bottom", "Interval", "s")
        self.throughput.showGrid(x=True, y=True, alpha=0.15)
        self.throughput.setMenuEnabled(False)
        self.throughput.setMouseEnabled(False, False)
        self.throughput.hideButtons()
        self.throughput.setMinimumHeight(220)
        self.latency = pg.PlotWidget(title="Completion latency")
        self.latency.setLabel("left", "ms")
        self.latency.setLabel("bottom", "Interval", "s")
        self.latency.showGrid(x=True, y=True, alpha=0.15)
        self.latency.setMenuEnabled(False)
        self.latency.setMouseEnabled(False, False)
        self.latency.hideButtons()
        self.latency.setMinimumHeight(220)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.throughput)
        layout.addWidget(self.latency)
        self.clear()
        self.set_dark(True)

    def clear(self) -> None:
        self._x: list[float] = []
        self._bw: list[float] = []
        self._lat: list[float] = []
        self.throughput.clear()
        self.latency.clear()
        self._bw_line = self.throughput.plot(pen=pg.mkPen("#2dd4bf", width=2), name="Throughput")
        self._lat_line = self.latency.plot(pen=pg.mkPen("#f5b942", width=2), name="Latency")

    def add_sample(self, sample: Sample) -> None:
        self._x.append(sample.t_ms / 1000)
        self._bw.append(sample.bw_bytes / 1_000_000)
        self._lat.append(sample.lat_ns / 1_000_000)
        if len(self._x) > 600:
            self._x, self._bw, self._lat = self._x[-600:], self._bw[-600:], self._lat[-600:]
        self._bw_line.setData(self._x, self._bw)
        self._lat_line.setData(self._x, self._lat)

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        color = "#e8f0f7" if dark else "#14202b"
        muted = "#8ea3b7" if dark else "#5f7387"
        background = "#111821" if dark else "#ffffff"
        for chart, title in ((self.throughput, "Throughput"), (self.latency, "Completion latency")):
            chart.setBackground(background)
            chart.setTitle(title, color=color)
            for axis_name in ("left", "bottom"):
                axis = chart.getAxis(axis_name)
                axis.setTextPen(color)
                axis.setPen(pg.mkPen(muted))
        self._bw_line.setPen(pg.mkPen("#2dd4bf" if dark else "#0f8f7a", width=2))
        self._lat_line.setPen(pg.mkPen("#f5b942" if dark else "#b7791f", width=2))
