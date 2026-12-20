# DiskPulse Pro — Implementation Plan

Modular PyQt6 + fio + smartmontools desktop app for Linux that inventories internal/external
storage, benchmarks it with direct I/O, scores SMART health, and emits executive PDF reports.

This document is the build contract: architecture, guardrails, module interfaces, phase gates,
and the places where the original brief needs a technical correction.

**Implementation status (2026-12-02):** Phases 1–4 are implemented and the 45-test suite is green,
including real temporary-file fio execution, two-device mock batching, PDF rendering, and offscreen
UI cancellation/report journeys. Iterative security-audit findings were addressed.
Physical SMART access, interactive polkit authentication, USB hot-plug behavior, and a full real-drive
benchmark remain manual validation items; no claim of real-hardware certification is made.

---

## 1. Scope

**In scope:** single-host, single-user Linux desktop app; discovery of all block devices with
bus/transport telemetry; 5 benchmark presets over fio; SMART/NVMe health with risk scoring;
self-tests; dmesg evidence; SQLite history; PDF/JSON/CSV export; PyQt6 UI with live charts;
polkit-based privilege separation; `--mock` mode.

**Out of scope (v1):** RAID/md/LVM aggregate benchmarking, network/remote targets, destructive
tests (write patterns like `badblocks`, secure erase), Windows/macOS, telemetry upload,
scheduled background benchmarking. Stated explicitly so the guardrails stay simple.

---

## 2. Environment preflight (measured on this host)

| Item | State | Consequence for the build |
|---|---|---|
| OS | Kali Rolling 2026.3 (Debian-based) | `install_deps.sh` targets apt; README covers Debian/Ubuntu/Kali |
| Python | 3.14.8 | ≥3.10 satisfied; keep code 3.10-compatible (no 3.12+ syntax only) |
| User | uid 1000, non-root | matches the "never launch GUI as root" rule; polkit path must be built and tested |
| `fio` | 3.41 | `io_uring` available; `libaio` fallback; `--json` + log-file streaming available |
| `smartctl` | 7.5 | JSON mode (`-j`) and `--scan-open -j` available |
| `lsblk`/`findmnt`/`udevadm`/`lsusb`/`pkexec`/`dmesg` | present | no shims needed |
| `nvme-cli` | **missing** | NVMe health must come from `smartctl -d nvme`; `nvme-cli` is optional enrichment only |
| PyQt6, pyqtgraph 0.14, matplotlib 3.10, jinja2 3.1 | present | UI/charts ready |
| `pyudev` | **missing** | hotplug must degrade to `QTimer` polling by default (design it as the baseline, not the emergency path) |
| `weasyprint` | **missing** | PDF needs a real fallback renderer, not a `try: ... except: raise` stub |
| pytest | present | unit/guardrail tests runnable immediately |

Phase 0 of the build is fixing the last three rows; the app must still work if they stay broken.

---

## 3. Spec corrections and binding decisions

These are decisions, not questions. Each one exists because the literal brief cannot work as written.

1. **`--ioengine=libio` does not exist.** fio engines are `libaio`, `io_uring`, `posixaio`, `sync`,
   `psync`. Use `io_uring` when the engine list advertises it (fio 3.41 does), else `libaio`,
   else `posixaio`; surface the chosen engine in the results so two runs are comparable.
2. **`--status-interval=1` cannot feed live charts.** fio emits JSON once, at exit; its
   human-readable status line is not machine-stable. Live plotting reads fio's own per-interval
   logs instead: `--write_bw_log`, `--write_iops_log`, `--write_lat_log`, `--log_avg_msec=1000`,
   tailed by a reader thread. The final JSON remains the source of truth for the results table;
   the logs are display-only. Both are persisted so a chart can be redrawn from history.
3. **fio does not need root, and must not create root-owned files.** `--direct=1` on a file in a
   user-writable directory is unprivileged. The helper therefore runs fio as the *invoking* user
   (`setpriv --reuid "$PKEXEC_UID" --regid ... --clear-groups`), so temp files are owned by the
   GUI user and cleanup can never fail on permissions. Only `mount`/`umount`/`smartctl`/`dmesg`
   actually execute as root. This satisfies "all privileged commands go through the helper"
   without creating a root-artifact trap.
4. **`smartctl -d sat` first is wrong for NVMe.** Order is: `-d auto` (default, correct for NVMe
   and native SATA) → if stderr says "Unknown USB bridge" or exit code indicates the device type
   is wrong, walk an allowlist of bridge types (`sat`, `usbjmicron`, `usbsunplus`, `jmb39x`,
   `jmb39x-q`, `satajmicron`, `usbasm1352r`, `sntasmedia`, `sntrealtek`) → finally use whatever
   `smartctl --scan-open -j` reports for that device. The type that worked is recorded and reused.
5. **Health badges vs. severities.** Findings carry `INFO|WARNING|CRITICAL`; the report/UI badge
   is the 3-state `HEALTHY (≥80) | CAUTION (50–79) | AT RISK (<50)`. Mapping is one function,
   used by UI and PDF alike so they can never disagree.
6. **`--direct=1` + `--time_based` on a small file measures the device's internal cache.** Mitigate:
   default test file 2 GiB (4 GiB when free space allows), `--invalidate=1`, `--ramp_time=2`, and
   label read results as "cache-warm" unless the file is ≥ 4× the drive's reported cache size.
   Never claim a cold-cache number we did not produce.
7. **WeasyPrint is optional and absent here.** Primary renderer: WeasyPrint + Jinja2. Fallback:
   `QTextDocument` → `QPdfWriter` (pure Qt, always present). Because Qt's rich-text CSS is a
   subset, the template is written for the *intersection*: table-based layout, no flex/grid,
   inline-ish CSS, charts as PNG files referenced by absolute path. Same template feeds both.
8. **`storage.pi` → `storage.py`.** Typo in the brief's tree.
9. **One job at a time, globally.** Two concurrent benchmarks on the same host corrupt each
   other's numbers. The UI allows one active worker at a time (`_set_busy` disables job actions)
   and the batch queue runs strictly sequentially.

---

## 4. Architecture

