import json
from pathlib import Path

import pytest

from diskpulse.core.benchmark import build_phases, parse_fio_json, parse_interval_logs
from diskpulse.core.models import BenchmarkPhase

FIXTURE = Path(__file__).parent / "fixtures" / "fio.json"


def test_all_five_presets_generate_expected_workloads():
    assert len(build_phases("Quick Standard")) == 4
    assert len(build_phases("Fixed Size", file_size_mb=256, block_size="64K")) == 4
    assert build_phases("Fixed Size", file_size_mb=256)[0].size_bytes == 256 * 1024**2
    assert build_phases("Custom Duration", runtime=23)[0].runtime == 23
    sweep = build_phases("Auto Multi-Block Sweep")
    assert len(sweep) == 20
    assert {phase.bs for phase in sweep} == {"4K", "64K", "256K", "1024K", "4096K"}
    mixed = build_phases("Real-World Mixed")
    assert len(mixed) == 2
    assert all(phase.rw == "randrw" and phase.rwmixread == 70 for phase in mixed)


def test_extended_presets_generate_expected_workloads():
    assert len(build_phases("QD Scaling")) == 7
    assert len(build_phases("Mixed Ratio")) == 4
    assert len(build_phases("Steady State")) == 4
    assert len(build_phases("Thermal Stress")) == 3
    for name in ("Database", "Video Editing", "Torrent", "Boot Load", "Backup"):
        phases = build_phases(name)
        assert phases
        assert all(phase.preset == name for phase in phases)


def test_fio_json_units_and_latency_percentiles():
    phase = BenchmarkPhase("Quick Standard", "sequential_write", "write", "1M")
    result = parse_fio_json(FIXTURE.read_text(), phase)
    assert result.bw_bytes == 104_857_600
    assert result.mb_s == pytest.approx(104.8576)
    assert result.mib_s == pytest.approx(100)
    assert result.mbit_s == pytest.approx(838.8608)
    assert result.iops == pytest.approx(100.25)
    assert result.avg_latency_ms == pytest.approx(1.2345678)
    assert result.clat_p50_ns == 1_000_000
    assert result.clat_p95_ns == 2_000_000
    assert result.p99_latency_ms == 3
    assert result.clat_p999_ns == 5_000_000
    assert result.phase.status == "completed"


def test_mixed_workload_combines_read_and_write():
    data = json.loads(FIXTURE.read_text())
    job = data["jobs"][0]
    job["read"] = dict(job["write"])
    job["read"]["bw_bytes"] = 50_000_000
    job["read"]["iops"] = 50
    phase = BenchmarkPhase("Real-World Mixed", "mixed", "randrw", "4K", rwmixread=70)
    result = parse_fio_json(data, phase)
    assert result.bw_bytes == 154_857_600
    assert result.iops == pytest.approx(150.25)


def test_zero_throughput_is_failure_not_a_plotted_zero():
    data = json.loads(FIXTURE.read_text())
    data["jobs"][0]["write"]["bw_bytes"] = 0
    phase = BenchmarkPhase("test", "write", "write", "1M")
    result = parse_fio_json(data, phase)
    assert result.phase.status == "failed"
    assert "zero throughput" in result.error


def test_interval_logs_merge_binary_bandwidth_and_latency(tmp_path):
    (tmp_path / "live_bw.1.log").write_text("1000, 1024, 0, 0\n1000, 512, 1, 0\n")
    (tmp_path / "live_iops.1.log").write_text("1000, 10, 0, 0\n1000, 20, 1, 0\n")
    (tmp_path / "live_lat.1.log").write_text("1000, 2000, 0, 0\n")
    samples = parse_interval_logs(tmp_path.glob("live_*.log"))
    assert len(samples) == 1
    assert samples[0].bw_bytes == 1536 * 1024
    assert samples[0].iops == 30
    assert samples[0].lat_ns == 2_000_000
