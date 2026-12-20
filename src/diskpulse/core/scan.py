"""Non-destructive read scans, bad-block mapping and counterfeit-capacity checks."""
from __future__ import annotations

import math
import os
import stat as stat_module
import statistics
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(item) for item in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (percentile / 100.0) * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _block_device_size(path: str) -> int:
    name = os.path.basename(os.path.realpath(path))
    try:
        sectors = int(Path(f"/sys/class/block/{name}/size").read_text(encoding="ascii").strip())
        return sectors * 512
    except (OSError, ValueError):
        return 0


def scan_plan(device_path: str, chunk_bytes: int = 4 * 1024 * 1024,
              max_bytes: int | None = None) -> dict[str, Any]:
    """Describe a read-only scan without opening the device for writing."""
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be positive")
    if max_bytes is not None and max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    path = os.fspath(device_path)
    stat = os.stat(path)
    size = stat.st_size
    if size == 0 and hasattr(stat, "st_mode") and os.path.exists(path):
        try:
            if stat_module.S_ISBLK(stat.st_mode):
                size = _block_device_size(path)
        except OSError:
            size = 0
    if max_bytes is None:
        limit = size
    elif size:
        limit = min(size, max_bytes)
    else:
        limit = max_bytes
    chunks = math.ceil(limit / chunk_bytes) if limit else 0
    return {
        "device_path": path,
        "chunk_bytes": chunk_bytes,
        "max_bytes": max_bytes,
        "size_bytes": size,
        "bytes_to_read": limit,
        "chunks": chunks,
        "read_only": True,
        "method": "pread",
    }


def read_scan(device_path: str, chunk_bytes: int = 4 * 1024 * 1024,
              max_bytes: int | None = None,
              progress: Callable[..., Any] | None = None,
              slow_threshold_ms: float = 100.0) -> dict[str, Any]:
    """Read a device or file with os.pread only and collect latency evidence."""
    plan = scan_plan(device_path, chunk_bytes=chunk_bytes, max_bytes=max_bytes)
    total = int(plan["bytes_to_read"])
    path = plan["device_path"]
    latency_ms: list[float] = []
    slow_regions: list[dict[str, Any]] = []
    failed_regions: list[dict[str, Any]] = []
    bytes_read = 0
    chunks = 0
    offset = 0
    started = time.perf_counter()
    fd = os.open(path, os.O_RDONLY)
    try:
        while offset < total:
            length = min(chunk_bytes, total - offset)
            chunk_started = time.perf_counter()
            try:
                data = os.pread(fd, length, offset)
            except OSError as exc:
                elapsed = (time.perf_counter() - chunk_started) * 1000.0
                chunks += 1
                failed_regions.append({
                    "offset": offset,
                    "length": length,
                    "error": str(exc),
                    "latency_ms": round(elapsed, 3),
                })
                offset += length
                if progress:
                    try:
                        progress(bytes_read, total)
                    except TypeError:
                        progress(bytes_read)
                continue
            elapsed = (time.perf_counter() - chunk_started) * 1000.0
            if not data:
                break
            chunks += 1
            bytes_read += len(data)
            latency_ms.append(round(elapsed, 3))
            if elapsed > slow_threshold_ms:
                slow_regions.append({
                    "offset": offset,
                    "length": len(data),
                    "latency_ms": round(elapsed, 3),
                })
            offset += len(data)
            if progress:
                try:
                    progress(bytes_read, total)
                except TypeError:
                    progress(bytes_read)
    finally:
        os.close(fd)
    duration_ms = (time.perf_counter() - started) * 1000.0
    return {
        "device_path": path,
        "chunk_bytes": chunk_bytes,
        "bytes_read": bytes_read,
        "total_bytes": total,
        "chunks": chunks,
        "latency_ms": latency_ms,
        "slow_regions": slow_regions,
        "failed_regions": failed_regions,
        "p99_ms": round(_percentile(latency_ms, 99.0), 3),
        "p999_ms": round(_percentile(latency_ms, 99.9), 3),
        "stall_count": len(slow_regions),
        "duration_ms": round(duration_ms, 3),
        "read_only": True,
    }


