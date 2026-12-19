"""QThread boundaries for every subprocess, SMART poll, benchmark and PDF render."""
from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QThread, pyqtSignal

from diskpulse.core.models import DeviceInfo, RunRecord
from diskpulse.core.smart import filter_dmesg


class BaseThread(QThread):
    result = pyqtSignal(object)
    error = pyqtSignal(str)
    log = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cancelled = False


class DiscoveryThread(BaseThread):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def run(self):
        try:
            self.result.emit(self.service.snapshot())
        except Exception as exc:
            self.error.emit(str(exc))


class SmartThread(BaseThread):
    def __init__(self, service, client, device: DeviceInfo):
        super().__init__()
        self.service, self.client, self.device = service, client, device

    def run(self):
        try:
            report = self.service.read(self.device.path)
            try:
                kernel = self.client.dmesg()
            except Exception as exc:
                kernel = ""
                self.log.emit(f"Kernel log unavailable: {exc}")
            self.result.emit((report, kernel))
        except Exception as exc:
            self.error.emit(str(exc))


class BenchmarkThread(BaseThread):
    progress = pyqtSignal(int, int, str)
    sample = pyqtSignal(object)

    def __init__(self, service, client, partition: DeviceInfo, preset: str,
                 file_size_mb: int, block_size: str, runtime: int):
        super().__init__()
        self.service, self.client, self.partition = service, client, partition
        self.preset, self.file_size_mb = preset, file_size_mb
        self.block_size, self.runtime = block_size, runtime

    def run(self):
        try:
            if self.partition.mountpoint:
                results = self._benchmark()
            else:
                self.log.emit(f"Creating a temporary mount for {self.partition.path}")
                with self.client.mounted_partition(self.partition):
                    results = self._benchmark()
            self.result.emit(results)
        except Exception as exc:
            if self.cancelled:
                self.log.emit("Benchmark cancelled; fio stopped and temporary files removed.")
            else:
                self.error.emit(str(exc))

    def _benchmark(self):
        return self.service.run(
            self.partition, self.preset, file_size_mb=self.file_size_mb,
            block_size=self.block_size, runtime=self.runtime,
            on_progress=self.progress.emit, on_sample=self.sample.emit, on_log=self.log.emit,
        )


class ReportThread(BaseThread):
    def __init__(self, generator, store, run: RunRecord):
        super().__init__()
        self.generator, self.store, self.run = generator, store, run

    def run(self):
        try:
            self.store.save_run(self.run)
            artifacts = self.generator.generate(self.run)
            for kind in ("pdf", "json", "csv", "smart_csv"):
                self.store.add_artifact(self.run.id, kind, artifacts[kind])
            self.result.emit(artifacts)
        except Exception as exc:
            self.error.emit(str(exc))


class FunctionThread(BaseThread):
    """Small one-shot worker for SQLite reads and other non-GUI operations."""
    def __init__(self, function: Callable[[], Any]):
        super().__init__()
        self.function = function

    def run(self):
        try:
            self.result.emit(self.function())
        except Exception as exc:
            self.error.emit(str(exc))


class SelfTestThread(BaseThread):
    progress = pyqtSignal(int)

    def __init__(self, service, device: DeviceInfo, test_type: str):
        super().__init__()
        self.service, self.device, self.test_type = service, device, test_type

    def run(self):
        try:
            self.service.start_self_test(self.device.path, self.test_type)
            self.progress.emit(5)
            if self.service.mock_report is None:
                def poll(status):
                    remaining = int(status.get("remaining_percent", 0) or 0)
                    self.progress.emit(max(5, 100 - remaining))
                self.service.poll_self_test(self.device.path, cancel=lambda: self.cancelled, callback=poll)
            if self.cancelled:
                self.log.emit("Self-test polling cancelled; the drive's internal test may still be running.")
            report = self.service.read(self.device.path)
            self.progress.emit(100)
            self.result.emit(report)
        except Exception as exc:
            self.error.emit(str(exc))


class BatchThread(BaseThread):
    progress = pyqtSignal(int, int, str)
    sample = pyqtSignal(object)
    batch_progress = pyqtSignal(int, int, str)

    def __init__(self, discovery_smart, benchmark, generator, store, client,
                 devices: list[DeviceInfo], partitions: dict[str, DeviceInfo], settings: dict[str, Any],
                 smart_factory: Callable[[str], Any] | None = None):
        super().__init__()
        self.smart_service, self.benchmark = discovery_smart, benchmark
        self.generator, self.store, self.client = generator, store, client
        self.devices, self.partitions, self.settings = devices, partitions, settings
        self.smart_factory = smart_factory
        self.artifacts = []

    def run(self):
        try:
            for index, device in enumerate(self.devices, 1):
                if self.benchmark.cancel_event.is_set():
                    self.cancelled = True
                    break
                self.batch_progress.emit(index, len(self.devices), device.model)
                if self.smart_factory:
                    self.smart_service.mock_report = self.smart_factory(device.path)
                try:
                    smart = self.smart_service.read(device.path)
                except Exception as exc:
                    smart = None
                    self.log.emit(f"SMART unavailable on {device.path}: {exc}")
                try:
                    kernel = self.client.dmesg()
                except Exception as exc:
                    kernel = ""
                    self.log.emit(f"Kernel log unavailable: {exc}")
                partition = self.partitions[device.path]
                if partition.mountpoint:
                    results = self._run(partition, index)
                else:
                    with self.client.mounted_partition(partition):
                        results = self._run(partition, index)
                run = RunRecord.create(device, smart, results)
                run.dmesg = filter_dmesg(kernel, [item.node for item in device.flatten()], device.serial)
                self.store.save_run(run)
                artifacts = self.generator.generate(run)
                for kind in ("pdf", "json", "csv", "smart_csv"):
                    self.store.add_artifact(run.id, kind, artifacts[kind])
                self.artifacts.append({"device": device.path, "artifacts": artifacts, "run_id": run.id})
                self.log.emit(f"Completed {device.model}: {artifacts['pdf']}")
            self.result.emit(self.artifacts)
        except Exception as exc:
            if self.cancelled:
                self.log.emit("Batch cancelled; active fio stopped and temporary files removed.")
            else:
                self.error.emit(str(exc))

    def _run(self, partition, index):
        return self.benchmark.run(
            partition, self.settings["preset"], file_size_mb=self.settings["file_size_mb"],
            block_size=self.settings["block_size"], runtime=self.settings["runtime"],
            on_progress=lambda done, total, name: self.progress.emit(done, total, f"{index}: {name}"),
            on_sample=self.sample.emit, on_log=self.log.emit,
        )
