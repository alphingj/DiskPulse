"""Terminal verbose logging shared by the CLI, GUI and core services."""
from __future__ import annotations

import sys
import threading
import time

_VERBOSE = False
_LOCK = threading.Lock()


def set_verbose(enabled: bool) -> None:
    global _VERBOSE
    _VERBOSE = bool(enabled)


def is_verbose() -> bool:
    return _VERBOSE


def vlog(message: str, *, prefix: str = "diskpulse") -> None:
    if not _VERBOSE:
        return
    stamp = time.strftime("%H:%M:%S")
    with _LOCK:
        print(f"[{stamp}] {prefix}: {message}", file=sys.stderr, flush=True)
