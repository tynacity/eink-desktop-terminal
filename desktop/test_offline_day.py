import json
from datetime import date, datetime
from pathlib import Path
import subprocess
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
import zlib
from unittest.mock import MagicMock, patch

from PIL import Image

from main import DeviceCooldown, FRAME_BYTES, send_frame
from offline_day import device_package, export_day, simulate
from offline_transfer import device_action


class OfflineDayTests(unittest.TestCase):
    def test_device_package_rejects_bad_pages_and_fits_real_flash_slots(self):
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / "day.einkday"
            minutes = [0, 840]
            def write(length):
                with ZipFile(archive, "w") as z:
                    z.writestr("manifest.json", json.dumps({"version": 1, "date": "2026-12-01",
                               "synced_at": "2026-12-01T10:00:00+08:00", "minutes": minutes}))
                    for m, n in zip(minutes, (FRAME_BYTES, length)):
                        z.writestr(f"{m:04d}.bin", bytes([m % 256]) * n)
            write(FRAME_BYTES)
            info = device_package(archive, 180, 18)[0]
            self.assertEqual(struct.unpack_from("<4sIII", info), (b"EDY1", 1796054400, 180, 2))
            self.assertEqual(struct.unpack_from("<II", info, 24),
                             (840, zlib.crc32(bytes([72]) * FRAME_BYTES)))
            self.assertEqual(info[32 + FRAME_BYTES:], bytes([72]) * FRAME_BYTES)
            with self.assertRaisesRegex(ValueError, "最多"):
                device_package(archive, 180, 1)
            write(FRAME_BYTES - 1)
            with self.assertRaisesRegex(ValueError, "尺寸"):
                device_package(archive, 180, 18)

    def test_disconnect_before_and_after_last_chunk_have_distinct_receipts(self):
        for chunk, status in ((9000, "not_sent"), (8192, "unconfirmed")):
            with self.subTest(chunk=chunk), patch("main.require_transfers_enabled"), patch("main.handshake", return_value=True), \
                 patch("main.serial_device") as serial, patch("offline_transfer.device_package") as package, \
                 patch("offline_transfer.secrets.randbits", return_value=4):
                package.return_value = bytes(chunk), {"date": "2026-12-01", "minutes": [0], "synced_at": "x"}
                peer = serial.return_value.__enter__.return_value
                peer.readline.side_effect = [b"DAYSTATE 0 0 0 - 0 0 - 0 18\n",
                                             b"DAYWRITE 4 0 8192\n", OSError("disconnected")]
                peer.write.side_effect = lambda data: len(data)
                result = device_action({"operation": "install", "package": "day.einkday"}, "COM9",
                                       MagicMock(interval=180), MagicMock(), lambda: False)
                self.assertEqual(result["status"], status)
                if status == "unconfirmed":
                    self.assertEqual(result["code"], "DAY-005")

    def test_online_handover_reads_actual_device_cooldown_before_sending(self):
        with patch("main.require_transfers_enabled"), patch("main.handshake", return_value=True), \
             patch("main.serial_device") as serial:
            peer = serial.return_value
            peer.readline.return_value = b"DAYSTATE 0 1796105000 1796054400 12345678 1796104800 1796104960 9A010203 140 18\n"
            with self.assertRaises(DeviceCooldown) as caught:
                send_frame("COM9", bytes(FRAME_BYTES))
            self.assertEqual(caught.exception.seconds, 140)
            peer.write.assert_called_once_with(b"DAYLIVE\n")

    def test_course_break_and_synced_todo_survive_without_the_agenda(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "agenda"
            cli = Path(__file__).resolve().parents[1] / "agenda/agendactl.py"
            seed = root / "sample.json"
            seed.write_text(json.dumps({
                "version": 1, "term": {"name": "测试学期", "first_week": 1, "last_week": 1,
                                        "start_date": "2035-11-26"},
                "periods": [["09:00", "09:50"], ["10:10", "11:00"]],
                "courses": [{"key": "studio", "name": "设计基础", "room": "A", "weekday": 1,
                             "first": 1, "last": 2}]}), encoding="utf8")
            def agenda(*args):
                return json.loads(subprocess.check_output([sys.executable, str(cli), "--data-dir", str(store),
                                                           *args], encoding="utf8"))
            agenda("import", str(seed))
            todo = agenda("todo", "add", "带笔记本")["todos"][0]
            agenda("todo", "done", str(todo["id"]))
            agenda("todo", "add", "带水杯")
            package = root / "monday.einkday"
            self.assertEqual(export_day(date(2035, 11, 26), package, store)["minutes"], [0, 540, 660])
            store.rename(root / "disconnected")
            frame = lambda h, m: simulate(package, datetime(2035, 11, 26, h, m))[0]
            before, during, gap, after = [frame(h, m) for h, m in [(8, 59), (9, 0), (9, 55), (11, 0)]]
            self.assertEqual(len({before, during, after}), 3)
            self.assertEqual(during, gap)
            page = Image.frombytes("1", (648, 480), gap)
            # The saved open task is first and the completed task has a filled box on the second row.
            self.assertTrue(page.getpixel((386, 281)))
            self.assertEqual(page.getpixel((386, 324)), 0)
            with self.assertRaisesRegex(ValueError, "只适用于"):
                simulate(package, datetime(2035, 11, 27, 9, 0))

    def test_reconnect_reports_what_was_displayed_while_changes_were_coalesced(self):
        with TemporaryDirectory() as tmp:
            package = Path(tmp) / "short.einkday"
            with ZipFile(package, "w") as z:
                minutes = [0, 540, 541, 542]
                z.writestr("manifest.json", json.dumps({"version": 1, "date": "2035-11-26",
                           "synced_at": "2035-11-25T20:00:00+08:00", "minutes": minutes}))
                for n, minute in enumerate(minutes):
                    z.writestr(f"{minute:04d}.bin", bytes([n]) * FRAME_BYTES)
            start = datetime(2035, 11, 26, 9, 0)
            frame, view = simulate(package, start.replace(minute=2, second=59), start_at=start)
            self.assertEqual((frame[0], view["retry_after_s"]), (1, 1))
            self.assertEqual(view["next_change_at"], "2035-11-26T09:03:00+08:00")
            frame, view = simulate(package, start.replace(minute=3), start_at=start)
            self.assertEqual((frame[0], view["retry_after_s"]), (3, 180))
            self.assertEqual(view["page_from"], "2035-11-26T09:02:00+08:00")
            self.assertEqual(view["displayed_at"], "2035-11-26T09:03:00+08:00")
