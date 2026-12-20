"""Executive PDF, JSON and CSV export with WeasyPrint and Qt fallback."""
from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .charts import generate_charts
from .log import vlog
from .models import RunRecord
from .report_options import ReportOptions, export_html, one_page_summary
from .risk import plain_verdict


class ReportGenerationError(RuntimeError):
    pass


_QT_APP = None


def _default_report_root() -> Path:
    root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return root / "diskpulse" / "reports"


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-")[:60] or "device"


def _file_uri(path: str) -> str:
    return "file://" + quote(str(Path(path).resolve()))


def _verdict(run: RunRecord) -> list[str]:
    bullets = []
    if run.smart:
        verdict = plain_verdict(run.smart)
        bullets.append(f"{verdict['sentence']} {verdict['reason']}")
        if run.smart.findings:
            for finding in run.smart.findings[:2]:
                bullets.append(f"{finding.title}: {finding.detail}")
        else:
            bullets.append("SMART reports no media, temperature or interface anomalies; the health score is 100/100.")
    else:
        bullets.append("This run contains benchmark data only; no SMART health verdict is available.")
    if run.benchmarks:
        fastest = max(run.benchmarks, key=lambda item: item.mb_s)
        bullets.append(f"Peak measured throughput was {fastest.mb_s:.1f} MB/s during {fastest.phase.name.replace('_', ' ')} using direct I/O.")
    else:
        bullets.append("No throughput phases were completed, so performance cannot be compared yet.")
    if run.dmesg:
        bullets.append(f"Kernel diagnostics contain {len(run.dmesg)} relevant USB, reset or I/O lines for administrator review.")
    elif len(bullets) < 3:
        bullets.append("No relevant kernel USB resets, disconnects or I/O errors were found in the captured log window.")
    return bullets[:3]


def _hardware_rows(run: RunRecord) -> list[tuple[str, Any]]:
    device, smart = run.device, run.smart
    assert device is not None
    usb = device.usb
    rows: list[tuple[str, Any]] = [
        ("Capacity", f"{device.size / 1_000_000_000_000:.2f} TB ({device.size:,} bytes)"),
        ("Bus / interface", (device.tran or "Unknown").upper()),
        ("USB link & driver", f"{usb.speed_label} · {usb.driver or 'unknown'}" if usb else "Not USB"),
        ("USB topology", usb.topology or usb.port_path if usb else "Not USB"),
        ("Filesystem / UUID", f"{device.fstype or 'Whole disk'} / {device.uuid or 'N/A'}"),
        ("Partitions", "; ".join(f"{item.path}: {item.fstype or 'unformatted'} {item.uuid or ''}".strip()
                                   for item in device.children) or "No partitions returned"),
    ]
    if smart:
        rows.extend([
            ("Sector size (logical / physical)", f"{smart.logical_sector_size or '?'} / {smart.physical_sector_size or '?'} bytes"),
            ("RPM / zoned-SMR", f"{smart.rpm or 'SSD / unknown'} · {smart.smr}"),
            ("Power-on hours / cycles", f"{smart.power_on_hours:,} h / {smart.power_cycles:,}"),
            ("Temperature (current / min / max)", f"{smart.temperature or '?'} / {smart.temperature_min or '?'} / {smart.temperature_max or '?'} °C"),
            ("Firmware / WWN", f"{smart.firmware or device.firmware or '?'} / {smart.wwn or 'N/A'}"),
        ])
    return rows


