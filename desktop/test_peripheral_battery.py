import asyncio
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from minute_refresh import MinuteQueue
import main as backend
import peripheral_battery as battery
from peripheral_battery import BatterySamples, headset_level, mouse_level
from timetable_home import draw_batteries, render_home


class PeripheralBatteryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.profile = Path(folder, "peripherals.json")
        self.enterContext(patch.object(battery, "PROFILE_FILE", self.profile))

    def test_missing_invalid_and_empty_config_never_probes_devices(self):
        sample = BatterySamples()
        with patch.object(battery.hid, "enumerate") as scan, patch.object(battery, "BleakScanner") as ble:
            for raw in (None, "{}", "[]", "{", '{"mouse":null}', '{"other":{}}',
                        '{"headset":{"usb_id":"abcd:0000","product":"Test"}}',
                        '{"mouse":{"usb_id":"1234:5678","product":" "}}'):
                if raw is not None:
                    self.profile.write_text(raw, encoding="utf8")
                sample.run()
                self.assertEqual(sample.latest, {})
            scan.assert_not_called()
            ble.assert_not_called()

    def test_only_one_exact_local_match_and_no_names_in_status(self):
        entry = {"usb_id": "1234:5678", "product": "Test Mouse"}
        self.profile.write_text(json.dumps({"mouse": entry}), encoding="utf8")
        device = dict(path=b"port", vendor_id=0x1234, product_id=0x5678, interface_number=2,
                      usage_page=0xff01, usage=1, product_string="TEST Mouse")
        sample = BatterySamples()
        with patch.object(battery.hid, "enumerate") as scan, patch.object(battery, "read_mouse") as read:
            for found in ([], [device, device], [dict(device, product_string="Test Mouse 2")],
                          [dict(device, product_id=1)], [dict(device, usage=2)], [dict(device, usage_page=1)],
                          [dict(device, interface_number=1)]):
                scan.return_value = found
                sample.run()
                self.assertEqual(sample.latest, {})
            read.assert_not_called()
            scan.return_value = [device]
            read.return_value = 50
            sample.run()
            read.assert_called_once_with(b"port", 0x1234)
            self.assertEqual(sample.latest["mouse"]["percent"], 50)
            self.assertNotIn("Test Mouse".casefold(), json.dumps(sample.latest).casefold())
            self.profile.write_text("{}", encoding="utf8")
            sample.run()
            self.assertEqual(sample.latest, {})
            read.assert_called_once()

    def test_headset_needs_exact_advertisement_unique_address_and_correct_service(self):
        def seen(address, name="Test Audio-App", manufacturer=0xcc12):
            return SimpleNamespace(address=address), SimpleNamespace(local_name=name, manufacturer_data={manufacturer: b""})

        def scanner(detection_callback):
            for device, adv in adverts:
                detection_callback(device, adv)
            return AsyncMock()

        with patch.object(battery, "BleakScanner", side_effect=scanner), \
             patch.object(battery.asyncio, "sleep", new=AsyncMock()), patch.object(battery, "BleakClient") as client:
            for adverts in ([], [seen("a", name="Other-App")], [seen("a", manufacturer=1)], [seen("a"), seen("b")]):
                self.assertIsNone(asyncio.run(battery.read_headset("Test Audio")))
            client.assert_not_called()
            adverts = [seen("a"), seen("a", name="test audio-app")]
            peer = client.return_value.__aenter__.return_value
            peer.services = MagicMock()
            peer.services.get_service.return_value = None
            self.assertIsNone(asyncio.run(battery.read_headset("Test Audio")))
            peer.write_gatt_char.assert_not_called()
            service = MagicMock()
            peer.services.get_service.return_value = service
            service.get_characteristic.return_value.properties = ["notify"]
            self.assertIsNone(asyncio.run(battery.read_headset("Test Audio")))
            peer.write_gatt_char.assert_not_called()
            service.get_characteristic.return_value.properties = ["notify", "write"]
            async def reply(_, data, response):
                peer.start_notify.call_args.args[1](None, bytes([0xff, data[1], 2, 0x0c, 48, 0xaa]))
            peer.write_gatt_char.side_effect = reply
            self.assertEqual(asyncio.run(battery.read_headset("Test Audio")), 48)
            peer.stop_notify.assert_awaited_once()

    def test_mouse_distinguishes_real_percent_from_a_sleeping_receiver(self):
        reply = bytes.fromhex("11 f9 cb ed fe ff ff ff ff ff ff d2 ff")
        self.assertEqual(mouse_level(reply, 0x1234), 45)
        self.assertIsNone(mouse_level(reply, 0x4567))
        self.assertEqual(mouse_level(bytes.fromhex("12 06 34 12 01 00 00 00 00 00 00 00 00"), 0x1234), 0)
        self.assertIsNone(mouse_level(bytes.fromhex("11 f9") + b"\xff" * 19, 0x1234))
        self.assertIsNone(mouse_level(reply[:11], 0x1234))
        self.assertIsNone(mouse_level(reply[:11] + b"\x00" + reply[12:], 0x1234))

    def test_headset_requires_matching_battery_notification(self):
        self.assertEqual(headset_level(bytes.fromhex("ff 21 04 0c 3c 00 00 aa"), 0x21), 60)
        self.assertEqual(headset_level(bytes.fromhex("ff 21 02 0c 00 aa"), 0x21), 0)
        for packet in ("ff 21 01 fe aa", "ff 22 02 0c 28 aa", "ff 21 04 0c 28 aa",
                       "ff 21 02 09 28 aa", "ff 21 02 0c ff aa"):
            self.assertIsNone(headset_level(bytes.fromhex(packet), 0x21))

    def test_sleep_cache_expires_and_unplugging_clears_both_devices(self):
        sample = BatterySamples()
        mouse = {"path": b"mouse", "usb_id": "1234:5678", "product": "Test Mouse"}
        headset = {"path": b"headset", "usb_id": "4567:0001", "product": "Test Audio"}
        with patch("peripheral_battery.receiver", side_effect=[mouse, headset] * 3 + [None, None]), \
             patch("peripheral_battery.read_mouse", side_effect=[53, None, None]), \
             patch("peripheral_battery.read_headset", new=AsyncMock(side_effect=[80, None])) as ear, \
             patch("peripheral_battery.time") as clock:
            clock.monotonic.side_effect = [1000, 1060, 1601, 1661]
            sample.run()
            self.assertEqual(sample.latest["headset"]["percent"], 80)
            sample.run()
            self.assertEqual((sample.latest["mouse"]["percent"], sample.latest["mouse"]["last_known"]), (53, True))
            self.assertEqual(ear.await_count, 1)
            sample.run()
            self.assertIsNone(sample.latest["mouse"]["percent"])
            self.assertIsNone(sample.latest["headset"]["percent"])
            sample.run()
            self.assertEqual(sample.latest, {})

    def test_ten_charge_bands_and_a_distinct_slash_for_missing_readings(self):
        def rings(devices):
            page = Image.new("1", (648, 480), 1)
            draw_batteries(page, devices)
            return page

        boxes = {"headset": (551, 433, 582, 464), "mouse": (592, 433, 623, 464)}
        icons = []
        for key, box in boxes.items():
            def ring(reading):
                return rings({key: reading}).crop(box)

            bands = [ring({"percent": p}).tobytes() for p in range(101)]
            self.assertEqual(len(set(bands)), 11)  # Empty plus ten nonzero ranges.
            for low in range(1, 101, 10):
                self.assertEqual(len(set(bands[low:low + 10])), 1)
            icons.append(ring({"percent": 64}).crop((9, 8, 22, 23)).tobytes())
            self.assertEqual(icons[-1], ring({"percent": 100}).crop((9, 8, 22, 23)).tobytes())
            absent = rings({}).crop(box)
            self.assertEqual(absent.tobytes(), ring({"percent": None}).tobytes())
            self.assertEqual(absent.tobytes(), ring({"percent": 64, "last_known": True}).tobytes())
            self.assertNotIn(absent.tobytes(), bands)
            self.assertTrue(all(absent.getpixel((i, 0)) for i in range(31)))
            self.assertTrue(any(not ring({"percent": 0}).getpixel((i, 0)) for i in range(31)))
            self.assertTrue(all(absent.getpixel((i, 30 - i)) == 0 for i in range(5, 26)))
        self.assertNotEqual(*icons)

    def test_footer_rings_update_on_partials_while_performance_waits_for_full(self):
        now = datetime(2035, 11, 29, 10)
        course = {"state": "free", "week": 10}

        def page(level, cpu=10, show_metrics=True, **options):
            return render_home({"cpu": cpu, "batteries": {"mouse": {"percent": level}}}, now, course,
                               22, False, True, show_metrics, [], None, "", **options)

        packed = backend.encode_image
        old, new = page(None), page(64, cpu=99)
        self.assertEqual(old.crop((0, 0, 648, 421)).tobytes(), new.crop((0, 0, 648, 421)).tobytes())
        queue = MinuteQueue(0)
        queue.confirm("minute_full", packed(old), "home", 0)
        mode, payload = queue.plan(packed(new), "home", 60, 180)
        self.assertEqual((mode, payload), ("minute_partial", packed(page(64))))
        self.assertNotEqual(payload, packed(new))
        queue.confirm(mode, payload, "home", 60)
        self.assertEqual(queue.plan(packed(page(70, cpu=99)), "home", 120, 180), ("unchanged", None))
        self.assertEqual(queue.plan(packed(page(None)), "home", 120, 180), ("minute_partial", packed(old)))

        area = (544, 432, 624, 464)
        rings = new.crop(area).tobytes()
        self.assertEqual(page(64, show_metrics=False).crop(area).tobytes(), rings)
        offline = page(64, offline_synced_at=now)
        self.assertEqual(offline.crop(area).convert("L").getextrema(), (255, 255))
        self.assertEqual(offline.tobytes(), page(None, offline_synced_at=now).tobytes())
