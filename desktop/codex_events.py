"""Follow active main chats in the current user's Codex Desktop."""

from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

import psutil
from PySide6.QtCore import QThread, Signal
from codex_hook import desktop_origin, local_path


PRIORITY = {"idle": 0, "working": 1, "confirm": 2}
QUESTION_REPLY_TAG = "send_user_message_question_reply"
TURN_START = re.compile(rb'(?:^|\n)(\{"timestamp":"[^"\n]+",(?:"ordinal":\d+,)?"type":"event_msg","payload":\{"type":"task_started")')


@dataclass(frozen=True)
class Snapshot:
    state: str = "idle"
    thread: str = ""
    updated_at: str = ""
    detail: str = "等待 Codex 事件"
    code: str = ""
    turn_id: str = ""
    working_threads: int = 0
    waiting_threads: int = 0
    pending_questions: int = 0
    project: str = ""


def is_direct_chat_reply(item):
    if item.get("type") != "UserMessage" or not item.get("client_id"):
        return False
    has_input = False
    for part in item.get("content", []):
        text = part.get("text", "")
        if f"<{QUESTION_REPLY_TAG}>" in text:
            return False
        if part.get("type") in ("image", "local_image") or (part.get("type") == "text" and text.strip()):
            has_input = True
    return has_input


class Turn:
    def __init__(self):
        self.turn = None
        self.proposed = {}
        self.pending = set()
        self.updated = ""

    @property
    def state(self):
        return "confirm" if self.pending else "working" if self.turn else "idle"

    def consume(self, row, since=0):
        prefix = row[:220]
        if b'"event_msg"' in prefix:
            if b'"item_completed"' in prefix:
                if len(self.pending) != 1 or self.proposed or b'"UserMessage"' not in row[:512]:
                    return
            elif not any(key in prefix for key in (b'"task_started"', b'"task_complete"', b'"turn_aborted"')):
                return
        elif not self.turn or b'"response_item"' not in prefix:
            return
        elif not (b'"request_user_input' in row[:500] or
                  (self.proposed and b'"function_call_output"' in prefix) or
                  ((self.pending or self.proposed) and b'send_user_message_question_reply' in row[:1200])):
            return
        event = json.loads(row)
        p = event["payload"]
        kind = p.get("type")
        before = (self.turn, len(self.pending))
        if event["type"] == "event_msg":
            if kind == "task_started":
                if float(p.get("started_at") or datetime.fromisoformat(event["timestamp"]).timestamp()) < since:
                    return
                if p["turn_id"] != self.turn:
                    self.turn = p["turn_id"]
                    self.pending.clear()
                    self.proposed.clear()
            elif kind in ("task_complete", "turn_aborted") and p.get("turn_id") == self.turn:
                self.turn = None
                self.proposed.clear()
                self.pending.clear()
            elif kind in ("task_complete", "turn_aborted") and self.turn is None and not self.updated:
                self.updated = event["timestamp"]
            elif kind == "item_completed" and p.get("turn_id") == self.turn and is_direct_chat_reply(p.get("item", {})):
                # A skipped card has no transcript event. A direct reply retires a lone reminder.
                self.pending.clear()
        elif kind == "function_call" and p.get("name") == "request_user_input_async":
            questions = json.loads(p["arguments"]).get("questions", [])
            if isinstance(questions, list) and questions:
                self.proposed[p["call_id"]] = set(range(len(questions)))
        elif kind == "function_call_output" and p.get("call_id") in self.proposed:
            call = p["call_id"]
            unanswered = self.proposed.pop(call)
            try:
                result = json.loads(p["output"])
            except (ValueError, TypeError):
                return
            if isinstance(result, dict) and result.get("accepted") is True:
                self.pending.update((call, index) for index in unanswered)
        elif kind == "message" and p.get("role") == "user":
            for part in p.get("content", []):
                tag = QUESTION_REPLY_TAG
                text = part.get("text", "").strip()
                if not (text.startswith(f"<{tag}>") and text.endswith(f"</{tag}>")):
                    continue
                try:
                    answers = json.loads(text[len(tag)+2:-len(tag)-3])
                except (ValueError, TypeError):
                    continue
                if not isinstance(answers, list):
                    continue
                for answer in answers:
                    try:
                        name, call, index = json.loads(answer["questionItemId"])
                    except (ValueError, TypeError, KeyError):
                        continue
                    if name == "request_user_input_async" and isinstance(call, str) and type(index) is int:
                        self.pending.discard((call, index))
                        if call in self.proposed:
                            self.proposed[call].discard(index)
        if before != (self.turn, len(self.pending)):
            self.updated = event["timestamp"]


