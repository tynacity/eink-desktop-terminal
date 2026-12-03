"""Battery telemetry for the A7-family USB receiver and iKF-V11 Max."""

import asyncio
from datetime import datetime
from fnmatch import fnmatchcase
import secrets
import time

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
import hid
from PySide6.QtCore import QThread


IKF_SERVICE = "000000fe-0000-1000-8000-00805f9b34fb"
IKF_COMMAND = "000000f1-0000-1000-8000-00805f9b34fb"
IKF_NOTIFY = "000000f2-0000-1000-8000-00805f9b34fb"


def receiver(vid, pid, interface, page, usage, product):
    try:
        matches = [d for d in hid.enumerate(vid, pid)
                   if (d["interface_number"], d["usage_page"], d["usage"]) == (interface, page, usage)
                   and fnmatchcase((d["product_string"] or "").casefold(), product)]
    except (OSError, ValueError):
        return None
    return matches[0] if len(matches) == 1 else None


def mchose_level(packet):
    if len(packet) < 13 or packet[0] not in (0x11, 0x12) or packet[1] not in (0x06, 0xf9):
        return None
    mask = 0xff if packet[1] == 0xf9 else 0
    status = bytes(value ^ mask for value in packet[2:13])
    # An idle receiver can echo the command or return an empty device identity.
    vendor = int.from_bytes(status[:2], "little")
    model = int.from_bytes(status[2:4], "little")
    if vendor in (0x5253, 0x3837) and 0 < model < 0xffff and status[9] <= 100 and status[10] in (0, 1):
        return status[9]
    return None


def read_mouse(path):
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
                    percent = mchose_level(device.get_feature_report(report, size))
                except (OSError, ValueError):
                    continue
                if percent is not None:
                    return percent
    except (OSError, ValueError):
        pass
    finally:
        device.close()
    return None


def ikf_level(packet, sequence):
    if (len(packet) >= 6 and packet[0] == 0xff and packet[1] == sequence
            and len(packet) == packet[2] + 4 and packet[3] == 0x0c
            and packet[-1] == 0xaa and packet[4] <= 100):
        return packet[4]
    return None


async def read_headset():
    matches = {}

    def discover(device, advertisement):
        if ((advertisement.local_name or "").casefold() == "ikf-v11 max-app"
                and 0xcc12 in advertisement.manufacturer_data):
            matches[device.address] = device

    async with BleakScanner(detection_callback=discover):
        await asyncio.sleep(2.5)
    if len(matches) != 1:
        return None

    async with BleakClient(next(iter(matches.values())), timeout=5, pair=False) as client:
        service = client.services.get_service(IKF_SERVICE)
        if service is None:
            return None
        command = service.get_characteristic(IKF_COMMAND)
        notify = service.get_characteristic(IKF_NOTIFY)
        if not command or not notify or "write" not in command.properties or "notify" not in notify.properties:
            return None
        sequence = secrets.randbelow(255) + 1
        reply = asyncio.get_running_loop().create_future()

        def receive(_, packet):
            percent = ikf_level(packet, sequence)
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
        previous = self.latest or {}
        snapshot = {}
        mouse = receiver(0x5253, 0x1020, 2, 0xff01, 1, "mchose *")
        if mouse:
            level = read_mouse(mouse["path"])
            old = previous.get("mouse", {})
            if level is not None:
                self.mouse_seen = now
            if (level is None and self.mouse_path == mouse["path"] and old.get("percent") is not None
                    and now - self.mouse_seen < 600):
                snapshot["mouse"] = {**old, "last_known": True}
            else:
                snapshot["mouse"] = self.reading(mouse, level)
        self.mouse_path = mouse["path"] if mouse else None

        headset = receiver(0x0d8c, 0x0334, 3, 0xff02, 2, "ikf-v11 max")
        if headset:
            if self.headset_path == headset["path"] and now < self.next_headset and "headset" in previous:
                snapshot["headset"] = previous["headset"]
            else:
                try:
                    level = asyncio.run(asyncio.wait_for(read_headset(), 12))
                except (BleakError, OSError, RuntimeError, TimeoutError):
                    level = None
                snapshot["headset"] = self.reading(headset, level)
                self.next_headset = now + (300 if level is not None else 60)
        self.headset_path = headset["path"] if headset else None
        self.latest = snapshot

    @staticmethod
    def reading(device, percent):
        return {"name": device["product_string"], "percent": percent, "last_known": False,
                "read_at": datetime.now().astimezone().isoformat(timespec="seconds") if percent is not None else None}
