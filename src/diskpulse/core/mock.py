"""Hardware-free device, SMART and fio data for demonstrations and tests."""
from __future__ import annotations

import json
import threading
from typing import Any, Callable

from .models import (
    BenchmarkPhase, BenchmarkResult, DeviceInfo, Sample, SmartAttribute,
    SmartReport, UsbInfo,
)
from .smart import score_smart


def mock_devices() -> list[DeviceInfo]:
    nvme = DeviceInfo("nvme0n1", "/dev/nvme0n1", "disk", 1_000_204_886_016,
                      tran="nvme", model="Samsung SSD 980 PRO 1TB", serial="MOCK-NVME-001",
                      firmware="5B2QGXA7")
    nvme.children = [
        DeviceInfo("nvme0n1p1", "/dev/nvme0n1p1", "part", 536_870_912, fstype="vfat",
                   uuid="MOCK-EFI", mountpoints=["/boot/efi"], parent_path=nvme.path,
                   role="efi", block_reason="Write tests blocked on efi partition"),
        DeviceInfo("nvme0n1p2", "/dev/nvme0n1p2", "part", 999_000_000_000, fstype="ext4",
                   uuid="mock-data", mountpoints=["/media/mock/NVMeData"], parent_path=nvme.path,
                   role="data", free_bytes=600_000_000_000, writable=True, write_test_allowed=True),
    ]
    usb = DeviceInfo("sdb", "/dev/sdb", "disk", 2_000_398_934_016, tran="usb", rota=True, rm=True,
                     model="Portable USB HDD", serial="MOCK-USB-001", firmware="1019",
                     usb=UsbInfo(480, "uas", "1234", "5678", "usb-2-2", bottleneck=True))
    usb.children = [DeviceInfo("sdb1", "/dev/sdb1", "part", 2_000_000_000_000, fstype="ext4",
                               label="Backup", uuid="mock-backup", mountpoints=["/media/mock/Backup"],
                               parent_path=usb.path, role="data", free_bytes=1_200_000_000_000,
                               writable=True, write_test_allowed=True)]
    return [nvme, usb]


def mock_smart(device_path: str = "/dev/sdb") -> SmartReport:
    attrs = [
        SmartAttribute(5, "Reallocated_Sector_Ct", 200, 200, 140, "0", 0),
        SmartAttribute(193, "Load_Cycle_Count", 98, 98, 0, "7221", 7221),
        SmartAttribute(197, "Current_Pending_Sector", 200, 200, 0, "0", 0),
        SmartAttribute(199, "UDMA_CRC_Error_Count", 199, 199, 0, "3", 3),
    ]
    from .models import Severity
    attrs[-1].severity = Severity.WARNING
    report = SmartReport(device_path, model="Portable USB HDD" if "sd" in device_path else "Samsung SSD 980 PRO 1TB",
                         serial="MOCK-USB-001" if "sd" in device_path else "MOCK-NVME-001",
                         firmware="1019", capacity=2_000_398_934_016,
                         logical_sector_size=512, physical_sector_size=4096, rpm=5400,
                         health_passed=True, temperature=43, temperature_min=21, temperature_max=48,
                         power_on_hours=1834, power_cycles=341, load_cycles=7221, attributes=attrs,
                         self_test_log=[{"status": "Completed without error", "type": "Short"}])
    report.score = 100
    return score_smart(report)


def mock_results(preset: str = "Quick Standard") -> list[BenchmarkResult]:
    from .benchmark import build_phases
    results = []
    for index, phase in enumerate(build_phases(preset, file_size_mb=256, runtime=1)):
        is_read = "read" in phase.rw
        speed = (480_000_000 if phase.bs != "4K" else 35_000_000) * (1.25 if is_read else 1.0)
        phase.status = "completed"
        results.append(BenchmarkResult(
            phase=phase, bw_bytes=speed, iops=speed / (4096 if phase.bs == "4K" else 1024**2),
            clat_mean_ns=850_000 + index * 100_000, clat_p50_ns=500_000,
            clat_p95_ns=1_500_000, clat_p99_ns=2_800_000, clat_p999_ns=5_000_000,
            runtime_ms=phase.runtime * 1000, engine="io_uring", warm_cache=False,
            samples=[Sample(second * 1000, speed * (0.94 + second * 0.01),
                            speed / 1024**2, 800_000 + second * 10_000)
                     for second in range(1, 11)],
        ))
    return results


