"""Extended benchmark phase builders, repeat statistics and scheduling helpers."""
from __future__ import annotations

import json
import math
import os
import statistics
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

from .models import BenchmarkPhase, BenchmarkResult, DeviceInfo, utc_now

QD_LEVELS = (1, 2, 4, 8, 16, 32, 64)
MIXED_RATIOS = ((100, 0), (70, 30), (50, 50), (0, 100))


def _validate_inputs(file_size_mb: int, runtime: int) -> int:
    if not 1 <= runtime <= 3600:
        raise ValueError("Runtime must be between 1 and 3600 seconds")
    if not 8 <= file_size_mb <= 65536:
        raise ValueError("Test file size must be between 8 and 65536 MiB")
    return file_size_mb * 1024**2


def _phase(preset: str, name: str, rw: str, bs: str, iodepth: int,
           runtime: int, size_bytes: int, rwmixread: int | None = None) -> BenchmarkPhase:
    return BenchmarkPhase(
        preset=preset,
        name=name,
        rw=rw,
        bs=bs,
        iodepth=iodepth,
        numjobs=1,
        runtime=runtime,
        size_bytes=size_bytes,
        rwmixread=rwmixread,
    )


def build_qd_scaling_phases(preset: str = "QD Scaling", file_size_mb: int = 2048,
                            runtime: int = 10) -> list[BenchmarkPhase]:
    """Build one random-read phase for each queue depth from 1 to 64."""
    size = _validate_inputs(file_size_mb, runtime)
    return [
        _phase(preset, f"qd_{qd}_randread", "randread", "4K", qd, runtime, size)
        for qd in QD_LEVELS
    ]


def build_mixed_ratio_phases(file_size_mb: int = 2048, runtime: int = 10,
                             preset: str = "Mixed Ratio") -> list[BenchmarkPhase]:
    """Build mixed read/write phases for 100/0, 70/30, 50/50 and 0/100."""
    size = _validate_inputs(file_size_mb, runtime)
    return [
        _phase(preset, f"mixed_{read}_{write}", "randrw", "4K", 16, runtime, size,
               rwmixread=read)
        for read, write in MIXED_RATIOS
    ]


def build_steady_state_phases(file_size_mb: int = 2048, runtime: int = 60,
                              preset: str = "Steady State") -> list[BenchmarkPhase]:
    """Build sustained sequential and random phases for steady-state testing."""
    size = _validate_inputs(file_size_mb, runtime)
    return [
        _phase(preset, "steady_state_write", "write", "1M", 8, runtime, size),
        _phase(preset, "steady_state_read", "read", "1M", 8, runtime, size),
        _phase(preset, "steady_state_randwrite", "randwrite", "4K", 16, runtime, size),
        _phase(preset, "steady_state_randread", "randread", "4K", 16, runtime, size),
    ]


def build_thermal_stress_phases(file_size_mb: int = 2048, runtime: int = 300,
                                preset: str = "Thermal Stress") -> list[BenchmarkPhase]:
    """Build sustained write, read and mixed phases for thermal stress."""
    size = _validate_inputs(file_size_mb, runtime)
    return [
        _phase(preset, "thermal_write", "write", "1M", 16, runtime, size),
        _phase(preset, "thermal_read", "read", "1M", 16, runtime, size),
        _phase(preset, "thermal_mixed", "randrw", "4K", 16, runtime, size, rwmixread=70),
    ]


def _profile(preset: str, specs: Sequence[tuple[str, str, str, int, int | None]],
             file_size_mb: int = 2048, runtime: int = 10) -> list[BenchmarkPhase]:
    size = _validate_inputs(file_size_mb, runtime)
    return [
        _phase(preset, name, rw, bs, iodepth, runtime, size, rwmixread)
        for name, rw, bs, iodepth, rwmixread in specs
    ]


WORKLOAD_PROFILES: dict[str, list[BenchmarkPhase]] = {
    "database": _profile("Database", [
        ("db_randread_4k", "randread", "4K", 32, None),
        ("db_randwrite_4k", "randwrite", "4K", 32, None),
        ("db_mixed_70_30", "randrw", "4K", 16, 70),
        ("db_log_write_64k", "write", "64K", 8, None),
    ]),
    "video_editing": _profile("Video Editing", [
        ("video_seq_write", "write", "1M", 8, None),
        ("video_seq_read", "read", "1M", 8, None),
        ("video_mixed_80_20", "randrw", "256K", 16, 80),
        ("video_scrub_read", "read", "64K", 16, None),
    ]),
    "torrent": _profile("Torrent", [
        ("torrent_mixed_50_50", "randrw", "64K", 16, 50),
        ("torrent_randwrite", "randwrite", "4K", 16, None),
        ("torrent_randread", "randread", "4K", 16, None),
    ]),
    "boot_load": _profile("Boot Load", [
        ("boot_randread_4k", "randread", "4K", 32, None),
        ("boot_read_64k", "read", "64K", 16, None),
        ("boot_randread_256k", "randread", "256K", 8, None),
    ]),
    "backup": _profile("Backup", [
        ("backup_seq_write", "write", "1M", 8, None),
        ("backup_seq_read", "read", "1M", 8, None),
        ("backup_verify_read", "read", "4M", 4, None),
    ]),
}


