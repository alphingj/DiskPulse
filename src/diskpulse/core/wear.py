"""SSD wear and endurance estimation from NVMe and ATA SMART data."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .models import SmartReport


def _integer(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _history_rate(history: list[dict[str, Any]] | None) -> tuple[float, float, datetime] | None:
    points: list[tuple[datetime, float]] = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        percentage = item.get("percentage_used", item.get("value"))
        if percentage is None:
            continue
        timestamp = _parse_timestamp(
            item.get("timestamp") or item.get("date") or item.get("scanned_at")
        )
        if timestamp is None:
            continue
        try:
            points.append((timestamp, float(percentage)))
        except (TypeError, ValueError):
            continue
    if len(points) < 2:
        return None
    points.sort(key=lambda item: item[0])
    first_time, first_percentage = points[0]
    last_time, last_percentage = points[-1]
    if (first_time.tzinfo is None) != (last_time.tzinfo is None):
        first_time = first_time.replace(tzinfo=timezone.utc)
        last_time = last_time.replace(tzinfo=timezone.utc)
    days = (last_time - first_time).total_seconds() / 86400.0
    if days <= 0:
        return None
    rate = (last_percentage - first_percentage) / days
    if rate <= 0:
        return None
    return rate, last_percentage, last_time


def estimate_ssd_wear(report: SmartReport,
                      history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Estimate remaining SSD life and end date from NVMe or ATA wear data."""
    nvme = report.nvme or {}
    now = datetime.now(timezone.utc)
    percentage_used = nvme.get("percentage_used")
    if percentage_used is not None:
        used = max(0.0, min(100.0, float(_integer(percentage_used))))
        remaining = round(max(0.0, 100.0 - used), 1)
        basis_parts = [f"NVMe percentage_used={used:g}%"]
        estimated_end: str | None = None
        rate_info = _history_rate(history)
        if rate_info is not None:
            rate, last_percentage, last_time = rate_info
            days_left = max(0.0, (100.0 - last_percentage) / rate)
            estimated_end = (last_time + timedelta(days=days_left)).date().isoformat()
            basis_parts.append(f"history wear rate={rate:.2f}%/day")
        elif used > 0 and report.power_on_hours > 0:
            total_hours = report.power_on_hours / (used / 100.0)
            remaining_hours = max(0.0, total_hours - report.power_on_hours)
            estimated_end = (now + timedelta(hours=remaining_hours)).date().isoformat()
            basis_parts.append(f"power_on_hours={report.power_on_hours}")
        elif used >= 100:
            estimated_end = now.date().isoformat()
        return {
            "remaining_life_percent": remaining,
            "estimated_end_date": estimated_end,
            "basis": "; ".join(basis_parts),
        }

    attrs = {item.id: item for item in report.attributes}
    for attr_id in (233, 177):
        attr = attrs.get(attr_id)
        if attr is not None and attr.value > 0:
            remaining = round(max(0.0, min(100.0, float(attr.value))), 1)
            basis_parts = [f"ATA attribute {attr_id} normalized value={attr.value}"]
            estimated_end = None
            used = 100.0 - remaining
            if used > 0 and report.power_on_hours > 0:
                total_hours = report.power_on_hours / (used / 100.0)
                remaining_hours = max(0.0, total_hours - report.power_on_hours)
                estimated_end = (now + timedelta(hours=remaining_hours)).date().isoformat()
                basis_parts.append(f"power_on_hours={report.power_on_hours}")
            return {
                "remaining_life_percent": remaining,
                "estimated_end_date": estimated_end,
                "basis": "; ".join(basis_parts),
            }

    data_units = nvme.get("data_units_written")
    if data_units is not None:
        units = _integer(data_units)
        tbw = units * 512_000 / 1e12
        return {
            "remaining_life_percent": None,
            "estimated_end_date": None,
            "basis": (
                f"data_units_written={units} ({tbw:.2f} TB written); "
                "rated endurance not reported"
            ),
        }
    return {
        "remaining_life_percent": None,
        "estimated_end_date": None,
        "basis": "No SSD wear data available (not an NVMe drive or SMART data missing)",
    }
