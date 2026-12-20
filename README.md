# DiskPulse Pro

DiskPulse Pro is a native PyQt6 Linux desktop application for block-device discovery, file-based `fio` direct-I/O benchmarks, SMART/NVMe diagnostics, SQLite history comparisons, and multi-page PDF reports.

> **Recommended: run the GUI as your desktop user.** Polkit starts a closed-verb helper only for SMART, kernel logs, temporary mounts, and `fio`; the helper drops back to your user before executing `fio`. Running as root is also supported: the helper runs directly and `fio` drops to `SUDO_UID` when available.

## Quick start: safe preview

The mock path uses synthetic devices and replays `fio`-shaped results. It does not open block devices, mount filesystems, invoke `pkexec`, or run benchmark workloads.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/diskpulse-pro --mock
```

Generate the same executive report without opening a window:

```bash
.venv/bin/diskpulse-pro --mock --headless-report --output-dir artifacts
```

The command prints the PDF, JSON, benchmark CSV, SMART CSV, chart paths, and renderer used.

Add `--verbose` (or `-v`) to any command to stream detailed diagnostics to the terminal: startup arguments, discovery results, pkexec requests and responses, subprocess output, SMART reads, benchmark phases, worker lifecycle and report paths.

## Install on Debian, Kali, or Ubuntu

### One-line install from the release package

```bash
curl -fsSL https://github.com/alphingj/DiskPulse/releases/download/v1.0.3/diskpulse-pro_1.0.3_all.deb -o /tmp/diskpulse-pro.deb && sudo apt-get install -y /tmp/diskpulse-pro.deb
```

Equivalent self-updating installer (resolves the latest GitHub release):

```bash
curl -fsSL https://raw.githubusercontent.com/alphingj/DiskPulse/main/packaging/install.sh | sudo bash
```

The package installs the app under `/usr/lib/python3/dist-packages/diskpulse`, the
`diskpulse-pro` launcher and desktop entry, the root-owned `/usr/libexec/diskpulse/worker`,
and the polkit policy. Launch it as your desktop user from the app menu or with `diskpulse-pro`;
never with `sudo`.

### Install from source

Run the dependency installer as your normal desktop user. It uses `sudo` only for `apt` and for installing the root-owned helper and polkit policy.

```bash
chmod +x install_deps.sh
./install_deps.sh
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e '.[pdf,dev]'
.venv/bin/diskpulse-pro --preflight
```

To build the `.deb` yourself (requires `dpkg-deb`, no `debhelper` needed):

```bash
./packaging/build_deb.sh
```

The installer provides:

- `fio`, `smartmontools`, `util-linux`, `usbutils`, and polkit (`pkexec`, or
  `policykit-1` on older releases);
- Qt runtime libraries and WeasyPrint's Pango/Cairo system libraries;
- `/usr/libexec/diskpulse/worker`, its Python modules, and `com.diskpulse.worker.policy`.

Re-run `install_deps.sh` or upgrade the package after updating the application so the root-owned helper matches the GUI. WeasyPrint is optional at runtime: if its Python package or system libraries cannot load, reports fall back to Qt's PDF renderer and identify the fallback in the report metadata.

## Start a real diagnostic

```bash
.venv/bin/diskpulse-pro
```

1. Select any physical disk or an individual partition in the sidebar.
2. Review the negotiated USB link, partition policy, SMART score, attributes, error log, and filtered kernel evidence.
3. Choose a benchmark preset and run it on an eligible data partition.
4. Generate the PDF report or queue several disks for sequential benchmarks with separate reports.
5. Open **History and Compare** to diff matching workloads and SMART scores from two saved runs.

Polkit may prompt for authentication. Dismissing the prompt leaves read-only discovery available and reports the privileged-operation error in the UI. If authentication fails, run `diskpulse-pro --preflight` and `diskpulse-pro --verbose` to see the exact pkexec error.

### Benchmark presets

| Preset | Workloads |
|---|---|
| Quick Standard | 1 MiB sequential write/read at QD8 and 4 KiB random write/read at QD16 |
| Fixed Size | Configurable 256–8192 MiB file and block size |
| Custom Duration | Configurable seconds per phase |
| Auto Multi-Block Sweep | Sequential and random write/read at 4K, 64K, 256K, 1024K, and 4096K |
| Real-World Mixed | 70% read / 30% write random mixed I/O with latency percentiles |

The requested `libio` engine name does not exist in `fio`. DiskPulse selects `io_uring`, then `libaio`, then `posixaio`, and records the engine in every result. Every workload uses `--direct=1`, `--group_reporting`, JSON final output, and one-second binary bandwidth/IOPS/latency logs for live charts.

## Data-loss protections

DiskPulse deliberately fails closed:

- Raw block-device paths are rejected as `fio` targets. The helper creates a uniquely named directory and regular benchmark file on a mounted partition.
- `findmnt -n -o SOURCE --target <mountpoint>` must resolve to the exact selected partition. A root, missing, or mismatched source aborts the job.
- Whole disks, `/`, `/boot`, `/boot/efi`, swap, and partitions whose discovered role is not `data` cannot run write tests.
- Free space must be at least twice the configured test-file size plus a 256 MiB reserve.
- The helper repeats discovery and mount validation as root instead of trusting GUI-supplied roles.
- `fio` runs in its own process group as the invoking user. Cancellation, `SIGINT`, `SIGTERM`, `SIGHUP`, and `finally` cleanup stop the group and remove temporary files.
- Temporary mounts are claim-tracked and unmounted only by the matching claim. Application workers release their claims in `finally` contexts.
- Only one benchmark runs at a time; batch mode is strictly sequential.

Write benchmarks still create and fill a large file on the selected filesystem. Keep backups and expect performance and wear impacts, especially on flash devices.

## Reports and history

Reports contain an executive verdict, hardware/bus telemetry, all six performance unit columns, three charts, SMART findings and attributes, device/kernel errors, and finding-specific recommendations.

Default locations:

| Data | Location |
|---|---|
| SQLite history | `~/.local/share/diskpulse/history.db` |
| PDF, JSON, CSV, and chart directories | `~/.local/share/diskpulse/reports/<run-id>/` |

Set `XDG_DATA_HOME` to relocate both. Report JSON preserves the complete run payload; benchmark CSV contains one row per phase, and SMART CSV contains one row per attribute.

## Command reference

```bash
# Dependency inventory
.venv/bin/diskpulse-pro --preflight