```
┌──────────────────────────── user session (uid 1000) ────────────────────────────┐
│  PyQt6 GUI (src/main.py, src/ui/**)                                             │
│    │  signals/slots only, zero blocking calls                                   │
│    ▼                                                                            │
│  QThread workers (ui/workers.py)  ── wraps ──▶  core services                   │
│    DiscoveryService · SmartService · BenchmarkService · ReportService           │
│    workers.py (QThread, single active job, cancel, sequential batch progress)    │
│    storage.py (SQLite, WAL, ~/.local/share/diskpulse/history.db)                │
└───────────────┬──────────────────────────────────────────┬──────────────────────┘
                │ unprivileged subprocess                  │ pkexec
                ▼                                          ▼
      fio (as uid 1000, file-based)            /usr/libexec/diskpulse/worker
                                               (root: mount, umount, smartctl,
                                                dmesg, optional nvme)
                                                          │
                                                          ▼
                                              kernel: udev, /proc, block layer
```

**Trust boundary rule:** the helper is a dumb command executor with a closed verb list. It never
takes a shell string, never evaluates paths from argv without canonicalisation, and never writes
outside its own temp dir. The GUI never runs as root, and the helper never renders UI.

**Core/UI split:** every core service is importable headless and testable with no Qt event loop.
Qt lives only in `src/ui/**` and `src/main.py`. That is what makes `--mock` and the pytest suite
possible.

---

## 5. Package layout

```
diskpulse-pro/
├── pyproject.toml                  # src layout, console script `diskpulse-pro`
├── requirements.txt / requirements-dev.txt
├── install_deps.sh                 # apt deps + helper install + polkit policy install
├── polkit/com.diskpulse.worker.policy
├── README.md
├── PLAN.md
├── src/diskpulse/
│   ├── __init__.py
│   ├── __main__.py                 # python -m diskpulse entrypoint
│   ├── main.py                     # argparse + QApplication bootstrap
│   ├── core/
│   │   ├── models.py               # dataclasses + enums (see §6)
│   │   ├── exec.py                 # safe subprocess wrapper: timeout, env scrub, no shell
│   │   ├── preflight.py            # binary/polkit/optional-dep checks
│   │   ├── discovery.py            # lsblk tree + udev + lsusb -t + hotplug
│   │   ├── privileged_worker.py    # CLI helper (also runnable directly for tests)
│   │   ├── client.py               # GUI-side pkexec client + JSON protocol
│   │   ├── benchmark.py            # fio job builder, runner, JSON parser, log tailer, presets
│   │   ├── smart.py                # smartctl JSON + fallback chain + scoring + selftests + dmesg
│   │   ├── charts.py               # matplotlib Agg → PNG
│   │   ├── pdf_report.py           # WeasyPrint → Qt fallback, JSON/CSV export
│   │   ├── storage.py              # SQLite schema/migrations/queries
│   │   └── mock.py                 # hardware-free fixtures/demo data
│   ├── ui/
│   │   ├── main_window.py          # tabs, presets, status/report link, workers orchestration
│   │   ├── workers.py              # QThread wrappers around core services
│   │   ├── widgets/                # device_sidebar, health_gauge, live_charts,
│   │   │                           # results_table, smart_table, compare_view
│   │   └── themes/{dark.qss,light.qss,theme.py}
│   └── templates/
│       └── report.html.j2          # shared WeasyPrint + Qt fallback template
├── tests/
    ├── fixtures/                   # real captured lsblk/smartctl/fio/udev/lsusb payloads
    ├── test_discovery.py
    ├── test_smart_scoring.py
    ├── test_benchmark_parse.py
    ├── test_guardrails.py
    ├── test_storage.py
    └── test_pdf_report.py
```

---

## 6. Data model and schema

`models.py` (frozen dataclasses, JSON-serialisable, no Qt imports):

- `DeviceInfo` — node, path, type, size, fstype/fsver/label/uuid, mountpoints, tran, rota, rm,
  model, serial, firmware, `parent_path`, `usb` (`UsbInfo: vid/pid/link_speed_mbps/driver/
  port_path/sysfs_path`), `smart_capable`, `write_test_allowed`, `block_reason`.
- `PartitionInfo` — node, path, size, fstype, uuid, mountpoint, `role` (`root|boot|efi|swap|data`),
  free_bytes, `writable`.
- `BenchmarkPhase` — preset, name, rw, bs, iodepth, numjobs, runtime, size_bytes, status.
- `BenchmarkResult` — phase spec + `bw_bytes`, `iops`, `clat_mean_ns`, `clat_p50/p95/p99/p99_9`,
  `runtime_ms`, `engine`, `warm_cache: bool`, plus `samples: list[Sample]` (t_ms, bw, iops, lat).
- `SmartAttribute` — id, name, value, worst, threshold, raw, raw_int, `severity`.
- `SmartReport` — identity (model/serial/wwn/fw/capacity/sector sizes/rpm/pcie gen+lanes/smr),
  health_passed, temperature (cur/min/max), power_on_hours, power_cycles, load_cycles,
  nvme dict, attributes, error_log entries, self_test log, `findings: list[Finding]`,
  `score: int`, `badge: Badge`.
- `Finding` — id, severity, title, detail, evidence (attr id/value), recommendation key.
- `RunRecord` — id, device_id, kind (`benchmark|smart|combined`), started_at, finished_at,
  app_version, host snapshot (kernel, distro, fio/smartctl versions), payload JSON.

SQLite (`PRAGMA user_version` migrations, WAL, `foreign_keys=ON`):

```sql
devices(id, wwn, serial, model, first_seen, last_seen, last_node)
runs(id, device_id, kind, started_at, finished_at, app_version, host_json)
benchmark_phases(id, run_id, preset, name, rw, bs, iodepth, runtime_s, size_bytes,
                 bw_bytes, iops, clat_mean_ns, clat_p50_ns, clat_p95_ns, clat_p99_ns,
                 clat_p999_ns, engine, warm_cache)
benchmark_samples(id, phase_id, t_ms, bw_bytes, iops, lat_ns)
smart_snapshots(id, run_id, health_passed, score, badge, temp_c, power_on_hours,
                power_cycles, load_cycles, nvme_json, raw_json)
smart_attributes(id, snapshot_id, attr_id, name, value, worst, threshold, raw, severity)
self_tests(id, run_id, type, started_at, status, pct, log_text)
artifacts(id, run_id, kind, path, created_at)   -- generated PDFs/JSON/CSV
```

Indices on `(device_id, started_at)` for history and comparison. Comparison works because
`benchmark_phases` is keyed by workload identity, so two runs diff by `(preset, name)`.

---

## 7. Guardrails (defence in depth)

The write path is the only path that can destroy data, so it is gated at four independent layers,
and any single layer failing still aborts the job.

