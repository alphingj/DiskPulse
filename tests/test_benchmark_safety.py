from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from diskpulse.core import benchmark_ext, cli, safety, scan
from diskpulse.core.benchmark import validate_phase
from diskpulse.core.models import (
    Badge, BenchmarkPhase, BenchmarkResult, DeviceInfo, Finding, Severity, SmartReport,
)


def test_benchmark_ext_phase_builders_are_valid():
    qd = benchmark_ext.build_qd_scaling_phases("QD Scaling", 64, 5)
    assert [phase.iodepth for phase in qd] == [1, 2, 4, 8, 16, 32, 64]
    assert all(phase.preset == "QD Scaling" for phase in qd)
    assert all(phase.size_bytes == 64 * 1024**2 for phase in qd)

    mixed = benchmark_ext.build_mixed_ratio_phases(64, 5)
    assert [phase.rwmixread for phase in mixed] == [100, 70, 50, 0]
    assert all(phase.rw == "randrw" for phase in mixed)

    steady = benchmark_ext.build_steady_state_phases(64, 30)
    thermal = benchmark_ext.build_thermal_stress_phases(64, 30)
    assert steady and thermal
    for phase in [*qd, *mixed, *steady, *thermal]:
        validate_phase(phase)
        assert phase.numjobs == 1


def test_benchmark_ext_workload_profiles_are_valid():
    expected = {"database", "video_editing", "torrent", "boot_load", "backup"}
    assert set(benchmark_ext.WORKLOAD_PROFILES) == expected
    for name, phases in benchmark_ext.WORKLOAD_PROFILES.items():
        assert phases, name
        for phase in phases:
            validate_phase(phase)
    custom = benchmark_ext.build_workload_profile("database", file_size_mb=128, runtime=7)
    assert all(phase.runtime == 7 and phase.size_bytes == 128 * 1024**2 for phase in custom)
    with pytest.raises(ValueError):
        benchmark_ext.build_workload_profile("missing")


def test_benchmark_ext_repeat_results_and_state(tmp_path):
    numeric = benchmark_ext.repeat_results([10, 10, 10, 10, 100], repeats=5)
    assert numeric["mean"] == pytest.approx(28.0)
    assert numeric["std"] > 0
    assert 100 in numeric["outliers"]
    assert numeric["repeats"] == 5

    phase = BenchmarkPhase("P", "seq_read", "read", "1M", iodepth=8, runtime=5)
    results = [
        BenchmarkResult(phase=phase, bw_bytes=value, iops=value / 1024, clat_p99_ns=value)
        for value in (1000.0, 1010.0, 990.0)
    ]
    aggregated = benchmark_ext.repeat_results(results, repeats=3)
    assert aggregated["mean"]["bw_bytes"] == pytest.approx(1000.0)
    assert aggregated["count"] == 3
    assert "seq_read" in aggregated["by_phase"]

    state_path = tmp_path / "state.json"
    assert benchmark_ext.load_state(state_path) is None
    benchmark_ext.save_state(state_path, {"phase": 2, "offset": 4096})
    assert benchmark_ext.load_state(state_path) == {"phase": 2, "offset": 4096}
    assert benchmark_ext.clear_state(state_path) is True
    assert benchmark_ext.load_state(state_path) is None


def test_benchmark_ext_schedule_window_and_parallel_plan():
    assert benchmark_ext.in_schedule_window("23:30", "22:00", "06:00") is True
    assert benchmark_ext.in_schedule_window("12:00", "22:00", "06:00") is False
    assert benchmark_ext.in_schedule_window("03:00", "22:00", "06:00") is True
    assert benchmark_ext.in_schedule_window("12:00", "09:00", "17:00") is True
    start, end = benchmark_ext.parse_schedule_window("22:00-06:00")
    assert (start.hour, end.hour) == (22, 6)
    status = benchmark_ext.schedule_window_status(datetime(2026, 1, 1, 12, 0), "22:00", "06:00")
    assert status["in_window"] is False
    assert status["next_start"].startswith("2026-01-01T22:00")

    disk_a = DeviceInfo(node="sda1", path="/dev/sda1", type="part", parent_path="/dev/sda")
    disk_a2 = DeviceInfo(node="sda2", path="/dev/sda2", type="part", parent_path="/dev/sda")
    disk_b = DeviceInfo(node="sdb1", path="/dev/sdb1", type="part", parent_path="/dev/sdb")
    groups = benchmark_ext.parallel_plan([disk_a, disk_a2, disk_b])
    assert len(groups) == 2
    assert all(len({item.parent_path for item in group}) == len(group) for group in groups)


