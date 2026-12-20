"""Per-disk SMART history plots for reallocated sectors, temperature and power-on hours."""
from __future__ import annotations

from datetime import datetime
from typing import Any

import pyqtgraph as pg
from PyQt6.QtWidgets import QHBoxLayout, QWidget


class HistoryGraph(QWidget):
    def __init__(self):
        super().__init__()
        self.dark = True
        self.reallocated = pg.PlotWidget(title="Reallocated sectors")
        self.temperature = pg.PlotWidget(title="Temperature")
        self.power_on = pg.PlotWidget(title="Power-on hours")
        for chart, unit in (
            (self.reallocated, "sectors"),
            (self.temperature, "°C"),
            (self.power_on, "hours"),
        ):
            chart.setLabel("left", unit)
            chart.setLabel("bottom", "Days")
            chart.showGrid(x=True, y=True, alpha=0.15)
            chart.setMenuEnabled(False)
            chart.setMouseEnabled(False, False)
            chart.hideButtons()
            chart.setMinimumHeight(180)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.reallocated)
        layout.addWidget(self.temperature)
        layout.addWidget(self.power_on)
        self.clear()
        self.set_dark(True)

    def clear(self) -> None:
        self.reallocated.clear()
        self.temperature.clear()
        self.power_on.clear()
        self._realloc_line = self.reallocated.plot(pen=pg.mkPen("#ff6b6b", width=2))
        self._temp_line = self.temperature.plot(pen=pg.mkPen("#f5b942", width=2))
        self._power_line = self.power_on.plot(pen=pg.mkPen("#2dd4bf", width=2))

    @staticmethod
    def _days(entries: list[dict[str, Any]]) -> list[float]:
        stamps: list[datetime | None] = []
        for entry in entries:
            text = str(entry.get("started_at") or "")
            try:
                stamps.append(datetime.fromisoformat(text.replace("Z", "+00:00")))
            except ValueError:
                stamps.append(None)
        first = next((stamp for stamp in stamps if stamp is not None), None)
        if first is None:
            return [float(index) for index in range(len(entries))]
        result = []
        for index, stamp in enumerate(stamps):
            if stamp is None:
                result.append(float(index))
            else:
                result.append(max(0.0, (stamp - first).total_seconds() / 86400.0))
        return result

    @staticmethod
    def _reallocated(entry: dict[str, Any]) -> float | None:
        smart = entry.get("smart") or {}
        for attr in smart.get("attributes") or []:
            if isinstance(attr, dict) and int(attr.get("id", -1)) == 5:
                try:
                    return float(attr.get("raw_int", attr.get("raw", 0)) or 0)
                except (TypeError, ValueError):
                    return None
        return None

    def set_history(self, entries: list[dict[str, Any]]) -> None:
        self.clear()
        if not entries:
            return
        x = self._days(entries)
        realloc = [self._reallocated(entry) for entry in entries]
        temps = [entry.get("temp_c") for entry in entries]
        power = [entry.get("power_on_hours") for entry in entries]
        if any(value is not None for value in realloc):
            self._realloc_line.setData(x, [value if value is not None else 0 for value in realloc])
        if any(value is not None for value in temps):
            self._temp_line.setData(x, [value if value is not None else 0 for value in temps])
        if any(value is not None for value in power):
            self._power_line.setData(x, [value if value is not None else 0 for value in power])

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        color = "#e8f0f7" if dark else "#14202b"
        muted = "#8ea3b7" if dark else "#5f7387"
        background = "#111821" if dark else "#ffffff"
        for chart, title in (
            (self.reallocated, "Reallocated sectors"),
            (self.temperature, "Temperature"),
            (self.power_on, "Power-on hours"),
        ):
            chart.setBackground(background)
            chart.setTitle(title, color=color)
            for axis_name in ("left", "bottom"):
                axis = chart.getAxis(axis_name)
                axis.setTextPen(color)
                axis.setPen(pg.mkPen(muted))
        self._realloc_line.setPen(pg.mkPen("#ff6b6b" if dark else "#c53030", width=2))
        self._temp_line.setPen(pg.mkPen("#f5b942" if dark else "#b7791f", width=2))
        self._power_line.setPen(pg.mkPen("#2dd4bf" if dark else "#0f8f7a", width=2))
