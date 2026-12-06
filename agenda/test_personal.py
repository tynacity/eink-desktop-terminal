from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agenda.recurrence import agenda_items
from personal import claim_reminders, events_on, personal_summary, read_checklist, read_events, screen_snapshot, write_event
from shared_todos import TodoStore


class PersonalAgendaTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "events.sqlite3")

    def test_schedule_existing_todo_atomically_and_deliver_single_reminder(self):
        store = TodoStore(self.path.parent)
        todo, = store.apply("add", text="还书")
        store.apply("done", uid=todo["id"])
        with self.assertRaises(ValueError):
            write_event(self.path, {"start": "2027-01-06 10:00", "repeat": "progress", "steps": 4}, from_todo=todo["id"])
        self.assertTrue(store.list()[0]["done"])
        self.assertEqual(read_events(self.path), [])
        result = write_event(self.path, {"start": "2027-01-06 10:00", "remind": True}, from_todo=todo["id"])
        self.assertTrue(result["done"])
        self.assertEqual(store.list(), [])
        now = datetime(2027, 1, 6, 10)
        self.assertEqual(claim_reminders(self.path, now), [])
        write_event(self.path, {"done": False}, result["id"])
        self.assertEqual([r["title"] for r in claim_reminders(self.path, now)], ["还书"])
        self.assertEqual(claim_reminders(self.path, now), [])
        write_event(self.path, {"start": "2027-01-07 10:00"}, result["id"])
        self.assertEqual(claim_reminders(self.path, now), [])
        self.assertEqual([r["id"] for r in claim_reminders(self.path, now + timedelta(days=1))], [result["id"]])

    def test_home_counts_the_full_checklist_before_selecting_six_screen_rows(self):
        at = datetime(2026, 12, 6, 19, 16)
        store = TodoStore(self.path.parent)
        timetable = self.path.with_name("timetable.sqlite3")
        deadline = write_event(self.path, {"title": "还书", "kind": "deadline", "start": "2026-12-07 18:00"})
        view = screen_snapshot(timetable, at)
        self.assertEqual(view["todo_counts"], {"pending": 1, "total": 1})
        self.assertEqual(view["todos"], [])
        self.assertEqual([item["id"] for item in view["agenda_events"]], [deadline["id"]])
        write_event(self.path, {"done": True}, deadline["id"])
        self.assertEqual(screen_snapshot(timetable, at)["todo_counts"], {"pending": 0, "total": 1})
        # A same-name undated task and D1 are separate items. Future D2..D20 do not exist yet.
        plain, = store.apply("add", text="还书")
        for number in range(6):
            store.apply("add", text=f"练习 {number}")
        store.apply("done", uid=plain["id"])
        first = write_event(self.path, {"title": "练习", "start": "2026-12-06 09:00", "repeat": "progress", "steps": 20})
        view = screen_snapshot(timetable, at)
        self.assertEqual(len(view["todos"]), 6)
        self.assertEqual(view["todo_counts"], {"pending": 7, "total": 9})
        write_event(self.path, {"done": True}, first["id"], now=at)
        self.assertEqual(screen_snapshot(timetable, at)["todo_counts"], {"pending": 7, "total": 10})

    def test_checklist_migrates_legacy_todos_alongside_existing_events_once(self):
        store = TodoStore(self.path.parent)
        write_event(self.path, {"title": "取书", "start": "2026-12-07 18:00"})
        store.legacy = self.path.with_name("settings.json")
        store.legacy.write_text('{"todos":[{"text":"带卡","done":false}]}', encoding="utf-8")
        at = datetime(2026, 12, 6, 19, 16)
        dated, todos = read_checklist(store, at)
        self.assertEqual([r["title"] for r in dated], ["取书"])
        self.assertEqual(todos, [{"id": 1, "text": "带卡", "done": False}])
        self.assertEqual(read_checklist(store, at), (dated, todos))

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

    def test_progress_waits_for_completion_and_retry_does_not_advance_twice(self):
        first = write_event(self.path, {"title": "绘图练习", "start": "2026-12-01 09:00",
                                        "repeat": "progress", "steps": 20})
        late = datetime(2026, 12, 4, 22, 30)
        path = self.path.with_name("timetable.sqlite3")
        self.assertEqual(screen_snapshot(path, late)["featured_event"]["title"], "D1 · 绘图练习")
        self.assertEqual([e["id"] for e in events_on(read_events(self.path), late.date(), today=late.date())],
                         [first["id"]])
        with ThreadPoolExecutor(2) as pool:
            writes = [pool.submit(write_event, self.path, {"done": True}, first["id"], now=late) for _ in range(2)]
            self.assertTrue(all(f.result()["done"] for f in writes))
        self.assertEqual(events_on(read_events(self.path), late.date(), today=late.date())[0]["completed_at"],
                         "2026-12-04T22:30")
        next_step = screen_snapshot(path, late)["featured_event"]
        self.assertEqual((next_step["title"], next_step["start"]), ("D2 · 绘图练习", "2026-12-05T09:00"))
        write_event(self.path, {"done": False}, first["id"])
        with self.assertRaises(ValueError):
            write_event(self.path, {"done": True}, next_step["id"])
        for n in range(1, 21):
            current = screen_snapshot(path, late + timedelta(days=n-1))["featured_event"]
            self.assertEqual(current["number"], n)
            write_event(self.path, {"done": True}, current["id"], now=late + timedelta(days=n-1))
        self.assertNotIn("featured_event", screen_snapshot(path, late + timedelta(days=20)))
        with self.assertRaises(ValueError):
            write_event(self.path, {"done": False}, first["id"])
        write_event(self.path, {"done": False}, current["id"])
        self.assertEqual(screen_snapshot(path, late + timedelta(days=25))["featured_event"]["number"], 20)

    def test_monthly_dates_restore_anchor_and_completion_is_per_month(self):
        first = write_event(self.path, {"title": "续费", "start": "2027-01-31 10:00", "repeat": "monthly"})
        def on_day(iso):
            return events_on(read_events(self.path), date.fromisoformat(iso))
        feb = on_day("2027-02-28")[0]
        self.assertEqual(on_day("2027-03-28"), [])
        self.assertEqual(on_day("2027-03-31")[0]["number"], 3)
        self.assertEqual(on_day("2028-02-29")[0]["start"], "2028-02-29T10:00")
        self.assertEqual(on_day("2026-12-31"), [])
        write_event(self.path, {"done": True}, feb["id"])
        self.assertFalse(on_day("2027-01-31")[0]["done"])
        self.assertTrue(on_day("2027-02-28")[0]["done"])
        self.assertFalse(on_day("2027-03-31")[0]["done"])
        write_event(self.path, {"title": "订阅续费"}, first["series_id"])
        self.assertEqual(on_day("2027-02-28")[0]["title"], "订阅续费")
        with self.assertRaises(ValueError):
            write_event(self.path, {"start": "2027-01-25 10:00"}, first["series_id"])
        write_event(self.path, {}, first["series_id"], remove=True)
        self.assertEqual(read_events(self.path), [])

    def test_reminders_survive_restarts_suppression_and_clock_changes(self):
        first = write_event(self.path, {"title": "练习", "start": "2026-12-01 09:00", "repeat": "progress", "steps": 2})
        month = write_event(self.path, {"title": "续费", "start": "2026-10-31 11:00", "repeat": "monthly"})
        now = datetime(2026, 12, 1, 9)
        with ThreadPoolExecutor(2) as pool:
            reads = [pool.submit(claim_reminders, self.path, now) for _ in range(2)]
            notices = [item for future in reads for item in future.result()]
        self.assertCountEqual([(r["title"], r["start"]) for r in notices],
                              [("D1 · 练习", "2026-12-01T09:00"), ("续费", "2026-11-30T11:00")])
        self.assertEqual(claim_reminders(self.path, now), [])
        self.assertEqual(claim_reminders(self.path, datetime(2026, 12, 2, 8, 59)), [])
        self.assertEqual([r["id"] for r in claim_reminders(self.path, datetime(2026, 12, 2, 9))], [first["id"]])
        self.assertEqual(claim_reminders(self.path, now), [])
        write_event(self.path, {"done": True}, first["id"], now=datetime(2026, 12, 2, 12))
        self.assertEqual(claim_reminders(self.path, datetime(2026, 12, 2, 23)), [])
        write_event(self.path, {"remind": False}, first["series_id"])
        self.assertEqual(claim_reminders(self.path, datetime(2026, 12, 31, 10, 59)), [])
        self.assertEqual([r["series_id"] for r in claim_reminders(self.path, datetime(2026, 12, 31, 11))],
                         [month["series_id"]])

    def test_early_monthly_completion_shows_next_unpaid_month(self):
        first = write_event(self.path, {"title": "续费", "start": "2027-01-31 10:00", "repeat": "monthly"})
        early = datetime(2027, 1, 20, 12)
        write_event(self.path, {"done": True}, first["id"], now=early)
        self.assertEqual(personal_summary({}, read_events(self.path), early)["featured_event"]["start"],
                         "2027-02-28T10:00")
        self.assertEqual(claim_reminders(self.path, datetime(2027, 1, 31, 10)), [])

    def test_mixed_items_at_same_minute_and_cross_midnight_monthly_event(self):
        write_event(self.path, {"title": "单次", "start": "2026-12-31 23:00"})
        write_event(self.path, {"title": "值班", "start": "2026-12-31 23:00", "end": "2027-01-01 01:00",
                                "repeat": "monthly", "remind": False})
        items = read_events(self.path)
        self.assertEqual([r["title"] for r in events_on(items, date(2027, 3, 1))], ["值班"])
        self.assertEqual([r["title"] for r in agenda_items(items, datetime(2026, 12, 1))], ["单次", "值班"])
        self.assertIn("featured_event", personal_summary({}, items, datetime(2026, 12, 31, 22)))
