"""Vector health score gauge."""
from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from diskpulse.core.models import SmartReport


class HealthGauge(QWidget):
    def __init__(self):
        super().__init__()
        self.score = -1
        self.badge = "NOT READ"
        self.setMinimumSize(180, 150)

    def set_report(self, report: SmartReport | None) -> None:
        self.score = report.score if report else -1
        self.badge = report.badge.value if report else "NOT READ"
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(20, 15, self.width() - 40, self.height() - 45)
        painter.setPen(QPen(QColor("#46515d"), 11, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, 225 * 16, -270 * 16)
        if self.score >= 0:
            color = "#36c98f" if self.score >= 80 else "#f2b84b" if self.score >= 50 else "#ff6464"
            painter.setPen(QPen(QColor(color), 11, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, 225 * 16, int(-270 * 16 * self.score / 100))
        painter.setPen(self.palette().windowText().color())
        font = QFont(self.font())
        font.setPointSize(24)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(self.score) if self.score >= 0 else "—")
        font.setPointSize(10)
        font.setBold(False)
        painter.setFont(font)
        painter.drawText(QRectF(0, self.height() - 32, self.width(), 28), Qt.AlignmentFlag.AlignCenter, self.badge)