def build_workload_profile(name: str, file_size_mb: int = 2048,
                           runtime: int = 10) -> list[BenchmarkPhase]:
    """Return a fresh phase list for a named workload profile."""
    key = (name or "").strip().lower().replace(" ", "_")
    if key not in WORKLOAD_PROFILES:
        raise ValueError(f"Unknown workload profile: {name}")
    template = WORKLOAD_PROFILES[key]
    size = _validate_inputs(file_size_mb, runtime)
    return [
        _phase(phase.preset, phase.name, phase.rw, phase.bs, phase.iodepth,
               runtime, size, phase.rwmixread)
        for phase in template
    ]


def _outliers(values: Sequence[float]) -> list[float]:
    if len(values) < 3:
        return []
    ordered = sorted(float(item) for item in values)
    if len(ordered) >= 4:
        def quantile(fraction: float) -> float:
            position = fraction * (len(ordered) - 1)
            lower = math.floor(position)
            upper = math.ceil(position)
            if lower == upper:
                return ordered[lower]
            weight = position - lower
            return ordered[lower] * (1 - weight) + ordered[upper] * weight

        q1, q3 = quantile(0.25), quantile(0.75)
        iqr = q3 - q1
        if iqr > 0:
            low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            return [value for value in ordered if value < low or value > high]
    mean = statistics.fmean(ordered)
    std = statistics.pstdev(ordered)
    if std == 0:
        return []
    return [value for value in ordered if abs(value - mean) > 1.5 * std]


def _stats(values: Sequence[float]) -> dict[str, Any]:
    numbers = [float(item) for item in values]
    if not numbers:
        return {"mean": 0.0, "std": 0.0, "outliers": [], "count": 0}
    return {
        "mean": statistics.fmean(numbers),
        "std": statistics.pstdev(numbers) if len(numbers) > 1 else 0.0,
        "outliers": _outliers(numbers),
        "count": len(numbers),
    }


def repeat_results(results: Iterable[Any], repeats: int = 3) -> dict[str, Any]:
    """Aggregate repeated measurements with mean, standard deviation and outliers."""
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    items = list(results)
    if not items:
        return {"mean": {}, "std": {}, "outliers": {}, "count": 0, "repeats": repeats}
    if all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in items):
        stats = _stats(items)
        return {
            "mean": stats["mean"],
            "std": stats["std"],
            "outliers": stats["outliers"],
            "count": stats["count"],
            "repeats": repeats,
        }
    if all(isinstance(item, BenchmarkResult) for item in items):
        metrics = ("bw_bytes", "iops", "clat_mean_ns", "clat_p99_ns", "clat_p999_ns", "mb_s")
        mean: dict[str, float] = {}
        std: dict[str, float] = {}
        outliers: dict[str, list[float]] = {}
        for metric in metrics:
            stats = _stats([getattr(item, metric) for item in items])
            mean[metric] = stats["mean"]
            std[metric] = stats["std"]
            outliers[metric] = stats["outliers"]
        by_phase: dict[str, dict[str, Any]] = {}
        grouped: dict[str, list[BenchmarkResult]] = {}
        for item in items:
            grouped.setdefault(item.phase.name, []).append(item)
        for name, group in grouped.items():
            by_phase[name] = {
                "count": len(group),
                "mean_bw_bytes": statistics.fmean(item.bw_bytes for item in group),
                "mean_iops": statistics.fmean(item.iops for item in group),
                "mean_p99_ns": statistics.fmean(item.clat_p99_ns for item in group),
            }
        return {
            "mean": mean,
            "std": std,
            "outliers": outliers,
            "count": len(items),
            "repeats": repeats,
            "by_phase": by_phase,
        }
    if all(isinstance(item, dict) for item in items):
        keys = sorted({key for item in items for key, value in item.items()
                       if isinstance(value, (int, float)) and not isinstance(value, bool)})
        mean = {}
        std = {}
        outliers = {}
        for key in keys:
            stats = _stats([item[key] for item in items if isinstance(item.get(key), (int, float))])
            mean[key] = stats["mean"]
            std[key] = stats["std"]
            outliers[key] = stats["outliers"]
        return {
            "mean": mean,
            "std": std,
            "outliers": outliers,
            "count": len(items),
            "repeats": repeats,
        }
    raise TypeError("repeat_results expects numbers, BenchmarkResult objects or dicts")


