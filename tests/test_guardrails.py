import os
import signal
import subprocess
from pathlib import Path

import pytest

from diskpulse.core import privileged_worker as worker
from diskpulse.core.benchmark import UnsafeTargetError, build_fio_args, choose_io_engine, verify_write_target
from diskpulse.core.exec import CommandError, CommandResult
from diskpulse.core.models import BenchmarkPhase, DeviceInfo


def partition(role="data", mountpoint="/media/test/drive"):
    return DeviceInfo("sdb1", "/dev/sdb1", "part", role=role, fstype="ext4",
                      mountpoints=[mountpoint])


def test_mount_verification_requires_exact_partition(tmp_path):
    part = partition(mountpoint=str(tmp_path))
    verify_write_target(part, str(tmp_path), 100, source_resolver=lambda _: "/dev/sdb1",
                        free_bytes=200 + 256 * 1024**2)
    with pytest.raises(UnsafeTargetError, match="Mount verification failed"):
        verify_write_target(part, str(tmp_path), 100, source_resolver=lambda _: "/dev/sda1", free_bytes=1000)
    with pytest.raises(UnsafeTargetError, match="Mount verification failed"):
        verify_write_target(part, str(tmp_path), 100, source_resolver=lambda _: "/", free_bytes=1000)


@pytest.mark.parametrize("role", ["root", "boot", "efi", "swap"])
def test_system_partitions_are_read_only(tmp_path, role):
    part = partition(role=role, mountpoint=str(tmp_path))
    with pytest.raises(UnsafeTargetError, match="blocked"):
        verify_write_target(part, str(tmp_path), 100, source_resolver=lambda _: part.path, free_bytes=1000)


def test_whole_disk_and_system_mountpoints_are_refused(tmp_path):
    with pytest.raises(UnsafeTargetError, match="individual mounted partition"):
        verify_write_target(DeviceInfo("sdb", "/dev/sdb", "disk"), str(tmp_path), 100,
                            source_resolver=lambda _: "/dev/sdb", free_bytes=1000)
    with pytest.raises(UnsafeTargetError, match="System mountpoints"):
        verify_write_target(partition(mountpoint="/"), "/", 100,
                            source_resolver=lambda _: "/dev/sdb1", free_bytes=1000)


def test_free_space_must_be_twice_test_file_size(tmp_path):
    part = partition(mountpoint=str(tmp_path))
    with pytest.raises(UnsafeTargetError, match="Insufficient free space"):
        verify_write_target(part, str(tmp_path), 100, source_resolver=lambda _: part.path, free_bytes=199)
    with pytest.raises(UnsafeTargetError, match="256 MiB reserve"):
        verify_write_target(part, str(tmp_path), 100, source_resolver=lambda _: part.path,
                            free_bytes=200 + 256 * 1024**2 - 1)


def test_fio_builder_rejects_raw_devices_and_uses_direct_io(tmp_path):
    phase = BenchmarkPhase("test", "seq", "write", "1M", size_bytes=8 * 1024**2)
    target = str(tmp_path / "benchmark.bin")
    args = build_fio_args(phase, target)
    assert f"--filename={target}" in args
    assert "--direct=1" in args
    assert "--group_reporting" in args
    assert "--output-format=json" in args
    with pytest.raises(UnsafeTargetError, match="Raw block-device"):
        build_fio_args(phase, "/dev/sda")
    with pytest.raises(UnsafeTargetError, match="Raw block-device"):
        build_fio_args(phase, "/tmp/../dev/sda")
    with pytest.raises(ValueError, match="Test file size"):
        build_fio_args(BenchmarkPhase("test", "bad", "write", "1M", size_bytes=0), target)
    with pytest.raises(ValueError, match="Invalid block size"):
        build_fio_args(BenchmarkPhase("test", "bad", "write", "1M;--filename=/dev/sda",
                                      size_bytes=8 * 1024**2), target)


def test_symlinked_mountpoint_is_refused(tmp_path):
    target = tmp_path / "target"
    link = tmp_path / "link"
    target.mkdir()
    link.symlink_to(target, target_is_directory=True)
    part = partition(mountpoint=str(link))
    with pytest.raises(UnsafeTargetError, match="Symlinked"):
        verify_write_target(part, str(link), 100, source_resolver=lambda _: part.path, free_bytes=1000)


