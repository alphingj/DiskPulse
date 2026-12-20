"""Parse SCT temperature history from smartctl JSON output."""
from __future__ import annotations

import json
from typing import Any


def parse_sct_temperature_history(smartctl_json: dict[str, Any] | str) -> list[dict[str, Any]]:
    """Return [{hours, temperature_c}] from an SCT temperature history section."""
    if isinstance(smartctl_json, str):
        try:
            data = json.loads(smartctl_json)
        except (TypeError, ValueError):
            return []
    elif isinstance(smartctl_json, dict):
        data = smartctl_json
    else:
        return []
    if not isinstance(data, dict):
        return []
    section: dict[str, Any] | None = None
    for key in (
        "ata_sct_temperature_history", "sct_temperature_history",
        "sct_temp_history", "temperature_history",
    ):
        value = data.get(key)
        if isinstance(value, dict):
            section = value
            break
    if section is None:
        if "table" in data:
            section = data
        else:
            return []
    table = section.get("table") or section.get("entries") or []
    if not isinstance(table, list):
        return []
    interval_minutes = section.get("logging_interval_minutes", section.get("interval_minutes", 1))
    try:
        interval_minutes = float(interval_minutes)
    except (TypeError, ValueError):
        interval_minutes = 1.0
    points: list[dict[str, Any]] = []
    for index, entry in enumerate(table):
        if not isinstance(entry, dict):
            continue
        temperature = entry.get("temperature", entry.get("temperature_c", entry.get("temp")))
        if temperature is None:
            continue
        try:
            temperature_c = int(temperature)
        except (TypeError, ValueError):
            continue
        if entry.get("hours") is not None:
            try:
                hours = float(entry["hours"])
            except (TypeError, ValueError):
                hours = index * interval_minutes / 60.0
        elif entry.get("interval") is not None:
            try:
                hours = float(entry["interval"]) * interval_minutes / 60.0
            except (TypeError, ValueError):
                hours = index * interval_minutes / 60.0
        else:
            hours = index * interval_minutes / 60.0
        points.append({"hours": round(hours, 2), "temperature_c": temperature_c})
    points.sort(key=lambda item: item["hours"])
    return points


def parse_smartctl_sct(payload: dict[str, Any] | str) -> list[dict[str, Any]]:
    """Parse SCT temperature history from a smartctl JSON payload or string."""
    return parse_sct_temperature_history(payload)