1. **Preset/plan layer (`benchmark.py`)** — a write phase is only built for a *mounted, writable
   partition* whose `role` is `data`. `/`, `/boot`, `/boot/efi`, `[SWAP]`, read-only fs, and
   anything under `/usr`, `/var` resolution is refused with a typed `UnsafeTargetError` carrying a
   user-facing reason.
2. **Pre-flight checks** — `statvfs` free space ≥ `2 × file_size + 256 MiB` margin; target mount
   resolves via `findmnt -n -o SOURCE --target <mp>` to the *same* device node as the selected
   partition (compare `os.path.realpath` of both and the partition's `UUID`/`PARTUUID` as a second
   check); mountpoint must not be `/`; temp dir created with `mkdtemp(prefix=".diskpulse-", dir=mp)`
   and verified to be on the target by comparing `os.stat(tmp).st_dev` with `os.stat(mp).st_dev`.
3. **Helper layer (`privileged_worker.py`)** — re-validates target (defence against a compromised
   GUI), re-runs the findmnt invariant, refuses block-device paths for fio (`^/dev/` rejected),
   refuses `..`/symlink escapes when creating the temp dir, and holds the `try/finally` cleanup.
4. **Cleanup layer** — `JobRunner` holds the resource ledger (temp dirs, temp mounts, child PIDs);
   `finally` + `SIGINT`/`SIGTERM`/`SIGHUP` handlers delete files, unmount only mounts *we* created,
   and terminate fio process groups (`start_new_session=True` + `killpg`). Cleanup runs on cancel,
   crash of a worker thread, and normal exit; leftovers from a previous crash are swept at startup
   by matching the `.diskpulse-` prefix and an embedded run UUID.

Also enforced: no `shell=True` anywhere; every subprocess gets `env` scrubbed to
`PATH=/usr/sbin:/usr/bin:/sbin:/bin`, `LC_ALL=C`, and a timeout; device paths are validated against
the discovered set before use (no arbitrary `/dev/...` from UI state).

---

## 8. Benchmark engine

**Presets** (all file-based, `--direct=1`, `--group_reporting`, `--output-format=json`,
`--percentile_list=50:95:99:99.9`, per-phase logs for live charts):

| Preset | Phases | Key flags |
|---|---|---|
| Quick Standard | 1M seq write, 1M seq read, 4K rand write, 4K rand read | `--runtime=10 --time_based --iodepth=8` (seq) / `16` (4K), size 1–2 GiB |
| Fixed Size | user MB (256–8192) × block size, read+write | `--size=<Mb>M`, `--runtime` cap as backstop |
| Custom Duration | user seconds per phase, 1M + 4K | `--time_based --runtime=<n>` |
| Multi-Block Sweep | 4K/64K/256K/1M/4M × seq+rand × read+write = 20 phases | 10 s/phase (configurable), fixed 1 GiB file |
| Mixed Real-World | `--rw=randrw --rwmixread=70` at 4K and 64K | 15 s/phase, latency percentiles |

Defaults chosen to bound total runtime: Quick ≈ 55 s, Sweep ≈ 4 min, Mixed ≈ 40 s, per device.

**Execution model:** one fio process per phase, `--name=dp_<preset>_<rw>_<bs>`; the shared test file
is created once per partition per run (`--unlink=0`, explicit cleanup) so repeated phases do not
re-pay allocation. Progress = `phases done / total`, with the tailer supplying within-phase motion.

**Unified metrics:** from `bw_bytes` (fio JSON `bw` is KiB/s — use `bw_bytes`), derive decimal
MB/s (`/1e6`), MiB/s (`/2^20`), Mbit/s (`×8/1e6`), IOPS, mean `clat` (ms), and `clat_ns.percentile`
p99. Rounding is display-only; storage keeps raw bytes/ns.

**Validation of results:** if `fio` exits non-zero, JSON is truncated, or `bw_bytes==0` while
`runtime_ms>0`, the phase is marked `FAILED` with stderr tail — never silently plotted as 0 MB/s.

---

## 9. SMART, self-tests, kernel logs

- **Identity/health** from `smartctl -j -a -d <type> <dev>`, cache device-type resolution per run.
- **NVMe** path parses `nvme_smart_health_information_log` (percentage_used, data_units_written,
  media_errors, available_spare, spare_threshold, critical_warning, controller_busy_time).
- **Error log:** `ata_smart_error_log` summary + `--log=error` entries (LBA, timestamp, type);
  NVMe `--log=error`. Both rendered as a table, newest first.
- **Self-tests:** `-t short` / `-t long`; poll `-j -l selftest` every 10 s; show `progress%` plus
  remaining-percent text and the parsed self-test log table (date/type/status/remaining); stop
  button aborts polling, not the test (documented in UI tooltip).
- **dmesg:** helper runs `dmesg --time-format iso` (root, or `journalctl -k` if restricted) and the
  GUI filters by device node, parent disk, and USB `ID_PATH`/`ID_SERIAL`; regex uses word
  boundaries so `sda` does not match `sdab`.
- **Scoring rubric** (deterministic, auditable, unit-tested):

| Signal | Deduction | Severity |
|---|---|---|
| SMART overall FAILED | −40 | CRITICAL |
| Reallocated_Sector_Ct > 0 (ID 5) | −15 (×2 if >16) | WARNING→CRITICAL |
| Reallocated_Event_Count > 0 (196) | −5 | WARNING |
| Current_Pending_Sector > 0 (197) | −25 | CRITICAL |
| Offline_Uncorrectable > 0 (198) | −25 | CRITICAL |
| UDMA_CRC_Error_Count > 0 (199) | −10 | WARNING (cable/enclosure) |
| G-Sense_Error_Rate high (191, raw > 100) | −5 | INFO/WARNING (shock history) |
| ATA/NVMe error log non-empty | −10 | WARNING |
| Temp > 60 °C / > 50 °C | −20 / −8 | CRITICAL / WARNING |
| NVMe Percentage Used ≥ 90 | −20 | WARNING |
| NVMe media_errors > 0 | −25 | CRITICAL |
| NVMe available_spare < threshold | −25 | CRITICAL |
| Last self-test failed | −30 | CRITICAL |

Score = `clamp(100 − Σdeductions, 0, 100)`; badge per §3.5. Every deduction emits a `Finding`
with the recommendation key used by the PDF's recommendations section, so the number is always
explainable in one click.

---

## 10. Reporting and exports

