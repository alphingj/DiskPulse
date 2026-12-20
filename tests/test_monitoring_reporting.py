import json
import urllib.request

from diskpulse.core import alerts, baselines, hardware, monitor, report_options, temperature
from diskpulse.core.mock import mock_devices, mock_results, mock_smart
from diskpulse.core.models import BenchmarkPhase, BenchmarkResult, RunRecord, SmartReport


class FakeDiscovery:
    def __init__(self, devices):
        self.devices = devices

    def snapshot(self):
        return self.devices


class FakeSmartService:
    def __init__(self):
        self.calls = []

    def read(self, device_path):
        self.calls.append(device_path)
        return mock_smart(device_path)


class FakeStore:
    def __init__(self):
        self.runs = []

    def save_run(self, run):
        self.runs.append(run)
        return run.id


def test_scan_all_persists_each_disk_and_detect_changes():
    discovery = FakeDiscovery(mock_devices())
    smart = FakeSmartService()
    store = FakeStore()
    results = monitor.scan_all(discovery, smart, store)
    assert len(results) == 2
    assert len(store.runs) == 2
    assert {item["device_path"] for item in results} == {"/dev/nvme0n1", "/dev/sdb"}
    assert all(item["error"] == "" for item in results)

    previous = [dict(results[0], score=100, temperature=40, findings=[])]
    current = [dict(results[0], score=80, temperature=55, findings=["crc_errors"]),
               dict(results[1])]
    changes = monitor.detect_changes(previous, current)
    fields = {change["field"] for change in changes}
    assert {"score", "temperature", "findings", "device"} <= fields
    assert any("New device detected" in change["message"] for change in changes)


def test_systemd_units_and_notify_desktop(monkeypatch):
    units = monitor.systemd_unit_files()
    assert "[Service]" in units["service"]
    assert "ExecStart=" in units["service"]
    assert "[Timer]" in units["timer"]
    assert "OnCalendar=daily" in units["timer"]

    monkeypatch.setattr(monitor.shutil, "which", lambda name: None)
    assert monitor.notify_desktop("title", "body") is False

    class Completed:
        returncode = 0

    calls = []
    monkeypatch.setattr(monitor.shutil, "which", lambda name: "/usr/bin/notify-send")
    monkeypatch.setattr(monitor.subprocess, "run",
                        lambda args, **kwargs: calls.append(args) or Completed())
    assert monitor.notify_desktop("title", "body") is True
    assert calls == [["/usr/bin/notify-send", "title", "body"]]


def test_run_once_reports_changes_and_notifies(monkeypatch):
    notified = []
    monkeypatch.setattr(monitor, "notify_desktop",
                        lambda title, body: notified.append((title, body)) or True)
    discovery = FakeDiscovery(mock_devices())
    smart = FakeSmartService()
    store = FakeStore()
    outcome = monitor.run_once(discovery, smart, store, previous=[])
    assert len(outcome["results"]) == 2
    assert len(outcome["changes"]) == 2
    assert outcome["notified"] is True
    assert len(notified) == 1


def test_send_alert_skips_unconfigured_channels():
    results = alerts.send_alert(alerts.AlertConfig(), "subject", "body")
    assert results["email"]["skipped"] is True
    assert results["webhook"]["skipped"] is True
    assert results["telegram"]["skipped"] is True
    assert all(item["sent"] is False for item in results.values())


def test_send_alert_email_webhook_and_telegram(monkeypatch):
    sent_messages = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=10):
            self.host, self.port = host, port

        def starttls(self):
            return None

        def login(self, user, password):
            return None

        def send_message(self, message):
            sent_messages.append(message)

        def quit(self):
            return None

    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "user@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")

    requests = []

    class FakeResponse:
        status = 200

        def read(self):
            return b"ok"

        def close(self):
            return None

    def fake_urlopen(request, timeout=10):
        requests.append(request)
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    config = alerts.AlertConfig(
        email="ops@example.test",
        webhook_url="https://hooks.example.test/alert",
        telegram_bot_token="TOKEN",
        telegram_chat_id="12345",
    )
    results = alerts.send_alert(config, "Disk warning", "Drive temperature high")
    assert results["email"]["sent"] is True
    assert results["webhook"]["sent"] is True
    assert results["telegram"]["sent"] is True
    assert len(sent_messages) == 1
    assert sent_messages[0]["To"] == "ops@example.test"
    assert len(requests) == 2
    payload = json.loads(requests[0].data.decode("utf-8"))
    assert payload == {"subject": "Disk warning", "body": "Drive temperature high"}
    assert "api.telegram.org/botTOKEN/sendMessage" in requests[1].full_url


def test_send_alert_records_transport_errors(monkeypatch):
    def failing_urlopen(request, timeout=10):
        raise OSError("network down")

    monkeypatch.setattr(urllib.request, "urlopen", failing_urlopen)
    config = alerts.AlertConfig(webhook_url="https://hooks.example.test/alert")
    results = alerts.send_alert(config, "subject", "body")
    assert results["webhook"]["sent"] is False
    assert "network down" in results["webhook"]["detail"]


