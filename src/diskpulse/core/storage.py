"""SQLite run history with WAL, normalized metrics and lossless JSON payloads."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .log import vlog
from .models import RunRecord, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, wwn TEXT, serial TEXT, model TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, last_node TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, kind TEXT NOT NULL,
    started_at TEXT NOT NULL, finished_at TEXT NOT NULL, app_version TEXT NOT NULL,
    host_json TEXT NOT NULL, payload_json TEXT NOT NULL,
    FOREIGN KEY(device_id) REFERENCES devices(id)
);
CREATE TABLE IF NOT EXISTS benchmark_phases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    preset TEXT, name TEXT, rw TEXT, bs TEXT, iodepth INTEGER, runtime_s INTEGER,
    size_bytes INTEGER, bw_bytes REAL, iops REAL, clat_mean_ns REAL,
    clat_p50_ns REAL, clat_p95_ns REAL, clat_p99_ns REAL, clat_p999_ns REAL,
    engine TEXT, warm_cache INTEGER, FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS benchmark_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT, phase_id INTEGER NOT NULL,
    t_ms INTEGER, bw_bytes REAL, iops REAL, lat_ns REAL,
    FOREIGN KEY(phase_id) REFERENCES benchmark_phases(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS smart_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    health_passed INTEGER, score INTEGER, badge TEXT, temp_c INTEGER,
    power_on_hours INTEGER, power_cycles INTEGER, load_cycles INTEGER,
    nvme_json TEXT, raw_json TEXT, FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS smart_attributes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_id INTEGER NOT NULL,
    attr_id INTEGER, name TEXT, value INTEGER, worst INTEGER, threshold INTEGER,
    raw TEXT, severity TEXT, FOREIGN KEY(snapshot_id) REFERENCES smart_snapshots(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS self_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    type TEXT, started_at TEXT, status TEXT, pct INTEGER, log_text TEXT,
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    kind TEXT, path TEXT, created_at TEXT,
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_runs_device_time ON runs(device_id, started_at);
CREATE INDEX IF NOT EXISTS idx_phases_run ON benchmark_phases(run_id);
"""


def default_database_path() -> Path:
    root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return root / "diskpulse" / "history.db"


class HistoryStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def migrate(self) -> None:
        with self.connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                connection.executescript(SCHEMA)
                connection.execute("PRAGMA user_version=1")
            elif version > 1:
                raise RuntimeError(f"History database schema {version} is newer than this application")

    def save_run(self, run: RunRecord) -> str:
        payload = run.to_dict()
        device = run.device
        if device is None:
            raise ValueError("A run must include its device")
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO devices(id,wwn,serial,model,first_seen,last_seen,last_node) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen,last_node=excluded.last_node,model=excluded.model",
                (run.device_id, run.smart.wwn if run.smart else "", device.serial, device.model,
                 now, now, device.path),
            )
            connection.execute(
                "INSERT INTO runs(id,device_id,kind,started_at,finished_at,app_version,host_json,payload_json) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (run.id, run.device_id, run.kind, run.started_at, run.finished_at,
                 run.app_version, json.dumps(run.host), json.dumps(payload)),
            )
            for result in run.benchmarks:
                phase = result.phase
                cursor = connection.execute(
                    "INSERT INTO benchmark_phases(run_id,preset,name,rw,bs,iodepth,runtime_s,size_bytes,"
                    "bw_bytes,iops,clat_mean_ns,clat_p50_ns,clat_p95_ns,clat_p99_ns,clat_p999_ns,engine,warm_cache) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run.id, phase.preset, phase.name, phase.rw, phase.bs, phase.iodepth, phase.runtime,
                     phase.size_bytes, result.bw_bytes, result.iops, result.clat_mean_ns, result.clat_p50_ns,
                     result.clat_p95_ns, result.clat_p99_ns, result.clat_p999_ns, result.engine, int(result.warm_cache)),
                )
                connection.executemany(
                    "INSERT INTO benchmark_samples(phase_id,t_ms,bw_bytes,iops,lat_ns) VALUES(?,?,?,?,?)",
                    [(cursor.lastrowid, sample.t_ms, sample.bw_bytes, sample.iops, sample.lat_ns)
                     for sample in result.samples],
                )
            if run.smart:
                smart = run.smart
                cursor = connection.execute(
                    "INSERT INTO smart_snapshots(run_id,health_passed,score,badge,temp_c,power_on_hours,"
                    "power_cycles,load_cycles,nvme_json,raw_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (run.id, smart.health_passed, smart.score, smart.badge.value, smart.temperature,
                     smart.power_on_hours, smart.power_cycles, smart.load_cycles,
                     json.dumps(smart.nvme), json.dumps(smart.to_dict())),
                )
                connection.executemany(
                    "INSERT INTO smart_attributes(snapshot_id,attr_id,name,value,worst,threshold,raw,severity) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    [(cursor.lastrowid, item.id, item.name, item.value, item.worst,
                      item.threshold, item.raw, item.severity.value) for item in smart.attributes],
                )
                for entry in smart.self_test_log:
                    if not isinstance(entry, dict):
                        continue
                    connection.execute(
                        "INSERT INTO self_tests(run_id,type,started_at,status,pct,log_text) "
                        "VALUES(?,?,?,?,?,?)",
                        (run.id, self._entry_text(entry, "type", "self_test_code"),
                         self._entry_text(entry, "timestamp") or None,
                         self._entry_text(entry, "status", "self_test_result"),
                         self._entry_int(entry.get("remaining_percent")), json.dumps(entry)),
                    )
        vlog(f"saved run {run.id} kind={run.kind} device={device.path} benchmarks={len(run.benchmarks)}", prefix="history")
        return run.id

    @staticmethod
    def _entry_text(entry: dict[str, Any], *keys: str) -> str:
        for key in keys:
            value = entry.get(key)
            if isinstance(value, dict):
                value = value.get("string", value.get("value"))
            if value not in (None, ""):
                return str(value)
        return ""

    @staticmethod
    def _entry_int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def add_artifact(self, run_id: str, kind: str, path: str | Path) -> None:
        with self.connect() as connection:
            connection.execute("INSERT INTO artifacts(run_id,kind,path,created_at) VALUES(?,?,?,?)",
                               (run_id, kind, str(path), utc_now()))

    def list_runs(self, device_id: str | None = None) -> list[dict[str, Any]]:
        query = ("SELECT r.id,r.device_id,r.kind,r.started_at,r.finished_at,r.app_version,"
                 "d.model,d.serial,d.last_node,s.score,s.badge,s.temp_c "
                 "FROM runs r JOIN devices d ON d.id=r.device_id "
                 "LEFT JOIN smart_snapshots s ON s.run_id=r.id ")
        params: tuple[Any, ...] = ()
        if device_id:
            query += "WHERE r.device_id=? "
            params = (device_id,)
        query += "ORDER BY r.started_at DESC"
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(query, params).fetchall()]

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT payload_json FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return json.loads(row["payload_json"])

    def smart_history(self, serial: str) -> list[dict[str, Any]]:
        query = (
            "SELECT r.id, r.started_at, s.score, s.badge, s.temp_c, s.power_on_hours, s.raw_json "
            "FROM runs r JOIN devices d ON d.id=r.device_id "
            "JOIN smart_snapshots s ON s.run_id=r.id "
            "WHERE d.serial=? ORDER BY r.started_at ASC"
        )
        with self.connect() as connection:
            rows = connection.execute(query, (serial,)).fetchall()
        history: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw = item.pop("raw_json", "{}")
            try:
                item["smart"] = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                item["smart"] = {}
            history.append(item)
        return history

    def compare_runs(self, first_id: str, second_id: str) -> dict[str, Any]:
        first, second = self.get_run(first_id), self.get_run(second_id)
        second_metrics = {(item["phase"]["preset"], item["phase"]["name"]): item
                          for item in second.get("benchmarks", [])}
        metrics = []
        for left in first.get("benchmarks", []):
            key = (left["phase"]["preset"], left["phase"]["name"])
            right = second_metrics.get(key)
            if right:
                baseline = left.get("bw_bytes", 0)
                metrics.append({
                    "preset": key[0], "name": key[1], "left": left, "right": right,
                    "bw_delta_percent": ((right.get("bw_bytes", 0) - baseline) / baseline * 100) if baseline else None,
                })
        vlog(f"compare runs {first_id} vs {second_id}: {len(metrics)} matching workloads", prefix="history")
        return {"left": first, "right": second, "metrics": metrics,
                "left_score": (first.get("smart") or {}).get("score"),
                "right_score": (second.get("smart") or {}).get("score")}
