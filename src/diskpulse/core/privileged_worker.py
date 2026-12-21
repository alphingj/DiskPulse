#!/usr/bin/env python3
"""Closed-verb polkit helper. stdin/stdout carry newline-delimited JSON only.

Only mount, umount, smartctl and dmesg retain root privileges. fio is
always launched through setpriv as PKEXEC_UID (or SUDO_UID in root mode) and only targets a helper-created
regular file on a verified mounted partition.
"""
from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .benchmark import build_fio_args, parse_interval_log_lines, validate_phase, verify_write_target
from .discovery import LSBLK_COLUMNS, parse_lsblk
from .exec import SAFE_ENV, CommandError, run_command
from .models import BenchmarkPhase, DeviceInfo
from .scan import read_scan

FIO_BIN = shutil.which("fio") or "/usr/bin/fio"
SMARTCTL_BIN = shutil.which("smartctl") or "/usr/sbin/smartctl"
CLAIM_DIR = Path("/run/diskpulse")
WORK_FILES = ("benchmark.bin", "live_bw.1.log", "live_iops.1.log", "live_lat.1.log",
              "live_clat.1.log", "live_slat.1.log")
_ACTIVE_PROCESS: subprocess.Popen[bytes] | None = None
_ACTIVE_TEMP: str = ""
_ACTIVE_MOUNT: str = ""
_ACTIVE_OUTER_FD: int | None = None
_ACTIVE_WORK_FD: int | None = None
_ACTIVE_TEMP_ID: tuple[int, int] | None = None
_ACTIVE_WORK_CREATED: set[str] = set()
_ACTIVE_OUTER_CREATED: set[str] = set()
_ACTIVE_WORK_DIR_CREATED = False


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _device_tree() -> list[DeviceInfo]:
    output = run_command(["lsblk", "-J", "-b", "-o", LSBLK_COLUMNS])
    return parse_lsblk(output.stdout)


def _find_device(path: str, expected_type: str = "disk") -> DeviceInfo:
    canonical = os.path.realpath(path)
    for disk in _device_tree():
        for device in disk.flatten():
            if os.path.realpath(device.path) == canonical and device.type == expected_type:
                return device
    raise ValueError(f"Device is not a discovered {expected_type}: {path}")


def _validated_device(path: str, expected_type: str = "disk") -> str:
    return _find_device(path, expected_type).path


def _request_partition(request: dict[str, Any]) -> DeviceInfo:
    data = request.get("partition") or {}
    # Never trust the GUI-supplied role or mount table: root performs a fresh
    # lsblk discovery and retains that partition's actual system/data role.
    return _find_device(str(data.get("path", "")), "part")


def _invoking_uid() -> int:
    raw = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID") or ""
    try:
        uid = int(raw)
    except ValueError:
        uid = 0
    if uid <= 0:
        raise RuntimeError(
            "Refusing to run fio as root: PKEXEC_UID or SUDO_UID is missing"
        )
    return uid


def _drop_user_args() -> list[str]:
    if os.geteuid() != 0:
        return []
    uid = _invoking_uid()
    gid = pwd.getpwuid(uid).pw_gid
    return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups"]


def _terminate_process() -> None:
    global _ACTIVE_PROCESS
    process = _ACTIVE_PROCESS
    if process is None:
        return
    if process.poll() is not None:
        _ACTIVE_PROCESS = None
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=3)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    _ACTIVE_PROCESS = None


def _exact_mount_source(mountpoint: str) -> str:
    result = run_command(["findmnt", "-n", "-o", "SOURCE", "--mountpoint", mountpoint], check=False)
    if result.returncode not in (0, 1) or (result.returncode == 1 and result.stderr.strip()):
        raise CommandError(f"Unable to verify exact mount state for {mountpoint}: {result.stderr.strip()}")
    return result.stdout.strip()


