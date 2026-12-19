"""Strictly sequential batch queue shared by GUI workers."""
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class JobRunner:
    def __init__(self):
        self._lock = threading.Lock()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run_batch(self, items: list[Any], operation: Callable[[Any, int, int], Any]) -> list[Any]:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("A job is already active")
        self._cancel.clear()
        results = []
        try:
            for index, item in enumerate(items, 1):
                if self._cancel.is_set():
                    break
                results.append(operation(item, index, len(items)))
            return results
        finally:
            self._cancel.clear()
            self._lock.release()
