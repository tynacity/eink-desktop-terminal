import json
from datetime import date, timedelta
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class AgendaErrorTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)

    def invoke(self, *args):
        process = subprocess.run([sys.executable, str(Path(__file__).with_name("agendactl.py")),
                                  "--data-dir", str(self.data), *args], capture_output=True, encoding="utf-8")
        if process.returncode:
            self.assertEqual(process.stdout, "")
        return process.returncode, json.loads(process.stderr if process.returncode else process.stdout)

    def test_usage_empty_schedule_missing_item_and_import_errors(self):
        status, result = self.invoke("screen")
        self.assertEqual((status, result["state"]), (0, "not_configured"))
        self.assertNotIn("code", result)
        for args, exit_code, code in ((["bad-command"], 2, "INPUT-001"),
                                     (["event", "done", "9"], 1, "AGENDA-006"),
                                     (["import", str(self.data / "missing")], 1, "STORE-001")):
            with self.subTest(args=args):
                status, result = self.invoke(*args)
                self.assertEqual((status, result["code"]), (exit_code, code))
                self.assertTrue(result["action"])
                self.assertTrue(result["error"])
        source = self.data / "bad.json"
        source.write_text("{", encoding="utf-8")
        self.assertEqual(self.invoke("import", str(source))[1]["code"], "AGENDA-004")
        self.assertFalse((self.data / "timetable.sqlite3").exists())

    def test_add_with_or_without_date_uses_existing_task_and_calendar_commands(self):
        code, plain = self.invoke("add", "绘图练习")
        self.assertEqual((code, plain["text"]), (0, "绘图练习"))
        first = date.today() + timedelta(days=7)
        args = ("add", "绘图练习", "--at", f"{first} 09:00", "--repeat", "progress", "--steps", "20")
        code, dated = self.invoke(*args)
        self.assertEqual((code, dated["title"]), (0, "D1 · 绘图练习"))
        self.invoke("event", "done", dated["id"])
        next_day = self.invoke("event", "list", "--date", str(first + timedelta(days=1)))[1]["events"]
        self.assertEqual(next_day[0]["title"], "D2 · 绘图练习")
        self.assertEqual(self.invoke("todo", "list")[1]["todos"], [plain])
        self.assertEqual(self.invoke("add", "无日期", "--repeat", "monthly")[0], 1)

    def test_locked_and_damaged_databases_have_different_recovery_advice(self):
        path = self.data / "timetable.sqlite3"
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE timetable (id INTEGER, document TEXT)")
            db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.invoke("screen")[1]["code"], "STORE-003")
            db.rollback()
            db.execute("INSERT INTO timetable VALUES (1, '[]')")
            db.commit()
            self.assertEqual(self.invoke("screen")[1]["code"], "STORE-004")
        finally:
            db.close()
