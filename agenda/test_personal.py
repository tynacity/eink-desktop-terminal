from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from personal import events_on, personal_summary, read_events, write_event


class PersonalAgendaTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "events.sqlite3")

    def test_appointments_across_midnight_and_deadline_at_midnight(self):
        evening = write_event(self.path, {"title": "晚间讨论", "start": "2026-11-30 23:00",
                                          "end": "2026-12-01 00:30"})
        write_event(self.path, {"title": "晚课", "start": "2026-11-30 22:00", "end": "2026-12-01 00:00"})
        due = write_event(self.path, {"title": "交作业", "kind": "deadline", "start": "2026-11-30T16:00+00:00"})
        items = read_events(self.path)
        self.assertEqual([i["title"] for i in events_on(items, date(2026, 12, 1))], ["晚间讨论", "交作业"])
        at_midnight = personal_summary({}, items, datetime.fromisoformat("2026-11-30T16:00+00:00"))
        self.assertEqual(at_midnight["featured_event"]["id"], evening["id"])
        self.assertEqual(at_midnight["event_note"]["label"], "现在截止")
        after = personal_summary({}, items, datetime.fromisoformat("2026-12-01T00:30"))
        self.assertEqual((after["featured_event"]["id"], after["featured_event"]["label"]), (due["id"], "已过截止时间"))
        write_event(self.path, {"done": True}, due["id"])
        self.assertEqual(personal_summary({}, read_events(self.path), datetime.fromisoformat("2026-12-01T00:31")), {})

    def test_courses_and_personal_items_share_the_headline(self):
        event = write_event(self.path, {"title": "见面", "start": "2026-12-01 08:30", "place": "西门"})
        course = {"date": "2026-12-01", "start": "09:00"}
        moment = datetime.fromisoformat("2026-12-01T08:00")
        def summary(status):
            return personal_summary(status, read_events(self.path), moment)
        self.assertEqual(summary({"next": course})["featured_event"]["title"], "见面")
        write_event(self.path, {"start": "2026-12-01 09:00"}, event["id"])
        self.assertNotIn("featured_event", summary({"next": course}))
        self.assertEqual(summary({"current": course})["event_note"]["place"], "西门")

    def test_partial_edits_and_failed_writes_preserve_data(self):
        self.assertEqual(read_events(self.path), [])
        self.assertFalse(self.path.exists())
        item = write_event(self.path, {"title": "讨论", "start": "2026-12-02 14:00", "end": "2026-12-02 15:30"})
        uid = item["id"]
        write_event(self.path, {"done": True}, uid)
        edited = write_event(self.path, {"place": "B202"}, uid)
        self.assertTrue(edited["done"])
        with self.assertRaises(ValueError):
            write_event(self.path, {"end": "2026-12-02 13:00"}, uid)
        self.assertEqual(read_events(self.path), [edited])
        write_event(self.path, {"done": False}, uid)
        self.assertFalse(read_events(self.path)[0]["done"])
        write_event(self.path, {}, uid, remove=True)
        with self.assertRaises(ValueError):
            write_event(self.path, {"title": "迟到的修改"}, uid)
        self.assertEqual(read_events(self.path), [])
