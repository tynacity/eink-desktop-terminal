"""Opt-in battery telemetry for locally selected USB receivers."""

import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import time

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
import hid
from PySide6.QtCore import QThread


HEADSET_SERVICE = "000000fe-0000-1000-8000-00805f9b34fb"
HEADSET_COMMAND = "000000f1-0000-1000-8000-00805f9b34fb"
HEADSET_NOTIFY = "000000f2-0000-1000-8000-00805f9b34fb"
INTERFACES = {"mouse": (2, 0xff01, 1), "headset": (3, 0xff02, 2)}
PROFILE_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / (
    "EInkDesktopTerminalCommunity/peripherals.json")


def usb_ids(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{4}", value):
        raise ValueError("请使用列表中的 USB 编号。")
    vid, pid = (int(part, 16) for part in value.split(":"))
    if not vid or not pid:  # Zero is a wildcard in hid.enumerate.
        raise ValueError("USB 编号不能含有全零字段。")
    return vid, pid


def load_profiles():
    try:
        profiles = json.loads(PROFILE_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(profiles, dict):
        raise ValueError("外设配置格式有误。")
    for kind, entry in profiles.items():
        if (kind not in INTERFACES or not isinstance(entry, dict) or set(entry) != {"usb_id", "product"}
                or not isinstance(entry["product"], str) or not entry["product"].strip()):
            raise ValueError("外设配置格式有误。")
        usb_ids(entry["usb_id"])
    return profiles


def candidates(kind, usb_id=None):
    """Enumerate interface descriptors only. Never open a receiver during setup."""
    vid, pid = usb_ids(usb_id) if usb_id is not None else (0, 0)
    matches = []
    for d in hid.enumerate(vid, pid):
        if (d.get("interface_number"), d.get("usage_page"), d.get("usage")) != INTERFACES[kind]:
            continue
        pair = d.get("vendor_id"), d.get("product_id")
        name = d.get("product_string")
        if (not all(pair) or (usb_id is not None and pair != (vid, pid)) or not d.get("path")
                or not isinstance(name, str) or not name.strip()):
            continue
        matches.append({"usb_id": "%04x:%04x" % pair, "product": name, "path": d["path"]})
    return matches


def receiver(kind, profile):
    if not profile:
        return None
    try:
        matches = [d for d in candidates(kind, profile["usb_id"])
                   if d["product"].casefold() == profile["product"].casefold()]
    except (OSError, ValueError):
        return None
    return matches[0] if len(matches) == 1 else None


def mouse_level(packet, receiver_vendor):
    if len(packet) < 13 or packet[0] not in (0x11, 0x12) or packet[1] not in (0x06, 0xf9):
        return None
    mask = 0xff if packet[1] == 0xf9 else 0
    status = bytes(value ^ mask for value in packet[2:13])
    # An idle receiver can echo the command or return an empty device identity.
    vendor = int.from_bytes(status[:2], "little")
    model = int.from_bytes(status[2:4], "little")
    if vendor in (receiver_vendor, 0x3837) and 0 < model < 0xffff and status[9] <= 100 and status[10] in (0, 1):
        return status[9]
    return None


def read_mouse(path, receiver_vendor):
    device = hid.device()
    try:
        device.open_path(path)
        for report, size in ((0x11, 21), (0x12, 65)):
            request = bytes([report, 0xf9]) + b"\xff" * (size - 2)
            # A second request fetches the radio reply; repeated reads can just echo the first request.
            for _ in range(3):
                if device.send_feature_report(request) != size:
                    break
                time.sleep(0.12)
                try:
                    percent = mouse_level(device.get_feature_report(report, size), receiver_vendor)
                except (OSError, ValueError):
                    continue
                if percent is not None:
                    return percent
    except (OSError, ValueError):
        pass
    finally:
        device.close()
    return None


def headset_level(packet, sequence):
    if (len(packet) >= 6 and packet[0] == 0xff and packet[1] == sequence
            and len(packet) == packet[2] + 4 and packet[3] == 0x0c
            and packet[-1] == 0xaa and packet[4] <= 100):
        return packet[4]
    return None


async def read_headset(product):
    matches = {}
    expected_name = (product + "-App").casefold()

    def discover(device, advertisement):
        if ((advertisement.local_name or "").casefold() == expected_name
                and 0xcc12 in advertisement.manufacturer_data):
            matches[device.address] = device

    async with BleakScanner(detection_callback=discover):
        await asyncio.sleep(2.5)
    if len(matches) != 1:
        return None

    async with BleakClient(next(iter(matches.values())), timeout=5, pair=False) as client:
        service = client.services.get_service(HEADSET_SERVICE)
        if service is None:
            return None
        command = service.get_characteristic(HEADSET_COMMAND)
        notify = service.get_characteristic(HEADSET_NOTIFY)
        if not command or not notify or "write" not in command.properties or "notify" not in notify.properties:
            return None
        sequence = secrets.randbelow(255) + 1
        reply = asyncio.get_running_loop().create_future()

        def receive(_, packet):
            percent = headset_level(packet, sequence)
            if percent is not None and not reply.done():
                reply.set_result(percent)

        await client.start_notify(notify, receive)
        try:
            await client.write_gatt_char(command, bytes([0xff, sequence, 2, 0xfa, 0x0c, 0xaa]), response=True)
            return await asyncio.wait_for(reply, 2)
        finally:
            await client.stop_notify(notify)


class BatterySamples(QThread):
    """Publish complete snapshots in the background, without delaying a minute frame."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.latest = None
        self.profiles = {}
        self.next_sample = 0
        self.headset_path = None
        self.next_headset = 0
        self.mouse_path = None
        self.mouse_seen = 0

    def sample_if_due(self):
        now = time.monotonic()
        if now >= self.next_sample and not self.isRunning():
            self.next_sample = now + 60
            self.start()

    def run(self):
        now = time.monotonic()
        try:
            profiles = load_profiles()
        except (OSError, ValueError, RecursionError):
            profiles = {}
        if profiles != self.profiles:
            self.profiles = profiles
            self.mouse_path = self.headset_path = None
            self.mouse_seen = self.next_headset = 0
        previous = self.latest or {}
        snapshot = {}
        mouse = receiver("mouse", profiles.get("mouse"))
        if mouse:
            level = read_mouse(mouse["path"], usb_ids(mouse["usb_id"])[0])
            old = previous.get("mouse", {})
            if level is not None:
                self.mouse_seen = now
            if (level is None and self.mouse_path == mouse["path"] and old.get("percent") is not None
                    and now - self.mouse_seen < 600):
                snapshot["mouse"] = {**old, "last_known": True}
            else:
                snapshot["mouse"] = self.reading("mouse", level)
        self.mouse_path = mouse["path"] if mouse else None

        headset = receiver("headset", profiles.get("headset"))
        if headset:
            if self.headset_path == headset["path"] and now < self.next_headset and "headset" in previous:
                snapshot["headset"] = previous["headset"]
            else:
                try:
                    level = asyncio.run(asyncio.wait_for(read_headset(headset["product"]), 12))
                except (BleakError, OSError, RuntimeError, TimeoutError):
                    level = None
                snapshot["headset"] = self.reading("headset", level)
                self.next_headset = now + (300 if level is not None else 60)
        self.headset_path = headset["path"] if headset else None
        self.latest = snapshot

    @staticmethod
    def reading(kind, percent):
        return {"name": kind, "percent": percent, "last_known": False,
                "read_at": datetime.now().astimezone().isoformat(timespec="seconds") if percent is not None else None}
