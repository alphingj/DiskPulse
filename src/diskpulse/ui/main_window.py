"""DiskPulse Pro main window and non-blocking job coordination."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QProcess, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSpinBox, QSplitter, QStatusBar, QSystemTrayIcon,
    QTabWidget, QTableWidget, QTableWidgetItem, QToolBar, QVBoxLayout, QWidget,
)

from diskpulse.core.baselines import compare_to_baseline
from diskpulse.core.benchmark import PRESETS, BenchmarkService
from diskpulse.core.cable import diagnose_connection
from diskpulse.core.client import PrivilegedClient
from diskpulse.core.discovery import DiscoveryService, HotplugMonitor
from diskpulse.core.log import vlog
from diskpulse.core.mock import MockPrivilegedClient, mock_devices, mock_smart
from diskpulse.core.models import DeviceInfo, RunRecord, SmartReport
from diskpulse.core.pdf_report import ReportGenerator
from diskpulse.core.preflight import check_dependencies
from diskpulse.core.risk import plain_verdict
from diskpulse.core.smart import SmartService, filter_dmesg, parse_smartctl
from diskpulse.core.storage import HistoryStore
from diskpulse.core.temperature import temperature_analytics
from diskpulse.core.trends import attribute_deltas, predict_threshold
from diskpulse.ui.themes.theme import apply_theme
from diskpulse.ui.tray import TrayIcon
from diskpulse.ui.wizard import FirstRunWizard
from diskpulse.ui.widgets.cards import Card, MetricCard, StatusPill
from diskpulse.ui.widgets.block_map import BlockMapWidget
from diskpulse.ui.widgets.compare_view import CompareView
from diskpulse.ui.widgets.device_sidebar import DeviceSidebar, capacity
from diskpulse.ui.widgets.health_gauge import HealthGauge
from diskpulse.ui.widgets.history_graph import HistoryGraph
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
        self.baseline_cache: dict[str, dict] = {}
        self.current_run: RunRecord | None = None
        self.active_thread = None
        self._threads: set = set()
        self._smart_loading: set[str] = set()
        self._pending_smart: str | None = None
        self._discovery_thread = None
        self.settings = QSettings("DiskPulse", "DiskPulse Pro")
        self.dark = self.settings.value("darkTheme", True, type=bool)
        self.expert_mode = self.settings.value("expertMode", True, type=bool)
        self.setWindowTitle("DiskPulse Pro" + (" — MOCK MODE" if mock else ""))
        self.resize(1480, 940)
        self.setMinimumSize(1180, 760)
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
        self.helper_status.setText("Mock helper" if mock else "Helper: on demand")
        if not mock:
            preflight = FunctionThread(check_dependencies)
            preflight.result.connect(self._preflight_ready)
            self._track(preflight)
        apply_theme(self._application(), self.dark)
        self.charts.set_dark(self.dark)
        self.compare_view.set_dark(self.dark)
        self.history_graph.set_dark(self.dark)
        self.block_map.set_dark(self.dark)
        self.health_gauge.set_dark(self.dark)
        self.smart_table.set_dark(self.dark)
        self.sidebar.set_dark(self.dark)
        self._apply_mode()
        self.tray = None
        self._setup_tray()
        if not mock and not smoke_test and self.settings.value("firstRun", True, type=bool):
            QTimer.singleShot(0, self._show_wizard)
        self.refresh_devices()
        if smoke_test:
            QTimer.singleShot(400, self._smoke_start)
        vlog(f"MainWindow ready mock={mock} smoke={smoke_test} dark={self.dark}", prefix="ui")

    @staticmethod
    def _application():
        from PyQt6.QtWidgets import QApplication
        return QApplication.instance()

    def _set_status(self, text: str, state: str = "neutral") -> None:
        self.worker_status.set_state(text, state)

    def _scroll_tab(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        page.setObjectName("tabPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("scrollArea")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("tabPage")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page, layout

    def _build_ui(self) -> None:
        toolbar = QToolBar("Actions")
        toolbar.setObjectName("topBar")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)

        brand = QWidget()
        brand.setObjectName("brandBlock")
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(10)
        mark = QLabel("DP")
        mark.setObjectName("brandMark")
        mark.setFixedSize(34, 34)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel("DiskPulse Pro")
        title.setObjectName("brandTitle")
        subtitle = QLabel("Storage diagnostics")
        subtitle.setObjectName("brandSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        brand_layout.addWidget(mark)
        brand_layout.addLayout(titles)
        toolbar.addWidget(brand)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)

        self.run_action = QAction("Run Benchmark", self)
        self.run_action.setToolTip("Run the selected benchmark preset on the chosen data partition")
        self.run_action.triggered.connect(self.start_benchmark)
        self.smart_action = QAction("Run SMART Short Test", self)
        self.smart_action.setToolTip("Start a non-destructive short SMART self-test")
        self.smart_action.triggered.connect(lambda: self.start_self_test("short"))
        self.report_action = QAction("Generate PDF Report", self)
        self.report_action.setToolTip("Render the current device report as PDF, JSON and CSV")
        self.report_action.triggered.connect(self.generate_report)
        self.compare_action = QAction("Compare History", self)
        self.compare_action.setToolTip("Open saved runs and compare matching workloads")
        self.compare_action.triggered.connect(lambda: self.tabs.setCurrentIndex(3))
        self.cancel_action = QAction("Cancel Active Job", self)
        self.cancel_action.setToolTip("Stop fio, clean temporary files and return to idle")
        self.cancel_action.triggered.connect(self.cancel_job)
        self.cancel_action.setEnabled(False)
        self.theme_action = QAction("Light Theme" if self.dark else "Dark Theme", self)
        self.theme_action.triggered.connect(self.toggle_theme)
        for action in (self.run_action, self.smart_action, self.report_action,
                       self.compare_action, self.cancel_action):
            toolbar.addAction(action)
        toolbar.addSeparator()
        toolbar.addAction(self.theme_action)
        for action, name in (
            (self.run_action, "primaryAction"),
            (self.smart_action, "secondaryAction"),
            (self.report_action, "secondaryAction"),
            (self.compare_action, "ghostAction"),
            (self.cancel_action, "dangerAction"),
            (self.theme_action, "ghostAction"),
        ):
            widget = toolbar.widgetForAction(action)
            if widget is not None:
                widget.setObjectName(name)

        self.sidebar = DeviceSidebar()
        self.sidebar.device_selected.connect(self.select_device)
        self.sidebar.refresh_requested.connect(self.refresh_devices)
        self.sidebar.batch_requested.connect(self.start_batch)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("workspaceTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._overview_tab(), "Overview")
        self.tabs.addTab(self._benchmark_tab(), "Benchmarks")
        self.tabs.addTab(self._smart_tab(), "SMART and Health")
        self.tabs.addTab(self._history_tab(), "History and Compare")
        self.tabs.addTab(self._fleet_tab(), "Fleet")
        self.tabs.addTab(self._block_map_tab(), "Block Map")
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("mainSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.sidebar)
        splitter.addWidget(self.tabs)
        splitter.setSizes([420, 1060])
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)

    def _build_statusbar(self) -> None:
        status = QStatusBar()
        status.setObjectName("statusBar")
        self.setStatusBar(status)
        self.worker_status = StatusPill("Starting discovery…", "busy")
        status.addWidget(self.worker_status, 1)
        self.helper_status = QLabel("Helper: on demand")
        self.helper_status.setObjectName("statusItem")
        self.hotplug_status = QLabel("Hotplug: starting")
        self.hotplug_status.setObjectName("statusItem")
        self.report_link = QLabel('<a href="">Open report</a>')
        self.report_link.setObjectName("reportLink")
        self.report_link.setVisible(False)
        self.report_link.linkActivated.connect(self.open_report)
        self.mode_button = QPushButton("Beginner Mode" if self.expert_mode else "Expert Mode")
        self.mode_button.setObjectName("ghostButton")
        self.mode_button.clicked.connect(self.toggle_mode)
        status.addPermanentWidget(self.mode_button)
        status.addPermanentWidget(self.hotplug_status)
        status.addPermanentWidget(self.helper_status)
        status.addPermanentWidget(self.report_link)
        self.last_report = ""

    def _overview_tab(self) -> QWidget:
        page = QWidget()
        page.setObjectName("tabPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("scrollArea")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("tabPage")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)

        hero = QFrame()
        hero.setObjectName("heroCard")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(20, 18, 20, 18)
        hero_layout.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(4)
        self.overview_title = QLabel("Select a storage device")
        self.overview_title.setObjectName("heroTitle")
        self.overview_subtitle = QLabel("Choose a disk or partition from the sidebar.")
        self.overview_subtitle.setObjectName("heroSubtitle")
        self.quick_verdict = QLabel("Health has not been read yet.")
        self.quick_verdict.setObjectName("heroVerdict")
        self.quick_verdict.setWordWrap(True)
        left.addWidget(self.overview_title)
        left.addWidget(self.overview_subtitle)
        left.addWidget(self.quick_verdict)
        hero_layout.addLayout(left, 1)
        right = QVBoxLayout()
        right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        right.setSpacing(2)
        self.overview_badge = StatusPill("HEALTH NOT READ", "neutral")
        self.overview_score = QLabel("—")
        self.overview_score.setObjectName("heroScore")
        self.overview_score.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(self.overview_badge, 0, Qt.AlignmentFlag.AlignRight)
        right.addWidget(self.overview_score)
        hero_layout.addLayout(right)
        layout.addWidget(hero)

        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        self.metric_cards: dict[str, MetricCard] = {}
        for label, hint in (
            ("Capacity", "Reported size"),
            ("Bus", "Transport"),
            ("USB link", "Negotiated link"),
            ("Temperature", "Current drive temp"),
            ("Power-on hours", "SMART lifetime"),
            ("Firmware", "Device revision"),
        ):
            card = MetricCard(label, hint)
            self.metric_cards[label] = card
            metrics.addWidget(card, 1)
        layout.addLayout(metrics)

        lower = QHBoxLayout()
        lower.setSpacing(16)
        identity_card = Card("Identity", "Hardware and device-node details")
        self.identity_form = QFormLayout()
        self.identity_form.setHorizontalSpacing(18)
        self.identity_form.setVerticalSpacing(8)
        self.identity_values: dict[str, QLabel] = {}
        for label in ("Model", "Serial", "Device node", "Capacity", "Bus", "USB link", "Firmware"):
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setWordWrap(True)
            self.identity_values[label] = value
            self.identity_form.addRow(label, value)
        identity_card.addLayout(self.identity_form)
        lower.addWidget(identity_card, 1)
        usb_card = Card("USB topology", "Negotiated link and port path")
        self.usb_topology = QPlainTextEdit()
        self.usb_topology.setReadOnly(True)
        self.usb_topology.setMinimumHeight(150)
        self.usb_topology.setMaximumHeight(190)
        usb_card.addWidget(self.usb_topology)
        lower.addWidget(usb_card, 1)
        layout.addLayout(lower)

        partition_card = Card("Partitions and write policy", "Only writable data partitions can run write benchmarks.")
        self.partition_table = QTableWidget(0, 6)
        self.partition_table.setHorizontalHeaderLabels(
            ["Partition", "Filesystem", "UUID", "Mountpoint", "Role", "Write test"]
        )
        self.partition_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.partition_table.verticalHeader().setVisible(False)
        self.partition_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.partition_table.setAlternatingRowColors(True)
        self.partition_table.setMinimumHeight(180)
        partition_card.addWidget(self.partition_table, 1)
        layout.addWidget(partition_card, 1)

        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page

    def _benchmark_tab(self) -> QWidget:
        page, layout = self._scroll_tab()

        controls_card = Card("Benchmark configuration", "File-based direct I/O on the selected data partition.")
        controls = QHBoxLayout()
        controls.setSpacing(12)

        def field(label: str, widget: QWidget) -> QVBoxLayout:
            box = QVBoxLayout()
            box.setSpacing(4)
            caption = QLabel(label)
            caption.setObjectName("fieldLabel")
            box.addWidget(caption)
            box.addWidget(widget)
            return box

        self.preset_combo = QComboBox()
        self.preset_combo.addItems(PRESETS)
        self.preset_combo.currentTextChanged.connect(self._preset_changed)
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
        self.run_button.setObjectName("primaryButton")
        self.run_button.clicked.connect(self.start_benchmark)
        controls.addLayout(field("Preset", self.preset_combo), 2)
        controls.addLayout(field("File size", self.size_spin), 1)
        controls.addLayout(field("Block", self.block_combo), 1)
        controls.addLayout(field("Runtime", self.runtime_spin), 1)
        controls.addWidget(self.run_button, 0, Qt.AlignmentFlag.AlignBottom)
        controls_card.addLayout(controls)
        self.preset_hint = QLabel("")
        self.preset_hint.setObjectName("cardSubtitle")
        self.preset_hint.setWordWrap(True)
        controls_card.addWidget(self.preset_hint)
        layout.addWidget(controls_card)

        progress_card = Card()
        progress_row = QHBoxLayout()
        progress_row.setSpacing(12)
        self.benchmark_progress = QProgressBar()
        self.benchmark_progress.setRange(0, 100)
        self.benchmark_progress.setValue(0)
        self.benchmark_phase_label = QLabel("Idle")
        self.benchmark_phase_label.setObjectName("mutedLabel")
        progress_row.addWidget(self.benchmark_progress, 1)
        progress_row.addWidget(self.benchmark_phase_label)
        progress_card.addLayout(progress_row)
        layout.addWidget(progress_card)

        charts_card = Card("Live telemetry", "Throughput and completion latency from fio interval logs.")
        self.charts = LiveCharts()
        charts_card.addWidget(self.charts, 1)
        charts_card.setMinimumHeight(300)
        layout.addWidget(charts_card, 2)

        results_card = Card("Results", "All six performance units plus latency percentiles.")
        self.results_table = ResultsTable()
        results_card.addWidget(self.results_table, 1)
        results_card.setMinimumHeight(220)
        layout.addWidget(results_card, 1)

        log_card = Card("Activity log", "fio phase transitions, helper messages and report paths.")
        self.log_console = QPlainTextEdit()
        self.log_console.setReadOnly(True)
        self.log_console.setMaximumBlockCount(2000)
        self.log_console.setMinimumHeight(140)
        log_card.addWidget(self.log_console, 1)
        log_card.setMinimumHeight(190)
        layout.addWidget(log_card, 1)
        self._preset_changed(self.preset_combo.currentText())
        return page

    def _smart_tab(self) -> QWidget:
        page, layout = self._scroll_tab()

        top = QHBoxLayout()
        top.setSpacing(16)
        gauge_card = Card("Health score", "Deterministic SMART risk score")
        self.health_gauge = HealthGauge()
        gauge_card.addWidget(self.health_gauge, 1)
        top.addWidget(gauge_card, 0)
        summary_card = Card("Health summary", "Findings and self-test controls")
        self.smart_summary = QLabel("Select a device to read SMART health.")
        self.smart_summary.setObjectName("cardSubtitle")
        self.smart_summary.setWordWrap(True)
        summary_card.addWidget(self.smart_summary)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        short = QPushButton("Start Short Self-Test")
        short.setObjectName("secondaryButton")
        short.clicked.connect(lambda: self.start_self_test("short"))
        long = QPushButton("Start Long Self-Test")
        long.setObjectName("secondaryButton")
        long.clicked.connect(lambda: self.start_self_test("long"))
        long.setToolTip("Non-destructive, but may take hours. Cancelling the UI poll does not abort the drive's internal test.")
        conveyance = QPushButton("Start Conveyance Test")
        conveyance.setObjectName("secondaryButton")
        conveyance.clicked.connect(lambda: self.start_self_test("conveyance"))
        conveyance.setToolTip("Checks whether the drive was damaged during transport. Usually quick.")
        buttons.addWidget(short)
        buttons.addWidget(long)
        buttons.addWidget(conveyance)
        buttons.addStretch(1)
        summary_card.addLayout(buttons)
        selftest_row = QHBoxLayout()
        selftest_row.setSpacing(10)
        self.selftest_progress = QProgressBar()
        self.selftest_progress.setRange(0, 100)
        self.selftest_progress.setValue(0)
        self.selftest_remaining = QLabel("No self-test running")
        self.selftest_remaining.setObjectName("mutedLabel")
        selftest_row.addWidget(self.selftest_progress, 1)
        selftest_row.addWidget(self.selftest_remaining)
        summary_card.addLayout(selftest_row)
        top.addWidget(summary_card, 1)
        layout.addLayout(top)

        selftest_card = Card("Self-test log", "Parsed from smartctl self-test history.")
        self.selftest_table = QTableWidget(0, 4)
        self.selftest_table.setHorizontalHeaderLabels(["Date / hours", "Type", "Status", "Remaining"])
        self.selftest_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.selftest_table.verticalHeader().setVisible(False)
        self.selftest_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.selftest_table.setAlternatingRowColors(True)
        self.selftest_table.setMinimumHeight(110)
        selftest_card.addWidget(self.selftest_table, 1)
        selftest_card.setMinimumHeight(180)
        layout.addWidget(selftest_card, 1)

        attributes_card = Card("SMART attributes", "Warning and critical rows are highlighted.")
        self.smart_table = SmartTable()
        attributes_card.addWidget(self.smart_table, 1)
        attributes_card.setMinimumHeight(240)
        layout.addWidget(attributes_card, 2)

        error_card = Card("Device error log", "ATA or NVMe errors recorded by the drive.")
        self.error_table = QTableWidget(0, 4)
        self.error_table.setHorizontalHeaderLabels(["Timestamp", "Type", "LBA", "Detail"])
        self.error_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.error_table.verticalHeader().setVisible(False)
        self.error_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.error_table.setAlternatingRowColors(True)
        self.error_table.setMinimumHeight(100)
        error_card.addWidget(self.error_table, 1)
        error_card.setMinimumHeight(170)
        layout.addWidget(error_card, 1)

        kernel_card = Card("Kernel and USB diagnostics", "Filtered dmesg evidence for this device.")
        self.dmesg_view = QPlainTextEdit()
        self.dmesg_view.setReadOnly(True)
        self.dmesg_view.setMinimumHeight(100)
        kernel_card.addWidget(self.dmesg_view, 1)
        kernel_card.setMinimumHeight(170)
        layout.addWidget(kernel_card, 1)
        return page

    def _history_tab(self) -> QWidget:
        page, layout = self._scroll_tab()

        runs_card = Card("Saved runs", "History is stored locally in SQLite.")
        header = QHBoxLayout()
        header.addStretch(1)
        refresh = QPushButton("Refresh History")
        refresh.setObjectName("secondaryButton")
        refresh.clicked.connect(self.refresh_history)
        header.addWidget(refresh)
        runs_card.addLayout(header)
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels(["Date", "Device", "Node", "Kind", "Score", "Run ID"])
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.setMinimumHeight(180)
        runs_card.addWidget(self.history_table, 1)
        runs_card.setMinimumHeight(260)
        layout.addWidget(runs_card, 1)

        history_card = Card("Health history", "Reallocated sectors, temperature and power-on hours per disk.")
        self.history_graph = HistoryGraph()
        history_card.addWidget(self.history_graph, 1)
        history_card.setMinimumHeight(260)
        layout.addWidget(history_card, 1)

        compare_card = Card("Compare runs", "Match workloads by preset and phase name.")
        selectors = QHBoxLayout()
        selectors.setSpacing(10)
        self.run_a = QComboBox()
        self.run_b = QComboBox()
        compare = QPushButton("Compare Selected Runs")
        compare.setObjectName("primaryButton")
        compare.clicked.connect(self.compare_runs)
        selectors.addWidget(QLabel("Run A"))
        selectors.addWidget(self.run_a, 1)
        selectors.addWidget(QLabel("Run B"))
        selectors.addWidget(self.run_b, 1)
        selectors.addWidget(compare)
        compare_card.addLayout(selectors)
        self.compare_view = CompareView()
        compare_card.addWidget(self.compare_view, 1)
        compare_card.setMinimumHeight(420)
        layout.addWidget(compare_card, 2)
        return page

    def _fleet_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        card = Card("Fleet overview", "All discovered drives with health, age, last scan and trend.")
        self.fleet_table = QTableWidget(0, 8)
        self.fleet_table.setHorizontalHeaderLabels(
            ["Device", "Model", "Serial", "Health", "Score", "Temp", "Last scan", "Trend"]
        )
        self.fleet_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.fleet_table.verticalHeader().setVisible(False)
        self.fleet_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fleet_table.setAlternatingRowColors(True)
        self.fleet_table.setMinimumHeight(360)
        card.addWidget(self.fleet_table, 1)
        layout.addWidget(card, 1)
        return page

    def refresh_fleet(self) -> None:
        if not hasattr(self, "fleet_table"):
            return
        self.fleet_table.setRowCount(len(self.devices))
        for row, disk in enumerate(self.devices):
            report = self.smart_cache.get(disk.path)
            trend = "—"
            last_scan = "—"
            if disk.serial:
                try:
                    history = self.store.smart_history(disk.serial)
                except Exception:
                    history = []
                if history:
                    last_scan = str(history[-1].get("started_at", ""))[:19]
                    if len(history) >= 2:
                        old_score = history[-2].get("score")
                        new_score = history[-1].get("score")
                        if old_score is not None and new_score is not None:
                            trend = "up" if new_score > old_score else "down" if new_score < old_score else "stable"
            values = [
                disk.path,
                disk.model,
                disk.serial or "—",
                report.badge.value if report else "Not read",
                str(report.score) if report else "—",
                f"{report.temperature}°C" if report and report.temperature is not None else "—",
                last_scan,
                trend,
            ]
            for column, value in enumerate(values):
                self.fleet_table.setItem(row, column, QTableWidgetItem(value))
        self.fleet_table.resizeRowsToContents()

    def _block_map_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        controls_card = Card("Block scan", "Non-destructive read scan with latency and failed-region map.")
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(QLabel("Scan limit"))
        self.scan_max_spin = QSpinBox()
        self.scan_max_spin.setRange(16, 4096)
        self.scan_max_spin.setValue(256)
        self.scan_max_spin.setSuffix(" MiB")
        row.addWidget(self.scan_max_spin)
        self.scan_button = QPushButton("Scan Selected Device")
        self.scan_button.setObjectName("primaryButton")
        self.scan_button.clicked.connect(self.start_block_scan)
        row.addWidget(self.scan_button)
        row.addStretch(1)
        controls_card.addLayout(row)
        self.scan_status = QLabel("Select a disk and run a read scan to map slow or failed blocks.")
        self.scan_status.setObjectName("cardSubtitle")
        self.scan_status.setWordWrap(True)
        controls_card.addWidget(self.scan_status)
        layout.addWidget(controls_card)

        map_card = Card("Block map", "Teal = normal, amber = slow, red = failed read.")
        self.block_map = BlockMapWidget()
        map_card.addWidget(self.block_map, 1)
        map_card.setMinimumHeight(320)
        layout.addWidget(map_card, 2)

        summary_card = Card("Scan summary")
        self.scan_summary = QLabel("No scan yet.")
        self.scan_summary.setObjectName("cardSubtitle")
        self.scan_summary.setWordWrap(True)
        summary_card.addWidget(self.scan_summary)
        layout.addWidget(summary_card)
        return page

    def start_block_scan(self) -> None:
        if self.active_thread:
            return
        disk = self.selected_disk()
        if not disk:
            self._show_error("Select a disk before running a block scan.")
            return
        max_bytes = self.scan_max_spin.value() * 1024 * 1024
        self.scan_status.setText(f"Scanning {disk.path} (read-only, up to {self.scan_max_spin.value()} MiB)…")
        self._set_status(f"Block scan · {disk.path}", "busy")
        thread = FunctionThread(lambda: self.client.read_scan(disk.path, max_bytes=max_bytes))
        thread.result.connect(self._block_scan_ready)
        self._start_heavy(thread, f"Block scan · {disk.path}")

    def _block_scan_ready(self, result: dict) -> None:
        self.block_map.set_scan(result)
        self.scan_summary.setText(
            f"{result.get('device_path', '')}: read {result.get('bytes_read', 0):,} bytes in "
            f"{result.get('chunks', 0)} chunks; p99={result.get('p99_ms', 0)} ms, "
            f"p99.9={result.get('p999_ms', 0)} ms; slow={len(result.get('slow_regions', []))}, "
            f"failed={len(result.get('failed_regions', []))}"
        )
        self.scan_status.setText("Block scan complete.")
        self._set_status("Block scan complete", "ok")

    def _preset_changed(self, preset: str) -> None:
        hints = {
            "Quick Standard": "Four short phases: sequential write/read at 1 MiB and random write/read at 4 KiB.",
            "Fixed Size": "Uses the configured file size and block size for all four phases.",
            "Custom Duration": "Uses the configured runtime per phase with the selected file size.",
            "Auto Multi-Block Sweep": "Sweeps 4K through 4096K sequential and random write/read phases.",
            "Real-World Mixed": "70% read / 30% write random mixed I/O at 4K and 64K with latency percentiles.",
        }
        self.preset_hint.setText(hints.get(preset, ""))

    def _preflight_ready(self, dependencies: list) -> None:
        missing = [item.name for item in dependencies if item.required and not item.available]
        vlog(f"preflight missing={missing}", prefix="ui")
        if missing:
            self.helper_status.setText("Helper: missing dependencies")
            self._show_error("Missing required system dependencies: " + ", ".join(missing) + ". Run install_deps.sh.")
        else:
            self.helper_status.setText("Helper: installed · dependencies OK")

    def refresh_devices(self) -> None:
        if self._discovery_thread and self._discovery_thread.isRunning():
            return
        vlog("refreshing devices", prefix="ui")
        self._set_status("Discovering block devices…", "busy")
        thread = DiscoveryThread(self.discovery)
        self._discovery_thread = thread
        thread.result.connect(self._devices_ready)
        self._track(thread)

    def _devices_ready(self, devices: list[DeviceInfo]) -> None:
        self.devices = devices
        self.sidebar.set_devices(devices)
        self._set_status(f"{len(devices)} devices · ready", "ok")
        vlog(f"devices ready count={len(devices)}", prefix="ui")
        self.refresh_history()
        self.refresh_fleet()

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
        vlog(f"selected device {disk.path} model={disk.model!r}", prefix="ui")
        self._update_overview(disk)
        self.results_table.set_results(self.results_cache.get(disk.path, []))
        self._show_smart(disk, self.smart_cache.get(disk.path))
        self._refresh_history_graph()
        if disk.path not in self.smart_cache and disk.path not in self._smart_loading:
            if self._smart_loading:
                self._pending_smart = disk.path
            else:
                self._load_smart(disk)

    def _update_overview(self, disk: DeviceInfo) -> None:
        self.overview_title.setText(disk.model)
        self.overview_subtitle.setText(f"{disk.path} · {disk.role} · {capacity(disk.size)}")
        usb = disk.usb
        values = {
            "Model": disk.model, "Serial": disk.serial or "Not exposed", "Device node": disk.path,
            "Capacity": capacity(disk.size), "Bus": (disk.tran or "Unknown").upper(),
            "USB link": f"{usb.speed_label} · {usb.driver or 'unknown driver'}" if usb else "Not USB",
            "Firmware": disk.firmware or "Not exposed",
        }
        for label, value in values.items():
            self.identity_values[label].setText(value)
        smart = self.smart_cache.get(disk.path)
        self.metric_cards["Capacity"].set_value(capacity(disk.size), f"{disk.size:,} bytes")
        self.metric_cards["Bus"].set_value((disk.tran or "Unknown").upper(), "Transport")
        self.metric_cards["USB link"].set_value(
            f"{usb.speed_label} · {usb.driver or 'unknown driver'}" if usb else "Not USB",
            "Bottleneck detected" if usb and usb.bottleneck else "Negotiated link",
        )
        self.metric_cards["Temperature"].set_value(
            f"{smart.temperature}°C" if smart and smart.temperature is not None else "—",
            "Current drive temp",
        )
        self.metric_cards["Power-on hours"].set_value(
            f"{smart.power_on_hours:,} h" if smart else "—", "SMART lifetime"
        )
        self.metric_cards["Firmware"].set_value(disk.firmware or "Not exposed", "Device revision")
        if smart:
            state = "ok" if smart.badge.value == "HEALTHY" else "busy" if smart.badge.value == "CAUTION" else "error"
            self.overview_badge.set_state(smart.badge.value, state)
            self.overview_score.setText(f"{smart.score}/100")
        else:
            self.overview_badge.set_state("HEALTH NOT READ", "neutral")
            self.overview_score.setText("—")
        self.usb_topology.setPlainText(
            (usb.topology or usb.port_path or "No USB topology for this device") if usb else "Not a USB device"
        )
        self.partition_table.setRowCount(len(disk.children))
        for row, part in enumerate(disk.children):
            policy = "Allowed" if part.write_test_allowed else part.block_reason or "Mount required; helper will verify"
            values = [part.path, part.fstype or "—", part.uuid or "—", part.mountpoint or "Not mounted", part.role, policy]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if part.role != "data":
                    item.setForeground(QColor("#f5b942" if self.dark else "#b7791f"))
                self.partition_table.setItem(row, column, item)
        self.partition_table.resizeRowsToContents()

    def _load_smart(self, disk: DeviceInfo) -> None:
        self._smart_loading.add(disk.path)
        self.smart_service.mock_report = mock_smart(disk.path) if self.mock else None
        vlog(f"loading SMART for {disk.path}", prefix="ui")
        self._set_status(f"Reading SMART from {disk.path}…", "busy")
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
            vlog(f"history save failed: {exc}", prefix="ui")
        state = "ok" if report.badge.value == "HEALTHY" else "busy" if report.badge.value == "CAUTION" else "error"
        self._set_status(f"SMART ready · {report.badge.value} · {report.score}/100", state)
        vlog(f"SMART ready {path} score={report.score} badge={report.badge.value}", prefix="ui")
        self.refresh_fleet()
        self._start_pending_smart()

    def _start_pending_smart(self) -> None:
        pending = self._pending_smart
        self._pending_smart = None
        if not pending or pending in self.smart_cache or pending in self._smart_loading:
            return
        disk = next((item for item in self.devices if item.path == pending), None)
        if disk:
            self._load_smart(disk)

    def _smart_error(self, path: str, message: str) -> None:
        self._smart_loading.discard(path)
        self._pending_smart = None
        vlog(f"SMART error {path}: {message}", prefix="ui")
        self._set_status(f"SMART unavailable on {path}", "error")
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

    def _trend_deltas(self, disk: DeviceInfo, report: SmartReport) -> dict[int, dict]:
        if not disk.serial:
            return {}
        try:
            history = self.store.smart_history(disk.serial)
        except Exception:
            return {}
        previous = None
        previous_started = ""
        for entry in reversed(history):
            raw = entry.get("smart") or {}
            if not raw:
                continue
            try:
                previous = parse_smartctl(raw, disk.path)
                previous_started = str(entry.get("started_at") or "")
                break
            except Exception:
                continue
        if previous is None:
            return {}
        days = None
        if previous_started:
            try:
                from datetime import datetime, timezone
                started = datetime.fromisoformat(previous_started.replace("Z", "+00:00"))
                days = max(0, int((datetime.now(timezone.utc) - started).total_seconds() / 86400))
            except ValueError:
                days = None
        return attribute_deltas(previous, report, days=days)

    def _failure_prediction(self, disk: DeviceInfo) -> float | None:
        if not disk.serial:
            return None
        try:
            history = self.store.smart_history(disk.serial)
        except Exception:
            return None
        points = []
        for entry in history:
            smart = entry.get("smart") or {}
            for attr in smart.get("attributes") or []:
                if isinstance(attr, dict) and int(attr.get("id", -1)) == 5:
                    points.append({
                        "timestamp": entry.get("started_at"),
                        "value": attr.get("raw_int", attr.get("raw", 0)),
                    })
                    break
        return predict_threshold(points, 100)

    def _show_smart(self, disk: DeviceInfo, report: SmartReport | None) -> None:
        self.health_gauge.set_report(report)
        self.dmesg_view.setPlainText("\n".join(self.kernel_cache.get(disk.path, [])))
        self.error_table.setRowCount(0)
        self.selftest_table.setRowCount(len(report.self_test_log) if report else 0)
        if not report:
            self.smart_table.set_report(None)
            self.quick_verdict.setText("Health has not been read yet.")
            self.smart_summary.setText("Select a device to read SMART health.")
            self.overview_badge.set_state("HEALTH NOT READ", "neutral")
            self.overview_score.setText("—")
            return
        deltas = self._trend_deltas(disk, report)
        report.trends = deltas
        report.cable_issues = diagnose_connection(report, disk)
        report.verdict = plain_verdict(report, deltas)
        self.smart_table.set_report(report, deltas, report.vendor)
        for row, entry in enumerate(report.self_test_log):
            for column, value in enumerate(self._self_test_values(entry)):
                self.selftest_table.setItem(row, column, QTableWidgetItem(value))
        if self.mock and report.self_test_log:
            self.smoke_smart_verified = True
        state = "ok" if report.badge.value == "HEALTHY" else "busy" if report.badge.value == "CAUTION" else "error"
        self.overview_badge.set_state(report.badge.value, state)
        self.overview_score.setText(f"{report.score}/100")
        self.metric_cards["Temperature"].set_value(
            f"{report.temperature}°C" if report.temperature is not None else "—", "Current drive temp"
        )
        self.metric_cards["Power-on hours"].set_value(f"{report.power_on_hours:,} h", "SMART lifetime")
        verdict = report.verdict
        findings = "\n".join(f"• {item.title}: {item.detail}" for item in report.findings)
        summary_lines = [
            f"{report.badge.value} · {report.score}/100 · {verdict.get('rating', report.risk_rating)}",
            verdict.get("sentence", ""),
            f"Why: {verdict.get('reason', '')}",
        ]
        if report.completeness.get("warning"):
            summary_lines.append(f"Data warning: {report.completeness['warning']}")
        if report.cable_issues:
            summary_lines.append(
                "Connection: " + "; ".join(issue["issue"] for issue in report.cable_issues)
            )
        if report.wear.get("remaining_life_percent") is not None:
            summary_lines.append(
                f"SSD wear: {report.wear['remaining_life_percent']}% remaining"
                + (f", estimated end {report.wear['estimated_end_date']}" if report.wear.get("estimated_end_date") else "")
            )
        weeks = self._failure_prediction(disk)
        if weeks is not None:
            summary_lines.append(
                "Reallocated sectors are already at the threshold."
                if weeks <= 0
                else f"Reallocated sectors may reach 100 in about {weeks:g} weeks."
            )
        if report.firmware_check.get("warning"):
            summary_lines.append(f"Firmware: {report.firmware_check.get('reason', '')}")
        unsafe = next((attr for attr in report.attributes if attr.id == 174), None)
        if unsafe is not None and unsafe.raw_int > 0:
            summary_lines.append(f"Unsafe shutdowns: {unsafe.raw_int}")
        if report.nvme:
            nvme_parts = []
            for key, label in (
                ("percentage_used", "used"),
                ("available_spare", "spare"),
                ("media_errors", "media errors"),
            ):
                if report.nvme.get(key) is not None:
                    nvme_parts.append(f"{label}={report.nvme[key]}")
            if nvme_parts:
                summary_lines.append("NVMe: " + ", ".join(nvme_parts))
        if report.sct_history:
            temp = temperature_analytics([
                {"temperature_c": point.get("temperature_c")} for point in report.sct_history
            ])
            summary_lines.append(
                f"Temperature history: max {temp.get('max')}°C, "
                f"{temp.get('minutes_above_warn')} samples above warning"
            )
        if findings:
            summary_lines.append(findings)
        self.smart_summary.setText("\n".join(line for line in summary_lines if line))
        self.quick_verdict.setText(f"{verdict.get('sentence', '')} {verdict.get('reason', '')}".strip())
        self.error_table.setRowCount(len(report.error_log))
        for row, error in enumerate(report.error_log):
            for column, value in enumerate((error.timestamp, error.error_type, error.lba, error.detail)):
                self.error_table.setItem(row, column, QTableWidgetItem(value))
        self.error_table.resizeRowsToContents()

    def _benchmark_partition(self, disk: DeviceInfo) -> DeviceInfo | None:
        selected = self.sidebar.selected_device()
        if selected and selected.type == "part" and selected.role == "data":
            return selected
        return next((part for part in disk.children if part.write_test_allowed), None) or next(
            (part for part in disk.children if part.role == "data" and part.fstype), None
        )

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
        vlog(f"starting benchmark disk={disk.path} partition={partition.path} settings={settings}", prefix="ui")
        self.charts.clear()
        self.results_table.set_results([])
        self.log_console.appendPlainText(f"Target: {partition.path} at {partition.mountpoint or 'temporary verified mount'}")
        self.benchmark_progress.setValue(0)
        self.benchmark_phase_label.setText("Starting…")
        thread = BenchmarkThread(self.benchmark, self.client, partition, **settings)
        thread.progress.connect(self._benchmark_progress)
        thread.sample.connect(self.charts.add_sample)
        thread.log.connect(self.log_console.appendPlainText)
        thread.result.connect(lambda results, path=disk.path: self._benchmark_ready(path, results))
        self._start_heavy(thread, f"Benchmarking {disk.path}")

    def _benchmark_progress(self, done: int, total: int, name: str) -> None:
        self.benchmark_progress.setValue(int(done / total * 100) if total else 0)
        self.benchmark_phase_label.setText(f"{name} · {done}/{total}")
        self._set_status(f"fio {done}/{total} · {name}", "busy")

    def _benchmark_ready(self, path: str, results: list) -> None:
        self.results_cache[path] = results
        if self.selected_disk() and self.selected_disk().path == path:
            self.results_table.set_results(results)
        self.benchmark_progress.setValue(100)
        self.benchmark_phase_label.setText("Completed")
        disk = next(item for item in self.devices if item.path == path)
        run = RunRecord.create(disk, self.smart_cache.get(path), results)
        run.dmesg = self.kernel_cache.get(path, [])
        self.current_run = run
        try:
            self.store.save_run(run)
        except Exception as exc:
            self.log_console.appendPlainText(f"History save failed: {exc}")
            vlog(f"history save failed: {exc}", prefix="ui")
        self.log_console.appendPlainText(f"Completed {len(results)} fio phases. Results saved to history.")
        baseline = compare_to_baseline(disk.model, results)
        self.baseline_cache[path] = baseline
        self.log_console.appendPlainText(f"Baseline: {baseline.get('note', '')}")
        self._set_status(f"Benchmark complete · {len(results)} phases", "ok")
        vlog(f"benchmark ready {path} phases={len(results)} baseline={baseline.get('note')}", prefix="ui")

    def start_batch(self, devices: list[DeviceInfo]) -> None:
        if self.active_thread:
            return
        if not devices:
            self._show_error("No queued disk has an eligible data partition.")
            return
        partitions = {}
        for disk in devices:
            partition = next((part for part in disk.children if part.write_test_allowed), None) or next(
                (part for part in disk.children if part.role == "data" and part.fstype), None
            )
            if not partition:
                self._show_error(f"{disk.model} has no eligible data partition; remove it from the queue.")
                return
            partitions[disk.path] = partition
        vlog(f"starting batch devices={[disk.path for disk in devices]}", prefix="ui")
        self.benchmark_phase_label.setText("Batch queue")
        thread = BatchThread(self.smart_service, self.benchmark, self.reporter, self.store,
                             self.client, devices, partitions, self._settings(),
                             smart_factory=mock_smart if self.mock else None)
        thread.progress.connect(self._benchmark_progress)
        thread.sample.connect(self.charts.add_sample)
        thread.log.connect(self.log_console.appendPlainText)
        thread.batch_progress.connect(lambda index, total, name: self._set_status(f"Batch {index}/{total} · {name}", "busy"))
        thread.result.connect(self._batch_ready)
        self._start_heavy(thread, f"Batch queue · {len(devices)} devices")

    def _batch_ready(self, artifacts: list) -> None:
        if artifacts:
            self._report_ready(artifacts[-1]["artifacts"])
        self.log_console.appendPlainText(f"Batch complete: {len(artifacts)} independent PDF reports generated.")
        self._set_status(f"Batch complete · {len(artifacts)} reports", "ok")
        vlog(f"batch ready reports={len(artifacts)}", prefix="ui")

    def start_self_test(self, test_type: str) -> None:
        if self.active_thread:
            return
        disk = self.selected_disk()
        if not disk:
            self._show_error("Select a physical disk first.")
            return
        vlog(f"starting {test_type} self-test on {disk.path}", prefix="ui")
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
        self._set_status(f"Self-test {done_percent}%", "busy")

    def generate_report(self) -> None:
        if self.active_thread:
            return
        disk = self.selected_disk()
        if not disk:
            self._show_error("Select a device before generating its report.")
            return
        vlog(f"generating report for {disk.path}", prefix="ui")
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
        self._set_status(f"Report ready · {artifacts['renderer']}", "ok")
        self.log_console.appendPlainText(f"PDF: {self.last_report}\nJSON: {artifacts['json']}\nCSV: {artifacts['csv']}")
        vlog(f"report ready pdf={self.last_report} renderer={artifacts['renderer']}", prefix="ui")

    def open_report(self, _link: str = "") -> None:
        if self.last_report:
            vlog(f"opening report {self.last_report}", prefix="ui")
            QProcess.startDetached("xdg-open", [self.last_report])

    def _refresh_history_graph(self) -> None:
        if not hasattr(self, "history_graph"):
            return
        disk = self.selected_disk() or (self.devices[0] if self.devices else None)
        if not disk or not disk.serial:
            self.history_graph.set_history([])
            return
        try:
            entries = self.store.smart_history(disk.serial)
        except Exception:
            entries = []
        self.history_graph.set_history(entries)

    def refresh_history(self) -> None:
        try:
            rows = self.store.list_runs()
        except Exception as exc:
            self.log_console.appendPlainText(f"History unavailable: {exc}")
            vlog(f"history unavailable: {exc}", prefix="ui")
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
        self.history_table.resizeRowsToContents()
        self.refresh_fleet()
        self._refresh_history_graph()

    def compare_runs(self) -> None:
        first, second = self.run_a.currentData(), self.run_b.currentData()
        if not first or not second or first == second:
            self._show_error("Choose two different saved runs.")
            return
        vlog(f"comparing runs {first} vs {second}", prefix="ui")
        thread = FunctionThread(lambda: self.store.compare_runs(first, second))
        thread.result.connect(self.compare_view.set_comparison)
        self._track(thread)

    def _start_heavy(self, thread, status: str) -> None:
        self.active_thread = thread
        self._set_busy(True)
        self._set_status(status, "busy")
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
                self._set_status("Ready", "ok")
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
            vlog("cancellation requested", prefix="ui")
            self.active_thread.cancelled = True
            self._set_status("Cancelling and cleaning up…", "busy")
            self.log_console.appendPlainText("Cancellation requested; terminating fio and removing temporary files.")
            self.benchmark.cancel()
            self.client.cancel()

    def _show_error(self, message: str) -> None:
        vlog(f"error: {message}", prefix="ui")
        self._set_status("Error", "error")
        self.log_console.appendPlainText(f"ERROR: {message}")
        if "Polkit" in message or "pkexec" in message:
            self.helper_status.setText("Helper: polkit error")
        if self.smoke_test:
            self.smoke_failed = True
            print(f"UI_SMOKE_ERROR: {message}", flush=True)
        else:
            QMessageBox.critical(self, "DiskPulse Pro", message)

    def _show_wizard(self) -> None:
        wizard = FirstRunWizard(self)
        wizard.exec()
        self.settings.setValue("firstRun", False)

    def _setup_tray(self) -> None:
        if self.smoke_test or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        try:
            self.tray = TrayIcon(self)
            self.tray.show()
        except Exception:
            self.tray = None

    def _apply_mode(self) -> None:
        for widget in (self.smart_table, self.error_table, self.dmesg_view, self.log_console):
            widget.setVisible(self.expert_mode)
        self.mode_button.setText("Beginner Mode" if self.expert_mode else "Expert Mode")

    def toggle_mode(self) -> None:
        self.expert_mode = not self.expert_mode
        self.settings.setValue("expertMode", self.expert_mode)
        self._apply_mode()
        vlog(f"expert_mode={self.expert_mode}", prefix="ui")

    def toggle_theme(self) -> None:
        self.dark = not self.dark
        vlog(f"theme changed dark={self.dark}", prefix="ui")
        self.settings.setValue("darkTheme", self.dark)
        apply_theme(self._application(), self.dark)
        self.charts.set_dark(self.dark)
        self.compare_view.set_dark(self.dark)
        self.history_graph.set_dark(self.dark)
        self.block_map.set_dark(self.dark)
        self.health_gauge.set_dark(self.dark)
        self.smart_table.set_dark(self.dark)
        self.sidebar.set_dark(self.dark)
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
        vlog("closing MainWindow", prefix="ui")
        if self.tray is not None:
            self.tray.hide()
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
