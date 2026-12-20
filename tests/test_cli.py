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