def _unmount_confirmed(mountpoint: str) -> None:
    """Never recursively delete a mountpoint; remove only an empty, unmounted directory."""
    run_command(["umount", mountpoint], check=False, timeout=30)
    source = _exact_mount_source(mountpoint)
    if source:
        raise CommandError(f"Unmount failed; {mountpoint} is still mounted from {source} and was left intact")
    os.rmdir(mountpoint)


def _cleanup() -> None:
    global _ACTIVE_TEMP, _ACTIVE_MOUNT, _ACTIVE_OUTER_FD, _ACTIVE_WORK_FD
    global _ACTIVE_TEMP_ID, _ACTIVE_WORK_CREATED, _ACTIVE_OUTER_CREATED, _ACTIVE_WORK_DIR_CREATED
    _terminate_process()
    # Unlink only helper-created names through trusted directory FDs. Never
    # recursively delete a pathname whose parent is writable by another process.
    if _ACTIVE_WORK_FD is not None:
        for name in _ACTIVE_WORK_CREATED:
            try:
                os.unlink(name, dir_fd=_ACTIVE_WORK_FD)
            except OSError:
                pass
    if _ACTIVE_OUTER_FD is not None:
        for name in _ACTIVE_OUTER_CREATED:
            try:
                os.unlink(name, dir_fd=_ACTIVE_OUTER_FD)
            except OSError:
                pass
        if _ACTIVE_WORK_DIR_CREATED:
            try:
                os.rmdir("work", dir_fd=_ACTIVE_OUTER_FD)
            except OSError:
                pass
    for fd in (_ACTIVE_WORK_FD, _ACTIVE_OUTER_FD):
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    _ACTIVE_WORK_FD = _ACTIVE_OUTER_FD = None
    _ACTIVE_WORK_CREATED.clear()
    _ACTIVE_OUTER_CREATED.clear()
    _ACTIVE_WORK_DIR_CREATED = False
    if _ACTIVE_TEMP:
        try:
            stat = os.stat(_ACTIVE_TEMP, follow_symlinks=False)
            if _ACTIVE_TEMP_ID == (stat.st_dev, stat.st_ino):
                os.rmdir(_ACTIVE_TEMP)
        except OSError as exc:
            sys.stderr.write(f"DiskPulse cleanup warning: empty workspace directory remains: {exc}\n")
        _ACTIVE_TEMP = ""
        _ACTIVE_TEMP_ID = None
    if _ACTIVE_MOUNT:
        try:
            _unmount_confirmed(_ACTIVE_MOUNT)
            _ACTIVE_MOUNT = ""
        except Exception as exc:
            # A mount left in place is safer than deleting its contents. The
            # claim/directory remains for explicit administrator recovery.
            sys.stderr.write(f"DiskPulse cleanup warning: {exc}\n")


def _signal_handler(signum: int, _frame: Any) -> None:
    _cleanup()
    raise SystemExit(128 + signum)


def _smart(request: dict[str, Any]) -> dict[str, Any]:
    device = _validated_device(str(request.get("device", "")))
    extra = request.get("args") or []
    if extra:
        if len(extra) != 2 or extra[0] != "-d" or extra[1] not in {
            "sat", "ata", "scsi", "nvme", "usbjmicron", "usbsunplus", "jmb39x", "jmb39x-q",
            "satajmicron", "usbasm1352r", "sntasmedia", "sntrealtek",
        }:
            raise ValueError("SMART device type is not allowed")
    result = run_command([SMARTCTL_BIN, "-j", "-a", *extra, device], check=False, timeout=60)
    # smartctl uses bitmask exit statuses; JSON is returned even when health bits are set.
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise CommandError(f"smartctl returned invalid JSON: {result.stderr.strip()}", result.returncode) from exc
    if not payload or (result.returncode & 3):
        raise CommandError(result.stderr.strip() or "smartctl could not open the device", result.returncode)
    return payload


