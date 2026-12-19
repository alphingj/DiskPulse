import re
import shutil
import subprocess
from pathlib import Path

from diskpulse.core.mock import mock_devices, mock_results, mock_smart
from diskpulse.core.models import RunRecord
from diskpulse.core.pdf_report import ReportGenerator


def sample_run():
    device = mock_devices()[1]
    results = mock_results("Quick Standard") + mock_results("Auto Multi-Block Sweep")
    run = RunRecord.create(device, mock_smart(), results)
    run.dmesg = ["2026-11-29 usb 2-2: reset high-speed USB device number 3 using xhci_hcd"]
    return run


def assert_valid_multipage_pdf(path):
    data = Path(path).read_bytes()
    assert data.startswith(b"%PDF")
    assert data.rstrip().endswith(b"%%EOF")
    pages = len(re.findall(rb"/Type\s*/Page\b", data))
    if shutil.which("pdfinfo"):
        info = subprocess.check_output(["pdfinfo", str(path)], text=True)
        pages = int(re.search(r"^Pages:\s+(\d+)", info, re.MULTILINE).group(1))
    assert pages >= 2


def test_pdf_and_exports_contain_required_report_data(tmp_path):
    generator = ReportGenerator(tmp_path)
    artifacts = generator.generate(sample_run())
    assert_valid_multipage_pdf(artifacts["pdf"])
    assert Path(artifacts["json"]).read_text().startswith('{\n  "schema_version"')
    csv_text = Path(artifacts["csv"]).read_text()
    assert "MB/s" in csv_text and "MiB/s" in csv_text and "Mbit/s" in csv_text
    assert "p99_latency_ms" in csv_text
    assert len(list(Path(tmp_path).rglob("*.png"))) == 3
    if shutil.which("pdftotext"):
        text = subprocess.check_output(["pdftotext", artifacts["pdf"], "-"], text=True)
        assert "Interface CRC errors detected" in text
        assert "Hardware & bus telemetry" in text
        assert "Actionable recommendations" in text
        assert "480M" in text


def test_qt_pdf_fallback_produces_valid_pdf(tmp_path, monkeypatch):
    generator = ReportGenerator(tmp_path)
    def unavailable(*args):
        raise ImportError("simulated missing WeasyPrint system library")
    monkeypatch.setattr(generator, "_weasyprint_pdf", unavailable)
    artifacts = generator.generate(sample_run())
    assert_valid_multipage_pdf(artifacts["pdf"])
    assert "Qt PDF fallback" in artifacts["renderer"]
