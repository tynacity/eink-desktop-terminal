from datetime import datetime
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

from minute_refresh import MinuteQueue
import main as backend
from peripheral_battery import BatterySamples, ikf_level, mchose_level
from timetable_home import draw_batteries, render_home


class PeripheralBatteryTests(unittest.TestCase):
    def test_mouse_distinguishes_real_percent_from_a_sleeping_receiver(self):
        reply = bytes.fromhex("11 f9 ac ad ee ff fa ff f8 fb f6 d2 ff d2")
        self.assertEqual(mchose_level(reply), 45)
        self.assertEqual(mchose_level(bytes.fromhex("12 06 53 52 11 00 05 00 07 04 09 00 00")), 0)
        self.assertIsNone(mchose_level(bytes.fromhex("11 f9") + b"\xff" * 19))
        self.assertIsNone(mchose_level(reply[:11]))
        self.assertIsNone(mchose_level(reply[:11] + b"\x00" + reply[12:]))

    def test_headset_requires_matching_battery_notification(self):
        self.assertEqual(ikf_level(bytes.fromhex("ff 21 04 0c 3c 00 00 aa"), 0x21), 60)
        self.assertEqual(ikf_level(bytes.fromhex("ff 21 02 0c 00 aa"), 0x21), 0)
        for packet in ("ff 21 01 fe aa", "ff 22 02 0c 28 aa", "ff 21 04 0c 28 aa",
                       "ff 21 02 09 28 aa", "ff 21 02 0c ff aa"):
            self.assertIsNone(ikf_level(bytes.fromhex(packet), 0x21))

    def test_sleep_cache_expires_and_unplugging_clears_both_devices(self):
        sample = BatterySamples()
        mouse = {"path": b"mouse", "product_string": "MCHOSE A7 Ultra"}
        headset = {"path": b"headset", "product_string": "iKF-V11 Max"}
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
            icons.append(ring({"percent": 17}).crop((9, 8, 22, 23)).tobytes())
            self.assertEqual(icons[-1], ring({"percent": 100}).crop((9, 8, 22, 23)).tobytes())
            absent = rings({}).crop(box)
            self.assertEqual(absent.tobytes(), ring({"percent": None}).tobytes())
            self.assertEqual(absent.tobytes(), ring({"percent": 17, "last_known": True}).tobytes())
            self.assertNotIn(absent.tobytes(), bands)
            self.assertTrue(all(absent.getpixel((i, 0)) for i in range(31)))
            self.assertTrue(any(not ring({"percent": 0}).getpixel((i, 0)) for i in range(31)))
            self.assertTrue(all(absent.getpixel((i, 30 - i)) == 0 for i in range(5, 26)))
        self.assertNotEqual(*icons)

    def test_footer_rings_update_on_partials_while_performance_waits_for_full(self):
        now = datetime(2026, 12, 3, 10)
        course = {"state": "free", "week": 15}

        def page(level, cpu=10, show_metrics=True, **options):
            return render_home({"cpu": cpu, "batteries": {"mouse": {"percent": level}}}, now, course,
                               22, False, True, show_metrics, [], None, "", **options)

        packed = backend.encode_image
        old, new = page(None), page(17, cpu=99)
        self.assertEqual(old.crop((0, 0, 648, 421)).tobytes(), new.crop((0, 0, 648, 421)).tobytes())
        queue = MinuteQueue(0)
        queue.confirm("minute_full", packed(old), "home", 0)
        mode, payload = queue.plan(packed(new), "home", 60, 180)
        self.assertEqual((mode, payload), ("minute_partial", packed(page(17))))
        self.assertNotEqual(payload, packed(new))
        queue.confirm(mode, payload, "home", 60)
        self.assertEqual(queue.plan(packed(page(20, cpu=99)), "home", 120, 180), ("unchanged", None))
        self.assertEqual(queue.plan(packed(page(None)), "home", 120, 180), ("minute_partial", packed(old)))

        area = (544, 432, 624, 464)
        rings = new.crop(area).tobytes()
        self.assertEqual(page(17, show_metrics=False).crop(area).tobytes(), rings)
        offline = page(17, offline_synced_at=now)
        self.assertEqual(offline.crop(area).convert("L").getextrema(), (255, 255))
        self.assertEqual(offline.tobytes(), page(None, offline_synced_at=now).tobytes())
