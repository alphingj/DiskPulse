"""Cable, SATA link and USB connection diagnostics."""
from __future__ import annotations

import re
from typing import Any

from .models import DeviceInfo, SmartReport


def _attribute(report: SmartReport, attr_id: int) -> Any:
    return next((item for item in report.attributes if item.id == attr_id), None)


def _usb3_capable(udev: dict[str, str]) -> bool:
    version = (udev.get("ID_USB_VERSION", "") or udev.get("bcdUSB", "")).strip()
    if not version:
        return False
    try:
        if version.lower().startswith("0x"):
            return int(version, 16) >= 0x0300
        if "." in version:
            return int(version.partition(".")[0]) >= 3
        if len(version) == 1:
            return int(version) >= 3
        return int(version) >= 300
    except ValueError:
        return False


def _sata_link_speed(udev: dict[str, str]) -> float | None:
    for key in (
        "ID_ATA_LINK_SPEED", "ATA_LINK_SPEED",
        "ID_ATA_SATA_LINK_SPEED", "SATA_LINK_SPEED",
    ):
        value = udev.get(key)
        if not value:
            continue
        text = str(value).strip().lower()
        if "gen1" in text:
            return 1.5
        if "gen2" in text:
            return 3.0
        if "gen3" in text:
            return 6.0
        match = re.search(r"\d+(?:\.\d+)?", text)
        if match is None:
            continue
        number = float(match.group(0))
        if number > 100:
            return number / 1000.0
        return number
    if udev.get("ID_ATA_SATA_SIGNAL_RATE_GEN3"):
        return 6.0
    if udev.get("ID_ATA_SATA_SIGNAL_RATE_GEN2"):
        return 3.0
    if udev.get("ID_ATA_SATA_SIGNAL_RATE_GEN1"):
        return 1.5
    return None


def diagnose_connection(report: SmartReport,
                        device: DeviceInfo | None = None) -> list[dict[str, str]]:
    """Return likely cable, port, SATA link or USB issues for a drive."""
    issues: list[dict[str, str]] = []
    crc = _attribute(report, 199)
    if crc is not None and crc.raw_int > 0:
        issues.append({
            "issue": f"UDMA CRC errors recorded ({crc.raw_int})",
            "likely_cause": "Cable, port or USB enclosure fault rather than media damage",
            "recommendation": (
                "Replace or reseat the SATA/USB cable and try another port; "
                "confirm the CRC count stops increasing."
            ),
        })
    if device is None:
        return issues
    udev = device.udev or {}
    if udev.get("ID_ATA_SATA") or any(
        key in udev for key in ("ID_ATA_LINK_SPEED", "ATA_LINK_SPEED", "ID_ATA_SATA_LINK_SPEED")
    ):
        speed = _sata_link_speed(udev)
        if speed is not None and speed < 6.0:
            issues.append({
                "issue": f"SATA link speed downgraded to {speed:g} Gbps",
                "likely_cause": "Cable, port or backplane limiting SATA link negotiation",
                "recommendation": (
                    "Try a known-good SATA cable and port; check the backplane "
                    "and confirm the link trains at 6 Gbps."
                ),
            })
    usb = device.usb
    if usb is not None:
        speed = usb.link_speed_mbps
        if usb.bottleneck or (speed == 480 and _usb3_capable(udev)):
            issues.append({
                "issue": "USB link renegotiated to USB 2.0 speed (480 Mbps)",
                "likely_cause": "USB 3 device negotiated at USB 2.0 speed due to cable, port or enclosure",
                "recommendation": (
                    "Use a USB 3 cable and port; verify the enclosure supports USB 3 and UAS."
                ),
            })
        if usb.driver == "usb-storage" and speed is not None and speed >= 5000:
            issues.append({
                "issue": "USB mass-storage driver in use instead of UAS",
                "likely_cause": "UAS is not active for this enclosure or port",
                "recommendation": (
                    "Use a UAS-capable enclosure or driver for lower overhead and better performance."
                ),
            })
    return issues
