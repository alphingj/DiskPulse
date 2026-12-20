"""Daily SMART scan orchestration, change detection and desktop notifications."""
from __future__ import annotations

import shutil
import subprocess
from typing import Any

from .log import vlog
from .models import RunRecord


def _finding_ids(item: dict[str, Any]) -> list[str]:
    findings = item.get("findings") or []
    result: list[str] = []
    for finding in findings:
        if isinstance(finding, dict):
            value = finding.get("id") or finding.get("title") or ""
        else:
            value = str(finding)
        if value:
            result.append(str(value))
    return sorted(set(result))


def scan_all(discovery: Any, smart_service: Any, store: Any) -> list[dict[str, Any]]:
    """Run a SMART read for every physical disk and persist each run."""
    results: list[dict[str, Any]] = []
    devices = discovery.snapshot()
    for device in devices:
        if getattr(device, "type", "") != "disk" or not getattr(device, "smart_capable", True):
            continue
        entry: dict[str, Any] = {
            "device_path": device.path,
            "model": device.model,
            "serial": device.serial,
            "run_id": "",
            "score": None,
            "badge": "",
            "temperature": None,
            "health_passed": None,
            "findings": [],
            "error": "",
        }
        try:
            report = smart_service.read(device.path)
            run = RunRecord.create(device, report)
            if store is not None:
                store.save_run(run)
            entry.update({
                "run_id": run.id,
                "score": report.score,
                "badge": report.badge.value,
                "temperature": report.temperature,
                "health_passed": report.health_passed,
                "findings": [finding.id for finding in report.findings],
            })
            vlog(
                f"monitor scan {device.path}: score={report.score} badge={report.badge.value}",
                prefix="monitor",
            )
        except Exception as exc:  # keep scanning the remaining disks
            entry["error"] = str(exc)
            vlog(f"monitor scan {device.path} failed: {exc}", prefix="monitor")
        results.append(entry)
    return results


def detect_changes(previous: list[dict[str, Any]],
                   current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare two scan result lists and return one dict per meaningful change."""
    def key(item: dict[str, Any]) -> str:
        return str(item.get("serial") or item.get("device_path") or item.get("model") or "")

    old = {key(item): item for item in previous}
    new = {key(item): item for item in current}
    changes: list[dict[str, Any]] = []

    def add(item: dict[str, Any], field: str, before: Any, after: Any, message: str) -> None:
        changes.append({
            "device_path": item.get("device_path", ""),
            "model": item.get("model", ""),
            "field": field,
            "previous": before,
            "current": after,
            "message": message,
        })

    for device_key, item in new.items():
        before = old.get(device_key)
        if before is None:
            add(item, "device", None, "present",
                f"New device detected: {item.get('model') or item.get('device_path')}")
            continue
        if before.get("score") != item.get("score"):
            add(item, "score", before.get("score"), item.get("score"),
                f"Health score changed from {before.get('score')} to {item.get('score')}")
        if before.get("badge") != item.get("badge"):
            add(item, "badge", before.get("badge"), item.get("badge"),
                f"Health badge changed from {before.get('badge')} to {item.get('badge')}")
        if before.get("health_passed") != item.get("health_passed"):
            add(item, "health_passed", before.get("health_passed"), item.get("health_passed"),
                "SMART overall health status changed")
        old_temp, new_temp = before.get("temperature"), item.get("temperature")
        if old_temp is not None and new_temp is not None and abs(new_temp - old_temp) >= 5:
            add(item, "temperature", old_temp, new_temp,
                f"Temperature changed from {old_temp}°C to {new_temp}°C")
        old_findings, new_findings = _finding_ids(before), _finding_ids(item)
        if old_findings != new_findings:
            added = sorted(set(new_findings) - set(old_findings))
            removed = sorted(set(old_findings) - set(new_findings))
            parts = []
            if added:
                parts.append("new: " + ", ".join(added))
            if removed:
                parts.append("resolved: " + ", ".join(removed))
            add(item, "findings", old_findings, new_findings,
                "SMART findings changed (" + "; ".join(parts) + ")")

    for device_key, item in old.items():
        if device_key not in new:
            add(item, "device", "present", None,
                f"Device no longer detected: {item.get('model') or item.get('device_path')}")
    return changes


def systemd_unit_files() -> dict[str, str]:
    """Return user service and timer unit text for a daily SMART scan."""
    service = """[Unit]
Description=DiskPulse Pro daily SMART scan
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/usr/bin/diskpulse-pro monitor --once
Nice=10
IOSchedulingClass=idle
"""
    timer = """[Unit]
Description=Run DiskPulse Pro SMART scan daily

[Timer]
OnCalendar=daily
Persistent=true
RandomizedDelaySec=15m

[Install]
WantedBy=timers.target
"""
    return {"service": service, "timer": timer}


def notify_desktop(title: str, body: str) -> bool:
    """Send a desktop notification with notify-send when it is installed."""
    binary = shutil.which("notify-send")
    if not binary:
        return False
    try:
        completed = subprocess.run(
            [binary, title, body],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_once(discovery: Any, smart_service: Any, store: Any,
             previous: list[dict[str, Any]] | None = None,
             alert_config: Any = None, notify: bool = True) -> dict[str, Any]:
    """Scan all disks, detect changes and optionally notify or alert."""
    results = scan_all(discovery, smart_service, store)
    changes = detect_changes(previous or [], results)
    notified = False
    alert_results: dict[str, Any] | None = None
    if changes:
        title = "DiskPulse Pro: storage changes detected"
        body = "\n".join(change["message"] for change in changes[:5])
        if notify:
            notified = notify_desktop(title, body)
        if alert_config is not None:
            from .alerts import send_alert
            alert_results = send_alert(alert_config, title, body)
    return {
        "results": results,
        "changes": changes,
        "notified": notified,
        "alert_results": alert_results,
    }
