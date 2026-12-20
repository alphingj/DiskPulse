"""Detect missing SMART data caused by USB bridges, RAID controllers or NVMe gaps."""
from __future__ import annotations

from typing import Any

from .models import SmartReport

ATA_REQUIRED = (5, 9, 12, 194, 197, 198, 199)
NVME_REQUIRED = (
    "percentage_used", "data_units_written", "power_on_hours",
    "temperature", "media_errors", "available_spare",
)
USB_BRIDGE_TYPES = (
    "usbjmicron", "usbsunplus", "jmb39x", "jmb39x-q", "satajmicron",
    "usbasm1352r", "sntasmedia", "sntrealtek",
)


def _raw_device_type(report: SmartReport) -> str:
    raw = report.raw if isinstance(report.raw, dict) else {}
    device = raw.get("device")
    if isinstance(device, dict):
        return str(device.get("type", "")).lower()
    return ""


def assess_completeness(report: SmartReport) -> dict[str, Any]:
    """Return complete flag, missing items and a warning for hidden data."""
    missing: list[str] = []
    warnings: list[str] = []
    attrs = {item.id for item in report.attributes}
    nvme = report.nvme or {}
    device_type = (report.device_type or "").lower()
    raw_type = _raw_device_type(report)
    path = (report.device_path or "").lower()
    is_nvme = bool(nvme) or "nvme" in device_type or "nvme" in raw_type or "nvme" in path
    is_bridge = (
        any(token in device_type for token in USB_BRIDGE_TYPES)
        or "usb" in device_type
        or "usb" in raw_type
        or "usb" in path
    )
    is_raid = (
        "megaraid" in device_type
        or "raid" in device_type
        or "megaraid" in raw_type
        or "raid" in raw_type
    )

    if not report.smart_available:
        missing.append("SMART data")
        warnings.append("SMART data is unavailable; a clean report is not proof of health.")
    elif is_nvme:
        if not nvme:
            missing.append("NVMe health log")
        for field in NVME_REQUIRED:
            if field not in nvme or nvme.get(field) is None:
                missing.append(field)
    elif attrs:
        for attr_id in ATA_REQUIRED:
            if attr_id not in attrs:
                missing.append(f"attribute {attr_id}")
    else:
        missing.append("SMART attributes")

    if is_bridge and (not attrs or not nvme):
        warnings.append(
            "SMART attributes may be hidden by a USB bridge; a clean report is not proof of health."
        )
    if is_raid:
        warnings.append(
            "RAID controller may hide SMART attributes; use controller passthrough for full data."
        )
    if missing and not warnings:
        warnings.append(
            "Some expected SMART data is missing; the bridge or controller may hide it."
        )
    return {
        "complete": not missing,
        "missing": missing,
        "warning": " ".join(dict.fromkeys(warnings)),
    }
