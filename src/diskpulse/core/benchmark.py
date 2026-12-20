"""Safe fio workload construction, execution and unified JSON metrics."""
from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .discovery import is_system_mountpoint
from .exec import run_command
from .log import vlog
from .models import BenchmarkPhase, BenchmarkResult, DeviceInfo, Sample


class UnsafeTargetError(RuntimeError):
    """A benchmark target failed a non-negotiable safety invariant."""


class BenchmarkCancelled(RuntimeError):
    pass


PRESETS = (
    "Quick Standard", "Fixed Size", "Custom Duration", "Auto Multi-Block Sweep",
    "Real-World Mixed", "QD Scaling", "Mixed Ratio", "Steady State", "Thermal Stress",
    "Database", "Video Editing", "Torrent", "Boot Load", "Backup",
)
WRITE_MODES = {"write", "randwrite", "randrw", "readwrite"}
BLOCK_SIZES = ("4K", "64K", "256K", "1024K", "4096K")


def build_phases(preset: str, *, file_size_mb: int = 2048, block_size: str = "1M",
                 runtime: int = 10) -> list[BenchmarkPhase]:
    if preset not in PRESETS:
        raise ValueError(f"Unknown benchmark preset: {preset}")
    if not 1 <= runtime <= 3600:
        raise ValueError("Runtime must be between 1 and 3600 seconds")
    if not 8 <= file_size_mb <= 65536:
        raise ValueError("Test file size must be between 8 and 65536 MiB")
    if not re.fullmatch(r"(?i)\d+[km]?", block_size):
        raise ValueError("Invalid block size")
    size = file_size_mb * 1024**2
    bs = block_size.upper()
    if preset == "QD Scaling":
        from .benchmark_ext import build_qd_scaling_phases
        return build_qd_scaling_phases(preset, file_size_mb=file_size_mb, runtime=runtime)
    if preset == "Mixed Ratio":
        from .benchmark_ext import build_mixed_ratio_phases
        return build_mixed_ratio_phases(file_size_mb=file_size_mb, runtime=runtime, preset=preset)
    if preset == "Steady State":
        from .benchmark_ext import build_steady_state_phases
        return build_steady_state_phases(file_size_mb=file_size_mb, runtime=runtime, preset=preset)
    if preset == "Thermal Stress":
        from .benchmark_ext import build_thermal_stress_phases
        return build_thermal_stress_phases(file_size_mb=file_size_mb, runtime=runtime, preset=preset)
    if preset in ("Database", "Video Editing", "Torrent", "Boot Load", "Backup"):
        from .benchmark_ext import build_workload_profile
        return build_workload_profile(preset, file_size_mb=file_size_mb, runtime=runtime)
    if preset == "Auto Multi-Block Sweep":
        return [
            BenchmarkPhase(preset, f"{mode}_{block.lower()}", mode, block,
                           iodepth=8 if mode in ("write", "read") else 16,
                           runtime=runtime, size_bytes=size)
            for block in BLOCK_SIZES for mode in ("write", "read", "randwrite", "randread")
        ]
    if preset == "Real-World Mixed":
        return [
            BenchmarkPhase(preset, f"mixed_70_30_{block.lower()}", "randrw", block,
                           iodepth=16, runtime=runtime, size_bytes=size, rwmixread=70)
            for block in ("4K", "64K")
        ]
    selected_runtime = 10 if preset in ("Quick Standard", "Fixed Size") else runtime
    selected_size = 2048 if preset == "Quick Standard" else file_size_mb
    selected_bs = bs if preset == "Fixed Size" else "1M"
    phases = [
        BenchmarkPhase(preset, "sequential_write", "write", selected_bs, 8, runtime=selected_runtime,
                       size_bytes=selected_size * 1024**2),
        BenchmarkPhase(preset, "sequential_read", "read", selected_bs, 8, runtime=selected_runtime,
                       size_bytes=selected_size * 1024**2),
        BenchmarkPhase(preset, "random_write", "randwrite", "4K", 16, runtime=selected_runtime,
                       size_bytes=selected_size * 1024**2),
        BenchmarkPhase(preset, "random_read", "randread", "4K", 16, runtime=selected_runtime,
                       size_bytes=selected_size * 1024**2),
    ]
    return phases


