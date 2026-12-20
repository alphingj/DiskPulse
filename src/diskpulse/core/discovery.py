"""Linux block-device discovery, udev enrichment and USB link telemetry."""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable

from .exec import run_command
from .log import vlog
from .models import DeviceInfo, UsbInfo

LSBLK_COLUMNS = (
    "NAME,PATH,TYPE,SIZE,FSTYPE,FSVER,LABEL,UUID,MOUNTPOINTS,TRAN,ROTA,RM,"
    "MODEL,SERIAL,REV,PARTTYPE,PARTLABEL"
)

ESP_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
XBOOTLDR_GUID = "bc13c2ff-59e6-4262-a352-b275fd6f7172"
SYSTEM_PREFIXES = ("/usr", "/var", "/etc", "/bin", "/sbin", "/lib", "/lib64", "/opt")


def is_system_mountpoint(mountpoint: str) -> bool:
    resolved = os.path.realpath(mountpoint)
    if resolved in ("/", "/boot", "/boot/efi", "/efi"):
        return True
    return any(resolved == prefix or resolved.startswith(prefix + "/") for prefix in SYSTEM_PREFIXES)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _size(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def partition_role(mountpoints: list[str], fstype: str, parttype: str = "",
                   partlabel: str = "") -> str:
    mounts = {os.path.realpath(item) for item in mountpoints if item}
    if fstype.lower() == "swap" or "[SWAP]" in mountpoints:
        return "swap"
    parttype = parttype.lower()
    label = partlabel.strip().lower()
    if parttype == ESP_GUID or "/boot/efi" in mounts or "/efi" in mounts or label in ("efi", "esp", "efi system partition"):
        return "efi"
    if parttype == XBOOTLDR_GUID or "/boot" in mounts or label in ("xbootldr", "boot"):
        return "boot"
    if "/" in mounts:
        return "root"
    if any(is_system_mountpoint(item) for item in mounts):
        return "system"
    return "data"


def _device(row: dict[str, Any], parent_path: str = "") -> DeviceInfo:
    mountpoints = [_text(item) for item in (row.get("mountpoints") or []) if _text(item)]
    legacy_mount = _text(row.get("mountpoint"))
    if legacy_mount and legacy_mount not in mountpoints:
        mountpoints.append(legacy_mount)
    fstype = _text(row.get("fstype"))
    role = partition_role(mountpoints, fstype, _text(row.get("parttype")), _text(row.get("partlabel")))
    path = _text(row.get("path")) or f"/dev/{_text(row.get('name'))}"
    device = DeviceInfo(
        node=_text(row.get("name")),
        path=path,
        type=_text(row.get("type")),
        size=_size(row.get("size")),
        fstype=fstype,
        fsver=_text(row.get("fsver")),
        label=_text(row.get("label")),
        uuid=_text(row.get("uuid")),
        mountpoints=mountpoints,
        tran=_text(row.get("tran")),
        rota=_text(row.get("rota")) in ("1", "true", "True"),
        rm=_text(row.get("rm")) in ("1", "true", "True"),
        model=_text(row.get("model")) or "Unknown device",
        serial=_text(row.get("serial")),
        firmware=_text(row.get("rev")),
        parttype=_text(row.get("parttype")),
        partlabel=_text(row.get("partlabel")),
        parent_path=parent_path,
        role=role,
        smart_capable=_text(row.get("type")) == "disk",
    )
    if role != "data":
        device.block_reason = f"Write tests blocked on {role} partition"
    device.children = [_device(child, path) for child in row.get("children") or []]
    return device


def parse_lsblk(payload: str | dict[str, Any]) -> list[DeviceInfo]:
    """Build a physical-disk tree from lsblk JSON; sizes remain exact bytes."""
    data = json.loads(payload) if isinstance(payload, str) else payload
    return [_device(row) for row in data.get("blockdevices", [])]


def parse_lsusb_tree(text: str) -> list[dict[str, Any]]:
    """Return device entries with their bus/device numbers, driver and negotiated rate."""
    entries: list[dict[str, Any]] = []
    current_bus = ""
    for line in text.splitlines():
        bus_match = re.search(r"/:\s+Bus\s+(\d+)", line)
        if bus_match:
            current_bus = bus_match.group(1)
        match = re.search(
            r"Port\s+(\d+):\s+Dev\s+(\d+).*?Driver=([^,\s]+).*?,\s*(\d+)M\s*$",
            line,
        )
        if match:
            entries.append({
                "bus": current_bus,
                "port": match.group(1),
                "dev": match.group(2),
                "driver": match.group(3),
                "speed": int(match.group(4)),
                "line": line.strip(),
            })
    return entries


def _usb3_capable(props: dict[str, str]) -> bool:
    version = (props.get("ID_USB_VERSION", "") or props.get("bcdUSB", "")).strip()
    if not version:
        return False
    try:
        if version.lower().startswith("0x"):
            return int(version, 16) >= 0x0300
        if "." in version:
            major = version.partition(".")[0]
            return int(major) >= 3
        if len(version) == 1:
            return int(version) >= 3
        return int(version) >= 300
    except ValueError:
        return False


def enrich_from_udev(device: DeviceInfo, props: dict[str, str],
                     usb_entries: list[dict[str, Any]] | None = None) -> DeviceInfo:
    device.udev = dict(props)
    device.model = props.get("ID_MODEL", device.model).replace("_", " ").strip() or device.model
    device.serial = props.get("ID_SERIAL_SHORT", device.serial)
    device.firmware = props.get("ID_REVISION", device.firmware)
    device.tran = props.get("ID_BUS", device.tran)
    if props.get("ID_BUS") == "usb" or device.tran == "usb":
        bus = props.get("BUSNUM", "").lstrip("0") or "0"
        devnum = props.get("DEVNUM", "").lstrip("0") or "0"
        match = next((entry for entry in usb_entries or []
                      if str(int(entry["bus"])) == str(int(bus))
                      and str(int(entry["dev"])) == str(int(devnum))), None)
        speed = match["speed"] if match else None
        driver = props.get("ID_USB_DRIVER", "") or (match["driver"] if match else "")
        device.usb = UsbInfo(
            link_speed_mbps=speed,
            driver=driver,
            vendor_id=props.get("ID_VENDOR_ID", ""),
            product_id=props.get("ID_MODEL_ID", ""),
            port_path=props.get("ID_PATH", ""),
            sysfs_path=props.get("DEVPATH", ""),
            topology=match["line"] if match else "",
            bottleneck=speed == 480 and _usb3_capable(props),
        )
    return device


class DiscoveryService:
    def __init__(self, mock_devices: list[DeviceInfo] | None = None):
        self.mock_devices = mock_devices

    def snapshot(self) -> list[DeviceInfo]:
        if self.mock_devices is not None:
            vlog(f"mock discovery returned {len(self.mock_devices)} devices", prefix="discovery")
            return self.mock_devices
        result = run_command(["lsblk", "-J", "-b", "-o", LSBLK_COLUMNS])
        devices = [item for item in parse_lsblk(result.stdout) if item.type not in ("loop", "ram", "zram")]
        vlog(f"lsblk discovered {len(devices)} physical devices", prefix="discovery")
        try:
            usb_entries = parse_lsusb_tree(run_command(["lsusb", "-t"], check=False).stdout)
        except OSError:
            usb_entries = []
        for device in (item for disk in devices for item in disk.flatten()):
            try:
                props_text = run_command(
                    ["udevadm", "info", "--query=property", f"--name={device.path}"],
                    check=False,
                ).stdout
                props = dict(line.split("=", 1) for line in props_text.splitlines() if "=" in line)
                enrich_from_udev(device, props, usb_entries)
            except OSError as exc:
                vlog(f"udevadm unavailable for {device.path}: {exc}", prefix="discovery")
            if device.type == "part" and device.mountpoint:
                try:
                    stat = os.statvfs(device.mountpoint)
                    device.free_bytes = stat.f_bavail * stat.f_frsize
                    device.writable = os.access(device.mountpoint, os.W_OK)
                    read_only = bool(stat.f_flag & os.ST_RDONLY)
                    device.write_test_allowed = (
                        device.role == "data"
                        and not read_only
                        and device.fstype.lower() != "swap"
                    )
                    if device.role == "data":
                        device.block_reason = (
                            "Filesystem is mounted read-only" if read_only else ""
                        )
                except OSError as exc:
                    device.block_reason = str(exc)
            elif device.type == "part" and not device.block_reason:
                device.block_reason = "Partition is not mounted"
            vlog(
                f"{device.path} type={device.type} model={device.model!r} role={device.role} "
                f"mount={device.mountpoint or '-'} allowed={device.write_test_allowed}",
                prefix="discovery",
            )
        return devices


class HotplugMonitor:
    """Optional pyudev observer. The UI's QTimer remains the dependency-free fallback."""
    def __init__(self, callback: Callable[[], None]):
        self.callback = callback
        self.observer: Any = None

    def start(self) -> bool:
        try:
            import pyudev
            context = pyudev.Context()
            monitor = pyudev.Monitor.from_netlink(context)
            monitor.filter_by(subsystem="block")
            self.observer = pyudev.MonitorObserver(
                monitor, callback=lambda _action, _device: self.callback(), name="diskpulse-udev"
            )
            self.observer.daemon = True
            self.observer.start()
            return True
        except (ImportError, OSError, RuntimeError):
            self.observer = None
            return False

    def stop(self) -> None:
        if self.observer is not None:
            self.observer.stop()
            self.observer = None