class Rollout:
    def __init__(self, path):
        self.path = path
        self.offset = None
        self.identity = None
        self.turn = Turn()

    def poll(self, since):
        with self.path.open("rb") as stream:
            size = stream.seek(0, 2)
            identity = os.fstat(stream.fileno()).st_ino
            if self.offset is None or size < self.offset or identity != self.identity:
                self.identity = identity
                # Only a start establishes ownership. A late end can belong to a previous turn.
                self.turn = Turn()
                self.offset = 0
                end = size
                while end:
                    start = max(0, end - 65536)
                    stream.seek(start)
                    matches = list(TURN_START.finditer(stream.read(min(size-start, end-start+200))))
                    if matches:
                        self.offset = start + matches[-1].start(1)
                        break
                    end = start
            stream.seek(self.offset)
            while stream.tell() < size:
                row = stream.readline()
                if not row.endswith(b"\n"):
                    break
                self.offset = stream.tell()
                self.turn.consume(row, since)


def desktop_server():
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info["name"] or "").lower() == "codex.exe" and "app-server" in proc.cmdline():
                exe = Path(proc.exe())
                parent = proc.parent()
                if (exe.parent.name == "resources" and parent is not None
                        and parent.name().lower() in ("codex.exe", "chatgpt.exe")
                        and Path(parent.exe()).parent == exe.parent.parent):
                    return proc
        except (psutil.Error, OSError):
            continue
    return None


class CodexMonitor(QThread):
    changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.latest = Snapshot()
        self.ready = threading.Event()
        self.closed = threading.Event()

    def publish(self, snapshot):
        if snapshot != self.latest or not self.ready.is_set():
            self.latest = snapshot
            self.ready.set()
            self.changed.emit(snapshot)

    def indexed(self, since):
        path = self.home / "state_5.sqlite"
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
        try:
            rows = db.execute("""SELECT id, rollout_path, cwd, originator FROM threads
                WHERE archived=0 AND source='vscode' AND updated_at >= ?""", (int(since)-1,))
            root = local_path(self.home / "sessions")
            files = {}
            for key, name, cwd, originator in rows:
                if not name:
                    continue
                path = local_path(name)
                if path.is_relative_to(root) and desktop_origin(originator, path, key):
                    files[key] = (path, str(cwd or ""))
            return files
        finally:
            db.close()

    def run(self):
        proc = None
        readers = {}
        next_index = 0
        while not self.closed.is_set():
            try:
                if proc is None or not proc.is_running():
                    readers.clear()
                    proc = desktop_server()
                    next_index = 0
                if proc is None:
                    self.publish(Snapshot(detail="Codex 桌面未连接"))
                else:
                    since = proc.create_time()
                    if time.monotonic() >= next_index:
                        paths = self.indexed(since)
                        readers = {key: readers[key] if key in readers and readers[key].path == path
                                   else Rollout(path) for key, (path, _) in paths.items()}
                        next_index = time.monotonic() + 3
                    choices = []
                    read_error = False
                    for key, reader in readers.items():
                        try:
                            reader.poll(since)
                        except FileNotFoundError:
                            continue
                        except (OSError, ValueError, TypeError, KeyError, AttributeError):
                            read_error = True
                            continue
                        t = reader.turn
                        choices.append(Snapshot(t.state, key, t.updated, "本机 Codex 桌面对话",
                                                turn_id=t.turn or "", pending_questions=len(t.pending),
                                                project=paths[key][1]))
                    latest = max(choices, key=lambda s: (PRIORITY[s.state], s.updated_at),
                                 default=Snapshot(detail="本机暂无任务事件"))
                    self.publish(replace(latest, working_threads=sum(s.state == "working" for s in choices),
                                         waiting_threads=sum(s.state == "confirm" for s in choices),
                                         pending_questions=sum(s.pending_questions for s in choices),
                                         detail="部分对话暂时无法读取" if read_error else latest.detail,
                                         code="CTL-009" if read_error else ""))
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, psutil.Error) as exc:
                self.publish(Snapshot(detail=f"Codex 事件暂不可读 · {type(exc).__name__}", code="CTL-009"))
            self.closed.wait(0.5 if proc else 3)
