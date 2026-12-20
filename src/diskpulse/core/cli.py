"""Headless scan command helpers: orchestration, exit codes and output formats."""
from __future__ import annotations

import argparse
import json
from typing import Any, Iterable, Sequence

from .models import Badge, RunRecord, Severity, SmartReport, json_value


def _severity_from_smart(smart: Any) -> str:
    if smart is None:
        return "INFO"
    if isinstance(smart, SmartReport):
        if any(item.severity == Severity.CRITICAL for item in smart.findings):
            return "CRITICAL"
        if any(item.severity == Severity.WARNING for item in smart.findings):
            return "WARNING"
        if smart.badge == Badge.AT_RISK or smart.score < 50:
            return "CRITICAL"
        if smart.badge == Badge.CAUTION or smart.score < 80:
            return "WARNING"
        return "INFO"
    if isinstance(smart, dict):
        findings = smart.get("findings") or []
        severities = []
        for item in findings:
            if isinstance(item, dict):
                severities.append(str(item.get("severity", "")).upper())
            else:
                value = getattr(item, "severity", "")
                severities.append(str(getattr(value, "value", value)).upper())
        if "CRITICAL" in severities:
            return "CRITICAL"
        if "WARNING" in severities:
            return "WARNING"
        badge = str(smart.get("badge", "")).upper().replace("_", " ")
        score = smart.get("score")
        if badge == "AT RISK" or (isinstance(score, (int, float)) and score < 50):
            return "CRITICAL"
        if badge == "CAUTION" or (isinstance(score, (int, float)) and score < 80):
            return "WARNING"
        return "INFO"
    return "INFO"


def _report_severity(report: Any) -> str:
    if isinstance(report, SmartReport):
        return _severity_from_smart(report)
    if isinstance(report, dict):
        explicit = str(report.get("severity", "")).upper()
        if explicit in ("CRITICAL", "WARNING", "INFO"):
            return explicit
        if "smart" in report:
            nested = _severity_from_smart(report.get("smart"))
            if nested != "INFO":
                return nested
        return _severity_from_smart(report)
    return "INFO"


def scan_all(discovery: Any, smart_service: Any, store: Any = None) -> list[dict[str, Any]]:
    """Scan every discovered device, save runs and return JSON-friendly reports."""
    devices = discovery.snapshot() if hasattr(discovery, "snapshot") else discovery
    reports: list[dict[str, Any]] = []
    for device in devices or []:
        smart = None
        error = ""
        try:
            smart = smart_service.read(device.path)
        except Exception as exc:  # noqa: BLE001 - one failed device must not stop the scan
            error = str(exc)
        run_id = ""
        if store is not None:
            try:
                run = RunRecord.create(device, smart)
                run_id = store.save_run(run)
            except Exception as exc:  # noqa: BLE001 - history failure is reported, not fatal
                error = error or str(exc)
        severity = _severity_from_smart(smart) if smart is not None else ("WARNING" if error else "INFO")
        reports.append({
            "device": device.to_dict() if hasattr(device, "to_dict") else device,
            "device_path": getattr(device, "path", ""),
            "smart": smart.to_dict() if hasattr(smart, "to_dict") else smart,
            "run_id": run_id,
            "score": getattr(smart, "score", None),
            "badge": getattr(getattr(smart, "badge", None), "value", None),
            "severity": severity,
            "error": error,
        })
    return reports


def exit_code_for_reports(reports: Iterable[Any]) -> int:
    """Return 0 for healthy, 1 for warnings and 2 for critical findings."""
    code = 0
    for report in reports or []:
        severity = _report_severity(report)
        if severity == "CRITICAL":
            return 2
        if severity == "WARNING":
            code = max(code, 1)
    return code


def format_json(reports: Any) -> str:
    """Serialize reports as stable, indented JSON."""
    return json.dumps(json_value(reports), indent=2, sort_keys=True, default=str)


