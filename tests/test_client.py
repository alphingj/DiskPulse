import subprocess
import sys
import threading
import time

import pytest

from diskpulse.core.client import PrivilegedClient, pkexec_env
from diskpulse.core.exec import CommandError, PolkitError, PrivilegedTimeoutError
from diskpulse.core.models import SmartReport
from diskpulse.core.smart import SmartService


def test_client_reap_escalates_and_clears_process_handle():
    client = PrivilegedClient()
    process = subprocess.Popen(
        [sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
        start_new_session=True, text=True,
    )
    client._process = process
    client._reap(process)
    assert process.poll() is not None
    assert client._process is None


def test_pkexec_env_preserves_desktop_session_and_scrubs_secrets(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("SECRET_TOKEN", "do-not-leak")
    env = pkexec_env()
    assert env["DISPLAY"] == ":1"
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
    assert env["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert "SECRET_TOKEN" not in env
    assert env["PATH"] == "/usr/sbin:/usr/bin:/sbin:/bin"


def test_client_reports_missing_helper(tmp_path):
    client = PrivilegedClient(helper=str(tmp_path / "missing-worker"), pkexec=sys.executable)
    with pytest.raises(CommandError, match="Privileged helper not installed"):
        client.probe()


def test_client_maps_pkexec_errors(tmp_path, monkeypatch):
    helper = tmp_path / "worker"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    client = PrivilegedClient(helper=str(helper), pkexec=sys.executable)

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess([], 126, "", "Error executing command as another user: Dismissed")

    monkeypatch.setattr("diskpulse.core.client.subprocess.run", fake_run)
    with pytest.raises(CommandError, match="dismissed or cancelled"):
        client.probe()

    monkeypatch.setattr(
        "diskpulse.core.client.subprocess.run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 127, "", "No authentication agent found"),
    )
    with pytest.raises(CommandError, match="no authentication agent is available"):
        client.probe()

    monkeypatch.setattr(
        "diskpulse.core.client.subprocess.run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 127, "", "Error executing command as another user: Not authorized"),
    )
    with pytest.raises(CommandError, match="not authorized"):
        client.probe()


def test_client_passes_session_env_to_pkexec(tmp_path, monkeypatch):
    helper = tmp_path / "worker"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    client = PrivilegedClient(helper=str(helper), pkexec=sys.executable)
    monkeypatch.setenv("DISPLAY", ":7")
    captured = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args, 0, '{"ok": true, "result": {"version": 1}}\n', "")

    monkeypatch.setattr("diskpulse.core.client.subprocess.run", fake_run)
    assert client.probe() == {"version": 1}
    assert captured["env"]["DISPLAY"] == ":7"


def test_smart_service_does_not_retry_polkit_errors():
    class Client:
        calls = 0

        def smart(self, _device, _args):
            self.calls += 1
            raise PolkitError("Polkit authorization failed")

    client = Client()
    service = SmartService(client)
    with pytest.raises(PolkitError, match="Polkit authorization failed"):
        service.read("/dev/sdb")
    assert client.calls == 1


def test_smart_service_does_not_retry_timeouts():
    class Client:
        calls = 0

        def smart(self, _device, _args):
            self.calls += 1
            raise PrivilegedTimeoutError("Privileged helper timed out")

    client = Client()
    service = SmartService(client)
    with pytest.raises(PrivilegedTimeoutError, match="timed out"):
        service.read("/dev/sdb")
    assert client.calls == 1


def test_smart_service_does_not_retry_helper_timeout_messages():
    class Client:
        calls = 0

        def smart(self, _device, _args):
            self.calls += 1
            raise CommandError("smartctl timed out after 60 seconds")

    client = Client()
    service = SmartService(client)
    with pytest.raises(CommandError, match="timed out"):
        service.read("/dev/sdb")
    assert client.calls == 1


def test_smart_service_accepts_conveyance_self_test():
    service = SmartService(None, SmartReport("/dev/sdb"))
    result = service.start_self_test("/dev/sdb", "conveyance")
    assert result["type"] == "conveyance"


def test_root_client_runs_helper_directly(tmp_path, monkeypatch):
    helper = tmp_path / "worker"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    client = PrivilegedClient(helper=str(helper), pkexec="/nonexistent/pkexec")
    monkeypatch.setattr("diskpulse.core.client.os.geteuid", lambda: 0)
    monkeypatch.setenv("SUDO_UID", "1000")
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(args, 0, '{"ok": true, "result": {"version": 1}}\n', "")

    monkeypatch.setattr("diskpulse.core.client.subprocess.run", fake_run)
    assert client.probe() == {"version": 1}
    assert captured["args"] == [str(helper)]
    assert captured["env"]["SUDO_UID"] == "1000"


def test_privileged_calls_are_serialized(tmp_path, monkeypatch):
    helper = tmp_path / "worker"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    client = PrivilegedClient(helper=str(helper), pkexec=sys.executable)
    active = 0
    peak = 0
    guard = threading.Lock()

    def fake_run(args, **_kwargs):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with guard:
            active -= 1
        return subprocess.CompletedProcess(args, 0, '{"ok": true, "result": {"version": 1}}\n', "")

    monkeypatch.setattr("diskpulse.core.client.subprocess.run", fake_run)
    threads = [threading.Thread(target=client.probe) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak == 1
