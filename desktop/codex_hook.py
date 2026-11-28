"""Observe project-local Codex permission checks without participating in decisions."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import UUID


def local_path(value):
    name = os.fspath(value)
    if name.startswith("\\\\?\\UNC\\"):
        name = "\\\\" + name[8:]
    return Path(name.removeprefix("\\\\?\\")).resolve()


def record_permission(event, project, home, database):
    if event.get("hook_event_name") != "PermissionRequest" or not event.get("cwd"):
        return
    if local_path(event["cwd"]) != local_path(project):
        return
    thread = str(UUID(event["session_id"]))
    turn = str(UUID(event["turn_id"]))
    index = local_path(home / "state_5.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(index, uri=True, timeout=0.25)) as db:
        row = db.execute("""SELECT cwd, rollout_path FROM threads WHERE id=? AND archived=0
            AND source='vscode' AND originator='Codex Desktop'""", (thread,)).fetchone()
    if not row or local_path(row[0]) != local_path(project):
        return
    path = local_path(row[1])
    if not path.is_relative_to(local_path(home / "sessions")):
        return
    if event.get("transcript_path") and local_path(event["transcript_path"]) != path:
        return
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=0.5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS permission_checks (
            thread_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, observed_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO permission_checks VALUES (?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET turn_id=excluded.turn_id, observed_at=excluded.observed_at
            WHERE excluded.observed_at >= permission_checks.observed_at""", (thread, turn, stamp))


def permission_observed_at(database, thread, turn):
    if not turn or not database.is_file():
        return None
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
        row = db.execute("SELECT observed_at FROM permission_checks WHERE thread_id=? AND turn_id=?",
                         (thread, turn)).fetchone()
    return row[0] if row else None


if __name__ == "__main__":
    # No stdout, approval decision or connection to the screen. Observation is best effort.
    try:
        project_dir = Path(__file__).resolve().parents[1]
        codex_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        record_permission(json.load(sys.stdin.buffer), project_dir, codex_dir,
                          project_dir / "desktop" / "output" / "codex-hook.sqlite3")
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        pass
