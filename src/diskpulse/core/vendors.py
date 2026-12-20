"""Vendor detection and vendor-aware SMART attribute decoding."""
from __future__ import annotations

import re
from typing import Any

VENDORS = ("seagate", "western digital", "toshiba", "samsung", "generic")


def detect_vendor(model: str) -> str:
    text = (model or "").strip().lower()
    if not text:
        return "generic"
    if any(token in text for token in (
        "seagate", "ironwolf", "barracuda", "skynova", "skynawk", "exos",
        "firecuda", "st2000", "st3000", "st4000", "st8000", "st1000",
    )) or re.match(r"^st\d", text):
        return "seagate"
    if any(token in text for token in (
        "western digital", "wdc", "wd ", "wd_", "wd-", "ultrastar",
        "my passport", "my book", "elements", "easystore", "red plus",
        "red pro", "blue", "black", "purple", "green", "gold",
    )) or re.match(r"^wd\d", text):
        return "western digital"
    if any(token in text for token in (
        "toshiba", "hdwd", "dt01", "mg0", "mn0", "n300", "x300", "p300",
        "canvio", "kioxia",
    )):
        return "toshiba"
    if any(token in text for token in (
        "samsung", "ssd 980", "ssd 990", "ssd 970", "ssd 870", "ssd 860",
        "ssd 840", "pm9", "pm8", "sm9", "sm8", "evo", "pro 1tb",
    )):
        return "samsung"
    return "generic"


def _first_int(text: str) -> int | None:
    match = re.search(r"-?\d+", text or "")
    if match is None:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def _result(vendor: str, attr_id: int, raw_int: int,
            meaning: str, interpretation: str) -> dict[str, Any]:
    return {
        "vendor": vendor,
        "attribute_id": attr_id,
        "raw": raw_int,
        "meaning": meaning,
        "interpretation": interpretation,
    }


def decode_attribute(vendor: str, attr_id: int, raw_int: int,
                     raw_text: str = "") -> dict[str, Any]:
    """Decode a raw SMART attribute value with vendor-specific rules."""
    vendor = (vendor or "generic").lower()
    if vendor not in VENDORS:
        vendor = "generic"
    raw_int = int(raw_int or 0)
    raw_text = str(raw_text or "")

    if attr_id in (1, 7):
        label = "Raw read error rate" if attr_id == 1 else "Seek error rate"
        if vendor == "seagate":
            errors = raw_int & 0xFFFFFFFF
            operations = (raw_int >> 32) & 0xFFFF
            meaning = f"{label} (Seagate 48-bit encoding)"
            if errors == 0:
                interpretation = "No errors recorded"
            else:
                interpretation = f"{errors} errors across {operations} operations"
            return _result(vendor, attr_id, raw_int, meaning, interpretation)
        if vendor == "western digital":
            return _result(
                vendor, attr_id, raw_int,
                f"{label} (Western Digital vendor-specific)",
                "Vendor-specific raw value; not a direct error count on WD drives. "
                "Rely on the normalized value and other attributes.",
            )
        if vendor == "toshiba":
            return _result(
                vendor, attr_id, raw_int,
                f"{label} (Toshiba vendor-specific)",
                "Vendor-specific raw value; not a direct error count on Toshiba drives.",
            )
        meaning = f"{label} (Samsung)" if vendor == "samsung" else label
        interpretation = "No errors recorded" if raw_int == 0 else f"{raw_int} errors reported"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 5:
        meaning = "Reallocated sector count"
        if raw_int == 0:
            interpretation = "No reallocated sectors"
        elif raw_int <= 8:
            interpretation = f"{raw_int} reallocated sectors; small number, monitor growth"
        else:
            interpretation = f"{raw_int} reallocated sectors; back up and plan replacement"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 9:
        meaning = "Power-on hours"
        if raw_int <= 0:
            interpretation = "Less than one hour of power-on time"
        else:
            days = raw_int / 24.0
            years = raw_int / 8760.0
            interpretation = f"{raw_int} hours ({days:.0f} days, {years:.1f} years)"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 22:
        meaning = "Helium level in sealed enterprise drives"
        if raw_int == 0:
            interpretation = "Not reported or air-filled drive"
        elif raw_int >= 100:
            interpretation = "Helium level normal (100%)"
        elif raw_int >= 90:
            interpretation = f"{raw_int}% helium level; monitor for seal degradation"
        else:
            interpretation = f"{raw_int}% helium level; low helium may indicate a seal leak"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 174:
        meaning = "Unsafe shutdown count"
        if raw_int == 0:
            interpretation = "No unsafe shutdowns recorded"
        else:
            interpretation = f"{raw_int} unsafe shutdowns; check PSU and cable"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 187:
        meaning = "Reported uncorrectable errors"
        interpretation = (
            "No reported uncorrectable errors" if raw_int == 0
            else f"{raw_int} uncorrectable errors reported; back up now"
        )
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 188:
        meaning = "Command timeout count"
        interpretation = (
            "No command timeouts recorded" if raw_int == 0
            else f"{raw_int} command timeouts; check cable, port and power"
        )
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 191:
        meaning = "G-sense error rate (shock and vibration events)"
        if raw_int == 0:
            interpretation = "No shock events recorded"
        elif raw_int <= 100:
            interpretation = f"{raw_int} minor shock/vibration events"
        else:
            interpretation = f"{raw_int} significant shock/vibration events; secure the drive"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 192:
        meaning = "Power-off retract count"
        if raw_int == 0:
            interpretation = "No power-off retract events"
        else:
            interpretation = f"{raw_int} power-off retract events; check power supply and cable if rising"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 193:
        meaning = "Load cycle count (head load/unload cycles)"
        if raw_int == 0:
            interpretation = "No load cycles reported"
        elif raw_int < 300_000:
            interpretation = f"{raw_int} load cycles; within typical rating"
        elif raw_int < 600_000:
            interpretation = f"{raw_int} load cycles; high but within many drive ratings"
        else:
            interpretation = f"{raw_int} load cycles; near or beyond typical rating, monitor head parking"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 194:
        meaning = "Temperature in Celsius"
        temperature = _first_int(raw_text)
        if temperature is None:
            temperature = raw_int & 0xFF if raw_int > 255 else raw_int
        if temperature <= 0:
            interpretation = "Temperature not reported"
        elif temperature < 40:
            interpretation = f"{temperature}°C; cool"
        elif temperature <= 50:
            interpretation = f"{temperature}°C; normal"
        elif temperature <= 60:
            interpretation = f"{temperature}°C; warm, monitor airflow"
        else:
            interpretation = f"{temperature}°C; hot, improve cooling immediately"
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 197:
        meaning = "Current pending sector count"
        interpretation = (
            "No pending sectors" if raw_int == 0
            else f"{raw_int} unstable sectors waiting for reallocation; back up now"
        )
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 198:
        meaning = "Offline uncorrectable sector count"
        interpretation = (
            "No offline uncorrectable sectors" if raw_int == 0
            else f"{raw_int} uncorrectable sectors detected; back up and replace"
        )
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    if attr_id == 199:
        meaning = "UDMA CRC error count"
        interpretation = (
            "No interface CRC errors" if raw_int == 0
            else f"{raw_int} interface CRC errors; likely cable, port or enclosure fault rather than media damage"
        )
        return _result(vendor, attr_id, raw_int, meaning, interpretation)

    return _result(
        vendor, attr_id, raw_int,
        "Unknown SMART attribute",
        f"Raw value {raw_int}",
    )
