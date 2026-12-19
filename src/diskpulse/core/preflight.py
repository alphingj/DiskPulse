"""Runtime dependency inventory; never installs or modifies the host."""
from __future__ import annotations

import importlib
import shutil
from dataclasses import dataclass

from .exec import run_command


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
    Dependency("NVMe CLI", "nvme", False),
    Dependency("Polkit", "pkexec", True),
)


def check_dependencies() -> list[Dependency]:
    results: list[Dependency] = []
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
        results.append(Dependency(item.name, item.binary, item.required, path, version))
    return results


def python_dependencies() -> dict[str, bool]:
    available = {}
    for name in ("PyQt6", "pyqtgraph", "matplotlib", "jinja2", "pyudev", "weasyprint"):
        try:
            importlib.import_module(name)
            available[name] = True
        except (ImportError, OSError):
            available[name] = False
    return available


def preflight_text() -> str:
    lines = []
    for item in check_dependencies():
        state = "OK" if item.available else ("MISSING" if item.required else "OPTIONAL")
        lines.append(f"{state:8} {item.name:16} {item.version or item.path or 'not found'}")
    for name, available in python_dependencies().items():
        lines.append(f"{'OK' if available else 'OPTIONAL':8} {name:16} Python module")
    return "\n".join(lines)