def findmnt_source(mountpoint: str) -> str:
    result = run_command(["findmnt", "-n", "-o", "SOURCE", "--target", mountpoint])
    return result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""


def verify_write_target(partition: DeviceInfo, mountpoint: str, size_bytes: int, *,
                        source_resolver: Callable[[str], str] = findmnt_source,
                        free_bytes: int | None = None) -> None:
    """Fail closed unless a mounted data partition resolves to its exact device node."""
    if partition.type != "part":
        raise UnsafeTargetError("Benchmarks require an individual mounted partition, not a whole disk")
    if partition.role != "data" or partition.fstype.lower() == "swap":
        raise UnsafeTargetError(f"Write tests are blocked on {partition.role} partitions")
    if os.path.islink(mountpoint):
        raise UnsafeTargetError("Symlinked benchmark mountpoints are not allowed")
    if not os.path.isabs(mountpoint) or is_system_mountpoint(mountpoint):
        raise UnsafeTargetError("System mountpoints cannot be benchmark targets")
    if not os.path.isdir(mountpoint):
        raise UnsafeTargetError("The selected mountpoint does not exist")
    source = source_resolver(mountpoint).strip()
    if not source or source == "/" or os.path.realpath(source) != os.path.realpath(partition.path):
        raise UnsafeTargetError(
            f"Mount verification failed: {mountpoint} resolves to {source or 'nothing'}, not {partition.path}"
        )
    if free_bytes is None:
        free_bytes = os.statvfs(mountpoint).f_bavail * os.statvfs(mountpoint).f_frsize
    required_bytes = 2 * size_bytes + 256 * 1024**2
    if free_bytes < required_bytes:
        raise UnsafeTargetError(
            f"Insufficient free space: {free_bytes} bytes available; at least {required_bytes} required "
            "(2× test file plus 256 MiB reserve)"
        )


def validate_phase(phase: BenchmarkPhase) -> None:
    if phase.rw not in {"write", "read", "randwrite", "randread", "randrw", "readwrite"}:
        raise ValueError("Unsupported fio workload")
    if not re.fullmatch(r"(?i)[1-9]\d*[km]?", phase.bs):
        raise ValueError("Invalid block size")
    if not 1 <= phase.runtime <= 3600 or not 1 <= phase.iodepth <= 256 or phase.numjobs != 1:
        raise ValueError("Unsupported runtime, queue depth or worker count")
    if not 8 * 1024**2 <= phase.size_bytes <= 64 * 1024**3:
        raise ValueError("Test file size must be between 8 MiB and 64 GiB")
    if phase.rwmixread is not None and not 0 <= phase.rwmixread <= 100:
        raise ValueError("Read mix must be between 0 and 100")


def build_fio_args(phase: BenchmarkPhase, test_file: str, engine: str = "io_uring",
                   log_prefix: str = "diskpulse") -> list[str]:
    """Construct file-based direct-I/O fio arguments; raw devices are always rejected."""
    requested = Path(test_file)
    if not requested.is_absolute() or requested.name == "":
        raise UnsafeTargetError("fio requires an absolute regular-file target")
    test_file = os.path.normpath(test_file)
    if test_file == "/dev" or test_file.startswith("/dev/"):
        raise UnsafeTargetError("Raw block-device fio targets are forbidden")
    validate_phase(phase)
    if engine not in {"io_uring", "libaio", "posixaio"}:
        raise ValueError("Unsupported asynchronous fio engine")
    args = [
        "fio", f"--name=dp_{phase.name}", f"--filename={test_file}",
        "--output-format=json", "--direct=1", f"--ioengine={engine}", "--group_reporting",
        f"--rw={phase.rw}", f"--bs={phase.bs}", f"--iodepth={phase.iodepth}",
        f"--numjobs={phase.numjobs}", f"--size={phase.size_bytes}",
        f"--runtime={phase.runtime}", "--time_based", "--ramp_time=2", "--invalidate=1",
        "--unlink=0", "--percentile_list=50:95:99:99.9", "--status-interval=1",
        f"--write_bw_log={log_prefix}", f"--write_iops_log={log_prefix}",
        f"--write_lat_log={log_prefix}", "--log_avg_msec=1000",
    ]
    if phase.rwmixread is not None:
        args.append(f"--rwmixread={phase.rwmixread}")
    return args


