"""Subprocess execution with a fixed environment and no shell."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from .log import vlog


SAFE_ENV = {
    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
    "LC_ALL": "C",
    "LANG": "C",
}


class CommandError(RuntimeError):
    def __init__(self, message: str, returncode: int = 1, stderr: str = ""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class PrivilegedError(CommandError):
    """Privileged launch, authorization or timeout failure; do not retry."""


class PolkitError(PrivilegedError):
    """Polkit authorization failure; do not retry."""


class PrivilegedTimeoutError(PrivilegedError):
    """Privileged helper timed out; do not retry."""


@dataclass
class CommandResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str


def run_command(args: list[str], *, timeout: int = 30, check: bool = True,
                input_text: str | None = None) -> CommandResult:
    if not args or not isinstance(args[0], str):
        raise ValueError("A command argv is required")
    vlog(f"exec: {' '.join(args)}", prefix="exec")
    completed = subprocess.run(
        args,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
        env=SAFE_ENV,
        shell=False,
    )
    result = CommandResult(args, completed.returncode, completed.stdout, completed.stderr)
    vlog(
        f"exit={completed.returncode} stdout={completed.stdout!r} stderr={completed.stderr!r}",
        prefix="exec",
    )
    if check and completed.returncode:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise CommandError(f"{os.path.basename(args[0])} failed: {detail}",
                           completed.returncode, completed.stderr)
    return result