def _selftest(request: dict[str, Any]) -> dict[str, Any]:
    device = _validated_device(str(request.get("device", "")))
    test_type = str(request.get("type", ""))
    if test_type not in ("short", "long", "conveyance"):
        raise ValueError("Invalid self-test type")
    result = run_command([SMARTCTL_BIN, "-j", "-t", test_type, device], check=False, timeout=30)
    if result.returncode & 3:
        raise CommandError(result.stderr.strip() or "Unable to start self-test", result.returncode)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"status": "started", "type": test_type, "output": result.stdout}


def _dmesg() -> str:
    result = run_command(["dmesg", "--time-format", "iso"], check=False, timeout=30)
    if result.returncode == 0:
        return result.stdout
    journal = run_command(["journalctl", "-k", "--no-pager", "-o", "short-iso"], check=False, timeout=30)
    if journal.returncode:
        raise CommandError(result.stderr.strip() or journal.stderr.strip() or "Kernel logs are restricted")
    return journal.stdout


def _mount(request: dict[str, Any]) -> dict[str, Any]:
    global _ACTIVE_MOUNT
    partition = _find_device(str(request.get("device", "")), "part")
    if partition.role != "data" or partition.fstype.lower() == "swap":
        raise ValueError(f"Refusing to mount {partition.role} partition for benchmarking")
    device = partition.path
    CLAIM_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    mountpoint = tempfile.mkdtemp(prefix="mount-", dir=str(CLAIM_DIR))
    token = Path(mountpoint).name.removeprefix("mount-")
    try:
        run_command(["mount", "-o", "nosuid,nodev,noexec", device, mountpoint], timeout=30)
        _ACTIVE_MOUNT = mountpoint
        source = run_command(["findmnt", "-n", "-o", "SOURCE", "--target", mountpoint]).stdout.strip()
        if os.path.realpath(source) != os.path.realpath(device):
            raise RuntimeError("Post-mount source verification failed")
        claim = {"token": token, "device": device, "mountpoint": mountpoint,
                 "uid": int(os.environ.get("PKEXEC_UID", "0"))}
        (CLAIM_DIR / f"{token}.json").write_text(json.dumps(claim))
        (CLAIM_DIR / f"{token}.json").chmod(0o600)
        _ACTIVE_MOUNT = ""
        return claim
    except Exception:
        if _ACTIVE_MOUNT:
            try:
                _unmount_confirmed(mountpoint)
                _ACTIVE_MOUNT = ""
            except Exception as cleanup_error:
                sys.stderr.write(f"DiskPulse cleanup warning: {cleanup_error}\n")
        else:
            os.rmdir(mountpoint)
        raise


def _umount(request: dict[str, Any]) -> dict[str, Any]:
    token = str(request.get("token", ""))
    if not re.fullmatch(r"[a-zA-Z0-9_]{8,40}", token):
        raise ValueError("Invalid mount claim")
    claim_path = CLAIM_DIR / f"{token}.json"
    claim = json.loads(claim_path.read_text())
    mountpoint = os.path.realpath(claim["mountpoint"])
    expected_parent = os.path.realpath(CLAIM_DIR)
    if Path(mountpoint).parent != Path(expected_parent) or not mountpoint.startswith(expected_parent + os.sep):
        raise ValueError("Mount claim escapes the helper directory")
    source = _exact_mount_source(mountpoint)
    if source and os.path.realpath(source) != os.path.realpath(claim["device"]):
        raise RuntimeError("Refusing to unmount a changed mount target")
    _unmount_confirmed(mountpoint)
    claim_path.unlink()
    return {"unmounted": mountpoint}


def _log_names(work_fd: int) -> list[str]:
    return sorted(name for name in os.listdir(work_fd)
                  if re.fullmatch(r"live_(?:bw|iops|lat)\.1\.log", name))


