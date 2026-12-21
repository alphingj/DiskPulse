"""GUI-side pkexec JSON client with streaming samples and cancellation."""
from __future__ import annotations

import json
import os
import signal
import select
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

from .exec import SAFE_ENV, CommandError, PolkitError, PrivilegedError, PrivilegedTimeoutError
from .log import vlog
from .models import DeviceInfo, Sample

# Only one pkexec prompt may run at a time. Concurrent prompts collide in
# polkit-agent-helper-1 and fail with "No session for cookie".
_PRIVILEGED_LOCK = threading.Lock()

# pkexec must see the desktop session so polkit can find the user's
# authentication agent. Keep the rest of the environment scrubbed.
PKEXEC_SESSION_ENV = (
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
    "DESKTOP_SESSION", "XDG_SESSION_ID", "XDG_SEAT", "XDG_VTNR", "TERM", "HOME",
)


def pkexec_env() -> dict[str, str]:
    env = dict(SAFE_ENV)
    for key in PKEXEC_SESSION_ENV:
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


class PrivilegedClient:
    def __init__(self, helper: str | None = None, pkexec: str = "/usr/bin/pkexec"):
        self.helper = helper or "/usr/libexec/diskpulse/worker"
        self.pkexec = pkexec
        self._process: subprocess.Popen[str] | None = None
        self._process_lock = threading.Lock()

    @staticmethod
    def _is_root() -> bool:
        return os.geteuid() == 0

    def _command(self) -> list[str]:
        if self._is_root():
            return [self.helper]
        command = [self.pkexec]
        if not sys.stdin.isatty():
            command.append("--disable-internal-agent")
        command.append(self.helper)
        return command

    def _launch_env(self) -> dict[str, str]:
        if self._is_root():
            env = dict(SAFE_ENV)
            for key in ("SUDO_UID", "SUDO_GID", "PKEXEC_UID"):
                value = os.environ.get(key)
                if value:
                    env[key] = value
            return env
        return pkexec_env()

    def _check_launch(self) -> None:
        if not self._is_root() and not os.path.exists(self.pkexec):
            raise PolkitError(
                f"pkexec not found at {self.pkexec}. Install polkit (pkexec) or run install_deps.sh."
            )
        if not os.path.exists(self.helper):
            raise PrivilegedError(
                f"Privileged helper not installed at {self.helper}. "
                "Reinstall diskpulse-pro or run install_deps.sh."
            )
        if not os.access(self.helper, os.X_OK):
            raise PrivilegedError(f"Privileged helper is not executable: {self.helper}")
        if self.helper == "/usr/libexec/diskpulse/worker":
            stat = os.stat(self.helper)
            if stat.st_uid != 0:
                raise PrivilegedError(
                    f"Privileged helper must be owned by root: {self.helper}. "
                    "Reinstall diskpulse-pro or run install_deps.sh."
                )
            if stat.st_mode & 0o022:
                raise PrivilegedError(
                    f"Privileged helper must not be writable by group or others: {self.helper}. "
                    "Reinstall diskpulse-pro or run install_deps.sh."
                )

    def _pkexec_error(self, returncode: int, stderr: str, stdout: str = "") -> PolkitError:
        detail = (stderr or stdout).strip()
        lower = detail.lower()
        if returncode == 126 or "request dismissed" in lower or "dismissed" in lower:
            message = "Polkit authentication was dismissed or cancelled."
        elif (
            "no authentication agent" in lower
            or "no agent" in lower
            or "textual authentication agent" in lower
            or "controlling terminal" in lower
            or "registering local authentication agent" in lower
        ):
            message = (
                "Polkit authentication failed: no authentication agent is available. "
                "Start a desktop polkit agent (for example polkit-gnome or lxpolkit) and retry."
            )
        elif "no session for cookie" in lower:
            message = (
                "Polkit authentication failed: the session cookie was rejected. "
                "Close other authentication prompts and retry from an active desktop session."
            )
        elif "authentication failed" in lower:
            message = "Polkit authentication failed: the password was not accepted."
        elif "not authorized" in lower or "not authorised" in lower:
            message = (
                "Polkit authorization failed: the action was not authorized. "
                "Ensure the DiskPulse policy is installed, the helper is root-owned and not writable by others, "
                "and your user is an administrator."
            )
        elif "cannot execute" in lower or "no such file" in lower or "not found" in lower:
            message = (
                "Polkit could not execute the DiskPulse helper. "
                "Reinstall diskpulse-pro or run install_deps.sh."
            )
        else:
            message = f"Polkit authentication failed (pkexec exit {returncode})."
        if detail:
            message += f" pkexec: {detail}"
        return PolkitError(message, returncode, detail)

    def _call(self, request: dict[str, Any], timeout: int = 90) -> Any:
        self._check_launch()
        command = self._command()
        env = self._launch_env()
        vlog(f"{' '.join(command)} request={json.dumps(request)}", prefix="privileged")
        if not self._is_root() and sys.stdin.isatty():
            vlog("polkit may prompt in this terminal; enter your password there", prefix="privileged")
        try:
            with _PRIVILEGED_LOCK:
                result = subprocess.run(
                    command, input=json.dumps(request), text=True,
                    capture_output=True, timeout=timeout, env=env, shell=False,
                )
        except subprocess.TimeoutExpired as exc:
            vlog("privileged helper timed out", prefix="privileged")
            raise PrivilegedTimeoutError("Privileged helper timed out") from exc
        except FileNotFoundError as exc:
            raise PrivilegedError(f"Privileged launcher not found: {command[0]}") from exc
        except OSError as exc:
            raise PrivilegedError(f"Unable to launch privileged helper: {exc}") from exc
        vlog(
            f"exit={result.returncode} stdout={result.stdout!r} stderr={result.stderr!r}",
            prefix="privileged",
        )
        if not self._is_root() and result.returncode in (126, 127):
            raise self._pkexec_error(result.returncode, result.stderr, result.stdout)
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

    def read_scan(self, device: str, max_bytes: int = 256 * 1024 * 1024) -> dict[str, Any]:
        return self._call({"verb": "read-scan", "device": device, "max_bytes": max_bytes}, timeout=300)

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
        self._check_launch()
        command = self._command()
        env = self._launch_env()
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
        with _PRIVILEGED_LOCK, tempfile.TemporaryFile(mode="w+") as stderr_file:
            vlog(f"{' '.join(command)} fio request={json.dumps(request)}", prefix="privileged")
            if not self._is_root() and sys.stdin.isatty():
                vlog("polkit may prompt in this terminal; enter your password there", prefix="privileged")
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=stderr_file, text=True, env=env, shell=False, start_new_session=True,
                )
            except FileNotFoundError as exc:
                raise PrivilegedError(f"Privileged launcher not found: {command[0]}") from exc
            except OSError as exc:
                raise PrivilegedError(f"Unable to launch privileged helper: {exc}") from exc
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
                        raise PrivilegedTimeoutError("Privileged fio helper exceeded its runtime deadline")
                    if cancel_event.is_set() and process.poll() is None:
                        self.cancel()
                    ready, _, _ = select.select([process.stdout], [], [], 0.2)
                    line = process.stdout.readline() if ready else ""
                    if line:
                        vlog(f"event={line.strip()}", prefix="fio")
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
                stderr_text = stderr_file.read().strip()
                vlog(f"fio helper stopped exit={returncode} stderr={stderr_text!r}", prefix="fio")
                if not self._is_root() and returncode in (126, 127):
                    raise self._pkexec_error(returncode, stderr_text)
                raise CommandError(stderr_text or "Privileged fio helper stopped", returncode)
            if not final.get("ok"):
                vlog(f"fio helper error={final.get('error')!r}", prefix="fio")
                raise CommandError(final.get("error", "fio helper failed"), returncode)
            result = final["result"]
            vlog(
                f"fio finished engine={result.get('engine')} samples={len(result.get('samples', []))}",
                prefix="fio",
            )
            # Use the helper's complete logs rather than potentially duplicated stream events.
            result["samples"] = result.get("samples", samples)
            return result
