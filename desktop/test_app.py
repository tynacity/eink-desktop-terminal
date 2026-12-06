"""Exercise real Qt worker completion and desktop scheduling without hardware."""

from contextlib import ExitStack
from datetime import datetime
import os
from pathlib import Path
import json
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import time
import unittest
import zlib
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QLockFile, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app
import einkctl
from codex_events import Snapshot
from app_runtime import RefreshState, Settings
import main as backend

qt_app = QApplication.instance() or QApplication([])
qt_app.setQuitOnLastWindowClosed(False)


class DesktopControlTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = Path(self.stack.enter_context(TemporaryDirectory()))
        self.image = folder / "image.png"
        Image.new("1", (648, 480), 1).save(self.image)
        settings = Settings(image=str(self.image))
        self.state = RefreshState(folder / "state.json")
        for target, value in (
            ("app.DATA_DIR", folder), ("app.LOG_FILE", folder / "app.log"),
            ("app_runtime.DRAFT_FILE", folder / "preview.png"),
            ("main.OUTPUT", folder / "confirmed.png"),
            ("main.WATCH_LOCK", folder / "watcher.lock"),
            ("main.STOP_FILE", folder / "watcher.stop"),
        ):
            self.stack.enter_context(patch(target, value))
        self.stack.enter_context(patch.object(Settings, "load", return_value=settings))
        self.stack.enter_context(patch.object(app, "TodoStore", return_value=app.TodoStore(folder)))
        self.stack.enter_context(patch.object(app, "login_startup_enabled", return_value=False))
        self.startup_writer = self.stack.enter_context(patch.object(app, "set_login_startup"))
        save_settings = Settings.save
        self.stack.enter_context(patch.object(Settings, "save", lambda value: save_settings(value, folder / "settings.json")))
        self.stack.enter_context(patch.object(backend, "collect_status", return_value={
            "cpu": 10, "gpu": 20, "ram": 30, "threads": 8,
            "ram_used": 4, "ram_total": 16, "gpu_temperature": 40,
        }))
        self.stack.enter_context(patch.object(app, "RefreshState", return_value=self.state))
        self.stack.enter_context(patch.object(backend, "resolve_port", return_value="COM9"))
        self.stack.enter_context(patch.object(backend.list_ports, "comports", return_value=[]))
        self.sender = self.stack.enter_context(patch.object(backend, "send_frame", side_effect=self.send))
        self.stack.enter_context(patch("app_runtime.device_action", return_value={"status": "unsupported"}))
        self.window = app.MainWindow(start_enabled=False)
        self.addCleanup(self.cleanup_window)
        self.pump_until(lambda: self.window.worker is None and self.window.preview_payload is not None
                        and not self.window.image_preview_timer.isActive())

    @staticmethod
    def send(*args, on_payload_start, should_abort=None, follow_home=False):
        on_payload_start()
        return 2.5

    def pump_until(self, condition):
        deadline = time.monotonic() + 4
        while not condition() and time.monotonic() < deadline:
            qt_app.processEvents()
            time.sleep(0.01)
        self.assertTrue(condition(), "Qt task failed to finish")

    def cleanup_window(self):
        self.window.automatic = False
        self.window.timer.stop()
        self.window.image_preview_timer.stop()
        if self.window.worker is not None:
            self.window.worker.requestInterruption()
            self.window.worker.wait(4000)
            qt_app.processEvents()
        self.window.release_transport()
        self.window.tray.hide()
        self.window.deleteLater()
        qt_app.processEvents()

    def test_preview_start_and_stop_restart_do_not_bypass_cooldown(self):
        self.sender.assert_not_called()
        self.window.start_updates()
        self.pump_until(lambda: self.window.update_count == 1 and self.window.worker is None)
        self.assertFalse(self.window.send_button.isEnabled())
        self.window.stop_updates()
        self.assertIsNone(self.window.transport_lock)
        self.window.send_once()
        self.window.start_updates()
        QTest.qWait(60)
        self.assertEqual(self.sender.call_count, 1)
        self.assertGreaterEqual(self.state.remaining(), 179)

    def test_follow_contacts_board_during_cooldown_and_pause_holds_the_screen(self):
        w = self.window
        w.settings.dashboard_style = "timetable"
        w.settings.refresh = "minute"
        self.state.hold(180)
        contacts = []

        def contact(request, port, *_):
            contacts.append((request["operation"], port))
            return {"status": "ok", "link_mode": "follow" if request["operation"] == "link" else "off"}

        with patch("app_runtime.device_action", side_effect=contact):
            w.start_updates()
            self.pump_until(lambda: w.worker is None and len(contacts) == 1)
            w.check_ejected_port(None)
            w.check_ejected_port("COM9")
            w.tick()
            self.pump_until(lambda: w.worker is None and len(contacts) == 2)
            w.stop_updates()
            self.pump_until(lambda: w.worker is None and len(contacts) == 3)
            w.tick()
        self.assertEqual(contacts, [("link", "COM9"), ("link", "COM9"), ("unlink", "COM9")])
        self.assertGreater(self.state.remaining(), 0)
        self.sender.assert_not_called()

    def test_eject_drains_active_frame_blocks_all_sends_and_restores_follow(self):
        entered, finish = threading.Event(), threading.Event()
        def send(*args, on_payload_start, **kwargs):
            on_payload_start()
            entered.set()
            if not finish.wait(3):
                raise AssertionError("Frame did not finish")
            return 2.5
        self.sender.side_effect = send
        w = self.window
        with patch.object(backend, "sleep_display") as sleep:
            w.start_updates()
            self.pump_until(entered.is_set)
            w.eject_button.click()
            self.assertEqual(w.cli_status()["status"], "ejecting")
            sleep.assert_not_called()
            self.assertFalse(w.resume_button.isEnabled())
            replies = []
            w.control_from_cli({"command": "eject"}, replies.append)
            for cmd in ("follow", "refresh", "queue", "restore", "takeover"):
                w.control_from_cli({"command": cmd}, replies.append)
                self.assertEqual(replies.pop()["code"], "CTL-010")
            w.push_from_cli(bytes(backend.FRAME_BYTES), replies.append)
            self.assertEqual(replies.pop()["code"], "CTL-010")
            finish.set()
            self.pump_until(lambda: bool(replies))
            self.assertTrue(replies[0]["safe_to_unplug"])
            self.assertEqual(w.update_count, 1)
            sleep.assert_called_once_with("COM9", w.settings.baudrate)
            with backend.acquire_watch_lock():
                self.assertEqual(w.cli_status()["status"], "safe_to_unplug")
            w.resume_button.click()
            self.assertTrue(w.automatic)
            self.assertGreater(self.state.remaining(), 0)
            self.assertEqual(self.sender.call_count, 1)

    def test_failed_eject_survives_restart_and_requires_explicit_resume(self):
        w = self.window
        with patch.object(backend, "sleep_display", side_effect=TimeoutError("No SLEEPING")):
            replies = []
            w.eject(replies.append)
            self.pump_until(lambda: bool(replies))
            self.assertFalse(replies[0]["safe_to_unplug"])
            self.assertEqual(w.cli_status()["status"], "eject_unconfirmed")
        w.settings.start_updates = True
        other = app.MainWindow(initial_preview=False)
        try:
            QTest.qWait(160)
            self.assertFalse(other.automatic)
            self.assertFalse(other.send_button.isEnabled())
            self.assertTrue(other.preview_button.isEnabled())
            with patch.object(backend, "sleep_display"):
                other.eject_button.click()
                self.pump_until(lambda: other.removal == "safe_to_unplug")
            with patch.object(backend, "resolve_port", side_effect=backend.serial.SerialException("unplugged")):
                self.assertFalse(other.cli_status()["safe_to_unplug"])
                other.resume_button.click()
                self.assertTrue(backend.removal_record()["blocked"])
            other.resume_button.click()
            self.assertIsNone(other.removal)
            self.assertFalse(other.automatic)
            self.sender.assert_not_called()
        finally:
            other.timer.stop()
            other.tray.hide()
            other.deleteLater()

    def test_eject_cancels_queued_image_without_replaying_it_on_resume(self):
        w = self.window
        self.state.hold(60)
        self.assertEqual(w.submit_image(bytes(backend.FRAME_BYTES)), "accepted")
        self.assertEqual(w.pending_kind, "image")
        with patch.object(backend, "sleep_display"):
            w.eject_button.click()
            self.pump_until(lambda: w.removal == "safe_to_unplug")
        self.assertFalse(w.pending_kind)
        w.resume_button.click()
        self.state.hold(0)
        w.tick()
        self.assertFalse(w.automatic)
        self.assertIsNone(w.worker)
        self.sender.assert_not_called()

    def test_overview_controls_stay_legible_when_window_shrinks(self):
        w = self.window
        w.setStyleSheet(app.STYLE)
        w.open_page("device")
        w.show()
        w.confirmed_label.setText("2026-01-02 08:30:00\n耗时 2.50 秒 · 本次已更新 3 次")
        for width, height in ((1220, 850), (860, 560)):
            w.resize(width, height)
            qt_app.processEvents()
            controls = [w.auto_button, w.send_button, w.preview_button, w.return_button,
                        w.confirmed_label, w.summary]
            for widget in controls:
                needed = widget.heightForWidth(widget.width()) if widget.hasHeightForWidth() else widget.sizeHint().height()
                self.assertGreaterEqual(widget.height(), needed)
            for before, after in zip(controls, controls[1:]):
                if before.y() == after.y():
                    self.assertGreater(after.x() - before.geometry().right(), 2)
                else:
                    self.assertGreater(after.y() - before.geometry().bottom(), 2)
            self.assertEqual(w.control_scroll.horizontalScrollBar().maximum(), 0)
            self.assertLess(w.screen.geometry().bottom(), w.preview_caption.y())
        bar = w.control_scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum())
        export = next(b for b in w.control_scroll.findChildren(app.QPushButton) if b.text() == "导出当前预览")
        pos = export.mapTo(w.control_scroll.viewport(), export.rect().bottomRight())
        self.assertTrue(w.control_scroll.viewport().rect().contains(pos))

    def test_busy_timetable_keeps_confirmed_frame_until_automatic_retry(self):
        self.window.settings.dashboard_style = "timetable"
        lesson = {"date": "2026-11-30", "course": "版画入门", "room": "纸艺室",
                  "start": "09:15", "end": "11:00"}
        first = {"state": "free", "next": lesson}
        updated = {"state": "free", "next": {**lesson, "room": "陶艺室"}}
        busy = sqlite3.OperationalError("database is locked")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch("app_runtime.load_timetable", side_effect=[first, busy, updated]):
            self.window.start_updates()
            self.pump_until(lambda: self.window.worker is None)
            previous = backend.OUTPUT.read_bytes()
            confirmed_crc = self.state.last_crc32

            self.state.deadline = time.monotonic()
            self.window.tick()
            self.pump_until(lambda: self.window.worker is None)
            self.assertEqual(self.sender.call_count, 1)
            self.assertEqual(backend.OUTPUT.read_bytes(), previous)
            self.assertEqual(self.state.last_crc32, confirmed_crc)
            self.assertEqual(self.state.remaining(), 0)
            self.assertIn("占用", self.window.notice.text())
            self.assertEqual(self.window.cli_status()["last_issue"]["code"], "STORE-003")
            self.assertTrue(self.window.automatic)
            self.window.tick()
            self.assertIsNone(self.window.worker)

            self.window.retry_at = time.monotonic()
            self.window.tick()
            self.pump_until(lambda: self.window.worker is None)
            self.assertEqual(self.sender.call_count, 2)
            self.assertNotEqual(self.state.last_crc32, confirmed_crc)
            self.assertNotIn("last_issue", self.window.cli_status())
            self.assertGreater(self.state.remaining(), 0)

    def test_external_watcher_prevents_gui_sending(self):
        with backend.acquire_watch_lock():
            self.window.start_updates()
            self.window.send_once()
            self.assertFalse(self.window.automatic)
            self.sender.assert_not_called()
        self.assertIn("另一个程序", self.window.notice.text())

    def test_cooldown_renders_only_latest_codex_state(self):
        self.state.hold(180)
        monitor = SimpleNamespace(project=Path("project"), ready=threading.Event(), latest=Snapshot())
        monitor.ready.set()
        self.window.codex_monitor = monitor
        self.window.follow_codex()
        for state in ("working", "confirm", "working", "idle"):
            monitor.latest = Snapshot(state, "thread", detail="本机 Codex 会话")
            self.window.show_codex(monitor.latest)
            self.assertIn(backend.CODEX_LABELS[state], self.window.codex_label.text())
            self.window.tick()
            self.sender.assert_not_called()
        self.state.deadline = time.monotonic()  # Only the isolated test clock advances.
        self.window.tick()
        self.pump_until(lambda: self.window.worker is None)
        self.sender.assert_called_once()
        self.assertEqual(self.state.last_codex_state, "idle")
        with Image.open(backend.OUTPUT) as frame, Image.open(
                Path(__file__).resolve().parent / "avatars" / "idle.png") as avatar:
            self.assertEqual(frame.crop((449, 14, 505, 70)).tobytes(), avatar.tobytes())

    def test_cli_subprocess_pushes_through_open_panel(self):
        folder = app.DATA_DIR
        instance = QLockFile(str(folder / "control-panel.lock"))
        self.assertTrue(instance.tryLock(0))
        self.addCleanup(instance.unlock)
        server = einkctl.listen_for_pushes(self.window, folder, self.window.push_from_cli)
        self.addCleanup(server.close)
        status_server = einkctl.listen_for_status(self.window, folder, self.window.cli_status)
        self.addCleanup(status_server.close)
        # Use an isolated IPC endpoint; this child must never open a serial port.
        entry = ("import sys; from pathlib import Path; import einkctl as c; "
                 "c.DATA_DIR=Path(sys.argv.pop(1)); c.backend.WATCH_LOCK=c.DATA_DIR/'watcher.lock'; "
                 "c.backend.acquire_watch_lock=lambda: sys.exit(99); sys.exit(c.main())")
        cmd = [sys.executable, "-c", entry, str(folder)]
        push = ["push", str(self.image)]
        for args, expected_code, expected_status in ((["status"], 0, "ready"), (push, 0, "confirmed"),
                                                     (["status"], 0, "cooldown"), (push, 3, "cooldown")):
            child = subprocess.Popen(cmd + args, cwd=Path(__file__).parent, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
            try:
                self.pump_until(lambda: child.poll() is not None)
                out, err = child.communicate()
                self.assertEqual(child.returncode, expected_code, err or out)
                response = json.loads(out)
                self.assertEqual(response["status"], expected_status)
                if args == ["status"]:
                    self.assertEqual((response["controller"], response["port"]), ("panel", "COM9"))
                if expected_status == "confirmed":
                    crc = response["crc32"]
                if args == ["status"] and expected_status == "cooldown":
                    self.assertEqual(response["last_crc32"], crc)
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate()
        self.sender.assert_called_once()
        self.assertEqual(len(self.window.recent_uploads), 1)

    def test_status_distinguishes_panel_transport_from_a_pending_request(self):
        self.assertTrue(self.window.acquire_transport())
        self.assertEqual(self.window.cli_status()["status"], "ready")
        self.window.pending_kind = "image"
        self.assertEqual(self.window.cli_status()["status"], "busy")
        self.sender.assert_not_called()

    def test_control_commands_from_a_separate_cli_process(self):
        folder = app.DATA_DIR
        owner = QLockFile(str(folder / "control-panel.lock"))
        self.assertTrue(owner.tryLock(0))
        self.addCleanup(owner.unlock)
        server = einkctl.listen_for_controls(self.window, folder, self.window.control_from_cli)
        self.addCleanup(server.close)
        entry = ("import sys; from pathlib import Path; import einkctl as c; "
                 "c.DATA_DIR=Path(sys.argv.pop(1)); c.backend.WATCH_LOCK=c.DATA_DIR/'watcher.lock'; "
                 "c.start_background_panel=lambda: sys.exit(99); "
                 "sys.exit(c.main())")

        def run(*args, code=0):
            with subprocess.Popen([sys.executable, "-c", entry, str(folder), *args], cwd=Path(__file__).parent,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
                self.pump_until(lambda: child.poll() is not None)
                out, err = child.communicate()
                self.assertEqual(child.returncode, code, err or out)
                return json.loads(out)

        output = folder / "saved preview.png"
        preview = run("preview", "--dashboard", "--output", str(output))
        with Image.open(output) as frame:
            self.assertEqual(preview["crc32"], f"{zlib.crc32(frame.tobytes()):08X}")
        self.sender.assert_not_called()
        confirmed = run("refresh")
        self.assertEqual(confirmed["status"], "confirmed")
        with Image.open(backend.OUTPUT) as frame:
            self.assertEqual(confirmed["crc32"], f"{zlib.crc32(frame.tobytes()):08X}")
        cooling = run("refresh", code=3)
        self.assertEqual((cooling["status"], cooling["code"]), ("cooldown", "CTL-002"))
        self.assertTrue(run("follow")["automatic"])
        self.assertFalse(run("pause")["automatic"])
        queued = run("push", str(self.image), "--queue")
        self.assertEqual((queued["status"], queued["content"], queued["pending"]), ("accepted", "image", "image"))
        self.assertEqual(run("restore")["pending"], "status")
        self.assertEqual(run("restore")["pending"], "status")
        self.assertIsNone(run("cancel")["pending"])
        self.sender.assert_called_once()

    def test_cli_settings_todos_and_unsaved_form(self):
        def invoke(**request):
            results = []
            self.window.control_from_cli(request, results.append)
            return results[0]
        self.assertEqual(invoke(command="settings", values={"interval": 1})["status"], "invalid_request")
        saved = invoke(command="settings", values={"dashboard_style": "cards", "port": "COM12"})
        self.assertEqual(saved["settings"]["dashboard_style"], "cards")
        self.assertEqual(self.window.port_combo.currentData(), "COM12")
        self.assertEqual(invoke(command="todo", operation="add", text="核对")["settings"]["todos"][0]["text"], "核对")
        done = invoke(command="todo", operation="done", index=1)
        self.assertTrue(done["settings"]["todos"][0]["done"])
        self.window.title_input.setText("尚未保存")
        self.assertEqual(invoke(command="todo", operation="remove", index=1)["settings"]["todos"], [])
        self.assertEqual(invoke(command="settings", values={"port": "COM10"})["reason"], "unsaved_settings")
        self.assertEqual(self.window.title_input.text(), "尚未保存")
        self.sender.assert_not_called()

    def test_quick_capture_complete_reopen_and_return_from_compact(self):
        w = self.window
        w.show()
        editor = w.todo_editor
        self.assertIs(w.pages.currentWidget(), editor)
        w.activateWindow()
        self.pump_until(w.isActiveWindow)
        self.assertTrue(editor.input.hasFocus())
        w.open_page("device")
        QTest.keyClick(w, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier)
        self.assertIs(w.pages.currentWidget(), editor)
        for title in ("第一件", "第二件"):
            editor.input.setText(title)
            QTest.keyClick(editor.input, Qt.Key.Key_Return)
            self.assertTrue(editor.input.hasFocus())
        editor.list.setCurrentRow(0)
        editor.list.setFocus()
        QTest.keyClick(editor.list, Qt.Key.Key_Space)
        self.pump_until(lambda: editor.list.count() == 1)
        self.assertEqual(editor.list.item(0).text(), "第二件")
        editor.filters["done"].click()
        self.assertEqual(editor.list.item(0).text(), "第一件")
        editor.list.setCurrentRow(0)
        QTest.keyClick(editor.list, Qt.Key.Key_Space)
        self.pump_until(lambda: editor.list.count() == 0)
        editor.filters["pending"].click()
        item = editor.list.item(0)
        editor.list.setCurrentItem(item)
        editor.rename.click()
        line = editor.list.findChild(app.QLineEdit)
        line.setText("改过的第一件")
        QTest.keyClick(line, Qt.Key.Key_Return)
        self.pump_until(lambda: w.todo_store.list()[0]["text"] == "改过的第一件")
        w.open_page("agenda")
        w.open_page("compact")
        self.assertIs(w.centralWidget(), w.agenda)
        self.assertLess(w.width(), 500)
        w.agenda.set_compact(False)
        self.assertIs(w.pages.currentWidget(), w.agenda)
        self.assertGreaterEqual(w.width(), 860)
        w.open_page("todos")
        self.assertEqual([r["text"] for r in editor.rows], ["改过的第一件", "第二件"])
        self.sender.assert_not_called()

    def test_one_capture_and_progress_shared_by_list_week_and_day(self):
        w, calendar, editor = self.window, self.window.agenda, self.window.todo_editor
        now = datetime.fromisoformat("2026-12-01T09:00+08:00")
        for target in ("agenda.planner.campus_now", "todo_editor.campus_now"):
            self.stack.enter_context(patch(target, return_value=now))
        w.show()
        w.open_page("agenda")
        calendar.selected = now.date()
        calendar.view("week")
        editor.input.setText("绘图练习")
        QTest.keyClick(editor.input, Qt.Key.Key_Return)
        self.assertEqual(w.todo_store.list()[0]["text"], "绘图练习")
        self.assertIsNone(calendar.week_grid.item(0, 2))
        editor.input.setText("绘图练习")
        w.open_page("todos")
        self.assertEqual(editor.input.text(), "绘图练习")

        def set_progress():
            dialog = QApplication.activeModalWidget()
            dialog.repeat.setCurrentIndex(dialog.repeat.findData("progress"))
            dialog.save()

        QTimer.singleShot(0, set_progress)
        editor.dates.click()
        self.assertEqual(editor.input.text(), "")
        self.assertEqual([r["text"] for r in editor.rows], ["D1 · 绘图练习", "绘图练习"])
        w.open_page("agenda")
        self.assertEqual(calendar.week_grid.item(0, 2).text(), "D1 · 绘图练习")
        w.open_page("todos")
        d1 = editor.rows[0]["event"]["id"]
        editor.list.item(0).setCheckState(Qt.CheckState.Checked)
        self.pump_until(lambda: editor.list.item(0).text().startswith("D2 ·"))
        self.assertEqual(w.todo_store.list(), [{"id": 1, "text": "绘图练习", "done": False}])
        w.open_page("agenda")
        calendar.check_event(d1, True)  # A second view can still be holding yesterday's checkbox.
        qt_app.processEvents()
        self.assertEqual(calendar.week_grid.item(0, 2).checkState(), Qt.CheckState.Checked)
        self.assertEqual(calendar.week_grid.item(0, 3).text(), "D2 · 绘图练习")
        calendar.column_clicked(3)
        day_check, = calendar.day_view.widget().findChildren(app.QCheckBox)
        self.assertEqual(day_check.accessibleName(), "D2 · 绘图练习")
        day_check.click()
        qt_app.processEvents()
        w.open_page("todos")
        self.assertEqual([r["text"] for r in editor.rows if not r["done"]], ["D3 · 绘图练习", "绘图练习"])
        self.assertEqual(editor.rows[2]["event"]["start"], "2026-12-03T09:00")
        editor.set_filter("done")
        self.assertEqual(editor.list.count(), 2)
        editor.list.item(1).setCheckState(Qt.CheckState.Unchecked)
        self.pump_until(lambda: editor.list.count() == 1)
        w.open_page("agenda")
        self.assertFalse(calendar.day_view.widget().findChild(app.QCheckBox).isChecked())
        w.open_page("todos")
        editor.set_filter("pending")
        editor.list.setCurrentRow(0)
        with patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.StandardButton.Yes):
            editor.remove()
        self.assertEqual(editor.rows, [{"id": 1, "text": "绘图练习", "done": False}])
        self.sender.assert_not_called()

    def test_shared_editors_and_latest_tasks_after_cooldown(self):
        panel = self.window.todo_editor
        peer = app.TodoEditor(app.TodoStore(self.window.todo_store.path.parent))
        self.addCleanup(peer.close)
        peer.show()
        self.window.show()
        panel.set_filter("all")
        peer.set_filter("all")
        self.window.settings.dashboard_style = "cards"
        self.state.hold(180)
        self.window.start_updates()
        panel.input.setText("第一条")
        panel.add()
        self.pump_until(lambda: peer.list.count() == 1)
        peer.list.item(0).setCheckState(Qt.CheckState.Checked)
        peer.input.setText("第二条")
        peer.add()
        panel.input.setText("尚未提交")
        self.pump_until(lambda: panel.list.count() == 2)
        self.assertEqual(panel.list.item(0).checkState(), Qt.CheckState.Checked)
        self.assertEqual(panel.input.text(), "尚未提交")
        panel.list.item(1).setCheckState(Qt.CheckState.Checked)
        self.pump_until(lambda: peer.list.item(1).checkState() == Qt.CheckState.Checked)
        self.window.tick()
        self.sender.assert_not_called()
        with patch.object(backend, "render_dashboard", wraps=backend.render_dashboard) as render:
            self.state.deadline = time.monotonic()
            self.window.tick()
            self.pump_until(lambda: self.window.worker is None)
            self.sender.assert_called_once()
            rows = render.call_args.kwargs["todos"]
            self.assertEqual([(r["text"], r["done"]) for r in rows], [("第一条", True), ("第二条", True)])

    def test_timetable_keeps_current_class_and_uses_latest_tasks_after_cooldown(self):
        folder = self.window.todo_store.path.parent
        cli = Path(__file__).resolve().parents[1] / "agenda" / "agendactl.py"

        def agenda(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, str(cli), "--data-dir", str(folder), *args], encoding="utf-8"))

        seed = folder / "sample.json"
        seed.write_text(json.dumps({
            "version": 1,
            "term": {"name": "测试", "first_week": 1, "last_week": 1, "start_date": "2026-11-30"},
            "periods": [["14:00", "14:50"], ["15:00", "15:50"]],
            "courses": [{"key": "studio", "name": "模型制作", "room": "A", "weekday": 1, "first": 1, "last": 2}],
        }), encoding="utf-8")
        agenda("import", str(seed))
        first = agenda("todo", "add", "带材料")["todos"][0]
        self.window.settings.dashboard_style = "timetable"
        self.state.hold(180)
        with patch("app_runtime.load_timetable", side_effect=lambda _: agenda("screen", "--at", "2026-11-30T14:55")), \
                patch.object(backend, "render_dashboard", wraps=backend.render_dashboard) as render:
            monitor = SimpleNamespace(ready=threading.Event(), latest=Snapshot("confirm"))
            monitor.ready.set()
            self.window.codex_monitor = monitor
            self.window.start_updates()
            self.window.upload_image()
            self.assertEqual(self.window.pending_kind, "image")
            replies = []
            self.window.control_from_cli({"command": "restore"}, replies.append)
            self.assertEqual((replies[0]["status"], replies[0]["pending"]), ("accepted", "status"))
            monitor.latest = Snapshot("working")
            self.window.todo_editor.input.setText("整理笔记")
            self.window.todo_editor.add()
            agenda("todo", "done", str(first["id"]))
            self.window.tick()
            self.sender.assert_not_called()
            self.state.deadline = time.monotonic()
            self.window.tick()
            self.pump_until(lambda: self.window.worker is None)
            self.sender.assert_called_once()
            view = render.call_args.kwargs
            self.assertEqual(view["codex_state"], "working")
            self.assertNotEqual(self.sender.call_args.args[1], self.window.image_payload)
            self.assertEqual((view["timetable"]["state"], view["timetable"]["current"]["course"]),
                             ("in_class", "模型制作"))
            self.assertEqual([(r["text"], r["done"]) for r in view["todos"]], [("整理笔记", False), ("带材料", True)])

    def test_minute_home_coalesces_edits_and_recovers_a_lost_receipt(self):
        clock = self.stack.enter_context(patch("app.time.time", return_value=1800000017))
        todo = {"text": "第一版", "done": False}
        other = {"text": "归还图书", "done": False}
        self.stack.enter_context(patch("app_runtime.load_timetable", return_value={"state": "free", "todos": [todo, other]}))
        render = self.stack.enter_context(patch.object(backend, "render_dashboard", wraps=backend.render_dashboard))
        self.window.settings.refresh = "minute"
        self.window.settings.dashboard_style = "timetable"
        monitor = SimpleNamespace(project=Path("project"), ready=threading.Event(), latest=Snapshot("working"))
        monitor.ready.set()
        self.window.codex_monitor = monitor
        self.window.start_updates()
        self.sender.side_effect = lambda *args, on_payload_start, **kw: (on_payload_start() or 2)

        def tick(stamp):
            clock.return_value = stamp
            self.window.tick()
            self.pump_until(lambda: self.window.worker is None)

        self.sender.assert_not_called()
        tick(1800000060)
        full = self.sender.call_args.args[1]
        self.assertEqual(self.sender.call_args.args[2], "minute_full")
        todo["text"] = "中间版"
        monitor.latest = Snapshot("confirm")
        tick(1800000080)
        todo.update(text="最终版", done=True)
        tick(1800000095)
        self.assertEqual(self.sender.call_count, 1)
        tick(1800000120)
        self.assertEqual(self.sender.call_args.args[2], "minute_partial")
        self.assertEqual(self.sender.call_args.kwargs["previous_crc"], zlib.crc32(full))
        partial = self.sender.call_args.args[1]
        self.assertEqual(self.state.last_codex_state, "confirm")
        self.assertEqual(partial[421*81:], full[421*81:])
        with Image.open(backend.codex_avatar("confirm")) as avatar:
            self.assertEqual(Image.frombytes("1", (648, 480), partial).crop((458, 16, 514, 72)).tobytes(),
                             avatar.convert("1").tobytes())
        self.assertEqual(render.call_args.kwargs["todos"], [{"text": "最终版", "done": True}, other])
        confirmed = self.state.last_crc32
        monitor.latest = Snapshot("working")
        self.sender.side_effect = backend.FrameUnconfirmedError("lost DONE")
        tick(1800000180)
        self.assertIsNone(self.window.minute_queue.frame)
        self.assertEqual(self.state.last_crc32, confirmed)
        tick(1800000240)
        self.assertEqual(self.sender.call_count, 3)
        self.state.deadline = time.monotonic()
        self.sender.side_effect = lambda *args, on_payload_start, **kw: (on_payload_start() or 2)
        tick(1800000300)
        self.assertEqual(self.sender.call_args.args[2], "minute_full")
        self.assertEqual(self.state.last_codex_state, "working")
        self.assertEqual(self.window.cli_status()["minute_refresh"]["partials"], 0)

    def test_minute_home_expands_and_collapses_on_an_eligible_full_refresh(self):
        clock = self.stack.enter_context(patch("app.time.time", return_value=1800000017))
        todo = {"text": "带卡", "done": True}
        counts = {"pending": 1, "total": 2}
        snapshot = {"state": "free", "todos": [todo], "todo_counts": counts}
        self.stack.enter_context(patch("app_runtime.load_timetable", return_value=snapshot))
        self.window.settings.refresh = "minute"
        self.window.settings.dashboard_style = "timetable"
        self.sender.side_effect = lambda *args, on_payload_start, **kw: (on_payload_start() or 2)
        self.window.start_updates()

        def tick(stamp):
            clock.return_value = stamp
            self.window.tick()
            self.pump_until(lambda: self.window.worker is None)

        def assert_frame(count, divider):
            self.assertEqual(self.sender.call_count, count)
            payload, mode = self.sender.call_args.args[1:3]
            self.assertEqual(mode, "minute_full")
            page = Image.frombytes("1", (648, 480), payload)
            self.assertEqual(bool(page.getpixel((363, 340))), not divider)

        tick(1800000060)
        assert_frame(1, False)
        for count, stamp, done in ((2, 1800000120, False), (3, 1800000420, True)):
            todo["done"] = done
            counts["pending"] = 1 if done else 2
            tick(stamp)
            self.assertEqual(self.sender.call_count, count - 1)
            self.window.minute_queue.full_at -= self.window.settings.interval
            tick(stamp + 180)
            assert_frame(count, not done)

    def test_pause_during_transmission_waits_for_completion(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        def send(*args, on_payload_start, should_abort=None):
            on_payload_start()
            started.set()
            if not release.wait(3):
                raise RuntimeError("test release timed out")
            return 2.5
        self.sender.side_effect = send
        self.window.start_updates()
        self.pump_until(started.is_set)
        self.window.stop_updates()
        self.assertIsNotNone(self.window.transport_lock)
        with self.assertRaises(BlockingIOError):
            backend.acquire_watch_lock()
        release.set()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.update_count, 1)
        self.assertIsNone(self.window.transport_lock)
        self.assertFalse(self.window.automatic)

    def test_legacy_handover_waits_for_lock_release_then_full_interval(self):
        with backend.acquire_watch_lock():
            self.window.stop_external()
            self.assertTrue(backend.STOP_FILE.exists())
            self.assertTrue(self.window.external_stop_pending)
            self.window.start_updates()
            self.window.send_once()
            self.sender.assert_not_called()
            self.window.check_external_stop()
            self.assertTrue(self.window.external_stop_pending)
        self.window.check_external_stop()
        self.assertFalse(self.window.external_stop_pending)
        self.assertFalse(backend.STOP_FILE.exists())
        self.assertGreaterEqual(self.state.remaining(), 179)
        self.window.start_updates()
        self.sender.assert_not_called()

    def test_import_and_conversion_never_send_or_change_active_mode(self):
        source = self.image.with_name("wide.png")
        Image.new("RGB", (1200, 400), "black").save(source)
        self.assertTrue(self.window.import_image(source))
        self.window.fit_combo.setCurrentIndex(1)
        self.window.conversion_combo.setCurrentIndex(1)
        self.assertEqual(len(self.window.image_payload), 38880)
        self.assertEqual(self.window.settings.content, "status")
        self.sender.assert_not_called()

    def test_queued_upload_uses_exact_preview_and_stops_automatic_updates(self):
        self.state.hold(180)
        self.window.start_updates()
        original = self.window.image_payload
        self.window.upload_image()
        saved_image = Path(self.window.settings.image)
        self.assertTrue(saved_image.exists())
        self.assertFalse(self.window.automatic)
        self.assertTrue(self.window.settings.image_resume_updates)
        self.assertEqual(self.window.pending_kind, "image")
        self.sender.assert_not_called()
        # Changing/deleting the source after approval cannot change queued bytes.
        Image.new("RGB", (600, 300), "black").save(self.image)
        self.window.import_image(self.image)
        self.image.unlink()
        self.state.deadline = 0
        self.window.tick()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.sender.call_args.args[1], original)
        self.assertNotEqual(self.window.image_payload, original)
        self.assertIn("当前编辑预览尚未上传", self.window.image_status.text())
        record = self.window.recent_uploads[0]
        with Image.open(app.DATA_DIR / "recent-uploads" / (record["id"] + ".png")) as cached:
            self.assertEqual(backend.encode_image(cached), original)
        self.state.deadline = 0
        self.window.tick()
        self.assertEqual(self.sender.call_count, 1)

    def test_return_preserves_status_settings_and_previous_auto_mode(self):
        self.window.settings.title = "保留我的标题"
        self.state.hold(180)
        self.window.start_updates()
        self.window.upload_image()
        self.window.restore_status()
        self.assertEqual(self.window.settings.content, "status")
        self.assertEqual(self.window.settings.title, "保留我的标题")
        self.assertTrue(self.window.automatic)
        self.assertEqual(self.window.pending_kind, "status")
        self.sender.assert_not_called()
        self.state.deadline = 0
        self.window.tick()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.sender.call_count, 1)
        self.assertTrue(self.window.automatic)
        self.assertNotEqual(self.sender.call_args.args[1], self.window.image_payload)

    def test_return_from_image_keeps_manual_mode_manual(self):
        self.window.upload_image()
        self.pump_until(lambda: self.window.worker is None)
        self.window.restore_status()
        self.assertFalse(self.window.automatic)
        self.assertEqual(self.window.pending_kind, "status")
        self.assertIsNotNone(self.window.transport_lock)
        self.state.deadline = 0
        self.window.tick()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.sender.call_count, 2)
        self.assertIsNone(self.window.transport_lock)
        self.assertFalse(self.window.automatic)

    def test_cancel_queued_image_releases_lock_without_upload(self):
        self.state.hold(180)
        self.window.upload_image()
        self.window.cancel_pending()
        self.assertEqual(self.window.pending_kind, "")
        self.assertIsNone(self.window.transport_lock)
        self.assertFalse(self.window.automatic)
        self.sender.assert_not_called()
        self.assertEqual(self.window.recent_uploads, [])

    def test_recent_uploads_keep_five_and_restore_exact_frames_after_reload(self):
        sent = []
        for number in range(6):
            picture = Image.new("1", (648, 480), 1)
            picture.paste(0, (number * 80, 0, number * 80 + 40, 480))
            picture.save(self.image)
            self.window.import_image(self.image)
            sent.append(self.window.image_payload)
            self.state.deadline = 0
            self.window.upload_image()
            self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(len(self.window.recent_uploads), 5)
        self.assertEqual(len(list((app.DATA_DIR / "recent-uploads").glob("*.png"))), 5)
        self.image.unlink()
        self.window.load_recent_uploads()
        self.assertEqual(self.window.recent_combo.count(), 5)
        self.window.invert_check.setChecked(True)
        self.window.image_adjustments["brightness"][1].setValue(160)
        self.window.restore_recent_upload(4)
        self.assertEqual(self.window.image_payload, sent[1])
        self.assertEqual(self.sender.call_count, 6)
        # Reusing a cached frame moves it to the front without duplicating it.
        reused = self.window.recent_uploads[4]["id"]
        self.state.deadline = 0
        self.window.upload_image()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.sender.call_args.args[1], sent[1])
        self.assertEqual(self.window.recent_uploads[0]["id"], reused)
        self.assertEqual(len(self.window.recent_uploads), 5)
        self.assertEqual(len(list((app.DATA_DIR / "recent-uploads").glob("*.png"))), 5)

    def test_unconfirmed_or_disconnected_upload_never_enters_recent_history(self):
        for error in (backend.serial.SerialException("disconnected"),
                      backend.FrameUnconfirmedError("missing DONE")):
            self.sender.side_effect = error
            self.state.deadline = 0
            self.window.upload_image()
            self.pump_until(lambda: self.window.worker is None)
            self.assertEqual(self.window.update_count, 0)
            self.assertEqual(self.window.recent_uploads, [])
            self.assertFalse((app.DATA_DIR / "recent-uploads.json").exists())

    def test_image_mode_refuses_periodic_upload(self):
        self.state.hold(180)
        self.window.upload_image()
        self.window.cancel_pending()
        self.window.start_updates()
        self.assertFalse(self.window.automatic)
        self.sender.assert_not_called()

    def test_return_during_image_transfer_waits_for_completion_and_cooldown(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def send(*args, on_payload_start, should_abort=None):
            on_payload_start()
            started.set()
            if not release.wait(3):
                raise RuntimeError("test release timed out")
            return 2.5
        self.sender.side_effect = send
        self.window.upload_image()
        self.pump_until(started.is_set)
        replies = []
        self.window.control_from_cli({"command": "restore"}, replies.append)
        self.assertEqual(replies[0]["status"], "accepted")
        self.assertEqual(self.window.pending_kind, "status")
        self.assertEqual(self.sender.call_count, 1)
        release.set()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.pending_kind, "status")
        self.assertGreaterEqual(self.state.remaining(), 179)
        self.assertIsNotNone(self.window.transport_lock)
        self.state.deadline = 0
        self.window.tick()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.window.settings.content, "status")
        self.assertFalse(self.window.automatic)

    def test_design_preview_and_save_preserve_active_image_mode(self):
        self.window.settings.content = "image"
        self.window.style_combo.setCurrentIndex(2)
        self.window.title_input.setText("今日工作")
        self.window.todo_editor.input.setText("完成本地待办编辑")
        self.window.todo_editor.add()
        self.window.preview_design()
        self.pump_until(lambda: self.window.worker is None)
        self.sender.assert_not_called()
        self.assertEqual(self.window.settings.content, "image")
        self.assertEqual(self.window.settings.dashboard_style, "classic")
        self.window.apply_settings()
        self.pump_until(lambda: self.window.worker is None)
        self.assertEqual(self.window.settings.dashboard_style, "cards")
        self.assertEqual(self.window.todo_store.list()[0]["text"], "完成本地待办编辑")
        self.assertEqual(self.window.settings.content, "image")
        self.startup_writer.assert_not_called()

    def test_image_adjustments_survive_source_removal_and_restore(self):
        Image.new("RGB", (800, 600), (100, 130, 160)).save(self.image)
        self.window.import_image(self.image)
        self.window.image_adjustments["brightness"][1].setValue(140)
        self.window.render_image_preview()
        expected = self.window.image_payload
        self.image.unlink()
        self.window.image_payload = None
        self.window.restore_image_editor()
        self.window.render_image_preview()
        self.assertEqual(self.window.image_payload, expected)
        self.assertEqual(self.window.image_adjustments["brightness"][1].value(), 140)
        self.sender.assert_not_called()

    def test_sleep_restores_auto_only_after_wait_and_reacquires_lock(self):
        self.state.hold(180)
        self.window.start_updates()
        self.window.system_pause("sleep")
        self.assertFalse(self.window.automatic)
        self.assertFalse(self.window.timer.isActive())
        self.window.release_transport()
        self.window.system_resume("sleep")
        self.assertTrue(self.window.automatic)
        self.assertIsNotNone(self.window.transport_lock)
        self.assertGreaterEqual(self.state.remaining(), 179)
        self.sender.assert_not_called()
        self.window.stop_updates()
        self.window.system_pause("sleep")
        self.window.system_resume("sleep")
        self.assertFalse(self.window.automatic)

    def test_sleep_cancels_queued_image_without_repeating_it(self):
        self.state.hold(180)
        self.window.upload_image()
        self.window.system_pause("sleep")
        self.window.system_resume("sleep")
        self.assertEqual(self.window.pending_kind, "")
        self.assertFalse(self.window.automatic)
        self.assertIsNone(self.window.transport_lock)
        self.state.deadline = 0
        self.window.tick()
        self.sender.assert_not_called()

    def test_cancelled_shutdown_preserves_manual_pause(self):
        self.state.hold(180)
        self.window.start_updates()
        self.window.system_pause("session")
        self.window.stop_updates()
        self.window.system_resume("session")
        self.assertFalse(self.window.automatic)
        self.assertTrue(self.window.timer.isActive())
        self.sender.assert_not_called()

    def test_login_startup_is_separate_from_auto_refresh(self):
        self.window.login_check.setChecked(True)
        self.window.start_check.setChecked(False)
        self.window.apply_settings()
        self.pump_until(lambda: self.window.worker is None)
        self.startup_writer.assert_called_once_with(True)
        self.assertFalse(self.window.settings.start_updates)
        self.assertFalse(self.window.automatic)
        self.sender.assert_not_called()


if __name__ == "__main__":
    unittest.main()
