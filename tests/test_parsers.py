import json
from pathlib import Path

import pytest

from diskpulse.core import discovery
from diskpulse.core.discovery import (
    DiscoveryService, _usb3_capable, enrich_from_udev, parse_lsblk, parse_lsusb_tree,
    partition_role,
)
from diskpulse.core.exec import CommandResult
from diskpulse.core.smart import filter_dmesg, parse_smartctl

FIXTURES = Path(__file__).parent / "fixtures"


def test_lsblk_tree_preserves_bytes_and_partition_roles():
    devices = parse_lsblk((FIXTURES / "lsblk.json").read_text())
    assert [item.path for item in devices] == ["/dev/nvme0n1", "/dev/sdb"]
    nvme, usb = devices
    assert nvme.size == 1_000_204_886_016
    assert nvme.children[0].role == "efi"
    assert nvme.children[1].role == "root"
    assert usb.children[0].mountpoint == "/media/user/Backup"
    assert usb.children[0].role == "data"
    assert len(usb.flatten()) == 2


def test_usb_topology_and_udev_enrichment_detects_usb3_on_usb2_port():
    topology = """/:  Bus 02.Port 1: Dev 1, Class=root_hub, Driver=xhci_hcd/4p, 10000M
    |__ Port 2: Dev 3, If 0, Class=Mass Storage, Driver=uas, 480M
"""
    entries = parse_lsusb_tree(topology)
    disk = parse_lsblk((FIXTURES / "lsblk.json").read_text())[1]
    enrich_from_udev(disk, {
        "ID_BUS": "usb", "ID_MODEL": "Portable_USB_HDD", "ID_SERIAL_SHORT": "USB12345",
        "BUSNUM": "002", "DEVNUM": "003", "ID_USB_VERSION": "3.20",
    }, entries)
    assert disk.usb.link_speed_mbps == 480
    assert disk.usb.driver == "uas"
    assert disk.usb.bottleneck is True


@pytest.mark.parametrize("version,expected", [
    ("3.0", True), ("3.20", True), ("03.00", True), ("0300", True),
    ("0x0300", True), ("300", True), ("2.0", False), ("02.00", False),
    ("0x0200", False), ("", False), ("bogus", False),
])
def test_usb3_version_parsing_handles_decimal_and_bcd(version, expected):
    assert _usb3_capable({"ID_USB_VERSION": version}) is expected


def test_unmounted_esp_xbootldr_and_system_mounts_are_never_data():
    esp = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
    xboot = "bc13c2ff-59e6-4262-a352-b275fd6f7172"
    assert partition_role([], "vfat", esp) == "efi"
    assert partition_role([], "ext4", xboot) == "boot"
    assert partition_role(["/efi"], "vfat") == "efi"
    assert partition_role(["/var"], "ext4") == "system"
    assert partition_role(["/home"], "ext4") == "data"


def test_smart_sata_identity_and_health_parsing():
    report = parse_smartctl((FIXTURES / "smart_sata.json").read_text(), "/dev/sdb", "sat")
    assert report.model == "Portable USB HDD"
    assert report.capacity == 2_000_398_934_016
    assert report.logical_sector_size == 512
    assert report.physical_sector_size == 4096
    assert report.rpm == 5400
    assert report.temperature == 38
    assert report.load_cycles == 7221
    assert report.score == 100
    assert report.badge.value == "HEALTHY"


def test_dmesg_filter_uses_whole_device_names():
    lines = ["usb 2-2: reset", "sd 0:0:0:0: [sda] I/O error", "sd 0:0:0:0: [sdab] clean"]
    assert filter_dmesg(lines, ["sda"]) == lines[:2]


def test_discovery_filters_loop_and_allows_helper_managed_data_mounts(monkeypatch):
    payload = json.dumps({"blockdevices": [
        {"name": "loop0", "path": "/dev/loop0", "type": "loop", "size": 1000,
         "mountpoints": ["/snap/core"], "tran": None, "rota": True, "rm": False},
        {"name": "sda", "path": "/dev/sda", "type": "disk", "size": 2000,
         "mountpoints": [None], "tran": "sata", "rota": True, "rm": False,
         "model": "Internal HDD", "serial": "S1", "children": [
             {"name": "sda1", "path": "/dev/sda1", "type": "part", "size": 2000,
              "fstype": "ext4", "mountpoints": ["/mnt/data"], "tran": None,
              "rota": True, "rm": False},
         ]},
    ]})

    def fake_run(args, **_kwargs):
        if args[0] == "lsblk":
            return CommandResult(args, 0, payload, "")
        return CommandResult(args, 0, "", "")

    class Stat:
        f_bavail = 100
        f_frsize = 4096
        f_flag = 0

    monkeypatch.setattr(discovery, "run_command", fake_run)
    monkeypatch.setattr(discovery.os, "access", lambda *_args: False)
    monkeypatch.setattr(discovery.os, "statvfs", lambda *_args: Stat())
    devices = DiscoveryService().snapshot()
    assert [item.path for item in devices] == ["/dev/sda"]
    part = devices[0].children[0]
    assert part.write_test_allowed is True
    assert part.block_reason == ""
