import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def test_install_deps_installs_helper_tree_in_temp_root(tmp_path):
    script_path = ROOT / "install_deps.sh"
    script = script_path.read_text()
    assert "nvme-cli" not in script
    assert "-mindepth 1 -delete" not in script
    subprocess.run(["sh", "-n", str(script_path)], check=True)

    fake_usr = tmp_path / "usr"
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "src", repo / "src")
    shutil.copytree(ROOT / "polkit", repo / "polkit")
    rewritten = script.replace("/usr/libexec", str(fake_usr / "libexec")).replace(
        "/usr/share", str(fake_usr / "share")
    )
    installed_script = repo / "install_deps.sh"
    installed_script.write_text(rewritten)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text("#!/bin/sh\necho 1000\n")
    (bin_dir / "apt-cache").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sudo").write_text(
        '#!/bin/sh\ncmd=$1; shift\nif [ "$cmd" = "apt-get" ]; then exit 0; fi\nexec "$cmd" "$@"\n'
    )
    for binary in (bin_dir / "id", bin_dir / "apt-cache", bin_dir / "sudo"):
        binary.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}

    for _ in range(2):
        subprocess.run(["sh", str(installed_script)], env=env, check=True, capture_output=True)

    worker = fake_usr / "libexec/diskpulse/worker"
    assert worker.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert (fake_usr / "libexec/diskpulse/diskpulse/__init__.py").is_file()
    assert (fake_usr / "libexec/diskpulse/diskpulse/core/privileged_worker.py").is_file()
    assert (fake_usr / "libexec/diskpulse/diskpulse/core/discovery.py").is_file()
    assert (fake_usr / "share/polkit-1/actions/com.diskpulse.worker.policy").is_file()


@pytest.mark.skipif(shutil.which("dpkg-deb") is None, reason="dpkg-deb is required")
def test_deb_contains_helper_policy_and_module_tree(tmp_path):
    output = subprocess.run(
        ["sh", str(ROOT / "packaging/build_deb.sh"), str(tmp_path / "dist")],
        check=True, text=True, capture_output=True,
    ).stdout.strip().splitlines()[-1]
    deb = Path(output)
    assert deb.is_file()
    contents = subprocess.check_output(["dpkg-deb", "--contents", str(deb)], text=True)
    for expected in (
        "/usr/bin/diskpulse-pro",
        "/usr/libexec/diskpulse/worker",
        "/usr/share/polkit-1/actions/com.diskpulse.worker.policy",
        "/usr/share/applications/diskpulse-pro.desktop",
        "/usr/lib/python3/dist-packages/diskpulse/core/privileged_worker.py",
    ):
        assert expected in contents
    recommends = subprocess.check_output(["dpkg-deb", "--field", str(deb), "Recommends"], text=True)
    assert "nvme-cli" not in recommends
    extracted = tmp_path / "extract"
    subprocess.run(["dpkg-deb", "-x", str(deb), str(extracted)], check=True)
    packages = extracted / "usr/lib/python3/dist-packages"
    smoke = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); "
         "from diskpulse.core import discovery, privileged_worker, preflight; print('IMPORT_OK')",
         str(packages)],
        check=True, text=True, capture_output=True,
    )
    assert "IMPORT_OK" in smoke.stdout
