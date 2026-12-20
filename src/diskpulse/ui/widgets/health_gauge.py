"""Vector health score gauge."""
from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from diskpulse.core.models import SmartReport


class HealthGauge(QWidget):
    def __init__(self):
        super().__init__()
        self.dark = True
        self.score = -1
        self.badge = "NOT READ"
        self.temperature: int | None = None
        self.setMinimumSize(220, 190)

    def set_report(self, report: SmartReport | None) -> None:
        self.score = report.score if report else -1
        self.badge = report.badge.value if report else "NOT READ"
        self.temperature = report.temperature if report else None
        self.update()

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        self.update()

    def _score_color(self) -> str:
        if self.score >= 80:
            return "#34d399" if self.dark else "#15803d"
        if self.score >= 50:
            return "#f5b942" if self.dark else "#b7791f"
        return "#ff6b6b" if self.dark else "#c53030"

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QColor("#243140" if self.dark else "#dbe4ee")
        text = QColor("#e8f0f7" if self.dark else "#14202b")
        muted = QColor("#8ea3b7" if self.dark else "#5f7387")
        rect = QRectF(28, 22, self.width() - 56, self.height() - 68)
        painter.setPen(QPen(track, 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, 225 * 16, -270 * 16)
        if self.score >= 0:
            painter.setPen(QPen(QColor(self._score_color()), 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, 225 * 16, int(-270 * 16 * self.score / 100))
        painter.setPen(text)
        font = QFont(self.font())
        font.setPointSize(26)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(self.score) if self.score >= 0 else "—")
        font.setPointSize(9)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(muted)
        painter.drawText(QRectF(0, self.height() - 46, self.width(), 18), Qt.AlignmentFlag.AlignCenter, "HEALTH SCORE")
        painter.setPen(QColor(self._score_color()) if self.score >= 0 else muted)
        font.setPointSize(10)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(0, self.height() - 28, self.width(), 22), Qt.AlignmentFlag.AlignCenter, self.badge)
