from diskpulse import main as app_main
from diskpulse.core import preflight


def test_preflight_report_separates_required_and_optional(monkeypatch):
    monkeypatch.setattr(preflight, "check_dependencies", lambda: [
        preflight.Dependency("fio", "fio", True),
        preflight.Dependency("usbutils", "lsusb", False),
    ])
    monkeypatch.setattr(preflight, "python_dependencies", lambda: {
        "PyQt6": False, "pyqtgraph": True, "matplotlib": True, "jinja2": False,
        "pyudev": False, "weasyprint": True,
    })
    text, missing = preflight.preflight_report()
    lines = text.splitlines()
    assert missing == ["fio", "PyQt6", "jinja2"]
    assert any(line.startswith("MISSING") and "fio" in line for line in lines)
    assert any(line.startswith("MISSING") and "PyQt6" in line for line in lines)
    assert any(line.startswith("OK") and "pyqtgraph" in line for line in lines)
    assert any(line.startswith("OPTIONAL") and "usbutils" in line for line in lines)
    assert any(line.startswith("OPTIONAL") and "pyudev" in line for line in lines)


def test_preflight_cli_returns_nonzero_when_required_missing(monkeypatch, capsys):
    monkeypatch.setattr(app_main, "preflight_report", lambda: ("STUB", ["PyQt6"]))
    assert app_main.main(["--preflight"]) == 1
    assert "STUB" in capsys.readouterr().out
    monkeypatch.setattr(app_main, "preflight_report", lambda: ("STUB", []))
    assert app_main.main(["--preflight"]) == 0


def test_check_dependencies_includes_helper_and_policy(monkeypatch):
    monkeypatch.setattr(preflight, "DEPENDENCIES", ())
    monkeypatch.setattr(preflight.os.path, "isfile", lambda path: path == preflight.POLICY_PATH)
    monkeypatch.setattr(preflight.os, "access", lambda _path, _mode: False)
    dependencies = {item.name: item for item in preflight.check_dependencies()}
    assert dependencies["Helper"].required is True
    assert dependencies["Helper"].available is False
    assert dependencies["Polkit policy"].required is True
    assert dependencies["Polkit policy"].available is True


def test_root_preflight_does_not_require_polkit(monkeypatch):
    monkeypatch.setattr(preflight, "DEPENDENCIES", ())
    monkeypatch.setattr(preflight.os, "geteuid", lambda: 0)
    monkeypatch.setattr(preflight.os.path, "isfile", lambda _path: False)
    monkeypatch.setattr(preflight.os, "access", lambda _path, _mode: False)
    dependencies = {item.name: item for item in preflight.check_dependencies()}
    assert dependencies["Helper"].required is True
    assert dependencies["Polkit policy"].required is False