class ReportGenerator:
    def __init__(self, output_root: str | Path | None = None):
        self.output_root = Path(output_root) if output_root else _default_report_root()
        template_dir = Path(__file__).parents[1] / "templates"
        self.jinja = Environment(loader=FileSystemLoader(template_dir), autoescape=select_autoescape(["html", "xml"]))

    def _weasyprint_pdf(self, html: str, output: Path, base_url: str) -> None:
        from weasyprint import HTML
        HTML(string=html, base_url=base_url).write_pdf(output)

    def _qt_pdf(self, html: str, output: Path) -> None:
        global _QT_APP
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QMarginsF, QSizeF
        from PyQt6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            # Keep one application alive for all headless reports. Destroying it
            # between pages can delete unrelated QThread workers in batch mode.
            _QT_APP = QApplication([])
            app = _QT_APP
        writer = QPdfWriter(str(output))
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setPageMargins(QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter)
        # QTextDocument's rich-text layout assumes a 96-DPI logical canvas.
        # A 300-DPI writer canvas shrinks CSS text and tables to unreadable sizes.
        writer.setResolution(96)
        writer.setTitle("DiskPulse Pro Storage Diagnostic Report")
        document = QTextDocument()
        document.setPageSize(QSizeF(writer.width(), writer.height()))
        document.setHtml(html)
        document.print(writer)

    def generate(self, run: RunRecord, options: ReportOptions | None = None) -> dict[str, Any]:
        if run.device is None:
            raise ValueError("A report requires device information")
        directory = self.output_root / run.id
        directory.mkdir(parents=True, exist_ok=True)
        charts = generate_charts(run.benchmarks, directory)
        chart_context = {key: _file_uri(value) for key, value in charts.items()}
        # Simple aliases make the template independent of local path handling.
        chart_paths = type("ChartPaths", (), {f"{key}_uri": value for key, value in chart_context.items()})()
        stamp = re.sub(r"[^0-9]", "", run.finished_at)[:14]
        base = f"diskpulse_{_slug(run.device.model)}_{_slug(run.device.serial)}_{stamp}"
        pdf_path = directory / f"{base}.pdf"
        json_path = directory / f"{base}.json"
        csv_path = directory / f"{base}.csv"
        smart_csv_path = directory / f"{base}_smart.csv"
        benchmark_rows = []
        for result in run.benchmarks:
            benchmark_rows.append({
                "name": result.phase.name.replace("_", " ").title(), "bs": result.phase.bs,
                "rw": result.phase.rw, "mb_s": result.mb_s, "mib_s": result.mib_s,
                "mbit_s": result.mbit_s, "iops": result.iops,
                "avg_latency_ms": result.avg_latency_ms, "p99_latency_ms": result.p99_latency_ms,
            })
        smart = run.smart.to_dict() if run.smart else None
        badge_class = "healthy" if smart and smart["badge"] == "HEALTHY" else "caution" if smart and smart["badge"] == "CAUTION" else "risk"
        recommendations = list(dict.fromkeys(item.recommendation for item in (run.smart.findings if run.smart else []) if item.recommendation))
        if run.smart:
            if run.smart.completeness.get("warning"):
                recommendations.insert(0, run.smart.completeness["warning"])
            for issue in run.smart.cable_issues:
                if issue.get("recommendation"):
                    recommendations.append(issue["recommendation"])
            if run.smart.firmware_check.get("warning"):
                recommendations.insert(0, run.smart.firmware_check.get("recommendation", "Update drive firmware."))
            if run.smart.wear.get("remaining_life_percent") is not None:
                recommendations.append(
                    f"SSD wear estimate: {run.smart.wear['remaining_life_percent']}% remaining"
                    + (f", estimated end {run.smart.wear['estimated_end_date']}" if run.smart.wear.get("estimated_end_date") else "")
                )
        if run.device.usb and run.device.usb.bottleneck:
            recommendations.insert(0, "Connect this USB 3.x device to a blue/red USB 3.x port; the negotiated 480M link limits throughput to USB 2.0.")
        if not recommendations:
            recommendations.append("Continue routine backups and repeat SMART plus benchmark checks after cable, enclosure, firmware or major usage changes.")
        template = self.jinja.get_template("report.html.j2")
        renderer_note = "WeasyPrint"
        html = template.render(run=run.to_dict(), device=run.device.to_dict(), smart=smart,
                               benchmark_rows=benchmark_rows, hardware_rows=_hardware_rows(run),
                               verdict_bullets=_verdict(run), recommendations=recommendations,
                               charts=chart_paths, dmesg=run.dmesg, badge_class=badge_class,
                               renderer_note=renderer_note)
        try:
            vlog(f"rendering PDF with WeasyPrint: {pdf_path}", prefix="report")
            self._weasyprint_pdf(html, pdf_path, str(directory))
        except Exception as weasy_error:
            vlog(f"WeasyPrint unavailable ({weasy_error}); using Qt PDF fallback", prefix="report")
            try:
                renderer_note = f"Qt PDF fallback (WeasyPrint unavailable: {weasy_error})"
                html = template.render(run=run.to_dict(), device=run.device.to_dict(), smart=smart,
                                       benchmark_rows=benchmark_rows, hardware_rows=_hardware_rows(run),
                                       verdict_bullets=_verdict(run), recommendations=recommendations,
                                       charts=chart_paths, dmesg=run.dmesg, badge_class=badge_class,
                                       renderer_note=renderer_note)
                self._qt_pdf(html, pdf_path)
            except Exception as qt_error:
                vlog(f"Qt PDF fallback failed: {qt_error}", prefix="report")
                raise ReportGenerationError(f"Both PDF renderers failed: {weasy_error}; {qt_error}") from qt_error
        payload = {"schema_version": 1, "run": run.to_dict(), "renderer": renderer_note}
        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["preset", "workload", "rw", "block_size", "MB/s", "MiB/s", "Mbit/s", "IOPS", "avg_latency_ms", "p99_latency_ms"])
            writer.writeheader()
            for result in run.benchmarks:
                writer.writerow({"preset": result.phase.preset, "workload": result.phase.name,
                                 "rw": result.phase.rw, "block_size": result.phase.bs,
                                 "MB/s": result.mb_s, "MiB/s": result.mib_s, "Mbit/s": result.mbit_s,
                                 "IOPS": result.iops, "avg_latency_ms": result.avg_latency_ms,
                                 "p99_latency_ms": result.p99_latency_ms})
        with smart_csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["id", "name", "value", "worst", "threshold", "raw", "severity"])
            writer.writeheader()
            for item in (run.smart.attributes if run.smart else []):
                writer.writerow({"id": item.id, "name": item.name, "value": item.value, "worst": item.worst,
                                 "threshold": item.threshold, "raw": item.raw, "severity": item.severity.value})
        html_path = directory / f"{base}.html"
        summary_path = directory / f"{base}_summary.txt"
        export_html(run.to_dict(), html_path, options or ReportOptions())
        summary_path.write_text(one_page_summary(run.to_dict()), encoding="utf-8")
        artifacts = {"pdf": str(pdf_path), "json": str(json_path), "csv": str(csv_path),
                     "smart_csv": str(smart_csv_path), "html": str(html_path),
                     "summary": str(summary_path), "renderer": renderer_note, "charts": charts}
        vlog(f"report artifacts: {artifacts}", prefix="report")
        return artifacts