# Native UI with synthetic devices
.venv/bin/diskpulse-pro --mock

# Native UI with verbose terminal diagnostics
.venv/bin/diskpulse-pro --verbose

# Hardware-free PDF/JSON/CSV generation
.venv/bin/diskpulse-pro --mock --headless-report --output-dir artifacts

# Headless SMART scan: JSON, Prometheus metrics, exit codes 0/1/2
.venv/bin/diskpulse-pro scan --json --all
.venv/bin/diskpulse-pro scan --prometheus --all

# Daily monitor once, or print systemd user service/timer units
.venv/bin/diskpulse-pro monitor --once
.venv/bin/diskpulse-pro monitor --print-systemd

# Non-destructive read scan with latency and bad-block map
.venv/bin/diskpulse-pro read-scan /dev/sdX --json

# Offscreen UI journey: tabs, device switching, cancellation, benchmark, PDF, themes
QT_QPA_PLATFORM=offscreen .venv/bin/diskpulse-pro --mock --selftest-ui

# Tests
.venv/bin/python -m pytest -q
```

For a source-tree run without installation:

```bash
PYTHONPATH=src python3 -m diskpulse --mock
```

## Troubleshooting

| Symptom | What to do |
|---|---|
| Polkit authentication fails | Run `diskpulse-pro --preflight` and `diskpulse-pro --verbose`. If launched from a terminal, `pkexec` may prompt in that terminal; enter your password there. If launched from the desktop, confirm a polkit agent is running (for example `polkit-gnome` or `lxpolkit`). DiskPulse serializes privileged calls so only one prompt runs at a time. Reinstall the `.deb` or re-run `install_deps.sh` if the helper or policy is missing. |
| SMART is unavailable over USB | The helper tries native auto detection and a closed list of SAT/USB/NVMe bridge types. Some enclosures simply do not pass SMART through. |
| Internal HDD/SSD not shown or SMART fails | Loop and ram devices are hidden; internal SATA/SAS/NVMe disks are listed. SMART tries `auto`, `sat`, `ata`, `scsi`, `nvme` and bridge types. Check polkit authentication with `--verbose`. |
| USB speed is `480M` on a USB 3.x device | Move the device to a USB 3.x port and replace questionable cables or hubs. A 480M link is USB 2.0 and bottlenecks the drive. |
| `fio` rejects direct I/O | Use a filesystem with `O_DIRECT` support. DiskPulse does not silently substitute buffered benchmarks. |
| WeasyPrint cannot load | Install the Pango/Cairo packages through `install_deps.sh`, or use the automatic Qt PDF fallback. |
| Kernel logs are restricted | The helper tries `dmesg`, then `journalctl -k`; other discovery, benchmark, and SMART sections remain usable. |

## Project layout

```text
src/diskpulse/
├── core/                 # Headless discovery, helper/client, fio, SMART, SQLite, charts, PDF
├── templates/            # Print-ready Jinja2 report
├── ui/                   # QMainWindow, QThreads, widgets, dark/light QSS
├── main.py               # CLI and QApplication bootstrap
└── __main__.py
polkit/                   # Closed-path polkit action
packaging/                # Debian package builder, desktop entry, installer, wrappers
tests/                    # Parser, safety, storage, PDF, and offscreen UI tests
```

## Verification scope

The automated suite uses realistic `lsblk`, `smartctl`, and `fio` fixtures, safety-failure matrices, cleanup with a real child process, SQLite round-trips, both PDF renderer paths, and an offscreen Qt smoke journey. The mock suite does not prove compatibility with a particular USB bridge, filesystem, desktop polkit agent, or physical drive. Perform the first real test on a backed-up, non-system data partition.
