import subprocess
import sys

from diskpulse.core.client import PrivilegedClient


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