class MockPrivilegedClient:
    """Replays fio-shaped data with short realistic pacing; touches no hardware."""
    def cancel(self) -> None:
        return None

    def probe(self) -> dict[str, Any]:
        return {"version": 1, "mock": True, "fio": "mock-fio", "smartctl": "mock-smartctl"}

    def smart(self, device: str, args: list[str]) -> dict[str, Any]:
        return mock_smart(device).raw

    def dmesg(self) -> str:
        return "2026-11-29T10:00:00 usb 2-2: new high-speed USB device\n2026-11-29T10:00:01 sd 0:0:0:0: [sdb] Attached SCSI disk"

    def read_scan(self, device: str, max_bytes: int = 256 * 1024 * 1024) -> dict[str, Any]:
        chunk_bytes = 4 * 1024 * 1024
        chunks = max(1, min(64, max_bytes // chunk_bytes))
        latency = [round(1.0 + (index % 7) * 0.4, 3) for index in range(chunks)]
        slow = [
            {"offset": index * chunk_bytes, "length": chunk_bytes, "latency_ms": 150.0}
            for index in range(0, chunks, 17)
        ]
        failed = (
            [{"offset": 3 * chunk_bytes, "length": chunk_bytes,
              "error": "simulated read error", "latency_ms": 200.0}]
            if chunks > 3 else []
        )
        return {
            "device_path": device,
            "chunk_bytes": chunk_bytes,
            "bytes_read": chunks * chunk_bytes,
            "total_bytes": chunks * chunk_bytes,
            "chunks": chunks,
            "latency_ms": latency,
            "slow_regions": slow,
            "failed_regions": failed,
            "p99_ms": max(latency),
            "p999_ms": max(latency),
            "stall_count": len(slow),
            "duration_ms": 100.0,
            "read_only": True,
        }

    def run_fio(self, *, partition: DeviceInfo, phase: BenchmarkPhase, cancel_event: threading.Event,
                on_sample: Callable[[Sample], None] | None = None, engine: str = "io_uring") -> dict[str, Any]:
        samples = []
        for second in range(1, 4):
            if cancel_event.wait(0.08):
                raise RuntimeError("Benchmark cancelled")
            sample = Sample(second * 1000, 100_000_000 + second * 2_000_000,
                            100 + second, 900_000)
            samples.append(sample.__dict__)
            if on_sample:
                on_sample(sample)
        read = "read" in phase.rw
        payload = {"jobs": [{"error": 0, "job options": {"ioengine": engine},
                             "write": {"io_bytes": 0 if read else phase.size_bytes,
                                       "bw_bytes": 0 if read else 100_000_000,
                                       "iops": 0 if read else 100, "runtime": phase.runtime * 1000,
                                       "clat_ns": {"mean": 900_000, "percentile": {"50.000000": 500000,
                                                   "95.000000": 1500000, "99.000000": 2800000, "99.900000": 5000000}}},
                             "read": {"io_bytes": phase.size_bytes if read else 0,
                                      "bw_bytes": 120_000_000 if read else 0,
                                      "iops": 120 if read else 0, "runtime": phase.runtime * 1000,
                                      "clat_ns": {"mean": 800_000, "percentile": {"50.000000": 450000,
                                                  "95.000000": 1200000, "99.000000": 2400000, "99.900000": 4500000}}}}]}
        return {"json": json.dumps(payload), "samples": samples, "engine": engine}
