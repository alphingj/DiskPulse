import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from diskpulse.core.mock import mock_devices, mock_smart
from diskpulse.core.models import DeviceInfo
from diskpulse.core.pdf_report import ReportGenerator
from diskpulse.core.storage import HistoryStore
from diskpulse.ui.main_window import MainWindow
from diskpulse.ui.widgets.device_sidebar import DeviceSidebar


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_sidebar_restores_exact_path_not_substring(app):
    first = DeviceInfo("sda1", "/dev/sda1", "disk", model="First")
    second = DeviceInfo("sda", "/dev/sda", "disk", model="Second")
    devices = [first, second]
    sidebar = DeviceSidebar()
    sidebar.set_devices(devices)
    sidebar.select_path("/dev/sda")
    sidebar.set_devices(devices)
    assert sidebar.selected_device().path == "/dev/sda"


def test_smart_tab_displays_self_test_log_and_remaining_progress(app, tmp_path):
    window = MainWindow(mock=True, store=HistoryStore(tmp_path / "history.db"),
                        report_generator=ReportGenerator(tmp_path / "reports"))
    try:
        disk = mock_devices()[0]
        window._show_smart(disk, mock_smart(disk.path))
        assert window.selftest_table.rowCount() == 1
        assert window.selftest_table.item(0, 1).text() == "Short"
        assert window.selftest_table.item(0, 2).text() == "Completed without error"
        window._selftest_progress(40)
        assert window.selftest_progress.value() == 40
        assert window.selftest_remaining.text() == "60% remaining"
    finally:
        window.close()


def test_beginner_mode_hides_raw_smart_tables(app, tmp_path):
    window = MainWindow(mock=True, store=HistoryStore(tmp_path / "history.db"),
                        report_generator=ReportGenerator(tmp_path / "reports"))
    try:
        window.expert_mode = True
        window._apply_mode()
        assert not window.smart_table.isHidden()
        window.toggle_mode()
        assert window.expert_mode is False
        assert window.smart_table.isHidden()
        assert window.log_console.isHidden()
        window.toggle_mode()
        assert window.expert_mode is True
        assert not window.smart_table.isHidden()
    finally:
        window.close()


def test_fleet_tab_lists_devices(app, tmp_path):
    window = MainWindow(mock=True, store=HistoryStore(tmp_path / "history.db"),
                        report_generator=ReportGenerator(tmp_path / "reports"))
    try:
        devices = mock_devices()
        window.devices = devices
        window.smart_cache[devices[0].path] = mock_smart(devices[0].path)
        window.refresh_fleet()
        assert window.fleet_table.rowCount() == 2
        assert window.fleet_table.item(0, 0).text() == devices[0].path
    finally:
        window.close()


def test_block_map_tab_renders_scan_result(app, tmp_path):
    window = MainWindow(mock=True, store=HistoryStore(tmp_path / "history.db"),
                        report_generator=ReportGenerator(tmp_path / "reports"))
    try:
        result = window.client.read_scan("/dev/sdb", max_bytes=64 * 1024 * 1024)
        window._block_scan_ready(result)
        assert "failed=" in window.scan_summary.text()
        assert window.block_map._cells()
    finally:
        window.close()
