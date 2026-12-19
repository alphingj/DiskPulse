import os
import subprocess
import sys
from pathlib import Path


def test_mock_ui_launches_switches_devices_and_generates_pdf():
    root = Path(__file__).parents[1]
    env = dict(os.environ, PYTHONPATH=str(root / "src"), QT_QPA_PLATFORM="offscreen")
    result = subprocess.run(
        [sys.executable, "-m", "diskpulse", "--mock", "--selftest-ui"],
        cwd=root, env=env, text=True, capture_output=True, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "UI_SMOKE_OK" in result.stdout
    assert "UI_SMOKE_ERROR" not in result.stdout
    assert (root / "artifacts" / "ui-dark.png").exists()
    assert (root / "artifacts" / "ui-light.png").exists()
