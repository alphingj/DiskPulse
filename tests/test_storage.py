import sqlite3

from diskpulse.core.mock import mock_devices, mock_results, mock_smart
from diskpulse.core.models import RunRecord
from diskpulse.core.storage import HistoryStore


def make_run():
    device = mock_devices()[1]
    run = RunRecord.create(device, mock_smart(), mock_results())
    run.dmesg = ["usb 2-2: reset"]
    return run


def test_migrate_is_idempotent_and_run_round_trip(tmp_path):
    path = tmp_path / "history.db"
    store = HistoryStore(path)
    store.migrate()
    run = make_run()
    store.save_run(run)
    store.add_artifact(run.id, "pdf", "/tmp/example.pdf")
    rows = store.list_runs(run.device_id)
    assert rows[0]["id"] == run.id
    assert rows[0]["model"] == run.device.model
    restored = store.get_run(run.id)
    assert restored["device"]["serial"] == run.device.serial
    assert len(restored["benchmarks"]) == 4
    assert restored["smart"]["findings"][0]["id"] == "crc_errors"
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM benchmark_samples").fetchone()[0] == 40
        assert connection.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 1


def test_compare_matches_workloads_and_calculates_delta(tmp_path):
    store = HistoryStore(tmp_path / "history.db")
    first, second = make_run(), make_run()
    second.id = "second-run"
    second.benchmarks[0].bw_bytes *= 2
    store.save_run(first)
    store.save_run(second)
    comparison = store.compare_runs(first.id, second.id)
    assert len(comparison["metrics"]) == 4
    assert comparison["metrics"][0]["bw_delta_percent"] == 100
    assert comparison["left_score"] == 90


def test_smart_history_returns_snapshots_by_serial(tmp_path):
    store = HistoryStore(tmp_path / "history.db")
    run = make_run()
    store.save_run(run)
    history = store.smart_history(run.device.serial)
    assert len(history) == 1
    assert history[0]["id"] == run.id
    assert history[0]["score"] == 90
    assert history[0]["smart"]["attributes"]
