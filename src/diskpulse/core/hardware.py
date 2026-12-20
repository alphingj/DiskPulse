"""RAID passthrough, NVMe health fields, USB bridge fallback and platform probes."""
from __future__ import annotations

import os
import platform
import re
import shutil
from typing import Any

from .smart import BRIDGE_TYPES


def parse_megaraid_devices(text: str) -> list[dict[str, Any]]:
    """Parse smartctl --scan-open lines that expose MegaRAID passthrough devices."""
    devices: list[dict[str, Any]] = []
    pattern = re.compile(
        r"(?P<device>/\S+)\s+-d\s+(?P<type>megaraid,(?P<id>\d+))"
        r"(?:.*?#\s*/dev/bus/(?P<controller>\d+))?"
    )
    for line in (text or "").splitlines():
        match = pattern.search(line)
        if not match:
            continue
        device = match.group("device")
        megaraid_id = int(match.group("id"))
        controller = int(match.group("controller")) if match.group("controller") else None
        devices.append({
            "device": device,
            "id": megaraid_id,
            "megaraid_id": megaraid_id,
            "controller": controller,
            "type": match.group("type"),
            "args": ["-d", match.group("type"), device],
            "line": line.strip(),
        })
    return devices


def smartctl_device_args(device: str, controller: Any = None) -> list[str]:
    """Build smartctl device arguments, including MegaRAID passthrough syntax."""
    if controller is None:
        return ["-d", "auto", device]
    if isinstance(controller, dict):
        device_type = controller.get("type") or f"megaraid,{controller.get('id', 0)}"
    else:
        text = str(controller)
        if text.startswith("megaraid,"):
            device_type = text
        elif text.isdigit():
            device_type = f"megaraid,{text}"
        else:
            device_type = text
    return ["-d", device_type, device]


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def nvme_health_summary(report: Any) -> dict[str, int | None]:
    """Extract the key NVMe endurance and integrity fields from a report."""
    if isinstance(report, dict):
        nvme = report.get("nvme") if isinstance(report.get("nvme"), dict) else report
    else:
        nvme = getattr(report, "nvme", None) or {}
    if not isinstance(nvme, dict):
        nvme = {}
    return {
        "percentage_used": _int_or_none(nvme.get("percentage_used")),
        "available_spare": _int_or_none(nvme.get("available_spare")),
        "media_errors": _int_or_none(nvme.get("media_errors")),
        "data_units_written": _int_or_none(nvme.get("data_units_written")),
    }


def usb_bridge_fallback(device: Any = None) -> list[str]:
    """Return candidate smartctl -d types to try for USB bridge passthrough."""
    return list(BRIDGE_TYPES)


def platform_capabilities() -> dict[str, Any]:
    """Probe the local platform and available storage tooling."""
    system = platform.system()
    return {
        "system": system,
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "linux": system == "Linux",
        "smartctl": shutil.which("smartctl") is not None,
        "nvme": shutil.which("nvme") is not None,
        "lsblk": shutil.which("lsblk") is not None,
        "notify_send": shutil.which("notify-send") is not None,
        "systemd": shutil.which("systemctl") is not None,
        "root": (os.geteuid() == 0) if hasattr(os, "geteuid") else False,
    }
