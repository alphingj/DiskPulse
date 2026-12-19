from pathlib import Path

from diskpulse.core.benchmark import BenchmarkService
from diskpulse.core.mock import MockPrivilegedClient, mock_devices, mock_smart
from diskpulse.core.pdf_report import ReportGenerator
from diskpulse.core.smart import SmartService
from diskpulse.core.storage import HistoryStore
from diskpulse.ui.workers import BatchThread


def test_mock_batch_generates_separate_persistent_reports(tmp_path):
    devices = mock_devices()
    client = MockPrivilegedClient()
    smart = SmartService(client, mock_smart())
    benchmark = BenchmarkService(client, engine_chooser=lambda: "io_uring")
    store = HistoryStore(tmp_path / "history.db")
    reporter = ReportGenerator(tmp_path / "reports")
    partitions = {disk.path: next(part for part in disk.children if part.write_test_allowed)
                  for disk in devices}
    settings = {"preset": "Quick Standard", "file_size_mb": 256, "block_size": "1M", "runtime": 1}
    completed = []
    thread = BatchThread(smart, benchmark, reporter, store, client, devices, partitions, settings,
                         smart_factory=mock_smart)
    thread.result.connect(completed.extend)
    thread.run()
    assert len(completed) == 2
    assert len({item["run_id"] for item in completed}) == 2
    for item in completed:
        assert Path(item["artifacts"]["pdf"]).read_bytes().startswith(b"%PDF")
        payload = store.get_run(item["run_id"])
        assert payload["dmesg"]
        assert len(payload["benchmarks"]) == 4
    with store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM artifacts WHERE kind='pdf'").fetchone()[0] == 2