def test_cleanup_kills_process_group_and_removes_tempdir(tmp_path):
    tempdir = tmp_path / ".diskpulse-test"
    work = tempdir / "work"
    work.mkdir(parents=True)
    (work / "benchmark.bin").write_bytes(b"test")
    (tempdir / "fio.json").write_text("{}")
    outer_fd = os.open(tempdir, os.O_RDONLY | os.O_DIRECTORY)
    work_fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    process = subprocess.Popen(["sleep", "30"], start_new_session=True)
    worker._ACTIVE_PROCESS = process
    worker._ACTIVE_TEMP = str(tempdir)
    stat = os.stat(tempdir)
    worker._ACTIVE_TEMP_ID = (stat.st_dev, stat.st_ino)
    worker._ACTIVE_OUTER_FD = outer_fd
    worker._ACTIVE_WORK_FD = work_fd
    worker._ACTIVE_WORK_CREATED = {"benchmark.bin"}
    worker._ACTIVE_OUTER_CREATED = {"fio.json"}
    worker._ACTIVE_WORK_DIR_CREATED = True
    with pytest.raises(SystemExit) as exit_info:
        worker._signal_handler(signal.SIGTERM, None)
    assert exit_info.value.code == 128 + signal.SIGTERM
    assert process.poll() is not None
    assert not tempdir.exists()


def test_helper_cleans_tempdir_after_malformed_fio_json(tmp_path, monkeypatch):
    fake_fio = tmp_path / "fake-fio"
    fake_fio.write_text("#!/bin/sh\nprintf 'not-json'\n")
    fake_fio.chmod(0o755)
    part = partition(mountpoint=str(tmp_path))
    monkeypatch.setattr(worker, "FIO_BIN", str(fake_fio))
    monkeypatch.setattr(worker, "_request_partition", lambda _request: part)
    monkeypatch.setattr(worker, "verify_write_target", lambda *args, **kwargs: None)
    request = {
        "partition": part.to_dict(), "mountpoint": str(tmp_path), "engine": "io_uring",
        "phase": {"name": "test", "rw": "write", "bs": "1M", "iodepth": 8,
                  "numjobs": 1, "runtime": 1, "size_bytes": 8 * 1024**2},
    }
    # The helper itself returns fio stdout; malformed JSON is rejected by the
    # normal parser, while this test proves dispatch always removes its files.
    result = worker._fio(request)
    assert result["json"] == "not-json"
    assert not list(tmp_path.glob(".diskpulse-*"))


def test_failed_unmount_preserves_mounted_contents_and_claim(tmp_path, monkeypatch):
    token = "abcdefgh"
    mountpoint = tmp_path / f"mount-{token}"
    mountpoint.mkdir()
    sentinel = mountpoint / "do-not-delete"
    sentinel.write_text("valuable data")
    claim = tmp_path / f"{token}.json"
    claim.write_text(__import__("json").dumps({"device": "/dev/sdb1", "mountpoint": str(mountpoint)}))
    monkeypatch.setattr(worker, "CLAIM_DIR", tmp_path)

    def fake_command(args, **kwargs):
        if args[0] == "findmnt":
            return CommandResult(args, 0, "/dev/sdb1\n", "")
        if args[0] == "umount":
            return CommandResult(args, 1, "", "target is busy")
        raise AssertionError(args)

    monkeypatch.setattr(worker, "run_command", fake_command)
    with pytest.raises(CommandError, match="left intact"):
        worker._umount({"token": token})
    assert sentinel.read_text() == "valuable data"
    assert claim.exists()


def test_successful_unmount_ignores_containing_parent_filesystem(tmp_path, monkeypatch):
    token = "abcdefgh"
    mountpoint = tmp_path / f"mount-{token}"
    mountpoint.mkdir()
    claim = tmp_path / f"{token}.json"
    claim.write_text(__import__("json").dumps({"device": "/dev/sdb1", "mountpoint": str(mountpoint)}))
    monkeypatch.setattr(worker, "CLAIM_DIR", tmp_path)
    mounted = {"value": True}

    def fake_command(args, **kwargs):
        if args[0] == "findmnt":
            assert "--mountpoint" in args
            return CommandResult(args, 0 if mounted["value"] else 1, "/dev/sdb1\n" if mounted["value"] else "", "")
        if args[0] == "umount":
            mounted["value"] = False
            return CommandResult(args, 0, "", "")
        raise AssertionError(args)

    monkeypatch.setattr(worker, "run_command", fake_command)
    assert worker._umount({"token": token})["unmounted"] == str(mountpoint)
    assert not mountpoint.exists()
    assert not claim.exists()


