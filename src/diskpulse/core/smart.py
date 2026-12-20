"""SMART/NVMe parsing, deterministic risk scoring, self-tests and kernel evidence."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from .completeness import assess_completeness
from .exec import PrivilegedError
from .firmware import check_firmware
from .log import vlog
from .models import (
    Badge, ErrorLogEntry, Finding, Severity, SmartAttribute, SmartReport,
)
from .risk import plain_verdict, risk_rating
from .sct import parse_smartctl_sct
from .vendors import detect_vendor
from .wear import estimate_ssd_wear

BRIDGE_TYPES = (
    "sat", "ata", "scsi", "nvme", "usbjmicron", "usbsunplus", "jmb39x", "jmb39x-q",
    "satajmicron", "usbasm1352r", "sntasmedia", "sntrealtek",
)


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _nested(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    value: Any = data
    for key in keys:
        if not isinstance(value, dict):
            return default
        value = value.get(key)
    return default if value is None else value


def _attribute_severity(attr_id: int, raw: int) -> Severity:
    if attr_id in (197, 198) and raw > 0:
        return Severity.CRITICAL
    if attr_id == 5 and raw > 16:
        return Severity.CRITICAL
    if raw > 0 and attr_id in (5, 196, 199):
        return Severity.WARNING
    if attr_id == 191 and raw > 100:
        return Severity.WARNING
    return Severity.INFO


def parse_attributes(data: dict[str, Any]) -> list[SmartAttribute]:
    attributes = []
    for item in _nested(data, "ata_smart_attributes", "table", default=[]):
        raw_value = item.get("raw", {}).get("value", 0)
        raw_int = _integer(raw_value)
        attr_id = _integer(item.get("id"))
        attributes.append(SmartAttribute(
            id=attr_id,
            name=str(item.get("name", f"Attribute {attr_id}")),
            value=_integer(item.get("value")),
            worst=_integer(item.get("worst")),
            threshold=_integer(item.get("thresh")),
            raw=str(item.get("raw", {}).get("string", raw_value)),
            raw_int=raw_int,
            severity=_attribute_severity(attr_id, raw_int),
        ))
    return attributes


def parse_error_log(data: dict[str, Any]) -> list[ErrorLogEntry]:
    entries: list[ErrorLogEntry] = []
    table = _nested(data, "ata_smart_error_log", "table", default=[])
    ata_count = _integer(_nested(data, "ata_smart_error_log", "summary", "count", default=0))
    if ata_count and not table:
        entries.append(ErrorLogEntry(error_type="ATA error count",
                                     detail=f"{ata_count} ATA errors logged; detailed entries unavailable"))
    for item in table:
        lba = item.get("lba", item.get("lba_48", ""))
        entries.append(ErrorLogEntry(
            timestamp=str(item.get("timestamp", item.get("when", item.get("hours", "")))),
            error_type=str(item.get("type", item.get("error", "ATA error"))),
            lba=str(lba),
            detail=str(item.get("status", item.get("description", ""))),
        ))
    nvme_log = data.get("nvme_error_information_log", []) or []
    nvme_count = _integer(_nested(data, "nvme_smart_health_information_log", "num_err_log_entries", default=0))
    if nvme_count and not nvme_log:
        entries.append(ErrorLogEntry(error_type="NVMe error count",
                                     detail=f"{nvme_count} NVMe errors logged; detailed entries unavailable"))
    for item in nvme_log:
        entries.append(ErrorLogEntry(
            timestamp=str(item.get("timestamp", item.get("time", ""))),
            error_type=str(item.get("status_field", item.get("error", "NVMe error"))),
            lba=str(item.get("lba", "")),
            detail=str(item.get("detail", item.get("command", ""))),
        ))
    return list(reversed(entries))


def _self_test_failed(log: list[dict[str, Any]]) -> bool:
    if not log:
        return False
    status = str(log[0].get("status", log[0].get("status_verbose", ""))).lower()
    return any(word in status for word in ("fail", "fatal", "error")) and "without error" not in status


def score_smart(report: SmartReport) -> SmartReport:
    findings: list[Finding] = []

    def add(identifier: str, severity: Severity, deduction: int, title: str,
            detail: str, evidence: str, recommendation: str) -> None:
        findings.append(Finding(identifier, severity, title, detail, evidence, recommendation))
        report.score -= deduction

    if report.health_passed is False:
        add("smart_failed", Severity.CRITICAL, 40, "Drive reports SMART failure",
            "The firmware predicts an imminent reliability failure.", "smart_status.passed=false",
            "Stop non-essential writes, verify backups and replace the drive.")
    attrs = {item.id: item for item in report.attributes}
    rules = {
        5: (15, "reallocated", "Reallocated sectors detected",
            "The drive has replaced defective media sectors.", "Back up immediately and monitor growth; replace the drive if the count increases."),
        196: (5, "reallocated_events", "Reallocation events recorded",
            "Sector reallocation attempts indicate media wear.", "Keep verified backups and schedule a long SMART self-test."),
        197: (25, "pending_sectors", "Unreadable pending sectors detected",
            "Sectors are waiting for reallocation and may cause data loss.", "Back up immediately, run a long self-test and plan replacement."),
        198: (25, "offline_uncorrectable", "Offline uncorrectable sectors detected",
            "The drive could not recover data from one or more sectors.", "Back up immediately and replace the drive."),
        199: (10, "crc_errors", "Interface CRC errors detected",
            "CRC errors usually indicate a cable, port or USB enclosure problem rather than media damage.",
            "Replace or reseat the cable/enclosure, then confirm the count stops increasing."),
        191: (5, "shock", "Physical shock history detected",
            "A high G-sense error count suggests impacts or vibration.", "Secure the enclosure against movement and inspect the drive for subsequent errors."),
    }
    for attr_id, (deduction, identifier, title, detail, recommendation) in rules.items():
        attr = attrs.get(attr_id)
        threshold = 100 if attr_id == 191 else 0
        if attr and attr.raw_int > threshold:
            severity = attr.severity
            extra = deduction if attr_id == 5 and attr.raw_int > 16 else 0
            add(identifier, severity, deduction + extra, title, detail,
                f"ID {attr_id} raw={attr.raw_int}", recommendation)
    if report.error_log:
        add("error_log", Severity.WARNING, 10, "Drive error log is not empty",
            "ATA or NVMe errors were recorded by the device.", f"{len(report.error_log)} logged entries",
            "Review the error timestamps and LBAs; replace cabling first if CRC errors are also present.")
    if report.temperature is not None and report.temperature > 60:
        add("temperature", Severity.CRITICAL, 20, "Critical drive temperature",
            "Sustained operation above 60°C accelerates wear.", f"{report.temperature}°C",
            "Stop heavy testing, improve airflow and confirm the temperature falls below 50°C.")
    elif report.temperature is not None and report.temperature > 50:
        add("temperature", Severity.WARNING, 8, "Elevated drive temperature",
            "The drive is operating above the recommended test range.", f"{report.temperature}°C",
            "Improve enclosure or chassis airflow before extended benchmarks.")
    nvme = report.nvme
    if _integer(nvme.get("percentage_used")) >= 90:
        add("nvme_wear", Severity.WARNING, 20, "NVMe endurance is nearly consumed",
            "The controller reports at least 90% of rated endurance used.",
            f"percentage_used={nvme.get('percentage_used')}", "Keep verified backups and budget for drive replacement.")
    if _integer(nvme.get("media_errors")) > 0:
        add("nvme_media", Severity.CRITICAL, 25, "NVMe media errors detected",
            "The controller reports unrecovered media or data integrity errors.",
            f"media_errors={nvme.get('media_errors')}", "Back up immediately and replace the NVMe device.")
    spare = nvme.get("available_spare")
    threshold = nvme.get("available_spare_threshold")
    if spare is not None and threshold is not None and _integer(spare) < _integer(threshold):
        add("nvme_spare", Severity.CRITICAL, 25, "NVMe spare capacity is below threshold",
            "The controller has exhausted its expected spare-block margin.",
            f"available_spare={spare}, threshold={threshold}", "Back up immediately and replace the NVMe device.")
    if _self_test_failed(report.self_test_log):
        add("selftest", Severity.CRITICAL, 30, "Most recent SMART self-test failed",
            "The drive's internal diagnostic did not complete successfully.", "Latest self-test failed",
            "Back up immediately, repeat the long test and replace the drive if it fails again.")

    report.findings = findings
    report.score = max(0, min(100, report.score))
    if any(item.severity == Severity.CRITICAL for item in findings):
        report.badge = Badge.AT_RISK
    elif findings:
        report.badge = Badge.CAUTION
    elif report.score >= 80:
        report.badge = Badge.HEALTHY
    elif report.score >= 50:
        report.badge = Badge.CAUTION
    else:
        report.badge = Badge.AT_RISK
    return report


def parse_smartctl(payload: str | dict[str, Any], device_path: str = "/dev/unknown",
                   device_type: str = "auto") -> SmartReport:
    data = json.loads(payload) if isinstance(payload, str) else payload
    nvme = dict(data.get("nvme_smart_health_information_log", {}) or {})
    temperature = _nested(data, "temperature", "current")
    if temperature is None:
        temperature = nvme.get("temperature")
    logical = _integer(_nested(data, "logical_block_size", default=0))
    physical = _integer(_nested(data, "physical_block_size", default=0))
    capacity = _integer(_nested(data, "user_capacity", "bytes", default=0))
    zoned = data.get("zoned_device", data.get("zoned", {}))
    smr = "Device managed zones" if zoned else "No device-managed zones reported"
    report = SmartReport(
        device_path=device_path,
        model=str(data.get("model_name", data.get("model_family", "Unknown device"))),
        serial=str(data.get("serial_number", "")),
        wwn=str(data.get("wwn", "")),
        firmware=str(data.get("firmware_version", "")),
        capacity=capacity,
        logical_sector_size=logical,
        physical_sector_size=physical,
        rpm=_integer(data.get("rotation_rate")),
        pcie_gen=str(_nested(data, "nvme_pcie_link", "current_speed", default="")),
        pcie_lanes=str(_nested(data, "nvme_pcie_link", "current_width", default="")),
        smr=smr,
        health_passed=_nested(data, "smart_status", "passed"),
        temperature=_integer(temperature) if temperature is not None else None,
        temperature_min=_nested(data, "temperature", "min"),
        temperature_max=_nested(data, "temperature", "max"),
        power_on_hours=_integer(_nested(data, "power_on_time", "hours", default=nvme.get("power_on_hours", 0))),
        power_cycles=_integer(data.get("power_cycle_count", nvme.get("power_cycles", 0))),
        attributes=parse_attributes(data),
        nvme=nvme,
        error_log=parse_error_log(data),
        self_test_log=list(_nested(data, "ata_smart_self_test_log", "standard", "table", default=[])),
        device_type=device_type,
        raw=data,
    )
    for attr in report.attributes:
        if attr.id == 193:
            report.load_cycles = attr.raw_int
    report.score = 100
    report = score_smart(report)
    report.vendor = detect_vendor(report.model)
    report.completeness = assess_completeness(report)
    report.wear = estimate_ssd_wear(report)
    report.firmware_check = check_firmware(report.model, report.firmware)
    report.sct_history = parse_smartctl_sct(data)
    report.risk_rating = risk_rating(report)
    report.verdict = plain_verdict(report)
    return report


class SmartUnavailable(RuntimeError):
    pass


class SmartService:
    """Uses an injected privileged client, keeping all smartctl calls out of the GUI."""
    def __init__(self, client: Any = None, mock_report: SmartReport | None = None):
        self.client = client
        self.mock_report = mock_report
        self._types: dict[str, str] = {}

    def read(self, device_path: str) -> SmartReport:
        if self.mock_report is not None:
            vlog(f"mock SMART read for {device_path}", prefix="smart")
            return self.mock_report
        if self.client is None:
            raise SmartUnavailable("No privileged SMART client is configured")
        candidates = [self._types[device_path]] if device_path in self._types else ["auto", *BRIDGE_TYPES]
        errors = []
        for device_type in candidates:
            args_type = [] if device_type == "auto" else ["-d", device_type]
            vlog(f"smartctl read {device_path} type={device_type}", prefix="smart")
            try:
                data = self.client.smart(device_path, args_type)
                self._types[device_path] = device_type
                report = parse_smartctl(data, device_path, device_type)
                vlog(
                    f"SMART {device_path}: score={report.score} badge={report.badge.value} "
                    f"attrs={len(report.attributes)} findings={len(report.findings)}",
                    prefix="smart",
                )
                return report
            except PrivilegedError:
                raise
            except (RuntimeError, ValueError) as exc:
                vlog(f"smartctl {device_path} type={device_type} failed: {exc}", prefix="smart")
                if "timed out" in str(exc).lower():
                    raise
                errors.append(str(exc))
        raise SmartUnavailable("SMART unavailable over this bridge: " + (errors[-1] if errors else "unknown error"))

    def start_self_test(self, device_path: str, test_type: str) -> dict[str, Any]:
        if test_type not in ("short", "long", "conveyance"):
            raise ValueError("Only short, long and conveyance self-tests are supported")
        vlog(f"starting {test_type} self-test on {device_path}", prefix="smart")
        if self.mock_report is not None:
            return {"status": "started", "type": test_type, "mock": True}
        if self.client is None:
            raise SmartUnavailable("No privileged SMART client is configured")
        return self.client.selftest(device_path, test_type)

    def poll_self_test(self, device_path: str, cancel: Callable[[], bool] | None = None,
                       callback: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        while not (cancel and cancel()):
            data = self.read(device_path).raw
            status = _nested(data, "ata_smart_self_test_log", "standard", "status", default={})
            vlog(f"self-test poll {device_path}: {status}", prefix="smart")
            if callback:
                callback(status)
            remaining = _integer(status.get("remaining_percent"), 0)
            if not status or remaining == 0:
                return status
            time.sleep(10)
        vlog(f"self-test polling cancelled for {device_path}", prefix="smart")
        return {"cancelled": True}


def filter_dmesg(lines: list[str] | str, device_names: list[str], serial: str = "") -> list[str]:
    """Filter kernel evidence with block-name boundaries (sda never matches sdab)."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    names = [name.removeprefix("/dev/") for name in device_names if name]
    pattern = re.compile(
        r"usb|uas|nvme|I/O error|reset|brownout|"
        + (r"\b(?:" + "|".join(re.escape(name) for name in names) + r")\b" if names else r"$^")
        + (r"|" + re.escape(serial) if serial else ""),
        re.IGNORECASE,
    )
    return [line for line in lines if pattern.search(line)]