def save_state(path: str | Path, state: dict[str, Any]) -> str:
    """Atomically persist pause/resume state as JSON."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "saved_at": utc_now(), "state": state}
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str))
    os.replace(temporary, target)
    return str(target)


def load_state(path: str | Path) -> dict[str, Any] | None:
    """Load pause/resume state; missing or corrupt files return None."""
    target = Path(path)
    try:
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("state"), dict):
        return data["state"]
    return data if isinstance(data, dict) else None


def clear_state(path: str | Path) -> bool:
    """Remove a saved state file if present."""
    try:
        Path(path).unlink()
        return True
    except FileNotFoundError:
        return False


def _parse_clock(value: str | time | datetime) -> time:
    if isinstance(value, datetime):
        return value.timetz().replace(tzinfo=None)
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    text = str(value).strip()
    parts = text.split(":")
    if len(parts) not in (2, 3):
        raise ValueError(f"Invalid time value: {value!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
        return time(hour, minute, second)
    except ValueError as exc:
        raise ValueError(f"Invalid time value: {value!r}") from exc


def parse_schedule_window(window: str | Sequence[str] | dict[str, str]) -> tuple[time, time]:
    """Parse a schedule window such as '22:00-06:00' into start and end times."""
    if isinstance(window, dict):
        start, end = window.get("start", ""), window.get("end", "")
    elif isinstance(window, str):
        if "-" not in window:
            raise ValueError("Schedule window must look like HH:MM-HH:MM")
        start, end = window.split("-", 1)
    else:
        values = list(window)
        if len(values) != 2:
            raise ValueError("Schedule window must contain start and end")
        start, end = values
    return _parse_clock(start), _parse_clock(end)


def _coerce_now(now: datetime | time | str | None) -> datetime:
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, time):
        return datetime.combine(datetime.now().date(), now)
    text = str(now).strip()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return datetime.combine(datetime.now().date(), _parse_clock(text))


def in_schedule_window(now: datetime | time | str | None,
                       start: str | time | datetime,
                       end: str | time | datetime) -> bool:
    """Return True when now falls inside the daily window, including midnight wrap."""
    current = _coerce_now(now).time().replace(tzinfo=None)
    start_time = _parse_clock(start)
    end_time = _parse_clock(end)
    if start_time == end_time:
        return True
    if start_time < end_time:
        return start_time <= current <= end_time
    return current >= start_time or current <= end_time


def next_schedule_window(now: datetime | time | str | None,
                         start: str | time | datetime,
                         end: str | time | datetime) -> datetime:
    """Return the next datetime at which the schedule window is open."""
    current = _coerce_now(now)
    start_time = _parse_clock(start)
    end_time = _parse_clock(end)
    if in_schedule_window(current, start_time, end_time):
        return current
    candidate = datetime.combine(current.date(), start_time)
    if candidate <= current:
        candidate += timedelta(days=1)
    return candidate


def schedule_window_status(now: datetime | time | str | None,
                           start: str | time | datetime,
                           end: str | time | datetime) -> dict[str, Any]:
    """Describe whether now is inside the window and when it next opens."""
    current = _coerce_now(now)
    start_time = _parse_clock(start)
    end_time = _parse_clock(end)
    active = in_schedule_window(current, start_time, end_time)
    next_start = next_schedule_window(current, start_time, end_time)
    return {
        "in_window": active,
        "start": start_time.strftime("%H:%M:%S"),
        "end": end_time.strftime("%H:%M:%S"),
        "next_start": next_start.isoformat(),
    }


def _conflict_key(device: Any) -> str:
    if isinstance(device, DeviceInfo):
        return device.parent_path or device.path or device.node
    if isinstance(device, dict):
        return str(device.get("parent_path") or device.get("path") or device.get("node") or "")
    return str(getattr(device, "parent_path", "") or getattr(device, "path", "") or device)


def parallel_plan(devices: Sequence[Any]) -> list[list[Any]]:
    """Group devices so no two partitions on the same physical disk run together."""
    groups: list[list[Any]] = []
    keys: list[set[str]] = []
    for device in devices:
        key = _conflict_key(device)
        for group, group_keys in zip(groups, keys, strict=True):
            if key not in group_keys:
                group.append(device)
                group_keys.add(key)
                break
        else:
            groups.append([device])
            keys.append({key})
    return groups
