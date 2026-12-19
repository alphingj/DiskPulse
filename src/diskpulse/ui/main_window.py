"""DiskPulse Pro main window and non-blocking job coordination."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QProcess, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter,
    QStatusBar, QTabWidget, QTableWidget, QTableWidgetItem, QToolBar, QVBoxLayout,
    QWidget,
)

from diskpulse.core.benchmark import PRESETS, BenchmarkService
from diskpulse.core.client import PrivilegedClient
from diskpulse.core.discovery import DiscoveryService, HotplugMonitor
from diskpulse.core.mock import MockPrivilegedClient, mock_devices, mock_smart
from diskpulse.core.models import DeviceInfo, RunRecord, SmartReport
from diskpulse.core.pdf_report import ReportGenerator
from diskpulse.core.preflight import check_dependencies
from diskpulse.core.smart import SmartService, filter_dmesg
from diskpulse.core.storage import HistoryStore
from diskpulse.ui.themes.theme import apply_theme
from diskpulse.ui.widgets.compare_view import CompareView
from diskpulse.ui.widgets.device_sidebar import DeviceSidebar, capacity
from diskpulse.ui.widgets.health_gauge import HealthGauge
from diskpulse.ui.widgets.live_charts import LiveCharts
from diskpulse.ui.widgets.results_table import ResultsTable
from diskpulse.ui.widgets.smart_table import SmartTable
from diskpulse.ui.workers import (
    BatchThread, BenchmarkThread, DiscoveryThread, FunctionThread, ReportThread,
    SelfTestThread, SmartThread,
)


class MainWindow(QMainWindow):
    hotplug_detected = pyqtSignal()

    def __init__(self, *, mock: bool = False, store: HistoryStore | None = None,
                 report_generator: ReportGenerator | None = None, smoke_test: bool = False):
        super().__init__()
        self.mock = mock
        self.smoke_test = smoke_test
        self.smoke_failed = False
        self.smoke_cancel_verified = False
        self.smoke_report_verified = False
        self.smoke_smart_verified = False
        self.client = MockPrivilegedClient() if mock else PrivilegedClient()
        self.discovery = DiscoveryService(mock_devices() if mock else None)
        self.smart_service = SmartService(self.client, mock_smart() if mock else None)
        self.benchmark = BenchmarkService(self.client, engine_chooser=(lambda: "io_uring") if mock else None) if mock else BenchmarkService(self.client)
        self.store = store or HistoryStore()
        self.reporter = report_generator or ReportGenerator()
        self.devices: list[DeviceInfo] = []
        self.smart_cache: dict[str, SmartReport] = {}
        self.kernel_cache: dict[str, list[str]] = {}
        self.results_cache: dict[str, list] = {}
        self.current_run: RunRecord | None = None
        self.active_thread = None
        self._threads: set = set()
        self._smart_loading: set[str] = set()
        self._discovery_thread = None
        self.settings = QSettings("DiskPulse", "DiskPulse Pro")
        self.dark = self.settings.value("darkTheme", True, type=bool)
        self.setWindowTitle("DiskPulse Pro" + (" — MOCK MODE" if mock else ""))
        self.resize(1440, 900)
        self._build_ui()
        self._build_statusbar()
        self.hotplug_detected.connect(self.refresh_devices)
        self.hotplug = HotplugMonitor(self.hotplug_detected.emit)
        self.hotplug_timer = QTimer(self)
        self.hotplug_timer.setInterval(10_000)
        self.hotplug_timer.timeout.connect(self.refresh_devices)
        if not mock and not self.hotplug.start():
            self.hotplug_timer.start()
            self.hotplug_status.setText("Hotplug: 10 s polling")
        else:
            self.hotplug_status.setText("MOCK · no hardware access" if mock else "Hotplug: pyudev")
        self.helper_status.setText("Mock helper" if mock else "pkexec helper: on demand")
        if not mock:
            preflight = FunctionThread(check_dependencies)
            preflight.result.connect(self._preflight_ready)
            self._track(preflight)
        apply_theme(self.window().app if hasattr(self.window(), "app") else self._application(), self.dark)
        self.charts.set_dark(self.dark)
        self.compare_view.set_dark(self.dark)
        self.refresh_devices()
        if smoke_test:
            QTimer.singleShot(400, self._smoke_start)

    @staticmethod
    def _application():
        from PyQt6.QtWidgets import QApplication
        return QApplication.instance()

    def _build_ui(self) -> None:
        toolbar = QToolBar("Actions")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        self.run_action = QAction("Run Benchmark", self)
        self.run_action.triggered.connect(self.start_benchmark)
        self.smart_action = QAction("Run SMART Short Test", self)
        self.smart_action.triggered.connect(lambda: self.start_self_test("short"))
        self.report_action = QAction("Generate PDF Report", self)
        self.report_action.triggered.connect(self.generate_report)
        compare_action = QAction("Compare History", self)
        compare_action.triggered.connect(lambda: self.tabs.setCurrentIndex(3))
        self.cancel_action = QAction("Cancel Active Job", self)
        self.cancel_action.triggered.connect(self.cancel_job)
        self.cancel_action.setEnabled(False)
        self.theme_action = QAction("Light Theme" if self.dark else "Dark Theme", self)
        self.theme_action.triggered.connect(self.toggle_theme)
        for action in (self.run_action, self.smart_action, self.report_action, compare_action, self.cancel_action, self.theme_action):
            toolbar.addAction(action)

        self.sidebar = DeviceSidebar()
        self.sidebar.device_selected.connect(self.select_device)
        self.sidebar.refresh_requested.connect(self.refresh_devices)
        self.sidebar.batch_requested.connect(self.start_batch)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._overview_tab(), "Overview")
        self.tabs.addTab(self._benchmark_tab(), "Benchmarks")
        self.tabs.addTab(self._smart_tab(), "SMART & Health")
        self.tabs.addTab(self._history_tab(), "History & Compare")
        splitter = QSplitter()
        splitter.addWidget(self.sidebar)
        splitter.addWidget(self.tabs)
        splitter.setSizes([335, 1105])
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)

    def _build_statusbar(self) -> None:
        status = QStatusBar()
        self.setStatusBar(status)
        self.worker_status = QLabel("Starting discovery…")
        self.helper_status = QLabel("Helper: not probed")
        self.hotplug_status = QLabel("Hotplug: starting")
        self.report_link = QLabel('<a href="">Open report</a>')
        self.report_link.setVisible(False)
        self.report_link.linkActivated.connect(self.open_report)
        status.addWidget(self.worker_status, 1)
        status.addPermanentWidget(self.hotplug_status)
        status.addPermanentWidget(self.helper_status)
        status.addPermanentWidget(self.report_link)
        self.last_report = ""

    def _overview_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.overview_title = QLabel("Select a storage device")
        self.overview_title.setObjectName("sectionLabel")
        self.identity_form = QFormLayout()
        self.identity_values: dict[str, QLabel] = {}
        for label in ("Model", "Serial", "Device node", "Capacity", "Bus", "USB link", "Firmware"):
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.identity_values[label] = value
            self.identity_form.addRow(label, value)
        layout.addWidget(self.overview_title)
        layout.addLayout(self.identity_form)
        self.quick_verdict = QLabel("Health has not been read yet.")
        self.quick_verdict.setWordWrap(True)
        layout.addWidget(self.quick_verdict)
        layout.addWidget(QLabel("USB topology"))
        self.usb_topology = QPlainTextEdit()
        self.usb_topology.setReadOnly(True)
        self.usb_topology.setMaximumHeight(95)
        layout.addWidget(self.usb_topology)
        layout.addWidget(QLabel("Partitions and write-test policy"))
        self.partition_table = QTableWidget(0, 6)
        self.partition_table.setHorizontalHeaderLabels(["Partition", "Filesystem", "UUID", "Mountpoint", "Role", "Write test"])
        self.partition_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.partition_table, 1)
        return page

    def _benchmark_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        controls = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(PRESETS)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(256, 8192)
        self.size_spin.setValue(2048)
        self.size_spin.setSuffix(" MiB")
        self.block_combo = QComboBox()
        self.block_combo.addItems(["4K", "64K", "256K", "1M", "4M"])
        self.block_combo.setCurrentText("1M")
        self.runtime_spin = QSpinBox()
        self.runtime_spin.setRange(1, 3600)
        self.runtime_spin.setValue(10)
        self.runtime_spin.setSuffix(" s / phase")
        self.run_button = QPushButton("Run Benchmark")
        self.run_button.clicked.connect(self.start_benchmark)
        for label, widget in (("Preset", self.preset_combo), ("File size", self.size_spin),
                              ("Block", self.block_combo), ("Runtime", self.runtime_spin)):
            controls.addWidget(QLabel(label))
            controls.addWidget(widget)
        controls.addWidget(self.run_button)
        layout.addLayout(controls)
        self.benchmark_progress = QProgressBar()
        self.benchmark_progress.setRange(0, 100)
        layout.addWidget(self.benchmark_progress)
        self.charts = LiveCharts()
        layout.addWidget(self.charts, 2)
        self.results_table = ResultsTable()
        layout.addWidget(self.results_table, 1)
        self.log_console = QPlainTextEdit()
        self.log_console.setReadOnly(True)
        self.log_console.setMaximumBlockCount(2000)
        layout.addWidget(self.log_console, 1)
        return page

    def _smart_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        top = QHBoxLayout()
        self.health_gauge = HealthGauge()
        top.addWidget(self.health_gauge)
        right = QVBoxLayout()
        self.smart_summary = QLabel("Select a device to read SMART health.")
        self.smart_summary.setWordWrap(True)
        right.addWidget(self.smart_summary)
        buttons = QHBoxLayout()
        short = QPushButton("Start Short Self-Test")
        short.clicked.connect(lambda: self.start_self_test("short"))
        long = QPushButton("Start Long Self-Test")
        long.clicked.connect(lambda: self.start_self_test("long"))
        long.setToolTip("Non-destructive, but may take hours. Cancelling the UI poll does not abort the drive's internal test.")
        buttons.addWidget(short)
        buttons.addWidget(long)
        right.addLayout(buttons)
        self.selftest_progress = QProgressBar()
        self.selftest_remaining = QLabel("No self-test running")
        selftest_row = QHBoxLayout()
        selftest_row.addWidget(self.selftest_progress, 1)
        selftest_row.addWidget(self.selftest_remaining)
        right.addLayout(selftest_row)
        top.addLayout(right, 1)
        layout.addLayout(top)
        layout.addWidget(QLabel("SMART self-test log"))
        self.selftest_table = QTableWidget(0, 4)
        self.selftest_table.setHorizontalHeaderLabels(["Date / hours", "Type", "Status", "Remaining"])
        self.selftest_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.selftest_table, 1)
        layout.addWidget(QLabel("SMART attributes"))
        self.smart_table = SmartTable()
        layout.addWidget(self.smart_table, 2)
        layout.addWidget(QLabel("ATA / NVMe error log"))
        self.error_table = QTableWidget(0, 4)
        self.error_table.setHorizontalHeaderLabels(["Timestamp", "Type", "LBA", "Detail"])
        self.error_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.error_table, 1)
        layout.addWidget(QLabel("Kernel & USB diagnostics"))
        self.dmesg_view = QPlainTextEdit()
        self.dmesg_view.setReadOnly(True)
        layout.addWidget(self.dmesg_view, 1)
        return page

    def _history_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        refresh = QPushButton("Refresh History")
        refresh.clicked.connect(self.refresh_history)
        layout.addWidget(refresh)
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels(["Date", "Device", "Node", "Kind", "Score", "Run ID"])
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.history_table)
        selectors = QHBoxLayout()
        self.run_a = QComboBox()
        self.run_b = QComboBox()
        compare = QPushButton("Compare Selected Runs")
        compare.clicked.connect(self.compare_runs)
        selectors.addWidget(QLabel("Run A"))
        selectors.addWidget(self.run_a, 1)
        selectors.addWidget(QLabel("Run B"))
        selectors.addWidget(self.run_b, 1)
        selectors.addWidget(compare)
        layout.addLayout(selectors)
        self.compare_view = CompareView()
        layout.addWidget(self.compare_view, 1)
        return page

    def _preflight_ready(self, dependencies: list) -> None:
        missing = [item.name for item in dependencies if item.required and not item.available]
        if missing:
            self._show_error("Missing required system dependencies: " + ", ".join(missing) + ". Run install_deps.sh.")
        else:
            self.helper_status.setText("pkexec helper: on demand · dependencies OK")

    def refresh_devices(self) -> None:
        if self._discovery_thread and self._discovery_thread.isRunning():
            return
        self.worker_status.setText("Discovering block devices…")
        thread = DiscoveryThread(self.discovery)
        self._discovery_thread = thread
        thread.result.connect(self._devices_ready)
        self._track(thread)

    def _devices_ready(self, devices: list[DeviceInfo]) -> None:
        self.devices = devices
        self.sidebar.set_devices(devices)
        self.worker_status.setText(f"{len(devices)} physical devices · ready")
        self.refresh_history()

    def selected_disk(self) -> DeviceInfo | None:
        selected = self.sidebar.selected_device()
        if selected is None:
            return None
        if selected.is_disk:
            return selected
        return next((disk for disk in self.devices if disk.path == selected.parent_path), None)

    def select_device(self, _device: DeviceInfo) -> None:
        disk = self.selected_disk()
        if not disk:
            return
        self._update_overview(disk)
        self.results_table.set_results(self.results_cache.get(disk.path, []))
        self._show_smart(disk, self.smart_cache.get(disk.path))
        if disk.path not in self.smart_cache and disk.path not in self._smart_loading:
            self._load_smart(disk)

    def _update_overview(self, disk: DeviceInfo) -> None:
        self.overview_title.setText(disk.model)
        usb = disk.usb
        values = {
            "Model": disk.model, "Serial": disk.serial or "Not exposed", "Device node": disk.path,
            "Capacity": capacity(disk.size), "Bus": (disk.tran or "Unknown").upper(),
            "USB link": f"{usb.speed_label} · {usb.driver or 'unknown driver'}" if usb else "Not USB",
            "Firmware": disk.firmware or "Not exposed",
        }
        for label, value in values.items():
            self.identity_values[label].setText(value)
        self.usb_topology.setPlainText((usb.topology or usb.port_path or "No USB topology for this device") if usb else "Not a USB device")
        self.partition_table.setRowCount(len(disk.children))
        for row, part in enumerate(disk.children):
            policy = "Allowed" if part.write_test_allowed else part.block_reason or "Mount required; helper will verify"
            values = [part.path, part.fstype or "—", part.uuid or "—", part.mountpoint or "Not mounted", part.role, policy]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if part.role != "data":
                    item.setForeground(QColor("#e8a33d"))
                self.partition_table.setItem(row, column, item)

    def _load_smart(self, disk: DeviceInfo) -> None:
        self._smart_loading.add(disk.path)
        self.smart_service.mock_report = mock_smart(disk.path) if self.mock else None
        self.worker_status.setText(f"Reading SMART from {disk.path}…")
        thread = SmartThread(self.smart_service, self.client, disk)
        thread.result.connect(lambda payload, path=disk.path: self._smart_ready(path, *payload))
        thread.error.connect(lambda message, path=disk.path: self._smart_error(path, message))
        self._track(thread)

    def _smart_ready(self, path: str, report: SmartReport, kernel: str) -> None:
        self._smart_loading.discard(path)
        disk = next((item for item in self.devices if item.path == path), None)
        if not disk:
            return
        names = [item.node for item in disk.flatten()]
        lines = filter_dmesg(kernel, names, report.serial)
        self.smart_cache[path] = report
        self.kernel_cache[path] = lines
        self.sidebar.update_smart(path, report)
        if self.selected_disk() and self.selected_disk().path == path:
            self._show_smart(disk, report)
        snapshot = RunRecord.create(disk, report, [])
        snapshot.dmesg = lines
        try:
            self.store.save_run(snapshot)
        except Exception as exc:
            self.log_console.appendPlainText(f"History save failed: {exc}")
        self.worker_status.setText(f"SMART ready · {report.badge.value} · {report.score}/100")

    def _smart_error(self, path: str, message: str) -> None:
        self._smart_loading.discard(path)
        self.worker_status.setText(f"SMART unavailable on {path}")
        self.log_console.appendPlainText(message)
        if self.selected_disk() and self.selected_disk().path == path:
            self.smart_summary.setText(message)
        if self.smoke_test:
            self._show_error(message)

    @staticmethod
    def _self_test_values(entry: dict) -> tuple[str, str, str, str]:
        def text(key: str) -> str:
            value = entry.get(key, "")
            if isinstance(value, dict):
                value = value.get("string", value.get("value", ""))
            return "" if value is None else str(value)

        hours = text("lifetime_hours")
        date = text("timestamp") or (f"{hours} h" if hours else "—")
        test_type = text("type") or text("self_test_code") or "—"
        status = text("status") or text("self_test_result") or "—"
        remaining = f"{text('remaining_percent')}%" if text("remaining_percent") else "—"
        return date, test_type, status, remaining

    def _show_smart(self, disk: DeviceInfo, report: SmartReport | None) -> None:
        self.health_gauge.set_report(report)
        self.smart_table.set_report(report)
        self.dmesg_view.setPlainText("\n".join(self.kernel_cache.get(disk.path, [])))
        self.error_table.setRowCount(0)
        self.selftest_table.setRowCount(len(report.self_test_log) if report else 0)
        if report:
            for row, entry in enumerate(report.self_test_log):
                for column, value in enumerate(self._self_test_values(entry)):
                    self.selftest_table.setItem(row, column, QTableWidgetItem(value))
            if self.mock and report.self_test_log:
                self.smoke_smart_verified = True
        if not report:
            self.quick_verdict.setText("Health has not been read yet.")
            return
        findings = "\n".join(f"• {item.title}: {item.detail}" for item in report.findings)
        self.smart_summary.setText(f"{report.badge.value} · {report.score}/100\n{findings or 'No SMART anomalies detected.'}")
        self.quick_verdict.setText(f"{report.badge.value}: {findings or 'No SMART anomalies detected.'}")
        self.error_table.setRowCount(len(report.error_log))
        for row, error in enumerate(report.error_log):
            for column, value in enumerate((error.timestamp, error.error_type, error.lba, error.detail)):
                self.error_table.setItem(row, column, QTableWidgetItem(value))

    def _benchmark_partition(self, disk: DeviceInfo) -> DeviceInfo | None:
        selected = self.sidebar.selected_device()
        if selected and selected.type == "part" and selected.role == "data":
            return selected
        return next((part for part in disk.children if part.write_test_allowed), None) or next(
            (part for part in disk.children if part.role == "data" and part.fstype), None)

    def _settings(self) -> dict:
        return {"preset": self.preset_combo.currentText(), "file_size_mb": self.size_spin.value(),
                "block_size": self.block_combo.currentText(), "runtime": self.runtime_spin.value()}

    def start_benchmark(self) -> None:
        if self.active_thread:
            return
        disk = self.selected_disk()
        partition = self._benchmark_partition(disk) if disk else None
        if not disk or not partition:
            self._show_error("Select a disk with a data partition. Root, EFI, boot and swap partitions are blocked.")
            return
        settings = self._settings()
        self.charts.clear()
        self.results_table.set_results([])
        self.log_console.appendPlainText(f"Target: {partition.path} at {partition.mountpoint or 'temporary verified mount'}")
        self.benchmark_progress.setValue(0)
        thread = BenchmarkThread(self.benchmark, self.client, partition, **settings)
        thread.progress.connect(self._benchmark_progress)
        thread.sample.connect(self.charts.add_sample)
        thread.log.connect(self.log_console.appendPlainText)
        thread.result.connect(lambda results, path=disk.path: self._benchmark_ready(path, results))
        self._start_heavy(thread, f"Benchmarking {disk.path}")

    def _benchmark_progress(self, done: int, total: int, name: str) -> None:
        self.benchmark_progress.setValue(int(done / total * 100) if total else 0)
        self.worker_status.setText(f"fio {done}/{total} · {name}")

    def _benchmark_ready(self, path: str, results: list) -> None:
        self.results_cache[path] = results
        if self.selected_disk() and self.selected_disk().path == path:
            self.results_table.set_results(results)
        self.benchmark_progress.setValue(100)
        disk = next(item for item in self.devices if item.path == path)
        run = RunRecord.create(disk, self.smart_cache.get(path), results)
        run.dmesg = self.kernel_cache.get(path, [])
        self.current_run = run
        try:
            self.store.save_run(run)
        except Exception as exc:
            self.log_console.appendPlainText(f"History save failed: {exc}")
        self.log_console.appendPlainText(f"Completed {len(results)} fio phases. Results saved to history.")

    def start_batch(self, devices: list[DeviceInfo]) -> None:
        if self.active_thread:
            return
        if not devices:
            self._show_error("No queued disk has an eligible data partition.")
            return
        partitions = {}
        for disk in devices:
            partition = next((part for part in disk.children if part.write_test_allowed), None) or next(
                (part for part in disk.children if part.role == "data" and part.fstype), None)
            if not partition:
                self._show_error(f"{disk.model} has no eligible data partition; remove it from the queue.")
                return
            partitions[disk.path] = partition
        thread = BatchThread(self.smart_service, self.benchmark, self.reporter, self.store,
                             self.client, devices, partitions, self._settings(),
                             smart_factory=mock_smart if self.mock else None)
        thread.progress.connect(self._benchmark_progress)
        thread.sample.connect(self.charts.add_sample)
        thread.log.connect(self.log_console.appendPlainText)
        thread.batch_progress.connect(lambda index, total, name: self.worker_status.setText(f"Batch {index}/{total} · {name}"))
        thread.result.connect(self._batch_ready)
        self._start_heavy(thread, f"Batch queue · {len(devices)} devices")

    def _batch_ready(self, artifacts: list) -> None:
        if artifacts:
            self._report_ready(artifacts[-1]["artifacts"])
        self.log_console.appendPlainText(f"Batch complete: {len(artifacts)} independent PDF reports generated.")

    def start_self_test(self, test_type: str) -> None:
        if self.active_thread:
            return
        disk = self.selected_disk()
        if not disk:
            self._show_error("Select a physical disk first.")
            return
        self.smart_service.mock_report = mock_smart(disk.path) if self.mock else None
        self.selftest_progress.setValue(0)
        self.selftest_remaining.setText("Starting self-test…")
        thread = SelfTestThread(self.smart_service, disk, test_type)
        thread.progress.connect(self._selftest_progress)
        thread.result.connect(lambda report, path=disk.path: self._smart_ready(path, report, "\n".join(self.kernel_cache.get(path, []))))
        self._start_heavy(thread, f"SMART {test_type} self-test · {disk.path}")

    def _selftest_progress(self, done_percent: int) -> None:
        self.selftest_progress.setValue(done_percent)
        self.selftest_remaining.setText(f"{max(0, 100 - done_percent)}% remaining")

    def generate_report(self) -> None:
        if self.active_thread:
            return
        disk = self.selected_disk()
        if not disk:
            self._show_error("Select a device before generating its report.")
            return
        run = RunRecord.create(disk, self.smart_cache.get(disk.path), self.results_cache.get(disk.path, []))
        run.dmesg = self.kernel_cache.get(disk.path, [])
        self.current_run = run
        thread = ReportThread(self.reporter, self.store, run)
        thread.result.connect(self._report_ready)
        self._start_heavy(thread, f"Rendering PDF · {disk.model}")

    def _report_ready(self, artifacts: dict) -> None:
        self.smoke_report_verified = True
        self.last_report = artifacts["pdf"]
        self.report_link.setToolTip(self.last_report)
        self.report_link.setVisible(True)
        self.worker_status.setText(f"Report ready · {artifacts['renderer']}")
        self.log_console.appendPlainText(f"PDF: {self.last_report}\nJSON: {artifacts['json']}\nCSV: {artifacts['csv']}")

    def open_report(self, _link: str = "") -> None:
        if self.last_report:
            QProcess.startDetached("xdg-open", [self.last_report])

    def refresh_history(self) -> None:
        try:
            rows = self.store.list_runs()
        except Exception as exc:
            self.log_console.appendPlainText(f"History unavailable: {exc}")
            return
        self.history_table.setRowCount(len(rows))
        current_a, current_b = self.run_a.currentData(), self.run_b.currentData()
        self.run_a.clear()
        self.run_b.clear()
        for row, run in enumerate(rows):
            values = [run["started_at"], f"{run['model']} ({run['serial']})", run["last_node"], run["kind"],
                      run["score"] if run["score"] is not None else "—", run["id"][:12]]
            for column, value in enumerate(values):
                self.history_table.setItem(row, column, QTableWidgetItem(str(value)))
            label = f"{run['started_at'][:19]} · {run['model']} · {run['score'] if run['score'] is not None else 'bench'}"
            self.run_a.addItem(label, run["id"])
            self.run_b.addItem(label, run["id"])
        if current_a:
            self.run_a.setCurrentIndex(max(0, self.run_a.findData(current_a)))
        if current_b:
            self.run_b.setCurrentIndex(max(0, self.run_b.findData(current_b)))
        elif len(rows) > 1:
            self.run_b.setCurrentIndex(1)

    def compare_runs(self) -> None:
        first, second = self.run_a.currentData(), self.run_b.currentData()
        if not first or not second or first == second:
            self._show_error("Choose two different saved runs.")
            return
        thread = FunctionThread(lambda: self.store.compare_runs(first, second))
        thread.result.connect(self.compare_view.set_comparison)
        self._track(thread)

    def _start_heavy(self, thread, status: str) -> None:
        self.active_thread = thread
        self._set_busy(True)
        self.worker_status.setText(status)
        self._track(thread)

    def _track(self, thread) -> None:
        self._threads.add(thread)
        thread.error.connect(self._show_error)
        thread.finished.connect(lambda: self._thread_finished(thread))
        thread.start()

    def _thread_finished(self, thread) -> None:
        self._threads.discard(thread)
        if self.smoke_test and isinstance(thread, BenchmarkThread) and thread.cancelled:
            self.smoke_cancel_verified = True
        if self.active_thread is thread:
            self.active_thread = None
            self._set_busy(False)
            if not self.worker_status.text().startswith("Report ready"):
                self.worker_status.setText("Ready")
            self.refresh_history()
        thread.deleteLater()

    def _set_busy(self, busy: bool) -> None:
        for action in (self.run_action, self.smart_action, self.report_action):
            action.setEnabled(not busy)
        self.run_button.setEnabled(not busy)
        self.sidebar.batch_button.setEnabled(not busy)
        self.cancel_action.setEnabled(busy)

    def cancel_job(self) -> None:
        if self.active_thread:
            self.active_thread.cancelled = True
            self.worker_status.setText("Cancelling and cleaning up…")
            self.log_console.appendPlainText("Cancellation requested; terminating fio and removing temporary files.")
            self.benchmark.cancel()
            self.client.cancel()

    def _show_error(self, message: str) -> None:
        self.worker_status.setText("Error")
        self.log_console.appendPlainText(f"ERROR: {message}")
        if self.smoke_test:
            self.smoke_failed = True
            print(f"UI_SMOKE_ERROR: {message}", flush=True)
        else:
            QMessageBox.critical(self, "DiskPulse Pro", message)

    def toggle_theme(self) -> None:
        self.dark = not self.dark
        self.settings.setValue("darkTheme", self.dark)
        apply_theme(self._application(), self.dark)
        self.charts.set_dark(self.dark)
        self.compare_view.set_dark(self.dark)
        self.theme_action.setText("Light Theme" if self.dark else "Dark Theme")

    def _smoke_start(self) -> None:
        for index in range(self.tabs.count()):
            self.tabs.setCurrentIndex(index)
        self.tabs.setCurrentIndex(1)
        if len(self.devices) > 1:
            self.sidebar.select_path(self.devices[1].path)
        self.preset_combo.setCurrentText("Auto Multi-Block Sweep")
        self.start_benchmark()
        QTimer.singleShot(350, self.cancel_job)
        QTimer.singleShot(900, self._smoke_quick_run)
        QTimer.singleShot(2400, self.generate_report)
        QTimer.singleShot(3300, self._smoke_light)
        QTimer.singleShot(4200, self._smoke_dark)
        QTimer.singleShot(5100, self.close)

    def _smoke_quick_run(self) -> None:
        self.preset_combo.setCurrentText("Quick Standard")
        self.start_benchmark()

    def _smoke_light(self) -> None:
        if self.dark:
            self.toggle_theme()
        self._save_screenshot("ui-light.png")

    def _smoke_dark(self) -> None:
        if not self.dark:
            self.toggle_theme()
        self._save_screenshot("ui-dark.png")

    def _save_screenshot(self, name: str) -> None:
        target = Path.cwd() / "artifacts"
        target.mkdir(exist_ok=True)
        self.grab().save(str(target / name))

    def closeEvent(self, event) -> None:
        self.hotplug.stop()
        self.hotplug_timer.stop()
        self.benchmark.cancel()
        self.client.cancel()
        for thread in list(self._threads):
            thread.wait(10_000)
        if self.smoke_test:
            if not self.smoke_cancel_verified:
                self.smoke_failed = True
                print("UI_SMOKE_ERROR: cancellation did not finish", flush=True)
            if not self.smoke_report_verified:
                self.smoke_failed = True
                print("UI_SMOKE_ERROR: PDF report did not finish", flush=True)
            if not self.smoke_smart_verified:
                self.smoke_failed = True
                print("UI_SMOKE_ERROR: self-test log did not populate", flush=True)
            if not self.smoke_failed:
                print("UI_SMOKE_OK", flush=True)
        event.accept()
