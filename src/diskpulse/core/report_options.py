"""Shareable HTML report options, redaction and one-page summaries."""
from __future__ import annotations

import copy
import html
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SECTIONS = ("summary", "hardware", "smart", "benchmarks", "recommendations")


@dataclass
class ReportOptions:
    redact_serials: bool = False
    redact_mounts: bool = False
    include_sections: list[str] = field(default_factory=lambda: list(DEFAULT_SECTIONS))
    company_name: str = ""
    customer_name: str = ""
    notes: str = ""
    logo_path: str = ""


def _redact(value: Any, options: ReportOptions) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if options.redact_serials and key in ("serial", "wwn", "device_id"):
                result[key] = "REDACTED" if item else ""
            elif options.redact_mounts and key == "mountpoint":
                result[key] = "[redacted]" if item else ""
            elif options.redact_mounts and key == "mountpoints":
                result[key] = ["[redacted]"] if item else []
            else:
                result[key] = _redact(item, options)
        return result
    if isinstance(value, list):
        return [_redact(item, options) for item in value]
    return value


def redact_run_dict(run_dict: dict[str, Any], options: ReportOptions) -> dict[str, Any]:
    """Return a deep-copied run dict with serials and/or mount paths hidden."""
    return _redact(copy.deepcopy(run_dict), options)


def _escape(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _section_enabled(options: ReportOptions, name: str) -> bool:
    return name in {item.lower() for item in options.include_sections}


def _summary_section(data: dict[str, Any]) -> str:
    device = data.get("device") or {}
    smart = data.get("smart") or {}
    rows = [
        ("Device", device.get("model", "Unknown device")),
        ("Health score", smart.get("score", "N/A")),
        ("Badge", smart.get("badge", "N/A")),
        ("Temperature", f"{smart.get('temperature')} °C" if smart.get("temperature") is not None else "N/A"),
        ("SMART passed", smart.get("health_passed")),
    ]
    body = "".join(f"<tr><th>{_escape(key)}</th><td>{_escape(value)}</td></tr>" for key, value in rows)
    return f"<section id='summary'><h2>Summary</h2><table>{body}</table></section>"


def _hardware_section(data: dict[str, Any]) -> str:
    device = data.get("device") or {}
    rows = [
        ("Model", device.get("model", "Unknown device")),
        ("Serial", device.get("serial", "")),
        ("Path", device.get("path", "")),
        ("Capacity", device.get("size", 0)),
        ("Interface", device.get("tran", "")),
        ("Mountpoints", ", ".join(device.get("mountpoints") or [])),
    ]
    body = "".join(f"<tr><th>{_escape(key)}</th><td>{_escape(value)}</td></tr>" for key, value in rows)
    return f"<section id='hardware'><h2>Hardware</h2><table>{body}</table></section>"


def _smart_section(data: dict[str, Any]) -> str:
    smart = data.get("smart") or {}
    findings = smart.get("findings") or []
    if findings:
        items = "".join(
            f"<li><strong>{_escape(item.get('title', item.get('id', '')))}</strong>: "
            f"{_escape(item.get('detail', ''))}</li>"
            for item in findings
        )
        content = f"<ul>{items}</ul>"
    else:
        content = "<p>No SMART findings were reported.</p>"
    return f"<section id='smart'><h2>SMART health</h2>{content}</section>"


def _benchmarks_section(data: dict[str, Any]) -> str:
    benchmarks = data.get("benchmarks") or []
    if not benchmarks:
        return "<section id='benchmarks'><h2>Benchmarks</h2><p>No benchmark results.</p></section>"
    rows = []
    for item in benchmarks:
        phase = item.get("phase") or {}
        rows.append(
            "<tr>"
            f"<td>{_escape(phase.get('name', ''))}</td>"
            f"<td>{_escape(phase.get('rw', ''))}</td>"
            f"<td>{_escape(phase.get('bs', ''))}</td>"
            f"<td>{_escape(round(float(item.get('mb_s', 0.0)), 1))}</td>"
            f"<td>{_escape(round(float(item.get('iops', 0.0)), 1))}</td>"
            f"<td>{_escape(round(float(item.get('avg_latency_ms', 0.0)), 3))}</td>"
            "</tr>"
        )
    header = ("<tr><th>Workload</th><th>Mode</th><th>Block</th>"
              "<th>MB/s</th><th>IOPS</th><th>Avg latency ms</th></tr>")
    return f"<section id='benchmarks'><h2>Benchmarks</h2><table>{header}{''.join(rows)}</table></section>"


def _recommendations_section(data: dict[str, Any]) -> str:
    smart = data.get("smart") or {}
    recommendations = []
    for finding in smart.get("findings") or []:
        text = finding.get("recommendation")
        if text and text not in recommendations:
            recommendations.append(text)
    if not recommendations:
        recommendations.append("Continue routine backups and repeat SMART checks periodically.")
    items = "".join(f"<li>{_escape(item)}</li>" for item in recommendations)
    return f"<section id='recommendations'><h2>Recommendations</h2><ul>{items}</ul></section>"


def render_html_report(run_dict: dict[str, Any], options: ReportOptions | None = None) -> str:
    """Render a self-contained HTML report with optional redaction and branding."""
    options = options or ReportOptions()
    data = redact_run_dict(run_dict, options)
    builders = {
        "summary": _summary_section,
        "hardware": _hardware_section,
        "smart": _smart_section,
        "benchmarks": _benchmarks_section,
        "recommendations": _recommendations_section,
    }
    sections = "".join(
        builder(data) for name, builder in builders.items() if _section_enabled(options, name)
    )
    branding = []
    if options.company_name:
        branding.append(f"<div class='company'>{_escape(options.company_name)}</div>")
    if options.customer_name:
        branding.append(f"<div class='customer'>Prepared for: {_escape(options.customer_name)}</div>")
    if options.logo_path:
        branding.append(f"<img class='logo' src='{_escape(options.logo_path)}' alt='logo'>")
    notes = f"<p class='notes'>{_escape(options.notes)}</p>" if options.notes else ""
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<title>DiskPulse Pro Report</title>"
        "<style>body{font-family:sans-serif;margin:2rem;color:#1f2933}"
        "table{border-collapse:collapse;margin:1rem 0}"
        "th,td{border:1px solid #cbd2d9;padding:.4rem .6rem;text-align:left}"
        "section{margin-bottom:2rem}.logo{max-height:64px}</style>"
        f"</head><body><header><h1>DiskPulse Pro Storage Report</h1>{''.join(branding)}{notes}</header>"
        f"{sections}</body></html>"
    )


