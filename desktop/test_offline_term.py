import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from agenda.timetable import database_path, import_file, change_lesson
from shared_todos import TodoStore
from offline_term import make_term, render_term, summary
from offline_transfer import device_action, pending_sync


class OfflineTermTests(unittest.TestCase):
    def test_large_desktop_list_matches_pending_only_online_and_offline_frames(self):
        from app_runtime import load_timetable
        import main as backend

        moment = datetime.fromisoformat("2026-12-01T08:00+08:00")
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "term.json"
            source.write_text(json.dumps({"version": 1, "term": {"name": "测试", "first_week": 1,
                "last_week": 1, "start_date": "2026-11-30"}, "periods": [["09:00", "09:50"]],
                "courses": [{"key": "a", "name": "早课", "room": "A", "weekday": 2, "first": 1, "last": 1}]}),
                encoding="utf8")
            import_file(database_path(folder), source)
            store = TodoStore(folder)
            for title in ("收好资料", "还书", "复习", "做实验", "画图", "检查", "交作业", "整理"):
                store.apply("add", text=title)
            store.apply("done", index=1)
            store.apply("done", index=2)
            record = load_timetable(moment, data_dir=folder)
            expected = ["复习", "做实验", "画图", "检查", "交作业", "整理"]
            self.assertEqual([r["text"] for r in record["todos"]], expected)
            packet = make_term(folder)
            self.assertEqual(summary(packet)["todos"], 6)
            native = render_term(packet, moment)[0]
            def online():
                return backend.render_dashboard({}, moment, style="timetable", timetable=record,
                                                todos=store.list()).tobytes()
            frame = online()
            store.apply("remove", index=1)
            store.apply("remove", index=1)
            self.assertEqual(native, render_term(make_term(folder), moment)[0])
            self.assertEqual(frame, online())
            store.apply("done", index=1)
            self.assertNotEqual(native, render_term(make_term(folder), moment)[0])
            self.assertNotEqual(frame, online())

    def test_link_checks_capability_and_device_status_does_not_reset_clock(self):
        with patch("main.serial_device") as serial, patch("main.handshake", return_value=True), \
             patch("main.require_transfers_enabled"), patch("main.query_day_state") as query, \
             patch("offline_transfer.time.time", return_value=1800000000):
            device = serial.return_value.__enter__.return_value
            settings = SimpleNamespace(baudrate=460800)
            def run(operation):
                return device_action({"operation": operation}, "port", settings, None, lambda: False)
            device.link_capable = False
            self.assertEqual(run("link")["status"], "unsupported")
            query.assert_not_called()
            device.link_capable = True
            query.return_value = {"link_mode": "auto", "playing": True}
            self.assertEqual(run("status")["link_mode"], "auto")
            query.assert_called_once_with(device)
            run("link")
            query.assert_called_with(device, "LINK 1800000000")
            run("unlink")
            query.assert_called_with(device, "LINKOFF")

    def test_duplicate_sync_skips_flash_and_a_replaced_package_is_preserved(self):
        with TemporaryDirectory() as tmp, patch("main.serial_device") as serial, \
             patch("main.handshake",return_value=True), patch("main.require_transfers_enabled"), \
             patch("main.query_day_state") as query, patch("offline_transfer.make_term",return_value=b"demo"), \
             patch("offline_transfer.summary",return_value={"from":"A","through":"B","courses":2}), \
             patch("offline_transfer.source_revision",return_value=[180,1]) as revision:
            peer=serial.return_value.__enter__.return_value
            peer.term_capable=True
            checksum=f"{zlib.crc32(b'demo'):08X}"
            query.return_value={"package_crc32":checksum}
            state=SimpleNamespace(path=Path(tmp)/"clock.json")
            settings=SimpleNamespace(baudrate=460800,interval=180)
            def send(request):
                return device_action(request,"test",settings,state,lambda:False)
            self.assertEqual(send({"operation":"sync"})["status"],"ok")
            peer.write.assert_not_called()
            self.assertIsNone(pending_sync(state,180))
            revision.return_value=[180,2]
            request=pending_sync(state,180)
            self.assertEqual(request["previous"],checksum)
            query.return_value={"package_crc32":"12345678"}
            self.assertEqual(send(request)["status"],"skipped")
            peer.write.assert_not_called()

    def test_weekend_endpoints_break_reschedule_and_saved_todos(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            source = directory / "table.json"
            source.write_text(json.dumps({
                "version": 1, "term": {"name":"测试", "first_week":15, "last_week":16,
                                         "start_date":"2026-11-30"},
                "periods":[["09:00","09:50"],["10:10","11:00"]],
                "courses":[{"key":"fri","name":"示例甲","room":"A","weekday":5,"first":1,"last":2},
                           {"key":"mon","name":"示例乙","room":"B","weekday":1,"first":1,"last":2}]}),
                encoding="utf8")
            path = database_path(directory)
            import_file(path, source)
            change_lesson(path,"2026-11-30/mon",{"cancelled":True})
            change_lesson(path,"2026-12-07/mon",{"room":"C"})
            original = make_term(directory)
            store = TodoStore(directory)
            store.apply("add",text="带书")
            packet = make_term(directory)
            self.assertEqual(packet,make_term(directory))
            self.assertEqual((summary(packet)["courses"],summary(packet)["todos"]),(3,1))
            scenes = [("11-29T21:00","unrecorded",None), ("12-04T09:55","in_class",15),
                      ("12-04T11:00","classes_finished",15), ("12-05T00:00","free",15),
                      ("12-06T23:59","free",15), ("12-07T00:00","next_class",16),
                      ("12-07T09:00","in_class",16), ("12-14T00:00","ended",None)]
            for stamp, state, week in scenes:
                at = datetime.fromisoformat("2026-"+stamp)
                frame, result = render_term(packet, at)
                self.assertEqual((result["state"],result["week"]),(state,week))
                self.assertEqual(len(frame),38880)
                self.assertNotEqual(frame,render_term(original,at)[0])
            with self.assertRaises(ValueError):
                render_term(packet[:-100],at)