def _escape_label(value: Any) -> str:
    text = str(value)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _metric_fields(report: Any) -> dict[str, Any]:
    if isinstance(report, SmartReport):
        return {
            "device": report.device_path or "unknown",
            "model": report.model or "unknown",
            "score": report.score,
            "temperature": report.temperature,
            "findings": len(report.findings),
            "severity": _severity_from_smart(report),
        }
    if not isinstance(report, dict):
        return {"device": "unknown", "model": "unknown", "score": None,
                "temperature": None, "findings": None, "severity": "INFO"}
    device = report.get("device") if isinstance(report.get("device"), dict) else {}
    smart = report.get("smart")
    smart_dict = smart if isinstance(smart, dict) else {}
    device_path = (
        report.get("device_path")
        or device.get("path")
        or smart_dict.get("device_path")
        or getattr(smart, "device_path", "")
        or "unknown"
    )
    model = device.get("model") or smart_dict.get("model") or getattr(smart, "model", "") or "unknown"
    score = report.get("score", smart_dict.get("score", getattr(smart, "score", None)))
    temperature = report.get("temperature", smart_dict.get("temperature", getattr(smart, "temperature", None)))
    findings = report.get("findings")
    if findings is None:
        findings = smart_dict.get("findings", getattr(smart, "findings", None))
    finding_count = len(findings) if isinstance(findings, (list, tuple)) else None
    return {
        "device": device_path,
        "model": model,
        "score": score,
        "temperature": temperature,
        "findings": finding_count,
        "severity": _report_severity(report),
    }


def prometheus_metrics(reports: Iterable[Any]) -> str:
    """Render scan reports in Prometheus text exposition format."""
    items = list(reports or [])
    lines = [
        "# HELP diskpulse_scan_reports_total Number of scanned devices",
        "# TYPE diskpulse_scan_reports_total gauge",
        f"diskpulse_scan_reports_total {len(items)}",
        "# HELP diskpulse_smart_score SMART health score (0-100)",
        "# TYPE diskpulse_smart_score gauge",
    ]
    fields = sorted((_metric_fields(item) for item in items),
                    key=lambda item: (str(item["device"]), str(item["model"])))
    for item in fields:
        labels = f'device="{_escape_label(item["device"])}",model="{_escape_label(item["model"])}"'
        if item["score"] is not None:
            lines.append(f"diskpulse_smart_score{{{labels}}} {item['score']}")
    lines.extend([
        "# HELP diskpulse_smart_temperature_celsius Drive temperature in Celsius",
        "# TYPE diskpulse_smart_temperature_celsius gauge",
    ])
    for item in fields:
        if item["temperature"] is not None:
            labels = f'device="{_escape_label(item["device"])}",model="{_escape_label(item["model"])}"'
            lines.append(f"diskpulse_smart_temperature_celsius{{{labels}}} {item['temperature']}")
    lines.extend([
        "# HELP diskpulse_smart_findings_total Number of SMART findings",
        "# TYPE diskpulse_smart_findings_total gauge",
    ])
    for item in fields:
        if item["findings"] is not None:
            labels = f'device="{_escape_label(item["device"])}",model="{_escape_label(item["model"])}"'
            lines.append(f"diskpulse_smart_findings_total{{{labels}}} {item['findings']}")
    lines.extend([
        "# HELP diskpulse_device_healthy Whether the device is healthy (1=yes, 0=no)",
        "# TYPE diskpulse_device_healthy gauge",
    ])
    for item in fields:
        labels = f'device="{_escape_label(item["device"])}",model="{_escape_label(item["model"])}"'
        healthy = 1 if item["severity"] == "INFO" else 0
        lines.append(f"diskpulse_device_healthy{{{labels}}} {healthy}")
    return "\n".join(lines) + "\n"


def parse_scan_args(argv: Sequence[str] | None = None) -> dict[str, Any]:
    """Parse simple scan CLI arguments into a plain dictionary."""
    parser = argparse.ArgumentParser(prog="diskpulse scan", add_help=True)
    parser.add_argument("devices", nargs="*", help="Device paths to scan")
    parser.add_argument("--device", action="append", default=[], dest="device_options",
                        help="Device path to scan (repeatable)")
    parser.add_argument("--all", action="store_true", dest="all_devices",
                        help="Scan all discovered devices")
    parser.add_argument("--json", action="store_true", dest="json_output",
                        help="Emit JSON output")
    parser.add_argument("--prometheus", action="store_true", dest="prometheus_output",
                        help="Emit Prometheus metrics")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logging")
    parser.add_argument("--output", default=None, help="Write output to this file")
    namespace = parser.parse_args(list(argv) if argv is not None else None)
    devices: list[str] = []
    seen: set[str] = set()
    for item in [*namespace.device_options, *namespace.devices]:
        if item not in seen:
            seen.add(item)
            devices.append(item)
    return {
        "devices": devices,
        "all": namespace.all_devices,
        "json": namespace.json_output,
        "prometheus": namespace.prometheus_output,
        "verbose": namespace.verbose,
        "output": namespace.output,
    }
