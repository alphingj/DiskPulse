"""Backup warnings, retirement checklists, erase commands and checksum helpers."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any, Iterable

from .models import DeviceInfo, Severity, SmartReport


def backup_check(partition: Any, threshold_gb: float = 50) -> dict[str, Any]:
    """Warn when a partition is large enough that a verified backup is essential."""
    if threshold_gb < 0:
        raise ValueError("threshold_gb must be non-negative")
    size_bytes = 0
    free_bytes: int | None = None
    path = ""
    if isinstance(partition, DeviceInfo):
        size_bytes = int(partition.size or 0)
        free_bytes = int(partition.free_bytes or 0)
        path = partition.path
    elif isinstance(partition, dict):
        size_bytes = int(partition.get("size", partition.get("size_bytes", 0)) or 0)
        free = partition.get("free_bytes")
        free_bytes = int(free) if free is not None else None
        path = str(partition.get("path", partition.get("mountpoint", "")))
    else:
        path = os.fspath(partition)
        try:
            info = os.stat(path)
            if stat.S_ISDIR(info.st_mode):
                vfs = os.statvfs(path)
                size_bytes = vfs.f_blocks * vfs.f_frsize
                free_bytes = vfs.f_bavail * vfs.f_frsize
            else:
                size_bytes = info.st_size
        except OSError:
            size_bytes = 0
    size_gb = size_bytes / 1024**3
    free_gb = free_bytes / 1024**3 if free_bytes is not None else None
    warning = size_gb >= threshold_gb
    if warning:
        message = (
            f"Partition {path or 'unknown'} is {size_gb:.1f} GiB "
            f"(threshold {threshold_gb} GiB); verify a backup before destructive work."
        )
        recommendation = "Create and verify a backup before benchmarking, erasing or retiring this device."
    else:
        message = (
            f"Partition {path or 'unknown'} is {size_gb:.1f} GiB, "
            f"below the {threshold_gb} GiB backup warning threshold."
        )
        recommendation = "Keep regular backups of important data."
    return {
        "warning": warning,
        "message": message,
        "path": path,
        "size_bytes": size_bytes,
        "size_gb": round(size_gb, 2),
        "free_gb": round(free_gb, 2) if free_gb is not None else None,
        "threshold_gb": threshold_gb,
        "recommendation": recommendation,
    }


def _report_is_critical(report: Any) -> bool:
    if report is None:
        return False
    if isinstance(report, SmartReport):
        if any(item.severity == Severity.CRITICAL for item in report.findings):
            return True
        return report.score < 50 or report.badge.value == "AT RISK"
    if isinstance(report, dict):
        findings = report.get("findings") or []
        for item in findings:
            severity = item.get("severity") if isinstance(item, dict) else getattr(item, "severity", "")
            if str(getattr(severity, "value", severity)).upper() == "CRITICAL":
                return True
        score = report.get("score")
        if isinstance(score, (int, float)) and score < 50:
            return True
        badge = str(report.get("badge", "")).upper()
        return badge in ("AT RISK", "AT_RISK")
    return False


def retire_checklist(device: Any, report: Any = None) -> list[str]:
    """Return ordered retirement steps for a device and its latest report."""
    if isinstance(device, DeviceInfo):
        label = device.path or device.model
        model = device.model
    elif isinstance(device, dict):
        label = str(device.get("path") or device.get("node") or device.get("model") or "device")
        model = str(device.get("model") or "device")
    else:
        label = str(device)
        model = str(device)
    steps = [
        f"Back up all important data from {label} and verify the backup with checksums.",
        f"Record the final SMART report, serial number and model ({model}) in the asset history.",
        f"Confirm {label} is unmounted and no process is using it.",
        "Run a secure erase with the appropriate ATA, NVMe or blkdiscard command and confirmation token.",
        "Physically destroy or shred the drive if it held sensitive data and secure erase is unavailable.",
        "Update inventory and retire the device from active use.",
    ]
    if _report_is_critical(report):
        steps.insert(1, "Replace the drive promptly; do not reuse it for important data.")
    return steps


def erase_confirmation_token(device: str) -> str:
    """Return the confirmation token required for a secure erase command."""
    return f"ERASE {device}"


def secure_erase_command(device: str, method: str,
                         confirm: str | None = None) -> list[str]:
    """Build a validated secure-erase command; a confirmation token is mandatory."""
    if not isinstance(device, str) or not device.startswith("/dev/") or len(device) <= 5:
        raise ValueError("Secure erase requires an explicit /dev/... device path")
    if any(character.isspace() for character in device) or ".." in device:
        raise ValueError("Invalid device path")
    normalized = (method or "").strip().lower()
    if normalized not in ("ata", "nvme", "blkdiscard"):
        raise ValueError("Unsupported secure erase method; use ata, nvme or blkdiscard")
    token = erase_confirmation_token(device)
    if confirm is None:
        raise ValueError(f"Confirmation token required: {token}")
    if confirm not in (token, device):
        raise ValueError(f"Invalid confirmation token; expected {token}")
    if normalized == "ata":
        return ["hdparm", "--user-master", "u", "--security-erase", "diskpulse", device]
    if normalized == "nvme":
        return ["nvme", "format", "--ses=1", device]
    return ["blkdiscard", "--force", "--secure", device]


def ddrescue_command(source: str, target: str, mapfile: str) -> list[str]:
    """Build a ddrescue command for imaging a failing device to a target file."""
    for name, value in (("source", source), ("target", target), ("mapfile", mapfile)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} path is required")
    if os.path.realpath(source) == os.path.realpath(target):
        raise ValueError("source and target must differ")
    return ["ddrescue", "-f", "-n", source, target, mapfile]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checksum_tree(path: str | Path) -> dict[str, str]:
    """Return a mapping of relative POSIX paths to SHA-256 digests."""
    root = Path(path)
    if not root.exists():
        raise FileNotFoundError(str(root))
    if root.is_file():
        return {root.name: _sha256_file(root)}
    result: dict[str, str] = {}
    for directory, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        for name in filenames:
            full = Path(directory) / name
            if full.is_symlink() or not full.is_file():
                continue
            relative = full.relative_to(root).as_posix()
            result[relative] = _sha256_file(full)
    return dict(sorted(result.items()))


def verify_checksums(path: str | Path, expected: dict[str, str]) -> dict[str, Any]:
    """Compare a directory tree against expected relative-path SHA-256 digests."""
    actual = checksum_tree(path)
    normalized = {str(key).replace("\\", "/"): str(value).lower()
                  for key, value in (expected or {}).items()}
    matched: list[str] = []
    mismatched: list[str] = []
    missing: list[str] = []
    extra: list[str] = []
    details: dict[str, dict[str, str]] = {}
    for relative, digest in sorted(normalized.items()):
        if relative not in actual:
            missing.append(relative)
        elif actual[relative].lower() == digest:
            matched.append(relative)
        else:
            mismatched.append(relative)
            details[relative] = {"expected": digest, "actual": actual[relative]}
    for relative in sorted(actual):
        if relative not in normalized:
            extra.append(relative)
    return {
        "ok": not mismatched and not missing and not extra,
        "matched": matched,
        "mismatched": mismatched,
        "missing": missing,
        "extra": extra,
        "details": details,
        "checked": len(normalized),
        "actual_count": len(actual),
    }


def export_bad_blocks(regions: Iterable[Any], path: str | Path) -> str:
    """Write bad-block regions to a tab-separated text file and return its path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# DiskPulse bad block map", "# offset\tlength\tkind\tdetail"]
    for region in regions or []:
        if isinstance(region, dict):
            offset = int(region.get("offset", region.get("start", 0)) or 0)
            length = int(region.get("length", region.get("size", 0)) or 0)
            kind = str(region.get("kind", region.get("type", "bad")))
            detail = str(region.get("error", region.get("detail", region.get("latency_ms", ""))))
        elif isinstance(region, (tuple, list)) and len(region) >= 2:
            offset, length = int(region[0]), int(region[1])
            kind = str(region[2]) if len(region) > 2 else "bad"
            detail = ""
        else:
            continue
        lines.append(f"{offset}\t{length}\t{kind}\t{detail}")
    target.write_text("\n".join(lines) + "\n")
    return str(target)
