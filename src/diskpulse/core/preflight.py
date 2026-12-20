"""Runtime dependency inventory; never installs or modifies the host."""
from __future__ import annotations

import importlib
import os
import shutil
from dataclasses import dataclass

from .exec import run_command

HELPER_PATH = "/usr/libexec/diskpulse/worker"
POLICY_PATH = "/usr/share/polkit-1/actions/com.diskpulse.worker.policy"


@dataclass
class Dependency:
    name: str
    binary: str
    required: bool
    path: str = ""
    version: str = ""

    @property
    def available(self) -> bool:
        return bool(self.path)


DEPENDENCIES = (
    Dependency("fio", "fio", True),
    Dependency("SMARTmontools", "smartctl", True),
    Dependency("util-linux", "findmnt", True),
    Dependency("usbutils", "lsusb", False),
    Dependency("Polkit", "pkexec", True),
)
PYTHON_REQUIRED = ("PyQt6", "pyqtgraph", "matplotlib", "jinja2")
PYTHON_OPTIONAL = ("pyudev", "weasyprint")


def check_dependencies() -> list[Dependency]:
    results: list[Dependency] = []
    root = os.geteuid() == 0
    for item in DEPENDENCIES:
        path = shutil.which(item.binary) or ""
        version = ""
        if path:
            try:
                version_args = [path, "--version"]
                if item.binary == "pkexec":
                    version_args = [path, "--version"]
                output = run_command(version_args, timeout=5, check=False)
                version = (output.stdout or output.stderr).splitlines()[0]
            except (OSError, RuntimeError):
                pass
        required = item.required and not (root and item.binary == "pkexec")
        results.append(Dependency(item.name, item.binary, required, path, version))
    helper_ok = os.path.isfile(HELPER_PATH) and os.access(HELPER_PATH, os.X_OK)
    results.append(Dependency("Helper", HELPER_PATH, True, HELPER_PATH if helper_ok else ""))
    policy_ok = os.path.isfile(POLICY_PATH)
    results.append(Dependency("Polkit policy", POLICY_PATH, not root, POLICY_PATH if policy_ok else ""))
    return results


def python_dependencies() -> dict[str, bool]:
    available = {}
    for name in (*PYTHON_REQUIRED, *PYTHON_OPTIONAL):
        try:
            importlib.import_module(name)
            available[name] = True
        except (ImportError, OSError):
            available[name] = False
    return available


def preflight_report() -> tuple[str, list[str]]:
    lines: list[str] = []
    missing: list[str] = []
    for item in check_dependencies():
        state = "OK" if item.available else ("MISSING" if item.required else "OPTIONAL")
        lines.append(f"{state:8} {item.name:16} {item.version or item.path or 'not found'}")
        if item.required and not item.available:
            missing.append(item.name)
    for name, available in python_dependencies().items():
        required = name in PYTHON_REQUIRED
        state = "OK" if available else ("MISSING" if required else "OPTIONAL")
        lines.append(f"{state:8} {name:16} Python module")
        if required and not available:
            missing.append(name)
    return "\n".join(lines), missing


def preflight_text() -> str:
    return preflight_report()[0]
