import json
import os
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from agenda.planner import AgendaPane, EventDialog
from personal import read_events, write_event
from test_timetable import sample
from timetable import change_lesson, import_file


class CompactWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "timetable.sqlite3"
        source = self.path.with_suffix(".json")
        source.write_text(json.dumps(sample()), encoding="utf-8")
        import_file(self.path, source)
        clock = patch("agenda.planner.campus_now", return_value=datetime.fromisoformat("2026-12-01T09:49+08:00"))
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.window = AgendaPane(self.path, standalone=True)
        self.addCleanup(self.window.close)
        self.window.set_compact(True)
        self.window.show()
        self.qt.processEvents()

    def test_schedule_changes_during_continuous_class_use_live_data(self):
        w = self.window
        self.assertLess(w.width(), 500)
        self.assertEqual(w.compact_title.text(), "早课")
        self.assertIn("午课", w.compact_next.text())
        uid = "2026-12-01/am"
        change_lesson(self.path, uid, {"room": "临时教室"})
        change_lesson(self.path, uid, {"room": "新教室"})
        event = write_event(w.event_path, {"title": "还书", "start": "2026-12-01 11:20", "place": "图书馆"})
        self.clock.return_value = datetime.fromisoformat("2026-12-01T09:50+08:00")
        w.reload()
        self.assertEqual(w.compact_tag.text(), "正在上课")
        self.assertEqual(w.compact_title.text(), "早课")
        self.assertEqual(w.compact_place.text(), "新教室")
        self.assertIn("图书馆", w.compact_next.text())
        write_event(w.event_path, {"done": True}, event["id"])
        self.clock.return_value = datetime.fromisoformat("2026-12-01T10:10+08:00")
        w.reload()
        self.assertIn("正在上课", w.compact_tag.text())
        self.assertIn("午课", w.compact_next.text())

    def test_pin_week_navigation_and_unavailable_data(self):
        w = self.window
        w.pin.click()
        self.assertTrue(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        w.set_compact(False)
        self.assertFalse(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(w.week_grid.isVisible())
        self.assertGreaterEqual(w.width(), 780)
        w.set_compact(True)
        self.assertTrue(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        w.event_path.write_bytes(b"invalid database")
        w.reload()
        self.assertTrue(w.compact_warning.isVisible())
        self.assertIn("STORE-004", w.compact_warning.toolTip())
        self.assertEqual(w.compact_title.text(), "早课")

    def test_add_progress_in_dialog_check_in_week_and_deliver_once(self):
        w = self.window
        w.set_compact(False)
        dialog = EventDialog(w, self.clock.return_value.date())
        dialog.title_box.setText("绘图练习")
        dialog.repeat.setCurrentIndex(dialog.repeat.findData("progress"))
        self.assertEqual(dialog.steps.value(), 20)
        dialog.save()
        self.assertEqual(dialog.result(), dialog.DialogCode.Accepted)
        w.reload(force=True)
        first = w.week_grid.item(0, 2)
        self.assertEqual(first.text(), "D1 · 绘图练习")
        cell = w.week_grid.visualItemRect(first)
        QTest.mouseClick(w.week_grid.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(cell.left() + 9, cell.center().y()))
        self.qt.processEvents()
        self.assertEqual(w.week_grid.item(0, 2).checkState(), Qt.CheckState.Checked)
        self.assertEqual(w.week_grid.item(0, 3).text(), "D2 · 绘图练习")
        self.clock.return_value = datetime.fromisoformat("2026-12-02T12:00+08:00")
        with patch("agenda.planner.QSystemTrayIcon") as platform:
            platform.isSystemTrayAvailable.return_value = platform.supportsMessages.return_value = True
            tray = Mock()
            w.start_reminders(tray)
            w.check_reminders()
            w.check_reminders()
            tray.showMessage.assert_called_once()
            self.assertIn("D2 · 绘图练习", tray.showMessage.call_args.args[1])
        self.assertEqual(len(read_events(w.event_path)), 1)
