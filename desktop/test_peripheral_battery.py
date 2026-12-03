from datetime import datetime
import unittest
from unittest.mock import AsyncMock, patch

from minute_refresh import MinuteQueue
import main as backend
from peripheral_battery import BatterySamples, ikf_level, mchose_level
from timetable_home import render_home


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

    def test_battery_changes_fit_a_minute_partial_and_stay_off_offline_pages(self):
        now = datetime(2026, 12, 3, 10)
        course = {"state": "free", "week": 15}
        def page(level, **options):
            return render_home({"batteries": {"mouse": {"percent": level}}}, now, course,
                               22, False, True, True, [], None, "", **options)
        unknown, empty, full = (page(level) for level in (None, 0, 100))
        ring = (404, 12, 449, 73)
        self.assertNotEqual(unknown.crop(ring).tobytes(), empty.crop(ring).tobytes())
        self.assertNotEqual(empty.crop(ring).tobytes(), full.crop(ring).tobytes())
        old, new = (backend.encode_image(p) for p in (empty, full))
        queue = MinuteQueue(0)
        queue.confirm("minute_full", old, "home", 0)
        self.assertEqual(queue.plan(new, "home", 60, 180), ("minute_partial", new))
        offline = render_home({}, now, course, 22, False, True, True, [], None, "", offline_synced_at=now)
        self.assertEqual(page(100, offline_synced_at=now).tobytes(), offline.tobytes())
