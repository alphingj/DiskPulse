"""Typed, JSON-serialisable data shared by every DiskPulse service."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {key: json_value(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return value


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class Badge(str, Enum):
    HEALTHY = "HEALTHY"
    CAUTION = "CAUTION"
    AT_RISK = "AT RISK"


def badge_for_score(score: int) -> Badge:
    if score >= 80:
        return Badge.HEALTHY
    if score >= 50:
        return Badge.CAUTION
    return Badge.AT_RISK


@dataclass
class UsbInfo:
    link_speed_mbps: int | None = None
    driver: str = ""
    vendor_id: str = ""
    product_id: str = ""
    port_path: str = ""
    sysfs_path: str = ""
    topology: str = ""
    bottleneck: bool = False

    @property
    def speed_label(self) -> str:
        return f"{self.link_speed_mbps}M" if self.link_speed_mbps else "Unknown"


@dataclass
class DeviceInfo:
    node: str
    path: str
    type: str
    size: int = 0
    fstype: str = ""
    fsver: str = ""
    label: str = ""
    uuid: str = ""
    mountpoints: list[str] = field(default_factory=list)
    tran: str = ""
    rota: bool = False
    rm: bool = False
    model: str = "Unknown device"
    serial: str = ""
    firmware: str = ""
    parttype: str = ""
    partlabel: str = ""
    parent_path: str = ""
    role: str = "data"
    free_bytes: int = 0
    writable: bool = False
    write_test_allowed: bool = False
    block_reason: str = ""
    usb: UsbInfo | None = None
    udev: dict[str, str] = field(default_factory=dict)
    children: list["DeviceInfo"] = field(default_factory=list)
    smart_capable: bool = True

    @property
    def is_disk(self) -> bool:
        return self.type == "disk"

    @property
    def mountpoint(self) -> str:
        return next((item for item in self.mountpoints if item), "")

    @property
    def identity(self) -> str:
        return self.serial or self.uuid or self.path

    def flatten(self) -> list["DeviceInfo"]:
        return [self, *(child for item in self.children for child in item.flatten())]

    def to_dict(self) -> dict[str, Any]:
        return json_value(self)


@dataclass
class BenchmarkPhase:
    preset: str
    name: str
    rw: str
    bs: str
    iodepth: int = 8
    numjobs: int = 1
    runtime: int = 10
    size_bytes: int = 2 * 1024**3
    rwmixread: int | None = None
    status: str = "pending"


@dataclass
class Sample:
    t_ms: int
    bw_bytes: float = 0.0
    iops: float = 0.0
    lat_ns: float = 0.0


@dataclass
class BenchmarkResult:
    phase: BenchmarkPhase
    bw_bytes: float = 0.0
    iops: float = 0.0
    clat_mean_ns: float = 0.0
    clat_p50_ns: float = 0.0
    clat_p95_ns: float = 0.0
    clat_p99_ns: float = 0.0
    clat_p999_ns: float = 0.0
    runtime_ms: int = 0
    engine: str = ""
    warm_cache: bool = True
    samples: list[Sample] = field(default_factory=list)
    error: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def mb_s(self) -> float:
        return self.bw_bytes / 1_000_000

    @property
    def mib_s(self) -> float:
        return self.bw_bytes / 1024**2

    @property
    def mbit_s(self) -> float:
        return self.bw_bytes * 8 / 1_000_000

    @property
    def avg_latency_ms(self) -> float:
        return self.clat_mean_ns / 1_000_000

    @property
    def p99_latency_ms(self) -> float:
        return self.clat_p99_ns / 1_000_000

    def to_dict(self) -> dict[str, Any]:
        data = json_value(self)
        data.update(mb_s=self.mb_s, mib_s=self.mib_s, mbit_s=self.mbit_s,
                    avg_latency_ms=self.avg_latency_ms, p99_latency_ms=self.p99_latency_ms)
        return data


@dataclass
class Finding:
    id: str
    severity: Severity
    title: str
    detail: str
    evidence: str = ""
    recommendation: str = ""


@dataclass
class SmartAttribute:
    id: int
    name: str
    value: int = 0
    worst: int = 0
    threshold: int = 0
    raw: str = ""
    raw_int: int = 0
    severity: Severity = Severity.INFO


@dataclass
class ErrorLogEntry:
    timestamp: str = ""
    error_type: str = ""
    lba: str = ""
    detail: str = ""


@dataclass
class SmartReport:
    device_path: str
    model: str = "Unknown device"
    serial: str = ""
    wwn: str = ""
    firmware: str = ""
    capacity: int = 0
    logical_sector_size: int = 0
    physical_sector_size: int = 0
    rpm: int = 0
    pcie_gen: str = ""
    pcie_lanes: str = ""
    smr: str = "Unknown"
    health_passed: bool | None = None
    temperature: int | None = None
    temperature_min: int | None = None
    temperature_max: int | None = None
    power_on_hours: int = 0
    power_cycles: int = 0
    load_cycles: int = 0
    attributes: list[SmartAttribute] = field(default_factory=list)
    nvme: dict[str, Any] = field(default_factory=dict)
    error_log: list[ErrorLogEntry] = field(default_factory=list)
    self_test_log: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    score: int = 100
    badge: Badge = Badge.HEALTHY
    smart_available: bool = True
    device_type: str = "auto"
    vendor: str = ""
    risk_rating: str = ""
    verdict: dict[str, Any] = field(default_factory=dict)
    completeness: dict[str, Any] = field(default_factory=dict)
    cable_issues: list[dict[str, str]] = field(default_factory=list)
    wear: dict[str, Any] = field(default_factory=dict)
    firmware_check: dict[str, Any] = field(default_factory=dict)
    sct_history: list[dict[str, Any]] = field(default_factory=list)
    trends: dict[int, dict[str, Any]] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return json_value(self)


@dataclass
class RunRecord:
    id: str
    device_id: str
    kind: str
    started_at: str
    finished_at: str
    app_version: str
    host: dict[str, Any] = field(default_factory=dict)
    device: DeviceInfo | None = None
    smart: SmartReport | None = None
    benchmarks: list[BenchmarkResult] = field(default_factory=list)
    dmesg: list[str] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, device: DeviceInfo, smart: SmartReport | None = None,
               benchmarks: list[BenchmarkResult] | None = None) -> "RunRecord":
        import platform
        import uuid
        from diskpulse import __version__
        now = utc_now()
        return cls(
            id=uuid.uuid4().hex,
            device_id=device.identity,
            kind="combined" if smart and benchmarks else ("smart" if smart else "benchmark"),
            started_at=now,
            finished_at=now,
            app_version=__version__,
            host={"os": platform.platform(), "kernel": platform.release()},
            device=device,
            smart=smart,
            benchmarks=benchmarks or [],
        )

    def to_dict(self) -> dict[str, Any]:
        return json_value(self)