def bad_block_map(scan_result: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert scan failures and slow regions into a sorted region list."""
    regions: list[dict[str, Any]] = []
    for item in scan_result.get("failed_regions", []) or []:
        regions.append({
            "offset": int(item.get("offset", 0) or 0),
            "length": int(item.get("length", 0) or 0),
            "kind": "failed",
            "severity": "critical",
            "error": str(item.get("error", "")),
        })
    for item in scan_result.get("slow_regions", []) or []:
        regions.append({
            "offset": int(item.get("offset", 0) or 0),
            "length": int(item.get("length", 0) or 0),
            "kind": "slow",
            "severity": "warning",
            "latency_ms": float(item.get("latency_ms", 0.0) or 0.0),
        })
    regions.sort(key=lambda region: (region["offset"], region["length"], region["kind"]))
    return regions


def counterfeit_capacity_check(path: str, pattern: bytes = b"DPULSE",
                               chunk_bytes: int = 4 * 1024 * 1024, *,
                               destructive: bool = False,
                               size_bytes: int | None = None) -> dict[str, Any]:
    """Write and verify a pattern across capacity; requires destructive=True."""
    if not destructive:
        raise PermissionError(
            "counterfeit_capacity_check writes to the target; pass destructive=True explicitly"
        )
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be positive")
    if not isinstance(pattern, (bytes, bytearray)) or not pattern:
        raise ValueError("pattern must be non-empty bytes")
    pattern = bytes(pattern)
    target = os.fspath(path)
    if size_bytes is None:
        size_bytes = os.stat(target).st_size
    if size_bytes <= 0:
        raise ValueError("size_bytes must be positive")
    max_offset = max(0, size_bytes - len(pattern))
    offsets = list(range(0, max_offset + 1, chunk_bytes))
    if not offsets or offsets[-1] != max_offset:
        offsets.append(max_offset)
    if len(offsets) > 1024:
        step = max(1, len(offsets) // 1024)
        offsets = offsets[::step]
        if offsets[-1] != max_offset:
            offsets.append(max_offset)
    mismatches: list[dict[str, Any]] = []
    fd = os.open(target, os.O_RDWR)
    try:
        for offset in offsets:
            os.pwrite(fd, pattern, offset)
        os.fsync(fd)
        for offset in offsets:
            observed = os.pread(fd, len(pattern), offset)
            if observed != pattern:
                mismatches.append({
                    "offset": offset,
                    "expected": pattern.hex(),
                    "observed": observed.hex(),
                })
    finally:
        os.close(fd)
    return {
        "path": target,
        "destructive": True,
        "pattern": pattern.hex(),
        "size_bytes": size_bytes,
        "chunk_bytes": chunk_bytes,
        "tested_offsets": offsets,
        "tested": len(offsets),
        "mismatches": mismatches,
        "passed": not mismatches,
    }


def _sample_bw(sample: Any) -> float:
    if isinstance(sample, (int, float)) and not isinstance(sample, bool):
        return float(sample)
    if hasattr(sample, "bw_bytes"):
        return float(getattr(sample, "bw_bytes") or 0.0)
    if isinstance(sample, dict):
        for key in ("bw_bytes", "bw", "throughput", "value"):
            if key in sample and sample[key] is not None:
                return float(sample[key])
        return 0.0
    if isinstance(sample, (tuple, list)) and sample:
        if len(sample) >= 2:
            return float(sample[1])
        return float(sample[0])
    return 0.0


def _sample_time(sample: Any) -> int | None:
    if isinstance(sample, dict):
        value = sample.get("t_ms", sample.get("time_ms"))
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    if hasattr(sample, "t_ms"):
        try:
            return int(getattr(sample, "t_ms"))
        except (TypeError, ValueError):
            return None
    return None


def slc_throttle_profile(samples: Iterable[Any]) -> dict[str, Any]:
    """Detect a sustained write-speed drop consistent with SLC cache exhaustion."""
    items = list(samples)
    values = [_sample_bw(item) for item in items]
    if not values:
        return {
            "sample_count": 0,
            "peak_bw_bytes": 0.0,
            "sustained_bw_bytes": 0.0,
            "throttle_ratio": 1.0,
            "throttled": False,
            "drop_index": None,
            "drop_t_ms": None,
        }
    peak = max(values)
    tail_start = max(0, int(len(values) * 0.75))
    tail = values[tail_start:] or values[-1:]
    sustained = float(statistics.median(tail))
    ratio = sustained / peak if peak > 0 else 1.0
    drop_index: int | None = None
    if peak > 0:
        peak_index = values.index(peak)
        for index in range(peak_index + 1, len(values)):
            if values[index] < 0.7 * peak:
                drop_index = index
                break
    throttled = len(values) >= 4 and ratio < 0.7
    return {
        "sample_count": len(values),
        "peak_bw_bytes": peak,
        "sustained_bw_bytes": sustained,
        "throttle_ratio": ratio,
        "throttled": throttled,
        "drop_index": drop_index,
        "drop_t_ms": _sample_time(items[drop_index]) if drop_index is not None else None,
    }


def filesystem_check_command(fstype: str, mountpoint: str) -> list[str]:
    """Return a read-only filesystem check command for the given type."""
    if not isinstance(mountpoint, str) or not mountpoint.strip():
        raise ValueError("mountpoint is required")
    if "\x00" in mountpoint:
        raise ValueError("mountpoint contains a null byte")
    fs = (fstype or "").strip().lower()
    if fs in ("ext2", "ext3", "ext4"):
        return ["e2fsck", "-n", mountpoint]
    if fs == "btrfs":
        return ["btrfs", "scrub", "start", "-B", "-r", mountpoint]
    if fs == "xfs":
        return ["xfs_repair", "-n", mountpoint]
    if fs in ("vfat", "fat", "fat32", "msdos"):
        return ["fsck.vfat", "-n", mountpoint]
    if fs == "exfat":
        return ["fsck.exfat", "-n", mountpoint]
    if fs in ("ntfs", "ntfs3"):
        return ["ntfsfix", "-n", mountpoint]
    if fs == "f2fs":
        return ["fsck.f2fs", "-n", mountpoint]
    raise ValueError(f"Unsupported filesystem for read-only check: {fstype}")