- `pdf_report.py` builds a `ReportContext` (device + smart + results + dmesg + host), renders
  `report.html.j2`, then: WeasyPrint → PDF; on `ImportError`/`OSError` fall back to
  `QTextDocument`+`QPdfWriter` using the same context and a subset-CSS template. Success path,
  renderer used, and any degradation are returned to the UI (not swallowed).
- Charts: matplotlib `Agg`, 200 dpi PNG, dark-on-white print palette, deterministic sizing
  (~1600 px wide), embedded by absolute path for both renderers. Generated into the run's artifact
  dir under `~/.local/share/diskpulse/reports/<run_id>/`.
- Report sections exactly as briefed: verdict banner + 3 plain-English bullets, hardware/bus
  telemetry, benchmark table (MB/s, MiB/s, Mbit/s, IOPS, avg lat, p99), charts (seq-vs-rand bars,
  block-size sweep line, latency distribution), SMART/risk table with colour-coded rows + error
  log + dmesg, recommendations. Page breaks controlled by `page-break-inside: avoid` on tables.
- Exports: JSON (full run payload + schema version), CSV (one row per phase, and a SMART attribute
  CSV). Filenames `diskpulse_<model-slug>_<serial>_<timestamp>.pdf`.
- Verdict bullets are generated from findings, not templates alone (e.g. CRC-only faults produce
  "no media damage found; interface errors point at cable/enclosure").

---

## 11. UI

- `QMainWindow` + `QSplitter`: left `DeviceSidebar` (custom `QListView` delegate: transport icon,
  model, `/dev` node, bus-speed badge, temp, capacity bar, health dot), top `QToolBar`
  (Run Benchmark, SMART Short, Generate PDF, Compare, Cancel — enabled/disabled by job state),
  central `QTabWidget` (Overview / Benchmarks / SMART & Health / History & Compare), status bar
  (active worker, helper/elevation status, clickable "Open report" link → `xdg-open`).
- Overview: identity cards, USB topology tree (`lsusb -t`), partition table with roles and
  writability, quick verdict.
- Benchmarks: preset combo + per-preset parameter widgets, live pyqtgraph throughput and latency
  plots fed by tailer batches at ~1 Hz (coalesced, so the GUI can never be flooded), log console
  (fio stderr + phase transitions), results table.
- SMART & Health: score gauge, colour-coded attributes table (`WARNING`/`CRITICAL` row tint),
  self-test progress bar + remaining-percent label + self-test log table, ATA/NVMe error log,
  dmesg filtered view.
- History & Compare: runs table (device, kind, date, score), pick two → side-by-side metric table
  + overlaid bar/line charts; handles differing workloads by matching on `(preset, name)`.
- Theming: QSS tokens in `themes/theme.py` (accent, surface, text, severity colours) rendered into
  dark/light QSS; persisted via `QSettings`. Charts read the same palette.
- Threading: every core call goes through `ui/workers.py` (`QThread` + worker object, signals
  `progress/phase/log/result/error/finished`), never a blocking call in a slot. Cancellation is
  cooperative: the active worker gets `cancelled = True`, `benchmark.cancel()` and `client.cancel()`
  stop the fio process group and run cleanup, then the worker returns to idle.
- Deferred/not shipped in 1.0.1: single-instance guard, `--debug` flag, and separate toast /
  `device_card` / `preset_panel` widget classes (the status-bar report link and in-window
  controls cover those roles).
- `--mock`: fixture-backed `Discovery`, `SmartService`, and a `FakeFio` that replays recorded
  JSON/log samples with realistic pacing. Whole UI + PDF pipeline runs with zero hardware access;
  banner in the window and status bar so mock data is never mistaken for real.

---

## 12. Phases and gates

Each phase ends with a runnable check; no phase starts until the previous gate passes.

**Phase 0 — scaffold + preflight (small)**
Tree above, `pyproject.toml`, `requirements*.txt`, `install_deps.sh`, `preflight.py`
(binary versions, polkit presence, optional deps), fixtures captured from *this* machine
(`lsblk`, `smartctl -j -a`, `lsusb -t`, `udevadm`, a real fio JSON).
*Gate:* `pytest -q` collects cleanly; `python -m diskpulse --preflight` prints a green/red table.

**Phase 1 — models, discovery, SMART (headless)**
`models.py`, `discovery.py` (lsblk tree, udev enrichment, lsusb -t speed map,
3.x-on-480M bottleneck warning, `QTimer`-safe snapshot function, optional pyudev hotplug),
`smart.py` (fallback chain, attributes, NVMe log, scoring, self-test polling, dmesg filter).
*Gate:* `pytest tests/test_discovery.py tests/test_smart_scoring.py` green, including the rubric
cases (clean drive = 100/HEALTHY, pending sectors = CRITICAL, CRC-only = CAUTION with interface
finding). Discovery output on this host matches `lsblk` byte sizes exactly.

**Phase 2 — helper, client, benchmark**
`privileged_worker.py` (verbs `smart`, `selftest`, `dmesg`, `mount`, `umount`, `run-fio`, `probe`;
JSON request/response on stdin/stdout; setpriv drop for fio), `client.py` (pkexec invocation,
timeouts, auth-cancel handling), `benchmark.py` (presets, job builder, runner, JSON parse, log
tailer), `jobs.py`, `exec.py`.
*Gate:* `test_guardrails.py` green — write refusal for `/`, `/boot`, `/boot/efi`, swap, ro fs;
free-space < 2× size; findmnt mismatch; symlink escape; cleanup after SIGTERM leaves no
`.diskpulse-*` dir and no fio process. Manual loop-device run (`losetup` + ext4, root) proves a
real benchmark end-to-end with `--direct=1`.

**Phase 3 — storage, charts, PDF**
`storage.py`, `charts.py`, `pdf_report.py`, templates.
*Gate:* `test_pdf_report.py` asserts `%PDF` magic, ≥2 pages, no renderer exception, and that
known finding text appears (extract text with `pdftotext` if available, else `/Type /Page` count);
`test_storage.py` covers migrate-from-empty, run round-trip, and compare query. Visual check: open
generated PDF, confirm no clipped tables/charts.

**Phase 4 — UI**
Main window, sidebar, tabs, workers, themes, toast, mock mode.
*Gate:* `QT_QPA_PLATFORM=offscreen python -m diskpulse --mock` starts and exits 0;
`--mock` + "Generate PDF" produces a report; switching devices updates all four tabs; cancel
mid-benchmark returns the UI to idle with a clean log. Screenshot review of light and dark themes.

