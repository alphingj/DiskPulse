"""GUI-side pkexec JSON client with streaming samples and cancellation."""
from __future__ import annotations

import json
import os
import signal
import select
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

from .exec import SAFE_ENV, CommandError
from .models import DeviceInfo, Sample


class PrivilegedClient:
    def __init__(self, helper: str | None = None, pkexec: str = "/usr/bin/pkexec"):
        self.helper = helper or "/usr/libexec/diskpulse/worker"
        self.pkexec = pkexec
        self._process: subprocess.Popen[str] | None = None
        self._process_lock = threading.Lock()

    def _call(self, request: dict[str, Any], timeout: int = 90) -> Any:
        try:
            result = subprocess.run(
                [self.pkexec, self.helper], input=json.dumps(request), text=True,
                capture_output=True, timeout=timeout, env=SAFE_ENV, shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CommandError("Privileged helper timed out") from exc
        if result.returncode in (126, 127) and not result.stdout:
            raise CommandError("Polkit authentication was dismissed or no agent is available",
                               result.returncode, result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        if not lines:
            raise CommandError(result.stderr.strip() or "Privileged helper returned no response", result.returncode)
        try:
            response = json.loads(lines[-1])
        except json.JSONDecodeError as exc:
            raise CommandError("Invalid response from privileged helper", result.returncode, result.stdout) from exc
        if not response.get("ok"):
            raise CommandError(response.get("error", "Privileged operation failed"), result.returncode)
        return response.get("result")

    def probe(self) -> dict[str, Any]:
        return self._call({"verb": "probe"}, timeout=30)

    def smart(self, device: str, args: list[str]) -> dict[str, Any]:
        return self._call({"verb": "smart", "device": device, "args": args})

    def selftest(self, device: str, test_type: str) -> dict[str, Any]:
        return self._call({"verb": "selftest", "device": device, "type": test_type})

    def dmesg(self) -> str:
        return self._call({"verb": "dmesg"})["text"]

    def mount(self, device: str) -> dict[str, Any]:
        return self._call({"verb": "mount", "device": device})

    def umount(self, token: str) -> dict[str, Any]:
        return self._call({"verb": "umount", "token": token})

    def cancel(self) -> None:
        with self._process_lock:
            process = self._process
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def _reap(self, process: subprocess.Popen[str]) -> None:
        """Bounded process-group termination on every exit path."""
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=3)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired as exc:
                    raise CommandError("Unable to reap the privileged fio process group") from exc
        with self._process_lock:
            if self._process is process:
                self._process = None

    @contextmanager
    def mounted_partition(self, partition: DeviceInfo):
        """Mount only when needed and always release claims created by this run."""
        if partition.mountpoint:
            yield partition
            return
        claim = self.mount(partition.path)
        partition.mountpoints = [claim["mountpoint"]]
        try:
            yield partition
        finally:
            partition.mountpoints = []
            self.umount(claim["token"])

    def run_fio(self, *, partition: DeviceInfo, phase: Any, cancel_event: threading.Event,
                on_sample: Callable[[Sample], None] | None = None,
                engine: str = "io_uring") -> dict[str, Any]:
        if not partition.mountpoint:
            raise CommandError("Partition must be mounted before benchmarking")
        request = {
            "verb": "run-fio",
            "partition": partition.to_dict(),
            "mountpoint": partition.mountpoint,
            "phase": {
                "preset": phase.preset, "name": phase.name, "rw": phase.rw, "bs": phase.bs,
                "iodepth": phase.iodepth, "numjobs": phase.numjobs, "runtime": phase.runtime,
                "size_bytes": phase.size_bytes, "rwmixread": phase.rwmixread,
            },
            "engine": engine,
        }
        with tempfile.TemporaryFile(mode="w+") as stderr_file:
            process = subprocess.Popen(
                [self.pkexec, self.helper], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=stderr_file, text=True, env=SAFE_ENV, shell=False, start_new_session=True,
            )
            with self._process_lock:
                self._process = process
            samples: list[dict[str, Any]] = []
            final: dict[str, Any] | None = None
            deadline = time.monotonic() + phase.runtime + 300
            try:
                assert process.stdin and process.stdout
                process.stdin.write(json.dumps(request))
                process.stdin.close()
                while True:
                    if time.monotonic() > deadline:
                        raise CommandError("Privileged fio helper exceeded its runtime deadline")
                    if cancel_event.is_set() and process.poll() is None:
                        self.cancel()
                    ready, _, _ = select.select([process.stdout], [], [], 0.2)
                    line = process.stdout.readline() if ready else ""
                    if line:
                        event = json.loads(line)
                        if "event" in event:
                            sample = Sample(**event["sample"])
                            samples.append(event["sample"])
                            if on_sample:
                                on_sample(sample)
                        else:
                            final = event
                    elif process.poll() is not None:
                        break
                    else:
                        cancel_event.wait(0.1)
                returncode = process.wait(timeout=10)
            finally:
                self._reap(process)
            if final is None:
                stderr_file.seek(0)
                raise CommandError(stderr_file.read().strip() or "Privileged fio helper stopped", returncode)
            if not final.get("ok"):
                raise CommandError(final.get("error", "fio helper failed"), returncode)
            result = final["result"]
            # Use the helper's complete logs rather than potentially duplicated stream events.
            result["samples"] = result.get("samples", samples)
            return result