def test_scan_plan_and_read_scan(tmp_path):
    target = tmp_path / "disk.img"
    target.write_bytes(b"a" * 1000)
    plan = scan.scan_plan(str(target), chunk_bytes=256, max_bytes=600)
    assert plan["bytes_to_read"] == 600
    assert plan["chunks"] == 3
    assert plan["read_only"] is True

    progress_calls = []
    result = scan.read_scan(str(target), chunk_bytes=256, max_bytes=600,
                            progress=lambda done, total: progress_calls.append((done, total)))
    assert result["bytes_read"] == 600
    assert result["chunks"] == 3
    assert len(result["latency_ms"]) == 3
    assert result["failed_regions"] == []
    assert result["p99_ms"] >= 0
    assert result["p999_ms"] >= 0
    assert result["stall_count"] == 0
    assert progress_calls[-1] == (600, 600)

    slow = scan.read_scan(str(target), chunk_bytes=256, max_bytes=600, slow_threshold_ms=-1.0)
    assert slow["stall_count"] == 3
    assert len(slow["slow_regions"]) == 3


def test_scan_failed_regions_and_bad_block_map(tmp_path, monkeypatch):
    target = tmp_path / "disk.img"
    target.write_bytes(b"b" * 512)

    def failing_pread(fd, length, offset):
        raise OSError("I/O error")

    monkeypatch.setattr(scan.os, "pread", failing_pread)
    result = scan.read_scan(str(target), chunk_bytes=256)
    assert result["bytes_read"] == 0
    assert len(result["failed_regions"]) == 2

    regions = scan.bad_block_map({
        "failed_regions": result["failed_regions"],
        "slow_regions": [{"offset": 0, "length": 256, "latency_ms": 500.0}],
    })
    assert [region["kind"] for region in regions] == ["failed", "slow", "failed"]
    assert regions[0]["severity"] == "critical"


def test_scan_counterfeit_capacity_check(tmp_path):
    target = tmp_path / "fake.img"
    target.write_bytes(b"\x00" * 1024)
    with pytest.raises(PermissionError):
        scan.counterfeit_capacity_check(str(target), chunk_bytes=256)
    assert target.read_bytes() == b"\x00" * 1024

    result = scan.counterfeit_capacity_check(
        str(target), pattern=b"DPULSE", chunk_bytes=256, destructive=True
    )
    assert result["passed"] is True
    assert result["tested"] >= 4
    assert result["mismatches"] == []
    assert target.read_bytes()[:6] == b"DPULSE"


def test_scan_slc_throttle_and_filesystem_commands():
    throttled = scan.slc_throttle_profile([
        {"t_ms": 0, "bw_bytes": 1000},
        {"t_ms": 1000, "bw_bytes": 1000},
        {"t_ms": 2000, "bw_bytes": 1000},
        {"t_ms": 3000, "bw_bytes": 200},
        {"t_ms": 4000, "bw_bytes": 200},
        {"t_ms": 5000, "bw_bytes": 200},
    ])
    assert throttled["throttled"] is True
    assert throttled["drop_index"] == 3
    assert throttled["drop_t_ms"] == 3000
    assert throttled["throttle_ratio"] < 0.7

    steady = scan.slc_throttle_profile([1000, 1000, 1000, 1000])
    assert steady["throttled"] is False

    assert scan.filesystem_check_command("ext4", "/mnt/data") == ["e2fsck", "-n", "/mnt/data"]
    assert scan.filesystem_check_command("btrfs", "/mnt/data") == [
        "btrfs", "scrub", "start", "-B", "-r", "/mnt/data",
    ]
    with pytest.raises(ValueError):
        scan.filesystem_check_command("unknownfs", "/mnt/data")


def test_safety_backup_and_retirement():
    large = DeviceInfo(node="sdb1", path="/dev/sdb1", type="part", size=100 * 1024**3)
    small = DeviceInfo(node="sdc1", path="/dev/sdc1", type="part", size=10 * 1024**3)
    assert safety.backup_check(large)["warning"] is True
    assert safety.backup_check(small)["warning"] is False
    assert safety.backup_check({"path": "/dev/sdd1", "size": 60 * 1024**3})["warning"] is True

    report = SmartReport(
        device_path="/dev/sdb",
        score=20,
        badge=Badge.AT_RISK,
        findings=[Finding("smart_failed", Severity.CRITICAL, "Failed", "detail")],
    )
    steps = safety.retire_checklist(large, report)
    assert isinstance(steps, list) and steps
    assert any("Back up" in step for step in steps)
    assert any("Replace" in step for step in steps)


