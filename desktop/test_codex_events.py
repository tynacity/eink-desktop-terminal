from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from codex_events import CodexMonitor, Rollout
from codex_hook import permission_observed_at, record_permission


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

    def test_answer_arriving_before_question_receipt_stays_answered(self):
        self.append("event_msg", type="task_started", turn_id="A")
        self.ask("q")
        self.answer("q", 0)
        self.append("response_item", type="function_call_output", call_id="q", output='{"accepted":true}')
        self.assertEqual(self.reader.turn.state, "confirm")
        self.answer("q", 1)
        self.assertEqual(self.reader.turn.state, "working")

    def test_normal_chat_reply_retires_a_single_reminder_in_the_same_turn(self):
        self.append("event_msg", type="task_started", turn_id="A")
        self.append("response_item", type="function_call", name="request_user_input_async",
                    call_id="photo", arguments='{"questions":[{}]}')
        self.append("response_item", type="function_call_output", call_id="photo", output='{"accepted":true}')
        reply = {"type": "UserMessage", "client_id": "upload", "content": [{"type": "local_image", "path": "board.png"}]}
        self.append("event_msg", type="item_completed", turn_id="older", item=reply)
        self.append("event_msg", type="item_completed", turn_id="A", item={**reply, "client_id": None})
        self.assertEqual(self.reader.turn.state, "confirm")
        self.append("event_msg", type="item_completed", turn_id="A", item=reply)
        self.assertEqual(self.reader.turn.state, "working")
        self.reader = Rollout(self.path)
        self.reader.poll(0)
        self.assertEqual(self.reader.turn.state, "working")

    def test_plain_messages_and_card_receipts_do_not_clear_other_questions(self):
        self.append("event_msg", type="task_started", turn_id="A")
        self.ask("q")
        self.append("response_item", type="function_call_output", call_id="q", output='{"accepted":true}')
        reply = {"type": "UserMessage", "client_id": "reply", "content": [{"type": "text", "text": "另有补充"}]}
        self.append("event_msg", type="item_completed", turn_id="A", item=reply)
        self.assertEqual(len(self.reader.turn.pending), 2)
        self.answer("q", 0)
        tag = '<send_user_message_question_reply>[{}]</send_user_message_question_reply>'
        self.append("event_msg", type="item_completed", turn_id="A",
                    item={**reply, "content": [{"type": "text", "text": tag}]})
        self.assertEqual(self.reader.turn.state, "confirm")
        self.append("event_msg", type="item_completed", turn_id="A", item=reply)
        self.assertEqual(self.reader.turn.state, "working")

    def test_restart_ignores_late_completion_from_an_older_turn(self):
        self.append("event_msg", type="task_started", turn_id="past")
        self.append("event_msg", type="task_started", turn_id="active")
        self.ask("q")
        self.append("response_item", type="function_call_output", call_id="q", output='{"accepted":true}')
        self.append("event_msg", type="task_complete", turn_id="past")
        self.reader = Rollout(self.path)
        self.reader.poll(0)
        self.assertEqual((self.reader.turn.state, self.reader.turn.turn), ("confirm", "active"))

    def test_machine_monitor_prioritizes_unanswered_chat_across_projects(self):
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
            db.executemany("INSERT INTO threads VALUES (?,?,?,'vscode',?,0,1)",
                           [("ask", str(self.path), str(home), "codex_work_desktop"),
                            ("work", str(work), str(home / "other"), "Codex Desktop"),
                            ("editor", str(self.path), str(home), "codex_vscode")])
            db.execute("INSERT INTO threads VALUES ('cli',?,?,'cli','codex_cli_rs',0,1)", (str(work), str(home)))
            db.execute("INSERT INTO threads VALUES ('child',?,?,'subagent','Codex Desktop',0,1)", (str(work), str(home)))
            db.execute("INSERT INTO threads VALUES ('archived',?,?,'vscode','Codex Desktop',1,1)", (str(work), str(home)))
            db.commit()
        monitor = CodexMonitor()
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
                self.assertEqual(monitor.latest.project, str(home))
                self.assertEqual((monitor.latest.working_threads, monitor.latest.waiting_threads,
                                  monitor.latest.pending_questions), (1, 1, 2))
                self.append("event_msg", type="task_complete", turn_id="ask-turn")
                await_state("working")
                self.assertEqual(monitor.latest.thread, "work")
                self.assertEqual(monitor.latest.project, str(home / "other"))
                self.assertEqual((monitor.latest.working_threads, monitor.latest.waiting_threads), (1, 0))
                self.path = work
                self.reader = Rollout(work)
                self.append("event_msg", type="task_complete", turn_id="ask-turn")
                await_state("idle")
            finally:
                monitor.closed.set()
                monitor.wait()

    def test_permission_observation_accepts_an_indexed_chat_in_another_project(self):
        root = self.path.parent
        sessions = root / "sessions"
        sessions.mkdir()
        thread, turn = str(uuid4()), str(uuid4())
        transcript = sessions / f"rollout-date-{thread}.jsonl"
        database = root / "hook.sqlite3"
        project = root / "other-project"
        event = {"cwd": str(project), "transcript_path": str(transcript), "session_id": thread,
                 "turn_id": turn, "hook_event_name": "PermissionRequest", "tool_input": {"command": "PRIVATE"}}
        with closing(sqlite3.connect(root / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads (id, cwd, rollout_path, source, originator, archived)")
            db.execute("INSERT INTO threads VALUES (?, ?, ?, 'cli', 'Codex Desktop', 0)",
                       (thread, str(project), str(transcript)))
        record_permission(event, root, database)
        self.assertFalse(database.exists())
        with closing(sqlite3.connect(root / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET source='vscode', originator='codex_work_desktop'")
        record_permission(dict(event, cwd=str(root)), root, database)
        self.assertFalse(database.exists())
        record_permission(dict(event, transcript_path=str(sessions / "child.jsonl")), root, database)
        self.assertFalse(database.exists())
        record_permission(dict(event, transcript_path=None), root, database)
        self.assertIsNotNone(permission_observed_at(database, thread, turn))
        self.assertIsNone(permission_observed_at(database, thread, str(uuid4())))
        self.assertNotIn(b"PRIVATE", database.read_bytes())