def _tail_samples(work_fd: int, offsets: dict[str, int],
                  fragments: dict[str, str]) -> list[dict[str, Any]]:
    """Read only complete lines and retain trailing fragments for the next poll."""
    events: list[dict[str, Any]] = []
    for name in _log_names(work_fd):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=work_fd)
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                handle.seek(offsets.get(name, 0))
                data = handle.read()
                offsets[name] = handle.tell()
        except OSError:
            continue
        combined = fragments.get(name, "") + data
        end = combined.rfind("\n") + 1
        complete, fragments[name] = combined[:end], combined[end:]
        if not complete:
            continue
        for sample in parse_interval_log_lines([(name, complete.splitlines())]):
            events.append(sample.__dict__)
    return events


def _all_samples(work_fd: int) -> list[dict[str, Any]]:
    streams = []
    for name in _log_names(work_fd):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=work_fd)
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                streams.append((name, handle.read().splitlines()))
        except OSError:
            continue
    return [sample.__dict__ for sample in parse_interval_log_lines(streams)]


def _secure_file(name: str, directory_fd: int, uid: int | None = None,
                 gid: int | None = None) -> int:
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(name, flags, 0o600, dir_fd=directory_fd)
    os.fchmod(fd, 0o600)
    if uid is not None and gid is not None and os.geteuid() == 0:
        os.fchown(fd, uid, gid)
    return fd


def _read_fd(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(fd), "rb") as handle:
        return handle.read().decode("utf-8", errors="replace")