**Phase 5 — polish (only if the earlier gates are green)**
README (Debian/Kali/Ubuntu apt + venv + polkit install + non-root guarantee), `.desktop` file,
packaging notes, one end-to-end real-hardware pass on this NVMe.

---

## 13. Test plan

- **Parsers:** fixtures from real tools, not hand-written guesses; assert units (bytes vs KiB),
  null/missing fields (`tran` absent on USB, `mountpoints: []`), multi-mount sources, `lsblk`
  children nesting.
- **Guardrails:** table-driven refusal matrix; invariant test fakes `findmnt` returning `/`;
  symlink-escape test; cleanup tests with a fake child that ignores SIGTERM (escalate to SIGKILL).
- **Scoring:** one test per rubric row + combination/clamp behaviour.
- **Storage:** schema migration idempotency; concurrent read while job writes (WAL).
- **PDF:** both renderers if WeasyPrint gets installed; fallback always tested.
- **UI smoke:** offscreen, mock only; no interaction tests required by the brief, but a
  `--mock --selftest-ui` path exercises tab switching for regression safety.
- **Not tested in CI:** real SMART data, polkit auth, hotplug — documented as manual steps with
  expected output, because they need hardware/desktop session.

---

## 14. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| pkexec refuses script targets or no polkit agent in session | privileged ops dead | root-owned `#!/bin/sh` wrapper installed to `/usr/libexec/diskpulse/`, policy `exec.path` on it; explicit "no agent" error with `pkexec` diagnostic; read-only features still work |
| USB bridges expose no SMART | blank health tab | detect, show "SMART unavailable over this bridge", keep benchmark + dmesg; try bridge-type allowlist first |
| Filesystem without O_DIRECT support (e.g. exFAT via FUSE, some NTFS setups) | fio fails | fail closed with a clear error; never fall back to `--direct=0`, because buffered results would violate the direct-I/O guarantee |
| `--time_based` small-file reads overstate speed | misleading report | 2–4 GiB default, `--invalidate=1`, "cache-warm" label in table/PDF |
| Root-owned mount dir blocks unprivileged fio | write phase fails | helper mounts then `chown` the `.diskpulse-*` dir to `PKEXEC_UID`; fio always runs as user |
| WeasyPrint absent (true here) / Qt fallback CSS limits | degraded report | intersection-only CSS (tables), PNG charts, renderer named in metadata; `install_deps.sh` offers WeasyPrint path |
| Long sweep on slow USB HDD (20 phases) | users abandon | per-phase progress with ETA, cancel, and a "reduced sweep" toggle (3 block sizes) |
| dmesg restricted | no kernel evidence | `journalctl -k` fallback through helper, else hide section with explanation |

---

## 15. Definition of done

1. GUI runs as uid 1000 with no `sudo`; every privileged action is attributable to a polkit prompt.
2. A full run on this NVMe produces: benchmark table with all six units, SMART score with findings,
   dmesg excerpt, saved SQLite row, PDF with all six required sections, and JSON/CSV exports.
3. Killing the app mid-write leaves no temp files, no mounts, no orphan fio.
4. `pytest -q` green; PDF test green; `--mock` UI smoke green offscreen.
5. README reproduces setup from a clean Kali/Debian/Ubuntu box, including the "do not run as root"
   warning and the optional-dependency matrix.

---

## 16. Hardening, packaging and release plan (2026-12-19)

### 16.1 Issue sweep and fixes
- Static pass: `python -m compileall`, shell syntax checks, grep for TODOs, unsafe paths, env overrides.
- Fix `install_deps.sh` failing on Kali: `policykit-1` has no candidate; install `pkexec` (and keep
  `policykit-1` only where available). Stop copying `__pycache__`/stale helper modules; install only
  clean tracked sources and replace stale files.
- Replace placeholder `vendor_url` in the polkit policy with the GitHub repository URL.
- Verify all helper, polkit, and desktop paths match the `.deb` layout.
- Keep the no-sudo GUI rule, helper-only privilege use, and mock/real guardrails intact.

### 16.2 Debian package
- Build script (`packaging/build_deb.sh`) producing `diskpulse-pro_1.0.0_all.deb` with `dpkg-deb`
  (no `debhelper` dependency on this host).
- Package contents:
  - `/usr/lib/python3/dist-packages/diskpulse/` (app package and templates/themes)
  - `/usr/bin/diskpulse-pro` and `/usr/bin/diskpulse-worker` console wrappers
  - `/usr/libexec/diskpulse/worker` root-owned polkit entrypoint
  - `/usr/share/polkit-1/actions/com.diskpulse.worker.policy`
  - `/usr/share/applications/diskpulse-pro.desktop` and a scalable icon
  - `/usr/share/doc/diskpulse-pro/` docs
- `control` Depends: `python3`, `python3-pyqt6`, `python3-pyqtgraph`, `python3-matplotlib`,
  `python3-jinja2`, `fio`, `smartmontools`, `util-linux`, `usbutils`, `pkexec`, X11/GL cursor libs.
  Recommends: `python3-pyudev`, `nvme-cli`, `weasyprint`.
- `postinst`/`postrm`: desktop database and icon cache updates only.

### 16.3 One-line install
- Publish `.deb` as a GitHub Release asset on `alphingj/DiskPulse`.
- One-line install:
  `curl -fsSL https://github.com/alphingj/DiskPulse/releases/download/v1.0.0/diskpulse-pro_1.0.0_all.deb -o /tmp/diskpulse-pro.deb && sudo apt-get install -y /tmp/diskpulse-pro.deb`
- Add `packaging/install.sh` that resolves the latest release for a stable raw-URL alternative.

### 16.4 Git and verification
- `git init -b main` inside `StorageSpikely` (separate from parent `/home/gj` repo); ignore `dist/`,
  `artifacts/`, build/cache files.
- Commit and push to `https://github.com/alphingj/DiskPulse.git` (`main`).
- Re-run `python3 -m pytest -q`, offscreen UI smoke, headless mock report, and `dpkg-deb --info`/`--contents`.

### 16.5 Manual-only risks (documented, not fabricated)
- Interactive polkit prompt, physical SMART/self-test, USB hot-plug, real-drive benchmark, and
  WeasyPrint rendering on a host where it loads were not tested.

---

## 17. Remaining issue audit and fix plan (2026-12-19)

Audit after release v1.0.0. Findings below are real gaps in the current tree,
not new features. Status: **fixed in v1.0.3** (2026-12-21).

