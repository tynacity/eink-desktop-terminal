from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from codex_events import CodexMonitor, Rollout


class RolloutTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "rollout.jsonl"
        self.path.touch()
        self.reader = Rollout(self.path)

    def append(self, kind, **payload):
        row = {"timestamp": "2026-11-27T12:00:00Z", "ordinal": 10, "type": kind, "payload": payload}
        with self.path.open("a", encoding="utf8") as out:
            out.write(json.dumps(row, separators=(",", ":")) + "\n")
        self.reader.poll(0)

    def ask(self, call):
        self.append("response_item", type="function_call", name="request_user_input_async",
                    call_id=call, arguments=json.dumps({"questions": [{}, {}]}))

    def answer(self, call, index):
        qid = json.dumps(["request_user_input_async", call, index])
        body = json.dumps([{"questionItemId": qid}])
        self.append("response_item", type="message", role="user", content=[
            {"type": "input_text", "text": f"<send_user_message_question_reply>{body}</send_user_message_question_reply>"}])

    def test_only_accepted_unanswered_questions_raise_priority(self):
        self.append("event_msg", type="task_started", turn_id="A")
        self.ask("rejected")
        self.append("response_item", type="function_call_output", call_id="rejected", output='{"accepted":false}')
        self.ask("q")
        self.assertEqual(self.reader.turn.state, "working")
        self.append("response_item", type="function_call_output", call_id="q", output='{"accepted":true}')
        self.assertEqual(self.reader.turn.state, "confirm")
        self.answer("another", 0)
        self.answer("q", 1)
        self.assertEqual(self.reader.turn.state, "confirm")
        self.reader = Rollout(self.path)
        self.reader.poll(0)
        self.assertEqual(self.reader.turn.state, "confirm")
        self.answer("q", 0)
        self.assertEqual(self.reader.turn.state, "working")
        self.append("event_msg", type="task_complete", turn_id="prior")
        self.assertEqual(self.reader.turn.state, "working")
        self.append("event_msg", type="turn_aborted", turn_id="A")
        self.assertEqual(self.reader.turn.state, "idle")

    def test_partial_record_and_old_session_boundary(self):
        self.append("event_msg", type="task_started", turn_id="A")
        row = b'{"timestamp":"2026-11-27T12:00:02Z","ordinal":11,"type":"event_msg","payload":{"type":"task_complete","turn_id":"A"}}'
        with self.path.open("ab") as out:
            out.write(row[:-3])
        self.reader.poll(0)
        self.assertEqual(self.reader.turn.state, "working")
        with self.path.open("ab") as out:
            out.write(row[-3:] + b"\n")
        self.reader.poll(0)
        self.assertEqual(self.reader.turn.state, "idle")
        self.append("event_msg", type="task_started", turn_id="B", started_at=100)
        self.reader = Rollout(self.path)
        self.reader.poll(200)
        self.assertEqual(self.reader.turn.state, "idle")

    def test_project_monitor_keeps_other_working_chat_when_question_turn_finishes(self):
        home = self.path.parent
        sessions = home / "sessions"
        sessions.mkdir()
        self.path = sessions / "ask.jsonl"
        self.reader = Rollout(self.path)
        self.append("event_msg", type="task_started", turn_id="ask-turn")
        work = sessions / "work.jsonl"
        work.write_bytes(self.path.read_bytes())
        self.ask("q")
        self.append("response_item", type="function_call_output", call_id="q", output='{"accepted":true}')
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            db.execute("CREATE TABLE threads (id, rollout_path, cwd, source, originator, archived, updated_at)")
            db.executemany("INSERT INTO threads VALUES (?,?,?,'vscode','Codex Desktop',0,1)",
                           [("ask", str(self.path), str(home)), ("work", str(work), str(home)),
                            ("unrelated", str(self.path), str(home / "other"))])
            db.commit()
        monitor = CodexMonitor(home)
        monitor.home = home
        def await_state(state):
            deadline = time.monotonic() + 4
            while monitor.latest.state != state and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(monitor.latest.state, state)
        with patch("codex_events.desktop_server", return_value=Mock(is_running=lambda: True, create_time=lambda: 1)):
            self.assertEqual(set(monitor.indexed(1)), {"ask", "work"})
            monitor.start()
            try:
                await_state("confirm")
                self.append("event_msg", type="task_complete", turn_id="ask-turn")
                await_state("working")
                self.assertEqual(monitor.latest.thread, "work")
            finally:
                monitor.closed.set()
                monitor.wait()