def choose_io_engine() -> str:
    output = run_command(["fio", "--enghelp"], check=False).stdout
    for engine in ("io_uring", "libaio", "posixaio"):
        if re.search(rf"^\s*{re.escape(engine)}\s*$", output, re.MULTILINE):
            return engine
    return "posixaio"


def _percentile(clat: dict[str, Any], percentile: str) -> float:
    values = clat.get("percentile", {}) or {}
    for key, value in values.items():
        try:
            if abs(float(key) - float(percentile)) < 0.0001:
                return float(value)
        except (TypeError, ValueError):
            continue
    return 0.0


def parse_fio_json(payload: str | dict[str, Any], phase: BenchmarkPhase,
                   samples: list[Sample] | None = None, engine: str = "") -> BenchmarkResult:
    data = json.loads(payload) if isinstance(payload, str) else payload
    jobs = data.get("jobs") or []
    if not jobs:
        raise ValueError("fio JSON contains no jobs")
    job = jobs[0]
    read = job.get("read", {}) or {}
    write = job.get("write", {}) or {}
    directions = [item for item in (read, write) if float(item.get("io_bytes", 0) or 0) > 0]
    if not directions:
        directions = [write if "write" in phase.rw and "read" not in phase.rw else read]
    total_bytes = sum(float(item.get("io_bytes", 0) or 0) for item in directions)
    bw = sum(float(item.get("bw_bytes", 0) or 0) for item in directions)
    iops = sum(float(item.get("iops", 0) or 0) for item in directions)

    def weighted(key: str) -> float:
        if not total_bytes:
            return 0.0
        return sum(float(item.get(key, 0) or 0) * float(item.get("io_bytes", 0) or 0)
                   for item in directions) / total_bytes

    clats = [item.get("clat_ns", {}) or {} for item in directions]
    result = BenchmarkResult(
        phase=phase,
        bw_bytes=bw,
        iops=iops,
        clat_mean_ns=sum(float(clat.get("mean", 0) or 0) * float(item.get("io_bytes", 0) or 0)
                         for item, clat in zip(directions, clats, strict=True)) / total_bytes if total_bytes else 0.0,
        clat_p50_ns=max((_percentile(clat, "50") for clat in clats), default=0.0),
        clat_p95_ns=max((_percentile(clat, "95") for clat in clats), default=0.0),
        clat_p99_ns=max((_percentile(clat, "99") for clat in clats), default=0.0),
        clat_p999_ns=max((_percentile(clat, "99.9") for clat in clats), default=0.0),
        runtime_ms=int(max((float(item.get("runtime", 0) or 0) for item in directions), default=0)),
        engine=engine or str(job.get("job options", {}).get("ioengine", "")),
        samples=samples or [],
        raw=data,
    )
    error = int(job.get("error", 0) or 0)
    if error:
        result.phase.status = "failed"
        result.error = f"fio job error {error}: {job.get('error text', '')}".strip()
    elif result.runtime_ms > 0 and result.bw_bytes == 0:
        result.phase.status = "failed"
        result.error = "fio returned zero throughput for a non-empty workload"
    else:
        result.phase.status = "completed"
    return result


