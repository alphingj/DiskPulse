"""DiskPulse Pro command-line and QApplication bootstrap."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from .core.log import set_verbose, vlog
from .core.preflight import preflight_report


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="diskpulse-pro", description="Linux storage benchmarks, SMART diagnostics and PDF reports")
    result.add_argument("--mock", action="store_true", help="Use synthetic devices and fio data; never touch real disks")
    result.add_argument("--preflight", action="store_true", help="Check required binaries and Python modules, then exit")
    result.add_argument("--headless-report", action="store_true", help="Generate a mock PDF/JSON/CSV report without opening the GUI")
    result.add_argument("--selftest-ui", action="store_true", help="Run the offscreen-friendly mock UI smoke journey, then exit")
    result.add_argument("--output-dir", type=Path, help="Report output directory (headless mode)")
    result.add_argument("--theme", choices=("dark", "light"), default="dark")
    result.add_argument("--verbose", "-v", action="store_true", help="Print detailed diagnostics and subprocess output to the terminal")
    result.add_argument("--version", action="version", version="DiskPulse Pro 1.0.3")
    return result


def headless_report(output_dir: Path | None) -> int:
    from .core.mock import mock_devices, mock_results, mock_smart
    from .core.models import RunRecord
    from .core.pdf_report import ReportGenerator
    run = RunRecord.create(mock_devices()[1], mock_smart(), mock_results() + mock_results("Auto Multi-Block Sweep"))
    run.dmesg = ["2026-11-29T10:00:00 usb 2-2: reset high-speed USB device"]
    artifacts = ReportGenerator(output_dir).generate(run)
    print(json.dumps(artifacts, indent=2))
    return 0


def monitor_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="diskpulse-pro monitor")
    parser.add_argument("--once", action="store_true", help="Run one SMART scan and exit")
    parser.add_argument("--print-systemd", action="store_true", help="Print systemd user service and timer units")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)
    set_verbose(args.verbose)
    if args.print_systemd:
        from .core.monitor import systemd_unit_files
        units = systemd_unit_files()
        print(units["service"])
        print(units["timer"])
        return 0
    if not args.once:
        parser.error("only --once or --print-systemd is supported")
    from .core.client import PrivilegedClient
    from .core.discovery import DiscoveryService
    from .core.monitor import run_once
    from .core.smart import SmartService
    from .core.storage import HistoryStore
    client = PrivilegedClient()
    result = run_once(DiscoveryService(), SmartService(client), HistoryStore())
    print(json.dumps(result, indent=2))
    return 1 if any(item.get("error") for item in result.get("results", [])) else 0


def read_scan_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="diskpulse-pro read-scan")
    parser.add_argument("device", help="Device or file to read")
    parser.add_argument("--chunk-bytes", type=int, default=4 * 1024 * 1024)
    parser.add_argument("--max-bytes", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", default=None)
    args = parser.parse_args(argv)
    from .core.scan import bad_block_map, read_scan
    result = read_scan(args.device, chunk_bytes=args.chunk_bytes, max_bytes=args.max_bytes)
    result["bad_blocks"] = bad_block_map(result)
    if args.json:
        output = json.dumps(result, indent=2)
    else:
        output = (
            f"{result['device_path']}: read {result['bytes_read']} bytes in {result['chunks']} chunks; "
            f"p99={result['p99_ms']} ms p99.9={result['p999_ms']} ms; "
            f"slow={len(result['slow_regions'])} failed={len(result['failed_regions'])}"
        )
    if args.output:
        Path(args.output).write_text(output, encoding="utf-8")
    else:
        print(output)
    return 2 if result["failed_regions"] else 0


def scan_command(argv: list[str]) -> int:
    from .core.cli import (
        exit_code_for_reports, format_json, parse_scan_args, prometheus_metrics, scan_all,
    )
    args = parse_scan_args(argv)
    set_verbose(args["verbose"])
    if not args["all"] and not args["devices"]:
        print("Specify --all or one or more device paths", file=sys.stderr)
        return 2
    from .core.client import PrivilegedClient
    from .core.discovery import DiscoveryService
    from .core.smart import SmartService
    from .core.storage import HistoryStore
    devices = DiscoveryService().snapshot()
    if not args["all"]:
        wanted = set(args["devices"])
        devices = [
            device for device in devices
            if device.path in wanted or any(child.path in wanted for child in device.children)
        ]
    reports = scan_all(devices, SmartService(PrivilegedClient()), HistoryStore())
    if args["prometheus"]:
        output = prometheus_metrics(reports)
    elif args["json"]:
        output = format_json(reports)
    else:
        lines = []
        for report in reports:
            lines.append(
                f"{report.get('device_path', '')} {report.get('severity', 'INFO')} "
                f"score={report.get('score')} {report.get('error', '')}".rstrip()
            )
        output = "\n".join(lines)
    if args["output"]:
        Path(args["output"]).write_text(output, encoding="utf-8")
    else:
        print(output)
    return exit_code_for_reports(reports)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "monitor":
        return monitor_command(raw[1:])
    if raw and raw[0] == "scan":
        return scan_command(raw[1:])
    if raw and raw[0] == "read-scan":
        return read_scan_command(raw[1:])
    args = parser().parse_args(raw)
    set_verbose(args.verbose)
    vlog(f"starting DiskPulse Pro args={vars(args)}")
    if args.preflight:
        text, missing = preflight_report()
        print(text)
        vlog(f"preflight missing={missing}")
        return 1 if missing else 0
    if args.headless_report:
        vlog("running headless mock report")
        return headless_report(args.output_dir)
    if os.geteuid() == 0:
        vlog("running as root; privileged helper will run directly", prefix="diskpulse")
        print("DiskPulse Pro is running as root. The helper will run directly; fio still drops to SUDO_UID when available.", file=sys.stderr)
    if args.selftest_ui and os.environ.get("QT_QPA_PLATFORM") is None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtWidgets import QApplication
    from .ui.main_window import MainWindow
    from .ui.themes.theme import apply_theme
    application = QApplication(sys.argv[:1])
    application.setApplicationName("DiskPulse Pro")
    application.setOrganizationName("DiskPulse")
    application.setStyle("Fusion")
    from PyQt6.QtGui import QIcon
    icon = QIcon.fromTheme("diskpulse-pro")
    icon_file = Path(__file__).resolve().parent / "ui" / "icon.svg"
    if icon.isNull() and icon_file.exists():
        icon = QIcon(str(icon_file))
    if not icon.isNull():
        application.setWindowIcon(icon)
    apply_theme(application, args.theme == "dark")
    if args.selftest_ui:
        with tempfile.TemporaryDirectory(prefix="diskpulse-ui-smoke-") as tempdir:
            from .core.storage import HistoryStore
            from .core.pdf_report import ReportGenerator
            window = MainWindow(mock=True, smoke_test=True,
                                store=HistoryStore(Path(tempdir) / "history.db"),
                                report_generator=ReportGenerator(Path(tempdir) / "reports"))
            window.dark = args.theme == "dark"
            window.show()
            code = application.exec()
            vlog(f"UI smoke finished code={code} failed={window.smoke_failed}")
            return 1 if window.smoke_failed else code
    window = MainWindow(mock=args.mock)
    window.dark = args.theme == "dark"
    window.show()
    vlog("GUI window shown")
    code = application.exec()
    vlog(f"GUI exited code={code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
