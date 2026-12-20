from diskpulse import main as app_main
from diskpulse.core import log as app_log


def test_verbose_flag_prints_startup_and_preflight_diagnostics(monkeypatch, capsys):
    monkeypatch.setattr(app_main, "preflight_report", lambda: ("STUB", []))
    assert app_main.main(["--preflight", "--verbose"]) == 0
    captured = capsys.readouterr()
    assert "STUB" in captured.out
    assert "starting DiskPulse Pro" in captured.err
    assert "preflight missing=[]" in captured.err
    assert app_log.is_verbose() is True
    app_log.set_verbose(False)


def test_verbose_is_off_by_default(monkeypatch, capsys):
    monkeypatch.setattr(app_main, "preflight_report", lambda: ("STUB", []))
    app_log.set_verbose(False)
    assert app_main.main(["--preflight"]) == 0
    captured = capsys.readouterr()
    assert "starting DiskPulse Pro" not in captured.err
    assert app_log.is_verbose() is False


def test_scan_cli_json_and_exit_code(monkeypatch, capsys):
    from diskpulse.core import cli, discovery, storage
    from diskpulse.core.mock import mock_devices

    monkeypatch.setattr(discovery.DiscoveryService, "snapshot", lambda self: mock_devices())
    monkeypatch.setattr(storage, "HistoryStore", lambda: None)
    monkeypatch.setattr(
        cli, "scan_all",
        lambda devices, smart, store: [
            {"device_path": "/dev/sdb", "severity": "WARNING", "score": 90, "error": ""}
        ],
    )
    assert app_main.main(["scan", "--json", "--all"]) == 1
    captured = capsys.readouterr()
    assert "/dev/sdb" in captured.out
    assert "WARNING" in captured.out


def test_monitor_print_systemd(capsys):
    assert app_main.main(["monitor", "--print-systemd"]) == 0
    captured = capsys.readouterr()
    assert "diskpulse-pro monitor --once" in captured.out
    assert "OnCalendar=daily" in captured.out


def test_read_scan_cli_json(tmp_path, capsys):
    target = tmp_path / "sample.bin"
    target.write_bytes(b"x" * 8192)
    assert app_main.main(["read-scan", str(target), "--json", "--chunk-bytes", "4096"]) == 0
    captured = capsys.readouterr()
    assert '"bytes_read": 8192' in captured.out
    assert '"read_only": true' in captured.out
