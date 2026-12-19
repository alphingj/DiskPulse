"""Hot-pluggable physical device tree with queue selection and capacity bars."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QProgressBar, QPushButton,
    QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from diskpulse.core.models import DeviceInfo, SmartReport


def capacity(size: int) -> str:
    return f"{size / 1_000_000_000_000:.2f} TB" if size >= 1_000_000_000_000 else f"{size / 1_000_000_000:.1f} GB"


class DeviceSidebar(QWidget):
    device_selected = pyqtSignal(object)
    refresh_requested = pyqtSignal()
    batch_requested = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Connected storage", "Capacity"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setUniformRowHeights(False)
        self.tree.currentItemChanged.connect(self._selection_changed)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_requested)
        self.batch_button = QPushButton("Test All Queued")
        self.batch_button.clicked.connect(self._queue)
        buttons = QHBoxLayout()
        buttons.addWidget(refresh)
        buttons.addWidget(self.batch_button)
        title = QLabel("DEVICES")
        title.setObjectName("sectionLabel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.addWidget(title)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)
        self._smart: dict[str, SmartReport] = {}

    @staticmethod
    def _label(device: DeviceInfo, smart: SmartReport | None = None) -> str:
        transport = (device.tran or device.type).upper()
        speed = f" · {device.usb.speed_label} {device.usb.driver}" if device.usb else ""
        health = f"● {smart.badge.value} · {smart.temperature or '?'}°C" if smart else "Health not read"
        return f"{transport}  {device.model}\n{device.path}{speed}\n{health}"

    def set_devices(self, devices: list[DeviceInfo]) -> None:
        selected_path = self.selected_device().path if self.selected_device() else ""
        checked = {item.path for item in self.queued_devices()}
        self.tree.clear()
        for device in devices:
            item = QTreeWidgetItem([self._label(device, self._smart.get(device.path)), ""])
            item.setData(0, Qt.ItemDataRole.UserRole, device)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            item.setCheckState(0, Qt.CheckState.Checked if device.path in checked else Qt.CheckState.Unchecked)
            item.setIcon(0, self.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon))
            item.setToolTip(0, device.block_reason or "Select this disk or an individual partition")
            self.tree.addTopLevelItem(item)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(100)
            bar.setFormat(capacity(device.size))
            bar.setMaximumWidth(105)
            self.tree.setItemWidget(item, 1, bar)
            for child in device.children:
                child_item = QTreeWidgetItem([f"{child.path}  {child.label or child.fstype}\n{child.mountpoint or 'Not mounted'} · {child.role}", capacity(child.size)])
                child_item.setData(0, Qt.ItemDataRole.UserRole, child)
                if child.block_reason:
                    child_item.setToolTip(0, child.block_reason)
                item.addChild(child_item)
            item.setExpanded(True)
        self.tree.resizeColumnToContents(1)
        if selected_path:
            matches = self.tree.findItems(selected_path, Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive)
            if matches:
                self.tree.setCurrentItem(matches[0])
        elif self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def selected_device(self) -> DeviceInfo | None:
        item = self.tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def select_path(self, path: str) -> None:
        for index in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(index)
            for item in [top, *(top.child(i) for i in range(top.childCount()))]:
                device = item.data(0, Qt.ItemDataRole.UserRole)
                if device.path == path:
                    self.tree.setCurrentItem(item)
                    return

    def queued_devices(self) -> list[DeviceInfo]:
        result = []
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.checkState(0) != Qt.CheckState.Unchecked:
                result.append(item.data(0, Qt.ItemDataRole.UserRole))
        return result

    def update_smart(self, path: str, report: SmartReport) -> None:
        self._smart[path] = report
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.data(0, Qt.ItemDataRole.UserRole).path == path:
                item.setText(0, self._label(item.data(0, Qt.ItemDataRole.UserRole), report))
                color = "#36c98f" if report.badge.value == "HEALTHY" else "#f2b84b" if report.badge.value == "CAUTION" else "#ff6464"
                item.setForeground(0, QColor(color))

    def _selection_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current:
            self.device_selected.emit(current.data(0, Qt.ItemDataRole.UserRole))

    def _queue(self) -> None:
        queued = self.queued_devices()
        if not queued:
            queued = []
            for index in range(self.tree.topLevelItemCount()):
                device = self.tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
                if any(part.role == "data" and part.fstype for part in device.children):
                    queued.append(device)
        self.batch_requested.emit(queued)