### 17.1 Found issues

| # | Priority | Area | Issue | Evidence |
|---|---|---|---|---|
| 1 | P1 bug | `install_deps.sh` | Helper refresh deletes `/usr/libexec/diskpulse/diskpulse/core` with `find -delete`, then copies `core/*.py` into a directory that no longer exists. Source install fails. | lines 29–35 of `install_deps.sh`; `find -mindepth 1 -delete` removes `core/` |
| 2 | P1 security | `privileged_worker.py` | Dead privileged verb `nvme` (`_nvme`, `NVME_BIN`) is unreachable from `PrivilegedClient` and untested, needlessly widening the root helper surface. `nvme-cli` is not actually used; NVMe health already comes from `smartctl`. | grep: only `dispatch` calls `_nvme`; no client method |
| 3 | P2 UI | `main_window.py` / `device_sidebar.py` | Self-test progress has no log/remaining-minutes table; `SmartReport.self_test_log` is parsed and scored but never displayed. | PLAN §9/§11 promise self-test log + progress |
| 4 | P2 bug | `device_sidebar.py` | Selection restore uses substring `findItems(..., MatchContains | MatchRecursive)`. `/dev/sda` can match `/dev/sda1`, selecting the wrong item. | `set_devices()` vs `select_path()` exact lookup |
| 5 | P2 bug | `preflight.py` / `main.py` | Missing required Python modules (`PyQt6`, `pyqtgraph`, `matplotlib`, `jinja2`) print as `OPTIONAL`; `--preflight` exits 0 even when required binaries/modules are absent. | `preflight_text()` marks every Python module optional; `main()` always returns 0 |
| 6 | P2 bug | `discovery.py` | `_usb3_capable("3.0")` returns `False` because it concatenates digits (`30 < 300`). | direct check: `3.0 False`, `3.00 True` |
| 7 | P3 lint | multiple | Ruff F/E9/B reports 9 issues: unused imports (`threading`, `Path`, `time`, `Badge`, `platform`, test `json`/`time`), unused `resolved_mount`, `zip()` without `strict=`. | `ruff check --select F,E9,B` |
| 8 | P3 dead code | `core/jobs.py` | `JobRunner` is unused; the UI uses `QThread` classes plus `BatchThread` directly. | grep: only `jobs.py` references it |
| 9 | P3 docs drift | PLAN/README | PLAN §5 promises `--debug`, single-instance guard, `report_qt.html.j2`, toast/device_card/preset_panel widgets; PLAN §14 promises `--direct=0` fallback while README promises fail-closed direct I/O; §9/§11 wording names `JobRunner` cancellation. | PLAN §5, §9, §11, §14 vs code/README |
| 10 | P3 tests | tests | No coverage for `--preflight` required/optional logic, USB version parsing, exact sidebar selection, self-test display, installer layout, or built `.deb` contents. | test list |

Manual-only items remain unchanged: interactive polkit prompt, physical SMART/self-tests,
USB hot-plug, real-drive benchmark, and WeasyPrint on a host where it loads.

### 17.2 Fix plan

1. **Installer (`P1`)**: recreate `.../diskpulse/core` after cleaning (or delete only files,
   keep directories), remove the duplicate `discovery.py` copy, keep `-I` root helper launcher.
   Add `sh -n` plus a stubbed-`sudo` temp-root layout test.
2. **Helper surface (`P1`)**: remove `_nvme`, `NVME_BIN`, `nvme` dispatch branch, `nvme-cli`
   from apt/package dependencies/preflight optional list and README wording. Keep NVMe health on
   `smartctl -j -a` (already parses `nvme_smart_health_information_log`). Add test that unknown verb
   `nvme` is rejected and that built `.deb` extracts the worker + policy + module tree intact.
3. **Self-test UI (`P2`)**: add a compact self-test log table (date/type/status/remaining) to the
   SMART tab, filled from `report.self_test_log`; show remaining-percent text beside the progress
   bar; keep cancellation semantics (abort poll, not drive test). Extend offscreen smoke to assert
   table populated in mock mode.
4. **Sidebar selection (`P2`)**: replace substring restore with exact `select_path()` lookup by
   `device.path`; add regression test with `/dev/sda` + `/dev/sda1`.
5. **Preflight (`P2`)**: split required Python modules (`PyQt6`, `pyqtgraph`, `matplotlib`,
   `jinja2`) from optional (`pyudev`, `weasyprint`); return nonzero from `--preflight` when any
   required binary or module is missing, while still printing the full table. Add test.
6. **USB version (`P2`)**: parse USB version as major.minor or BCD hex; treat `3.0`, `3.20`,
   `0300`, `0x0300` as USB 3.x. Add parameterized test.
7. **Static cleanup (`P3`)**: remove unused imports/`resolved_mount`; use `strict=True` ZIP pairing;
   make `ruff check --select F,E9,B src tests` clean.
8. **Dead code/docs (`P3`)**: delete unused `jobs.py`; reconcile PLAN §5/§9/§11/§14 and README with
   the implemented fail-closed direct-I/O behavior and actual widget/module names. Record deferred
   items explicitly (single-instance guard, `--debug`, toast) as future, not shipped.
9. **Verification**: run `python3 -m pytest -q`, `ruff check --select F,E9,B src tests`, offscreen
   `--mock --selftest-ui`, headless mock report, `packaging/build_deb.sh`, `dpkg-deb --contents`,
   and extract/import smoke. Bump version to **1.0.1**, commit/push, publish replacement release
   asset so the one-line install gets the fixes (v1.0.0 remains historical).

### 17.3 Completion notes (v1.0.1)

