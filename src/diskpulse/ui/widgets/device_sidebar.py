"""Hot-pluggable physical device tree with queue selection and capacity bars."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
    QPushButton, QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from diskpulse.core.models import DeviceInfo, SmartReport
from diskpulse.ui.widgets.cards import EmptyState


def capacity(size: int) -> str:
    return f"{size / 1_000_000_000_000:.2f} TB" if size >= 1_000_000_000_000 else f"{size / 1_000_000_000:.1f} GB"


class DeviceSidebar(QWidget):
    device_selected = pyqtSignal(object)
    refresh_requested = pyqtSignal()
    batch_requested = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setObjectName("sidebar")
        self.dark = True
        self._smart: dict[str, SmartReport] = {}
        self.tree = QTreeWidget()
        self.tree.setObjectName("deviceTree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tree.header().setStretchLastSection(False)
        self.tree.setColumnWidth(1, 96)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setUniformRowHeights(False)
        self.tree.setWordWrap(True)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.tree.setIndentation(12)
        self.tree.setAnimated(True)
        self.tree.currentItemChanged.connect(self._selection_changed)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("Storage")
        title.setObjectName("sectionLabel")
        self.count_label = QLabel("0 devices")
        self.count_label.setObjectName("countPill")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.count_label)

        subtitle = QLabel("Select a disk or partition to inspect.")
        subtitle.setObjectName("mutedLabel")
        subtitle.setWordWrap(True)

        self.empty_label = EmptyState("No storage devices found.\nConnect a drive and refresh.")
        self.empty_label.setVisible(False)

        self.selection_card = QFrame()
        self.selection_card.setObjectName("selectionCard")
        selection_layout = QVBoxLayout(self.selection_card)
        selection_layout.setContentsMargins(12, 10, 12, 10)
        selection_layout.setSpacing(3)
        self.selection_title = QLabel("No device selected")
        self.selection_title.setObjectName("selectionTitle")
        self.selection_title.setWordWrap(True)
        self.selection_meta = QLabel("Choose a disk or partition")
        self.selection_meta.setObjectName("selectionMeta")
        self.selection_meta.setWordWrap(True)
        self.selection_health = QLabel("")
        self.selection_health.setObjectName("selectionHealth")
        self.selection_health.setWordWrap(True)
        selection_layout.addWidget(self.selection_title)
        selection_layout.addWidget(self.selection_meta)
        selection_layout.addWidget(self.selection_health)

        refresh = QPushButton("Refresh")
        refresh.setObjectName("secondaryButton")
        refresh.clicked.connect(self.refresh_requested)
        self.batch_button = QPushButton("Test All Queued")
        self.batch_button.setObjectName("primaryButton")
        self.batch_button.clicked.connect(self._queue)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(refresh)
        buttons.addWidget(self.batch_button, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        layout.addLayout(header)
        layout.addWidget(subtitle)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.empty_label, 1)
        layout.addWidget(self.selection_card)
        layout.addLayout(buttons)

    def _health_color(self, badge: str) -> str:
        if badge == "HEALTHY":
            return "#34d399" if self.dark else "#15803d"
        if badge == "CAUTION":
            return "#f5b942" if self.dark else "#b7791f"
        return "#ff6b6b" if self.dark else "#c53030"

    def _label(self, device: DeviceInfo, smart: SmartReport | None = None) -> str:
        transport = (device.tran or device.type).upper()
        speed = f" · {device.usb.speed_label} {device.usb.driver}" if device.usb else ""
        health = f"● {smart.badge.value} · {smart.temperature or '?'}°C" if smart else "Health not read"
        return f"{device.model}\n{device.path} · {transport}{speed}\n{health}"

    def _apply_item_colors(self, item: QTreeWidgetItem, device: DeviceInfo) -> None:
        smart = self._smart.get(device.path)
        if smart:
            item.setForeground(0, QColor(self._health_color(smart.badge.value)))
        elif device.type == "part" and device.role != "data":
            item.setForeground(0, QColor("#f5b942" if self.dark else "#b7791f"))
        else:
            item.setForeground(0, QColor("#e8f0f7" if self.dark else "#14202b"))

    def set_devices(self, devices: list[DeviceInfo]) -> None:
        selected_path = self.selected_device().path if self.selected_device() else ""
        checked = {item.path for item in self.queued_devices()}
        self.tree.clear()
        self.count_label.setText(f"{len(devices)} device{'s' if len(devices) != 1 else ''}")
        self.tree.setVisible(bool(devices))
        self.empty_label.setVisible(not devices)
        for device in devices:
            item = QTreeWidgetItem([self._label(device, self._smart.get(device.path)), ""])
            item.setData(0, Qt.ItemDataRole.UserRole, device)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            item.setCheckState(0, Qt.CheckState.Checked if device.path in checked else Qt.CheckState.Unchecked)
            item.setIcon(0, self.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon))
            item.setToolTip(0, f"{device.model}\n{device.path}\n{device.block_reason or 'Select this disk or an individual partition'}")
            self._apply_item_colors(item, device)
            self.tree.addTopLevelItem(item)
            bar = QProgressBar()
            bar.setObjectName("capacityBar")
            bar.setRange(0, 100)
            bar.setValue(100)
            bar.setFormat(capacity(device.size))
            bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bar.setFixedWidth(88)
            bar.setFixedHeight(22)
            self.tree.setItemWidget(item, 1, bar)
            for child in device.children:
                child_item = QTreeWidgetItem([
                    f"{child.path}  {child.label or child.fstype or 'unformatted'}\n"
                    f"{child.mountpoint or 'Not mounted'} · {child.role}",
                    capacity(child.size),
                ])
                child_item.setData(0, Qt.ItemDataRole.UserRole, child)
                child_item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                child_item.setToolTip(
                    0,
                    f"{child.path}\n{child.mountpoint or 'Not mounted'}\n"
                    f"{child.block_reason or 'Select this partition'}",
                )
                self._apply_item_colors(child_item, child)
                item.addChild(child_item)
            item.setExpanded(True)
        self.tree.setColumnWidth(1, 96)
        if selected_path:
            self.select_path(selected_path)
        elif self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._update_selection_card()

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
            device = item.data(0, Qt.ItemDataRole.UserRole)
            if device.path == path:
                item.setText(0, self._label(device, report))
                self._apply_item_colors(item, device)
        self._update_selection_card()

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        for index in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(index)
            self._apply_item_colors(top, top.data(0, Qt.ItemDataRole.UserRole))
            for child_index in range(top.childCount()):
                child = top.child(child_index)
                self._apply_item_colors(child, child.data(0, Qt.ItemDataRole.UserRole))
        self._update_selection_card()

    def _update_selection_card(self) -> None:
        device = self.selected_device()
        if device is None:
            self.selection_title.setText("No device selected")
            self.selection_meta.setText("Choose a disk or partition")
            self.selection_health.setText("")
            return
        self.selection_title.setText(device.model)
        self.selection_meta.setText(f"{device.path} · {capacity(device.size)} · {device.role}")
        smart = self._smart.get(device.path)
        if smart:
            self.selection_health.setText(f"● {smart.badge.value} · {smart.score}/100 · {smart.temperature or '?'}°C")
            self.selection_health.setStyleSheet(f"color: {self._health_color(smart.badge.value)};")
        else:
            self.selection_health.setText("Health not read")
            self.selection_health.setStyleSheet("")

    def _selection_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current:
            self.device_selected.emit(current.data(0, Qt.ItemDataRole.UserRole))
        self._update_selection_card()

    def _queue(self) -> None:
        queued = self.queued_devices()
        if not queued:
            queued = []
            for index in range(self.tree.topLevelItemCount()):
                device = self.tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
                if any(part.role == "data" and part.fstype for part in device.children):
                    queued.append(device)
        self.batch_requested.emit(queued)