def test_cleanup_parent_rename_swap_never_deletes_substitute(tmp_path):
    tempdir = tmp_path / ".diskpulse-test"
    work = tempdir / "work"
    work.mkdir(parents=True)
    (work / "benchmark.bin").write_bytes(b"test")
    outer_fd = os.open(tempdir, os.O_RDONLY | os.O_DIRECTORY)
    work_fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    original_stat = os.stat(tempdir)
    worker._ACTIVE_TEMP_ID = (original_stat.st_dev, original_stat.st_ino)
    worker._ACTIVE_WORK_CREATED = {"benchmark.bin"}
    worker._ACTIVE_WORK_DIR_CREATED = True
    moved = tmp_path / "moved-original"
    tempdir.rename(moved)
    tempdir.mkdir()
    sentinel = tempdir / "valuable"
    sentinel.write_text("keep")
    worker._ACTIVE_TEMP = str(tempdir)
    worker._ACTIVE_OUTER_FD = outer_fd
    worker._ACTIVE_WORK_FD = work_fd
    worker._cleanup()
    assert sentinel.read_text() == "keep"
    assert not (moved / "work" / "benchmark.bin").exists()


def test_early_directory_substitution_preserves_existing_outputs(tmp_path, monkeypatch):
    part = partition(mountpoint=str(tmp_path))
    monkeypatch.setattr(worker, "_request_partition", lambda _request: part)
    monkeypatch.setattr(worker, "verify_write_target", lambda *args, **kwargs: None)
    real_open = os.open
    substituted = {"done": False}

    def swap_before_outer_open(path, flags, *args, **kwargs):
        if not substituted["done"] and flags & os.O_DIRECTORY and str(path).startswith(str(tmp_path / ".diskpulse-")):
            original = Path(path)
            original.rename(tmp_path / "original-workspace")
            original.mkdir()
            (original / "fio.json").write_text("pre-existing sentinel")
            substituted["done"] = True
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(worker.os, "open", swap_before_outer_open)
    request = {
        "partition": part.to_dict(), "mountpoint": str(tmp_path), "engine": "io_uring",
        "phase": {"name": "test", "rw": "write", "bs": "1M", "iodepth": 8,
                  "numjobs": 1, "runtime": 1, "size_bytes": 8 * 1024**2},
    }
    with pytest.raises(RuntimeError, match="changed before"):
        worker._fio(request)
    workspaces = list(tmp_path.glob(".diskpulse-*"))
    assert len(workspaces) == 1
    assert (workspaces[0] / "fio.json").read_text() == "pre-existing sentinel"


def test_secure_file_never_follows_a_preexisting_symlink(tmp_path):
    important = tmp_path / "important"
    important.write_text("safe")
    work = tmp_path / "work"
    work.mkdir()
    (work / "benchmark.bin").symlink_to(important)
    fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(FileExistsError):
            worker._secure_file("benchmark.bin", fd, os.getuid(), os.getgid())
    finally:
        os.close(fd)
    assert important.read_text() == "safe"


def test_partial_interval_line_is_retained_until_complete(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    log = work / "live_bw.1.log"
    fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    try:
        log.write_text("1000, 10")
        offsets, fragments = {}, {}
        assert worker._tail_samples(fd, offsets, fragments) == []
        with log.open("a") as handle:
            handle.write("24, 0, 0\n")
        events = worker._tail_samples(fd, offsets, fragments)
        assert events[0]["bw_bytes"] == 1024 * 1024
    finally:
        os.close(fd)


def test_helper_rejects_removed_nvme_verb():
    with pytest.raises(ValueError, match="Unknown helper verb: nvme"):
        worker.dispatch({"verb": "nvme", "device": "/dev/nvme0n1"})


def test_invoking_uid_accepts_sudo_uid_fallback(monkeypatch):
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.setenv("SUDO_UID", "1000")
    assert worker._invoking_uid() == 1000
    monkeypatch.delenv("SUDO_UID")
    with pytest.raises(RuntimeError, match="PKEXEC_UID or SUDO_UID"):
        worker._invoking_uid()


def test_real_fio_runs_only_in_secure_temp_workspace(tmp_path, monkeypatch):
    part = partition(mountpoint=str(tmp_path))
    monkeypatch.setattr(worker, "_request_partition", lambda _request: part)
    monkeypatch.setattr(worker, "verify_write_target", lambda *args, **kwargs: None)
    request = {
        "partition": part.to_dict(), "mountpoint": str(tmp_path), "engine": choose_io_engine(),
        "phase": {"name": "secure_test", "rw": "write", "bs": "1M", "iodepth": 8,
                  "numjobs": 1, "runtime": 1, "size_bytes": 8 * 1024**2},
    }
    result = worker._fio(request)
    assert '"error":0' in result["json"].replace(" ", "")
    assert result["engine"] in ("io_uring", "libaio", "posixaio")
    assert not list(tmp_path.glob(".diskpulse-*"))