def one_page_summary(run_dict: dict[str, Any]) -> str:
    """Return a compact plain-text summary suitable for printing or sharing."""
    device = run_dict.get("device") or {}
    smart = run_dict.get("smart") or {}
    benchmarks = run_dict.get("benchmarks") or []
    lines = [
        "DiskPulse Pro - One Page Summary",
        f"Device: {device.get('model', 'Unknown device')}",
        f"Serial: {device.get('serial', 'N/A')}",
        f"Health: {smart.get('score', 'N/A')}/100 ({smart.get('badge', 'N/A')})",
        f"Temperature: {smart.get('temperature', 'N/A')} C",
    ]
    findings = smart.get("findings") or []
    if findings:
        lines.append("Findings:")
        for finding in findings[:5]:
            lines.append(f"  - {finding.get('title', finding.get('id', 'Finding'))}")
    else:
        lines.append("Findings: none")
    if benchmarks:
        peak = max(benchmarks, key=lambda item: float(item.get("mb_s", 0.0)))
        phase = peak.get("phase") or {}
        lines.append(f"Peak throughput: {float(peak.get('mb_s', 0.0)):.1f} MB/s ({phase.get('name', '')})")
    else:
        lines.append("Peak throughput: no benchmark results")
    recommendations = [
        finding.get("recommendation") for finding in findings if finding.get("recommendation")
    ]
    if recommendations:
        lines.append(f"Next action: {recommendations[0]}")
    else:
        lines.append("Next action: continue routine backups and periodic SMART checks.")
    return "\n".join(lines)


def export_html(run_dict: dict[str, Any], path: str | Path,
                options: ReportOptions | None = None) -> str:
    """Write the HTML report to disk and return the output path."""
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html_report(run_dict, options), encoding="utf-8")
    return str(output)