def _fio(request: dict[str, Any]) -> dict[str, Any]:
    global _ACTIVE_PROCESS, _ACTIVE_TEMP, _ACTIVE_OUTER_FD, _ACTIVE_WORK_FD
    global _ACTIVE_TEMP_ID, _ACTIVE_WORK_CREATED, _ACTIVE_OUTER_CREATED, _ACTIVE_WORK_DIR_CREATED
    _ACTIVE_TEMP_ID = None
    _ACTIVE_WORK_CREATED.clear()
    _ACTIVE_OUTER_CREATED.clear()
    _ACTIVE_WORK_DIR_CREATED = False
    phase_data = request.get("phase") or {}
    phase = BenchmarkPhase(
        preset=str(phase_data.get("preset", ""))[:80],
        name=re.sub(r"[^a-zA-Z0-9_.-]", "_", str(phase_data.get("name", "job")))[:80],
        rw=str(phase_data.get("rw", "")),
        bs=str(phase_data.get("bs", "")),
        iodepth=int(phase_data.get("iodepth", 8)),
        numjobs=int(phase_data.get("numjobs", 1)),
        runtime=int(phase_data.get("runtime", 10)),
        size_bytes=int(phase_data.get("size_bytes", 0)),
        rwmixread=phase_data.get("rwmixread"),
    )
    validate_phase(phase)
    partition = _request_partition(request)
    requested_mount = str(request.get("mountpoint", ""))
    verify_write_target(partition, requested_mount, phase.size_bytes)
    mountpoint = os.path.realpath(requested_mount)
    engine = str(request.get("engine", "io_uring"))
    drop_args = _drop_user_args()  # fails closed before creating files if uid is invalid
    if os.geteuid() == 0:
        uid = _invoking_uid()
        gid = pwd.getpwuid(uid).pw_gid
    else:
        uid, gid = os.getuid(), os.getgid()
    tempdir = tempfile.mkdtemp(prefix=".diskpulse-", dir=mountpoint)
    _ACTIVE_TEMP = tempdir
    outer_fd = work_fd = stdout_fd = stderr_fd = None
    try:
        if os.path.realpath(Path(tempdir).parent) != mountpoint:
            raise RuntimeError("Temporary directory escaped its mountpoint")
        created_stat = os.stat(tempdir, follow_symlinks=False)
        if created_stat.st_uid != os.geteuid() or created_stat.st_dev != os.stat(mountpoint).st_dev:
            raise RuntimeError("Temporary directory has an unexpected owner or filesystem")
        _ACTIVE_TEMP_ID = (created_stat.st_dev, created_stat.st_ino)
        outer_fd = os.open(tempdir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _ACTIVE_OUTER_FD = outer_fd
        opened_stat = os.fstat(outer_fd)
        if _ACTIVE_TEMP_ID != (opened_stat.st_dev, opened_stat.st_ino):
            raise RuntimeError("Temporary directory changed before it could be opened safely")
        os.fchmod(outer_fd, 0o700)
        os.mkdir("work", 0o711, dir_fd=outer_fd)
        _ACTIVE_WORK_DIR_CREATED = True
        work_fd = os.open("work", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=outer_fd)
        _ACTIVE_WORK_FD = work_fd
        os.fchmod(work_fd, 0o711)
        # The directory stays root-owned and non-writable. fio receives only
        # pre-created regular files owned by the invoking user, preventing
        # symlink replacement and privileged output clobbering.
        for name in WORK_FILES:
            file_fd = _secure_file(name, work_fd, uid, gid)
            _ACTIVE_WORK_CREATED.add(name)
            os.close(file_fd)
        stdout_fd = _secure_file("fio.json", outer_fd)
        _ACTIVE_OUTER_CREATED.add("fio.json")
        stderr_fd = _secure_file("fio.stderr", outer_fd)
        _ACTIVE_OUTER_CREATED.add("fio.stderr")
        fd_prefix = f"/proc/self/fd/{work_fd}"
        args = build_fio_args(phase, f"{fd_prefix}/benchmark.bin", engine, f"{fd_prefix}/live")
        args[0] = FIO_BIN
        _ACTIVE_PROCESS = subprocess.Popen(
            [*drop_args, *args], stdout=stdout_fd, stderr=stderr_fd, env=SAFE_ENV,
            shell=False, start_new_session=True, pass_fds=(work_fd,),
        )
        offsets: dict[str, int] = {}
        fragments: dict[str, str] = {}
        while _ACTIVE_PROCESS.poll() is None:
            for sample in _tail_samples(work_fd, offsets, fragments):
                _emit({"event": "sample", "sample": sample})
            time.sleep(0.5)
        returncode = _ACTIVE_PROCESS.wait()
        _ACTIVE_PROCESS = None
        for sample in _tail_samples(work_fd, offsets, fragments):
            _emit({"event": "sample", "sample": sample})
        fio_json = _read_fd(stdout_fd)
        stderr = _read_fd(stderr_fd)[-8000:]
        if returncode:
            raise CommandError(f"fio failed ({returncode}): {stderr.strip()}", returncode, stderr)
        return {"json": fio_json, "samples": _all_samples(work_fd), "engine": engine, "stderr": stderr}
    finally:
        for fd in (stdout_fd, stderr_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        _cleanup()


def _read_scan(request: dict[str, Any]) -> dict[str, Any]:
    device = _validated_device(str(request.get("device", "")))
    try:
        max_bytes = int(request.get("max_bytes", 256 * 1024 * 1024))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid read-scan max_bytes") from exc
    if not 1 <= max_bytes <= 4 * 1024**3:
        raise ValueError("read-scan max_bytes must be between 1 byte and 4 GiB")
    return read_scan(device, max_bytes=max_bytes)


def dispatch(request: dict[str, Any]) -> dict[str, Any]:
    verb = request.get("verb")
    if verb == "probe":
        return {"version": 1, "uid": os.geteuid(), "fio": FIO_BIN, "smartctl": SMARTCTL_BIN}
    if verb == "smart":
        return _smart(request)
    if verb == "selftest":
        return _selftest(request)
    if verb == "dmesg":
        return {"text": _dmesg()}
    if verb == "read-scan":
        return _read_scan(request)
    if verb == "mount":
        return _mount(request)
    if verb == "umount":
        return _umount(request)
    if verb == "run-fio":
        return _fio(request)
    raise ValueError(f"Unknown helper verb: {verb}")


def main() -> int:
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _signal_handler)
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("Helper request must be a JSON object")
        result = dispatch(request)
        _emit({"ok": True, "result": result})
        return 0
    except Exception as exc:
        _cleanup()
        _emit({"ok": False, "error": str(exc), "type": type(exc).__name__})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