def parse_interval_log_lines(files: Iterable[tuple[str, Iterable[str]]]) -> list[Sample]:
    """Merge named fio log streams; malformed or partial records are ignored."""
    series: dict[int, dict[str, float]] = {}
    for name, lines in files:
        kind = "bw" if "_bw." in name else "iops" if "_iops." in name else "lat" if "_lat." in name else ""
        if not kind:
            continue
        for line in lines:
            fields = [item.strip() for item in line.split(",")]
            if len(fields) < 3 or not fields[0].isdigit():
                continue
            try:
                key = int(fields[0])
                value = float(fields[1])
            except (TypeError, ValueError):
                continue
            target = series.setdefault(key, {})
            if kind == "bw":
                target["bw_bytes"] = target.get("bw_bytes", 0) + value * 1024
            elif kind == "iops":
                target["iops"] = target.get("iops", 0) + value
            else:
                target["lat_ns"] = max(target.get("lat_ns", 0), value * 1000)
    return [Sample(t_ms=t, **values) for t, values in sorted(series.items())]


def parse_interval_logs(files: Iterable[str | Path]) -> list[Sample]:
    named_lines = []
    for filename in files:
        path = Path(filename)
        try:
            named_lines.append((path.name, path.read_text().splitlines()))
        except OSError:
            continue
    return parse_interval_log_lines(named_lines)


class BenchmarkService:
    """Single-flight benchmark coordinator. All real fio execution crosses the helper client."""
    def __init__(self, client: Any, engine_chooser: Callable[[], str] = choose_io_engine):
        self.client = client
        self.engine_chooser = engine_chooser
        self.cancel_event = threading.Event()
        self._lock = threading.Lock()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self, partition: DeviceInfo, preset: str, *, file_size_mb: int = 2048,
            block_size: str = "1M", runtime: int = 10,
            on_progress: Callable[[int, int, str], None] | None = None,
            on_sample: Callable[[Sample], None] | None = None,
            on_log: Callable[[str], None] | None = None) -> list[BenchmarkResult]:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Another benchmark is already active")
        self.cancel_event.clear()
        results: list[BenchmarkResult] = []
        try:
            phases = build_phases(preset, file_size_mb=file_size_mb, block_size=block_size, runtime=runtime)
            engine = self.engine_chooser()
            vlog(
                f"benchmark preset={preset!r} target={partition.path} engine={engine} "
                f"phases={len(phases)} size_mb={file_size_mb} block={block_size} runtime={runtime}",
                prefix="benchmark",
            )
            for index, phase in enumerate(phases, 1):
                if self.cancel_event.is_set():
                    raise BenchmarkCancelled("Benchmark cancelled")
                if on_progress:
                    on_progress(index - 1, len(phases), phase.name)
                if on_log:
                    on_log(f"Starting {phase.name}: {phase.rw} {phase.bs}, direct=1")
                vlog(f"phase {index}/{len(phases)} start {phase.name} rw={phase.rw} bs={phase.bs}", prefix="benchmark")
                response = self.client.run_fio(
                    partition=partition,
                    phase=phase,
                    cancel_event=self.cancel_event,
                    on_sample=on_sample,
                    engine=engine,
                )
                result = parse_fio_json(response["json"], phase,
                                        samples=[Sample(**item) for item in response.get("samples", [])],
                                        engine=response.get("engine", ""))
                vlog(
                    f"phase {index}/{len(phases)} done {phase.name}: {result.mb_s:.2f} MB/s "
                    f"{result.iops:.1f} IOPS p99={result.p99_latency_ms:.3f} ms error={result.error!r}",
                    prefix="benchmark",
                )
                results.append(result)
                if result.error:
                    raise RuntimeError(result.error)
            if on_progress:
                on_progress(len(phases), len(phases), "completed")
            return results
        except Exception as exc:
            vlog(f"benchmark failed: {exc}", prefix="benchmark")
            raise
        finally:
            self.cancel_event.clear()
            self._lock.release()
