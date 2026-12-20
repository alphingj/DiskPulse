"""SMART history trends, attribute deltas and simple failure prediction."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .models import SmartReport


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


def _report_timestamp(report: SmartReport) -> datetime | None:
    raw = report.raw if isinstance(report.raw, dict) else {}
    for key in ("timestamp", "scanned_at", "started_at", "finished_at", "date"):
        parsed = _parse_timestamp(raw.get(key))
        if parsed is not None:
            return parsed
    return None


def _days_between(previous: SmartReport, current: SmartReport) -> int:
    previous_time = _report_timestamp(previous)
    current_time = _report_timestamp(current)
    if previous_time is None or current_time is None:
        return 0
    if (previous_time.tzinfo is None) != (current_time.tzinfo is None):
        previous_time = previous_time.replace(tzinfo=timezone.utc)
        current_time = current_time.replace(tzinfo=timezone.utc)
    delta = current_time - previous_time
    return max(0, int(round(delta.total_seconds() / 86400)))


def attribute_deltas(previous: SmartReport, current: SmartReport,
                     days: int | None = None) -> dict[int, dict[str, Any]]:
    """Compare current SMART attributes with the previous report for the same serial."""
    if days is None:
        days = _days_between(previous, current)
    previous_attrs = {item.id: item for item in previous.attributes}
    deltas: dict[int, dict[str, Any]] = {}
    for attr in current.attributes:
        old = previous_attrs.get(attr.id)
        old_raw = old.raw_int if old is not None else 0
        deltas[attr.id] = {
            "name": attr.name,
            "raw": attr.raw,
            "current": attr.raw_int,
            "previous": old_raw,
            "delta": attr.raw_int - old_raw,
            "days": days,
        }
    return deltas


def format_delta(delta: int, days: int | None = None) -> str:
    """Format an attribute change for display, e.g. '+66 in 9 days'."""
    if delta == 0:
        return "+0 since last scan"
    if days is None or days <= 0:
        return f"{delta:+d} since last scan"
    unit = "day" if days == 1 else "days"
    return f"{delta:+d} in {days} {unit}"


def _point_xy(point: Any, index: int) -> tuple[float, float] | None:
    if isinstance(point, (tuple, list)) and len(point) >= 2:
        try:
            return float(point[0]), float(point[1])
        except (TypeError, ValueError):
            return None
    if not isinstance(point, dict):
        return None
    value: float | None = None
    for key in ("value", "raw_int", "raw", "current"):
        if key in point and point[key] is not None:
            try:
                value = float(point[key])
            except (TypeError, ValueError):
                value = None
            if value is not None:
                break
    if value is None:
        return None
    for key in ("days", "day", "hours"):
        if key in point and point[key] is not None:
            try:
                x = float(point[key])
            except (TypeError, ValueError):
                continue
            if key == "hours":
                x /= 24.0
            return x, value
    for key in ("timestamp", "date", "time", "scanned_at"):
        timestamp = _parse_timestamp(point.get(key))
        if timestamp is not None:
            return timestamp.timestamp() / 86400.0, value
    return float(index), value


def predict_threshold(history_points: list[Any], threshold: float) -> float | None:
    """Estimate weeks until a value reaches threshold using a simple linear fit."""
    points: list[tuple[float, float]] = []
    for index, point in enumerate(history_points or []):
        xy = _point_xy(point, index)
        if xy is not None:
            points.append(xy)
    if len(points) < 2:
        return None
    points.sort(key=lambda item: item[0])
    origin = points[0][0]
    xs = [x - origin for x, _ in points]
    ys = [y for _, y in points]
    current = ys[-1]
    if current >= threshold:
        return 0.0
    count = len(xs)
    mean_x = sum(xs) / count
    mean_y = sum(ys) / count
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / denominator
    if slope <= 0:
        return None
    days = (threshold - current) / slope
    if days <= 0:
        return 0.0
    return round(days / 7.0, 1)


def smart_history_points(store: Any, serial: str,
                         attr_id: int | None = None) -> list[dict[str, Any]]:
    """Extract normalized history points from a list of dicts or a store object."""
    if store is None:
        return []
    entries: list[Any]
    if isinstance(store, (list, tuple)):
        entries = list(store)
    elif hasattr(store, "smart_history"):
        entries = list(store.smart_history(serial) or [])
    elif hasattr(store, "list_smart_history"):
        entries = list(store.list_smart_history(serial) or [])
    else:
        return []
    points: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_serial = entry.get("serial")
        if entry_serial not in (None, "") and str(entry_serial) != str(serial):
            continue
        timestamp = (
            entry.get("timestamp")
            or entry.get("scanned_at")
            or entry.get("date")
            or entry.get("started_at")
            or ""
        )
        value = entry.get("value")
        if attr_id is not None:
            attributes = entry.get("attributes")
            if isinstance(attributes, dict):
                attr = attributes.get(attr_id, attributes.get(str(attr_id)))
                if isinstance(attr, dict):
                    value = attr.get("raw_int", attr.get("value", attr.get("raw")))
                elif attr is not None:
                    value = attr
            elif isinstance(attributes, list):
                for item in attributes:
                    if isinstance(item, dict) and int(item.get("id", -1)) == attr_id:
                        value = item.get("raw_int", item.get("value", item.get("raw")))
                        break
        elif value is None:
            value = entry.get("raw_int", entry.get("raw"))
        point: dict[str, Any] = {"timestamp": timestamp, "value": value}
        if entry.get("days") is not None:
            point["days"] = entry["days"]
        points.append(point)
    return points
