"""Graphical block map for read-scan latency and failed regions."""
from __future__ import annotations

import math
from typing import Any

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QWidget


class BlockMapWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.dark = True
        self._result: dict[str, Any] = {}
        self.setMinimumHeight(220)

    def set_scan(self, result: dict[str, Any] | None) -> None:
        self._result = result or {}
        self.update()

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        self.update()

    def _cells(self) -> list[tuple[int, str, float]]:
        result = self._result
        if not result:
            return []
        chunk_bytes = int(result.get("chunk_bytes", 4 * 1024 * 1024) or 4 * 1024 * 1024)
        latencies = list(result.get("latency_ms") or [])
        count = max(len(latencies), int(result.get("chunks", 0) or 0))
        if count == 0:
            return []
        failed = {
            int(item.get("offset", 0) or 0) // chunk_bytes
            for item in result.get("failed_regions", []) or []
        }
        slow = {
            int(item.get("offset", 0) or 0) // chunk_bytes
            for item in result.get("slow_regions", []) or []
        }
        cells = []
        for index in range(count):
            latency = float(latencies[index]) if index < len(latencies) else 0.0
            if index in failed:
                state = "failed"
            elif index in slow:
                state = "slow"
            else:
                state = "ok"
            cells.append((index, state, latency))
        return cells

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        background = QColor("#0b1117" if self.dark else "#f4f7fa")
        painter.fillRect(self.rect(), background)
        cells = self._cells()
        if not cells:
            painter.setPen(QColor("#8ea3b7" if self.dark else "#5f7387"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No block scan loaded")
            return
        columns = max(1, int(math.ceil(math.sqrt(len(cells)))))
        rows = int(math.ceil(len(cells) / columns))
        margin = 12
        width = max(1, (self.width() - margin * 2) // columns)
        height = max(1, (self.height() - margin * 2) // rows)
        ok_color = QColor("#2dd4bf" if self.dark else "#0f8f7a")
        slow_color = QColor("#f5b942" if self.dark else "#b7791f")
        failed_color = QColor("#ff6b6b" if self.dark else "#c53030")
        for index, state, _latency in cells:
            row, column = divmod(index, columns)
            rect = QRectF(margin + column * width, margin + row * height, max(1, width - 1), max(1, height - 1))
            if state == "failed":
                color = failed_color
            elif state == "slow":
                color = slow_color
            else:
                color = ok_color
            painter.fillRect(rect, color)