def test_safety_erase_ddrescue_and_checksums(tmp_path):
    with pytest.raises(ValueError):
        safety.secure_erase_command("/dev/sdb", "ata")
    with pytest.raises(ValueError):
        safety.secure_erase_command("/dev/sdb", "ata", confirm="wrong")
    with pytest.raises(ValueError):
        safety.secure_erase_command("sdb", "ata", confirm="ERASE sdb")
    with pytest.raises(ValueError):
        safety.secure_erase_command("/dev/sdb", "shred", confirm="ERASE /dev/sdb")

    token = safety.erase_confirmation_token("/dev/sdb")
    assert safety.secure_erase_command("/dev/sdb", "ata", confirm=token)[0] == "hdparm"
    assert safety.secure_erase_command("/dev/sdb", "nvme", confirm=token)[:2] == ["nvme", "format"]
    assert safety.secure_erase_command("/dev/sdb", "blkdiscard", confirm=token)[0] == "blkdiscard"

    rescue = safety.ddrescue_command("/dev/sdb", "/mnt/backup/sdb.img", "/mnt/backup/sdb.map")
    assert rescue[0] == "ddrescue"
    assert "/dev/sdb" in rescue and "/mnt/backup/sdb.img" in rescue
    with pytest.raises(ValueError):
        safety.ddrescue_command("/dev/sdb", "/dev/sdb", "/tmp/map")

    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "a.txt").write_text("alpha")
    (tree / "sub" / "b.txt").write_text("beta")
    checksums = safety.checksum_tree(tree)
    assert set(checksums) == {"a.txt", "sub/b.txt"}
    assert len(checksums["a.txt"]) == 64

    verified = safety.verify_checksums(tree, checksums)
    assert verified["ok"] is True
    assert verified["matched"] == ["a.txt", "sub/b.txt"]

    (tree / "a.txt").write_text("changed")
    (tree / "extra.txt").write_text("extra")
    broken = safety.verify_checksums(tree, checksums)
    assert broken["ok"] is False
    assert broken["mismatched"] == ["a.txt"]
    assert broken["extra"] == ["extra.txt"]

    map_path = tmp_path / "bad.map"
    exported = safety.export_bad_blocks(
        [{"offset": 4096, "length": 512, "kind": "failed", "error": "I/O"}], map_path
    )
    assert exported == str(map_path)
    text = map_path.read_text()
    assert "4096" in text and "failed" in text


class _FakeDiscovery:
    def __init__(self, devices):
        self._devices = devices

    def snapshot(self):
        return self._devices


class _FakeSmartService:
    def __init__(self, reports):
        self._reports = reports

    def read(self, device_path):
        value = self._reports[device_path]
        if isinstance(value, Exception):
            raise value
        return value


class _FakeStore:
    def __init__(self):
        self.saved = []

    def save_run(self, run):
        self.saved.append(run)
        return f"run-{len(self.saved)}"


def test_cli_scan_all_exit_codes_and_formats():
    healthy_device = DeviceInfo(node="sda", path="/dev/sda", type="disk", model="Good Disk")
    failing_device = DeviceInfo(node="sdb", path="/dev/sdb", type="disk", model="Bad Disk")
    healthy = SmartReport(device_path="/dev/sda", model="Good Disk", score=100,
                          badge=Badge.HEALTHY, temperature=35)
    failing = SmartReport(
        device_path="/dev/sdb", model="Bad Disk", score=30, badge=Badge.AT_RISK,
        temperature=65,
        findings=[Finding("smart_failed", Severity.CRITICAL, "Failed", "detail")],
    )
    store = _FakeStore()
    reports = cli.scan_all(
        _FakeDiscovery([healthy_device, failing_device]),
        _FakeSmartService({"/dev/sda": healthy, "/dev/sdb": failing}),
        store,
    )
    assert len(reports) == 2
    assert len(store.saved) == 2
    assert reports[0]["severity"] == "INFO"
    assert reports[1]["severity"] == "CRITICAL"
    assert cli.exit_code_for_reports(reports) == 2
    assert cli.exit_code_for_reports([reports[0]]) == 0
    assert cli.exit_code_for_reports([{"severity": "WARNING"}]) == 1
    assert cli.exit_code_for_reports([{"severity": "CRITICAL"}]) == 2

    parsed = json.loads(cli.format_json(reports))
    assert parsed[0]["device_path"] == "/dev/sda"

    metrics = cli.prometheus_metrics(reports)
    assert "diskpulse_scan_reports_total 2" in metrics
    assert 'diskpulse_smart_score{device="/dev/sda",model="Good Disk"} 100' in metrics
    assert 'diskpulse_device_healthy{device="/dev/sdb",model="Bad Disk"} 0' in metrics
    assert "diskpulse_smart_temperature_celsius" in metrics

    args = cli.parse_scan_args(["--json", "--device", "/dev/sda", "/dev/sdb", "--all"])
    assert args["json"] is True
    assert args["all"] is True
    assert args["devices"] == ["/dev/sda", "/dev/sdb"]
    assert args["prometheus"] is False


def test_cli_scan_all_records_smart_error():
    device = DeviceInfo(node="sdc", path="/dev/sdc", type="disk", model="Broken")
    reports = cli.scan_all(
        _FakeDiscovery([device]),
        _FakeSmartService({"/dev/sdc": RuntimeError("SMART unavailable")}),
        _FakeStore(),
    )
    assert reports[0]["smart"] is None
    assert "SMART unavailable" in reports[0]["error"]
    assert reports[0]["severity"] == "WARNING"
    assert cli.exit_code_for_reports(reports) == 1
