import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from timetable import (ImportConflict, Timetable, change_lesson, database_path, day_record,
                       import_file, parse_date, read_store, screen_record)


def sample():
    return {
        "version": 1,
        "term": {"name": "测试学期", "first_week": 15, "last_week": 18, "start_date": "2026-11-30"},
        "periods": [["09:00", "09:50"], ["10:10", "11:00"], ["14:00", "14:50"]],
        "courses": [
            {"key": "am", "name": "早课", "weekday": 2, "first": 1, "last": 2, "room": "A"},
            {"key": "pm", "name": "午课", "weekday": 2, "first": 3, "last": 3, "room": "B"},
        ],
    }


class TimetableTests(unittest.TestCase):
    def test_vacation_countdown_uses_campus_dates_after_term_only(self):
        doc = sample()
        self.assertNotIn("days_until_vacation", screen_record(Timetable(doc), datetime(2026, 12, 28)))
        doc["term"]["vacation_start"] = "2027-01-03"
        table = Timetable(doc)
        for stamp, days in [("2026-12-27T23:59", None), ("2026-12-28T00:00", 6),
                            ("2026-12-31T15:59Z", 3), ("2026-12-31T16:00Z", 2),
                            ("2027-01-02T23:59", 1), ("2027-01-03T00:00", 0), ("2027-01-04T00:00", None)]:
            with self.subTest(stamp=stamp):
                result = screen_record(table, datetime.fromisoformat(stamp))
                self.assertEqual(result.get("days_until_vacation"), days)

    def test_screen_uses_confirmed_weeks_and_single_occurrence_adjustments(self):
        doc = sample()
        doc["changes"] = {"2026-12-01/am": {"date": "2026-12-02", "room": "C"},
                          "2026-12-01/pm": {"cancelled": True}}
        table = Timetable(doc)
        early = screen_record(table, datetime.fromisoformat("2026-11-28T10:00"))
        self.assertEqual((early["state"], early["week"], early["week_start"], early["week_end"]),
                         ("unrecorded", 15, "2026-11-30", "2026-12-06"))
        self.assertEqual([(row["date"], row["room"], row["cancelled"]) for row in early["lessons"]],
                         [("2026-12-01", "B", True), ("2026-12-02", "C", False)])
        self.assertEqual(early["next"]["date"], "2026-12-02")
        self.assertEqual([(x["date"], x["room"]) for x in early["upcoming_lessons"]],
                         [("2026-12-02", "C"), ("2026-12-08", "A"),
                          ("2026-12-08", "B"), ("2026-12-15", "A")])
        recess = screen_record(table, datetime.fromisoformat("2026-12-02T01:50+00:00"))
        self.assertEqual((recess["state"], recess["current"]["room"], recess["resume_at"], recess["today_count"]),
                         ("in_class", "C", None, 1))
        last = screen_record(table, datetime.fromisoformat("2026-12-27T12:00"))
        self.assertEqual((last["week"], last["today_count"], last["next"]), (18, 0, None))
        ended = screen_record(table, datetime.fromisoformat("2026-12-27T16:00+00:00"))
        self.assertEqual((ended["state"], ended["week"], ended["lessons"]), ("ended", None, []))
        self.assertEqual(screen_record(None, datetime.now())["state"], "not_configured")

    def test_confirmed_weeks_and_empty_days(self):
        table = Timetable(sample())
        self.assertEqual([row.date.isoformat() for row in table.lessons if row.course == "早课"],
                         ["2026-12-01", "2026-12-08", "2026-12-15", "2026-12-22"])
        for day, week, coverage in [("2026-11-29", None, "unrecorded"), ("2026-11-30", 15, "covered"),
                                    ("2026-12-27", 18, "covered"), ("2026-12-28", None, "ended")]:
            record = day_record(table, parse_date(day))
            self.assertEqual((record["week"], record["coverage"], record["lessons"]), (week, coverage, []))

    def test_continuous_class_and_next_course_boundaries(self):
        table = Timetable(sample())
        for stamp, state, current, later, period, resume in [
            ("2026-11-29T15:00", "unrecorded", None, "早课", None, None),
            ("2026-12-01T08:59", "free", None, "早课", None, None),
            ("2026-12-01T09:00", "in_class", "早课", "午课", 1, None),
            ("2026-12-01T09:50", "in_class", "早课", "午课", None, None),
            ("2026-12-01T10:09", "in_class", "早课", "午课", None, None),
            ("2026-12-01T02:10+00:00", "in_class", "早课", "午课", 2, None),
            ("2026-12-01T11:00", "free", None, "午课", None, None),
            ("2026-12-22T14:50", "free", None, None, None, None),
            ("2026-12-28T00:00", "ended", None, None, None, None),
        ]:
            with self.subTest(stamp=stamp):
                result = table.status(datetime.fromisoformat(stamp))
                self.assertEqual((result["state"], (result["current"] or {}).get("course"),
                                  (result["next"] or {}).get("course"), result["period"], result["resume_at"]),
                                 (state, current, later, period, resume))

    def test_individual_adjustments_survive_import_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            db, source = database_path(folder), Path(folder, "source.json")
            source.write_text(json.dumps(sample()), encoding="utf-8")
            import_file(db, source)
            uid = "2026-12-01/am"
            change_lesson(db, uid, {"date": "2026-12-02", "room": "C"})
            with self.assertRaises(ImportConflict):
                import_file(db, source)
            moved = read_store(db)
            self.assertEqual([row.course for row in moved.day(parse_date("2026-12-01"))], ["午课"])
            self.assertEqual([(row.id, row.room) for row in moved.day(parse_date("2026-12-02"))], [(uid, "C")])
            self.assertEqual(moved.day(parse_date("2026-12-08"))[0].room, "A")
            change_lesson(db, uid, {"cancelled": True})
            result = read_store(db).status(datetime.fromisoformat("2026-12-02T09:05"))
            self.assertIsNone(result["current"])
            self.assertEqual(result["next"]["date"], "2026-12-08")
            change_lesson(db, uid)
            self.assertEqual(read_store(db).day(parse_date("2026-12-01"))[0].room, "A")
            import_file(db, source)
            change_lesson(db, uid, {"room": "C"})
            restored = change_lesson(db, uid, {"room": "A"})
            self.assertFalse(restored.day(parse_date("2026-12-01"))[0].changed)

    def test_failed_adjustments_preserve_previous_arrangement(self):
        with tempfile.TemporaryDirectory() as folder:
            db, source = database_path(folder), Path(folder, "source.json")
            source.write_text(json.dumps(sample()), encoding="utf-8")
            original = import_file(db, source)
            for delta in ({"first": 3, "last": 3}, {"date": "2026-12-28"}, {"first": 2, "last": 1}):
                with self.assertRaises(ValueError):
                    change_lesson(db, "2026-12-01/am", delta)
                self.assertEqual(read_store(db).lessons, original.lessons)


if __name__ == "__main__":
    unittest.main()