def test_temperature_analytics_flags_time_above_limits():
    samples = [
        {"timestamp": "2026-01-01T00:00:00", "temperature_c": 45},
        {"timestamp": "2026-01-01T00:01:00", "temperature_c": 55},
        {"timestamp": "2026-01-01T00:02:00", "temperature_c": 65},
        {"timestamp": "2026-01-01T00:03:00", "temperature_c": 55},
    ]
    result = temperature.temperature_analytics(samples)
    assert result["current"] == 55
    assert result["min"] == 45
    assert result["max"] == 65
    assert result["avg"] == 55.0
    assert result["minutes_above_warn"] == 2.0
    assert result["minutes_above_critical"] == 1.0
    assert "Critical" in result["recommendation"]

    empty = temperature.temperature_analytics([])
    assert empty["current"] is None
    assert empty["minutes_above_warn"] == 0.0

    safe = temperature.temperature_analytics([
        {"timestamp": "2026-01-01T00:00:00", "temperature_c": 35},
        {"timestamp": "2026-01-01T00:01:00", "temperature_c": 40},
    ])
    assert "safe" in safe["recommendation"].lower()


def test_compare_to_baseline_accepts_results_and_dicts():
    below = baselines.compare_to_baseline("Samsung SSD 980 PRO 1TB", [
        {"phase": {"name": "sequential_read"}, "mb_s": 3500.0},
    ])
    assert below["status"] == "below"
    assert below["percent_delta"] == -50.0
    assert "below normal" in below["note"]

    phase = BenchmarkPhase("Quick Standard", "sequential_read", "read", "1M")
    result = BenchmarkResult(phase=phase, bw_bytes=120_000_000)
    normal = baselines.compare_to_baseline("Portable USB HDD", [result])
    assert normal["status"] == "normal"
    assert normal["percent_delta"] == 0.0

    unknown = baselines.compare_to_baseline("Unknown Model", [
        {"phase": {"name": "sequential_read"}, "mb_s": 400.0},
    ])
    assert unknown["baseline_model"] == "generic"
    assert unknown["status"] == "above"


def test_hardware_helpers_parse_raid_nvme_and_platform():
    text = (
        "/dev/sda -d megaraid,0 -a # /dev/bus/0 [megaraid_disk_00]\n"
        "/dev/sda -d megaraid,1 -a # /dev/bus/0 [megaraid_disk_01]\n"
        "/dev/nvme0 -d nvme -a\n"
    )
    devices = hardware.parse_megaraid_devices(text)
    assert len(devices) == 2
    assert devices[0]["device"] == "/dev/sda"
    assert devices[0]["id"] == 0
    assert devices[0]["controller"] == 0
    assert devices[1]["megaraid_id"] == 1

    assert hardware.smartctl_device_args("/dev/sda") == ["-d", "auto", "/dev/sda"]
    assert hardware.smartctl_device_args("/dev/sda", 0) == ["-d", "megaraid,0", "/dev/sda"]
    assert hardware.smartctl_device_args("/dev/sda", "megaraid,2") == [
        "-d", "megaraid,2", "/dev/sda",
    ]

    report = SmartReport("/dev/nvme0", nvme={
        "percentage_used": 12,
        "available_spare": 100,
        "media_errors": 0,
        "data_units_written": 123456,
    })
    summary = hardware.nvme_health_summary(report)
    assert summary == {
        "percentage_used": 12,
        "available_spare": 100,
        "media_errors": 0,
        "data_units_written": 123456,
    }
    assert hardware.nvme_health_summary({"nvme": {"percentage_used": "5"}})["percentage_used"] == 5

    candidates = hardware.usb_bridge_fallback("/dev/sdb")
    assert "sat" in candidates
    assert "usbjmicron" in candidates

    caps = hardware.platform_capabilities()
    assert isinstance(caps["linux"], bool)
    assert isinstance(caps["smartctl"], bool)
    assert "system" in caps and "python" in caps


def test_report_options_redaction_html_summary_and_export(tmp_path):
    device = mock_devices()[0]
    run = RunRecord.create(device, mock_smart("/dev/nvme0n1"), mock_results())
    run_dict = run.to_dict()

    options = report_options.ReportOptions(
        redact_serials=True,
        redact_mounts=True,
        company_name="Acme Storage",
        customer_name="Jane Doe",
        notes="Quarterly check",
        logo_path="/tmp/logo.png",
    )
    redacted = report_options.redact_run_dict(run_dict, options)
    assert redacted["device"]["serial"] == "REDACTED"
    assert redacted["smart"]["serial"] == "REDACTED"
    assert redacted["device"]["children"][1]["mountpoints"] == ["[redacted]"]
    assert run_dict["device"]["serial"] == "MOCK-NVME-001"

    html = report_options.render_html_report(run_dict, options)
    assert "Acme Storage" in html
    assert "Jane Doe" in html
    assert "Quarterly check" in html
    assert "MOCK-NVME-001" not in html
    assert "/media/mock/NVMeData" not in html
    assert "<section id='benchmarks'>" in html

    summary_only = report_options.render_html_report(
        run_dict, report_options.ReportOptions(include_sections=["summary"]),
    )
    assert "<section id='summary'>" in summary_only
    assert "<section id='benchmarks'>" not in summary_only

    summary = report_options.one_page_summary(run_dict)
    assert "Samsung SSD 980 PRO 1TB" in summary
    assert "Peak throughput" in summary

    output = tmp_path / "reports" / "report.html"
    returned = report_options.export_html(run_dict, output, options)
    assert returned == str(output)
    assert output.is_file()
    assert "Acme Storage" in output.read_text(encoding="utf-8")