- All ten findings above are fixed and covered by tests.
- Polkit failures now preserve the desktop session environment (`DISPLAY`, `WAYLAND_DISPLAY`,
  `XAUTHORITY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, session type/desktop) when invoking
  `pkexec`, validate the helper path before launch, and report distinct messages for dismissed
  authentication, missing agent, unauthorized action and missing helper. Preflight also checks the
  installed helper and polkit policy. The policy allows `auth_admin_keep` for any/inactive/active
  sessions so inactive or remote sessions can still authenticate, and SMART no longer retries all
  bridge types after a polkit authorization failure. Privileged calls are serialized so concurrent
  prompts cannot collide with `No session for cookie`; root mode runs the helper directly and drops
  `fio` to `SUDO_UID` when available. Loop/ram devices are hidden, internal SATA/SAS/NVMe disks are
  scanned with `auto`/`sat`/`ata`/`scsi`/`nvme` fallbacks, and helper-managed write tests are allowed
  on mounted data partitions even when the mountpoint is not user-writable.
- `--verbose` / `-v` streams startup arguments, discovery, pkexec requests/responses, subprocess
  output, SMART reads, benchmark phases, worker lifecycle, history writes and report paths to the
  terminal.
- The PyQt6 frontend was rebuilt with a branded header, card-based overview, metric tiles,
  redesigned sidebar with selection summary, scrollable workspace tabs, restyled charts, tables,
  gauge and dark/light themes.
- Deferred items remain explicitly out of scope: single-instance guard, `--debug`, separate toast
  widget, and `report_qt.html.j2`.

---

## 18. Feature roadmap (2026-12-21)

Scope: 49 features from the user's list. **Deferred for later: 49 (plugin API/community database).**
Feature 8 (alerting infrastructure) is planned as a later big project inside Phase 2. Keep all
existing guardrails: no root GUI by default, closed-verb polkit helper, fail-closed direct I/O, no
raw-device writes, `findmnt` verification, system-partition blocking, guaranteed cleanup,
non-blocking UI, and commit/push after every file change.

### 18.1 Shared architecture additions

- `core/trends.py`: per-serial SMART history queries, attribute deltas, rates, failure prediction.
- `core/risk.py`: vendor-aware decoding, failure-rate weights, plain-language verdict, completeness
  warning, cable/link diagnostics, firmware warning list.
- `core/monitor.py`: daily scan service, tray/notification integration, alert transports.
- `core/scan.py`: full-surface read scan, latency heat map, bad-block export, counterfeit-capacity
  check, SLC/throttle profile, filesystem checks.
- `core/benchmark_ext.py`: QD scaling, mixed-ratio sweep, steady-state, thermal stress, workload
  profiles, repeat/average, pause/resume/schedule, optional parallel runs.
- `core/safety.py`: backup check, retire checklist, secure erase/sanitize, ddrescue handoff,
  checksum verification.
- `core/hardware.py`: RAID passthrough (`-d megaraid,N`), NVMe health fields, USB-bridge fallback
  detection, platform capability probes.
- `core/cli.py`: `scan --json --all`, exit codes `0/1/2`, Prometheus metrics.
- `storage.py` migrations: SMART history by serial, temperature samples, scan results, alerts,
  baselines, firmware warnings, settings.
- UI: fleet dashboard, history graphs, glossary tooltips, full log viewer, beginner/expert modes,
  first-run wizard, localization, report templates/branding.
- Tests: unit + fixtures + offscreen smoke + CLI exit codes + migration tests for every feature.

### 18.2 Phase 1: core health, CLI and quick wins (1, 2, 3, 4, 5, 7, 20, 21, 22, 23, 24, 27, 30, 46)

- **1 Trend-aware health scoring**: compare each attribute with previous saved run for same serial;
  show `+0 since last scan` / `+66 in 9 days`.
- **2 Failure-rate-based risk rating**: weight attributes 5, 187, 188, 197, 198 using published
  fleet-failure data (e.g. Backblaze); use "elevated risk"/"monitor" instead of bare CRITICAL.
- **3 Plain-language verdict box**: one sentence at top of report/UI, e.g. "Usable for non-critical
  data; back up now; recheck in 14 days." Include short reason and next action.
- **4 Vendor-aware attribute decoding**: per-vendor tables for Seagate, WD, Toshiba, Samsung raw
  values.
- **5 SMART self-test control**: short, long, conveyance tests from GUI; progress + result log.
- **7 Health history graph**: reallocated sectors, temperature, power-on hours over time per disk.
- **20 CLI and scripting mode**: `diskpulse-pro scan --json --all`; exit codes 0 healthy, 1 warning,
  2 critical; Prometheus metrics export.
- **21 SMART attribute glossary tooltips**: hover text for every attribute: meaning, why it matters,
  bad-value example.
- **22 Full SMART log viewer**: ATA error log, self-test log, selective test log, NVMe error info
  log; timestamps decoded against power-on hours.
- **23 Pre-fail vs old-age classification**: separate attribute types in UI so Power_On_Hours does
  not look as alarming as growing pending sectors.
- **24 SCT temperature history**: read drive SCT temperature log for days of readings.
- **27 SMART data completeness warning**: detect USB bridge/RAID-hidden attributes and warn that a
  clean report is not proof of health.
- **30 Cable and connection diagnostics**: interpret UDMA CRC, SATA link-speed downgrade, USB link
  renegotiation; say cable/port/drive likely fault.
- **46 Beginner and expert modes**: beginner shows green/yellow/red verdict + advice; expert shows
  raw values, fio parameters, logs.

### 18.3 Phase 2: monitoring, reporting, hardware and differentiators (6, 8, 9, 10, 11, 12, 16, 17, 18, 19, 25, 26, 28, 29, 40, 42, 45, 47, 48, 50)

- **6 Background monitor with tray icon**: systemd user timer/service daily SMART scan + desktop
  notification on change.
- **8 Alerts by email, webhook or Telegram**: later big project; headless/NAS use.
- **9 Temperature analytics**: flag time above safe limits; airflow recommendation.
- **10 Failure prediction**: simple trend fit; "reallocated sectors pass threshold in about N weeks".
- **11 Full-surface read scan**: non-destructive read of every sector with latency heat map; bad
  areas show slow/failed regions.
- **12 Latency spike and consistency analysis**: p99.9 tail latency + stall detector.
- **16 Fleet dashboard**: all drives health, age, last scan, trend arrow.
- **17 Baseline comparison against same model**: compare speeds with typical results for model;
  "normal" or "40% below normal".
- **18 Shareable report options**: HTML export, redacted version (hide serials/mount paths),
  printable one-page summary.
- **19 Wider hardware support**: RAID passthrough (`-d megaraid,N`), NVMe fields (percentage used,
  spare capacity, media errors), USB-bridge fallback detection. Linux first; Windows/macOS as a
  separate milestone after Linux support is stable.
- **25 SSD wear and endurance estimator**: Total LBAs Written + percentage used -> remaining life
  and estimated end date at current write rate.
- **26 Helium and vibration attributes**: decode enterprise HDD helium/shock/vibration attributes.
- **28 Drive firmware check**: compare firmware with known-bad list; warn.
- **29 Power-loss and unsafe shutdown tracking**: count unsafe shutdowns/power-cycle spikes over
  time; point at PSU/cable.
- **40 Safe-to-retire checklist**: guided copy off, checksum verify, optional secure erase.
- **42 Clone and imaging helper**: hand off to `ddrescue` with sensible defaults and progress view.
- **45 First-run guided wizard**: select drive, understand risks, safe scan, read result.
- **47 Localization**: translate UI and PDF report.
- **48 Report templates and branding**: company logo, customer name, notes, section selection.
- **50 Automated testing and release pipeline**: CI on Debian/Ubuntu/Kali, hardware matrix,
  Flatpak/AppImage, signed releases, update checker.

### 18.4 Phase 3: benchmarking and data safety (13, 14, 15, 31-39, 41, 43, 44)

- **13 Counterfeit-capacity check**: write/verify pattern across whole flash/SD space.
- **14 SLC cache and throttling profile**: sustained sequential write on SSD; plot throughput falloff.
- **15 Filesystem check integration**: read-only `e2fsck -n` or `btrfs scrub` result in report.
- **31 Queue-depth scaling curve**: QD1-QD64 throughput/latency plot.
- **32 Mixed-ratio sweep**: 100/0, 70/30, 50/50, 0/100 read/write mixes.
- **33 Steady-state SSD test**: precondition then sustained performance (SNIA-style).
- **34 Thermal stress test**: long load + temperature logging; throttling start/recovery.
- **35 Real-workload profiles**: database, video editing, torrent, boot/load, backup presets.
- **36 Multi-drive parallel benchmark**: optional simultaneous runs for shared-bus/controller
  bottlenecks.
- **37 Repeat-and-average runs**: N repeats with mean, standard deviation, outliers.
- **38 Pause, resume and schedule**: pause/resume long tests; off-hours scheduling.
- **39 One-click pre-test backup check**: warn if target partition has lots of data and no recent
  backup detected.
- **41 Secure erase and sanitize**: ATA Secure Erase, NVMe format, `blkdiscard` with strong
  confirmation and media-safety guidance.
- **43 Checksum verify tool**: hash folder before/after copy to catch silent corruption.
- **44 Bad-block map export**: export sector regions from surface scans.

### 18.5 Delivery gates

1. Phase 1 first: SMART intelligence, CLI and quick wins; add storage migrations and trend tests
   before UI graphs. Each feature gets tests, docs, UI/CLI check, commit/push per file.
2. Phase 2 next: read-only scans first; destructive tools behind explicit confirmation. Feature 8
   alerting last within the phase. Feature 19 Linux support first, then Windows/macOS milestone.
3. Phase 3 last: destructive operations require typed confirmation and fail-closed target
   validation.
4. Deferred: **49** (plugin API/community database). Revisit only after Phase 3 and explicit
   approval.

### 18.6 Implementation status (2026-12-21)

- **Phase 1:** trend deltas, failure-rate risk, plain verdict, vendor decoding, conveyance
  self-test, health history graph, CLI `scan --json --all` with exit codes/Prometheus, glossary
  tooltips, full log tables, pre-fail/old-age classes, SCT temperature history.
- **Phase 2:** monitor `--once` + systemd units, alert transports, temperature analytics, failure
  prediction, read-scan CLI, latency/bad-block map, fleet dashboard, baseline comparison, HTML and
  one-page report artifacts, wider hardware helpers, SSD wear, helium/vibration decoding, firmware
  check, unsafe shutdown tracking, cable diagnostics, retire/ddrescue helpers, beginner/expert
  mode, CI workflow.
- **Phase 3:** extended benchmark presets (QD scaling, mixed ratio, steady-state, thermal stress,
  workload profiles), repeat/pause/schedule/parallel helpers, counterfeit/SLC/filesystem helpers,
  backup check, secure erase command builder, checksum verification, bad-block export.
- **Still partial:** tray icon, alert configuration UI, RAID passthrough integration, selective
  SMART log UI, first-run wizard, localization, Flatpak/AppImage/signing/update checker.

---

## 19. Brand logo rollout (2026-12-21)

Source asset: `/home/gj/Downloads/Gemini_Generated_Image_a6605aa6b2cd28d4-Photoroom (1).png`
(2048x2048 RGBA, transparent background). Use it as the default DiskPulse Pro logo in the app,
package, README and GitHub.

### 19.1 Asset preparation

- Trim transparent padding, keep a square canvas with a small safe margin, and export optimized
  PNGs: 1024, 512, 256, 128, 64, 48, 32 and 16 px.
- Store the optimized 1024 px master at `assets/branding/diskpulse-logo.png`; do not commit the
  3.2 MB raw source.
- Generate a 1280x640 GitHub social preview at `assets/branding/diskpulse-social-preview.png`
  with the logo on the dark `#0b1117` background and the text "DiskPulse Pro".
- Keep the pixel-art edges crisp: use nearest-neighbor or high-quality downscale per size, no
  blur, no extra glow.

### 19.2 App and package changes

- Replace `src/diskpulse/ui/icon.svg` with `src/diskpulse/ui/icon.png` (512 px) and update
  `src/diskpulse/main.py` to load `icon.png` first, then `icon.svg` fallback.
- Update `pyproject.toml` package data to include `ui/icon.png`.
- Update `packaging/build_deb.sh` to install PNG sizes under
  `/usr/share/icons/hicolor/<size>x<size>/apps/diskpulse-pro.png` and remove the old scalable SVG
  install.
- Keep `packaging/diskpulse-pro.desktop` `Icon=diskpulse-pro`; verify the desktop entry resolves
  the new icon after `gtk-update-icon-cache`.
- Update `README.md` header with the new logo and alt text "DiskPulse Pro logo".
- Update `PLAN.md` §5 package layout and any icon references.

### 19.3 GitHub branding

- Upload the 1024 px logo as the repository avatar in GitHub Settings, General, Repository avatar.
- Upload the 1280x640 social preview in GitHub Settings, General, Social preview.
- Confirm the README header renders the new logo on the GitHub repo page.
- Add the logo to the next release notes and keep the release asset list unchanged.
- If an organization avatar is used, update it separately in the organization settings.

### 19.4 Verification

- `python3 -m pytest -q`, `ruff check --select F,E9,B src tests`, offscreen `--mock --selftest-ui`.
- Build `.deb`, inspect `dpkg-deb --contents` for all icon sizes, extract and confirm
  `diskpulse-pro` desktop icon resolves.
- Check the app window icon in dark and light themes, and the README logo on GitHub.
- Commit/push each file change separately.
