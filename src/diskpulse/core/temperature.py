"""Temperature history analytics and airflow recommendations."""
from __future__ import annotations

from datetime import datetime
from typing import Any


def _timestamp(value: Any) -> float | None:
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        number = float(value)
        return number / 1000 if number > 1e12 else number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
            return number / 1000 if number > 1e12 else number
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def temperature_analytics(samples: list[dict[str, Any]], warn_c: float = 50,
                          critical_c: float = 60) -> dict[str, Any]:
    """Summarise temperature samples and time spent above warning limits."""
    readings: list[tuple[float | None, float]] = []
    for sample in samples or []:
        value = sample.get("temperature_c")
        if value is None:
            continue
        try:
            temperature = float(value)
        except (TypeError, ValueError):
            continue
        readings.append((_timestamp(sample.get("timestamp")), temperature))

    if not readings:
        return {
            "current": None,
            "min": None,
            "max": None,
            "avg": None,
            "minutes_above_warn": 0.0,
            "minutes_above_critical": 0.0,
            "recommendation": "No temperature samples available.",
        }

    temperatures = [temperature for _, temperature in readings]
    current = temperatures[-1]
    minimum = min(temperatures)
    maximum = max(temperatures)
    average = round(sum(temperatures) / len(temperatures), 1)

    parsed = [(stamp, temperature) for stamp, temperature in readings if stamp is not None]
    minutes_warn = 0.0
    minutes_critical = 0.0
    if len(parsed) >= 2:
        parsed.sort(key=lambda item: item[0])
        for index in range(len(parsed) - 1):
            stamp, temperature = parsed[index]
            next_stamp = parsed[index + 1][0]
            delta_minutes = max(0.0, (next_stamp - stamp) / 60.0)
            if temperature > warn_c:
                minutes_warn += delta_minutes
            if temperature > critical_c:
                minutes_critical += delta_minutes
    else:
        minutes_warn = float(sum(1 for temperature in temperatures if temperature > warn_c))
        minutes_critical = float(sum(1 for temperature in temperatures if temperature > critical_c))

    if minutes_critical > 0 or maximum > critical_c:
        recommendation = (
            "Critical temperatures detected; improve airflow, reduce load and "
            "check the enclosure or chassis cooling immediately."
        )
    elif minutes_warn > 0 or maximum > warn_c:
        recommendation = (
            "Temperatures exceeded the warning threshold; improve airflow and "
            "monitor the drive during extended workloads."
        )
    else:
        recommendation = "Temperatures are within safe limits; keep airflow unobstructed."

    return {
        "current": current,
        "min": minimum,
        "max": maximum,
        "avg": average,
        "minutes_above_warn": round(minutes_warn, 2),
        "minutes_above_critical": round(minutes_critical, 2),
        "recommendation": recommendation,
    }
