"""Personal appointments and deadlines, kept separately from imported courses."""

import sqlite3
from contextlib import closing
from datetime import date, datetime

from agenda.recurrence import agenda_items, due_reminders, items_on, monthly_item, occurrence_key, progress_items
from agenda.timetable import CAMPUS_TIME, WEEKDAYS, campus_now, read_store, screen_record
from shared_todos import TodoStore, screen_todos
from terminal_errors import tagged


def local_stamp(value):
    if not isinstance(value, str) or len(value) < 16 or value[10:11] not in ("T", " "):
        raise ValueError("请填写日期和时间，例如 2026-12-01 14:00")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        moment = moment.astimezone(CAMPUS_TIME)
    return moment.replace(tzinfo=None).isoformat(timespec="minutes")


def _read_events(db, uid=None):
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('events','event_repeats','event_reminders')")}
    if "events" not in tables:
        return []
    args = () if uid is None else (uid,)
    by_id = {}
    for row in db.execute("SELECT id,title,kind,start,end,place,done FROM events" +
                          (" WHERE id=?" if args else "") + " ORDER BY start,id", args):
        item = dict(row)
        try:
            if (not isinstance(item["title"], str) or not item["title"].strip()
                    or not isinstance(item["place"], str) or item["kind"] not in ("event", "deadline")
                    or item["done"] not in (0, 1) or local_stamp(item["start"]) != item["start"]
                    or (item["end"] is not None and (local_stamp(item["end"]) != item["end"]
                        or item["end"] <= item["start"] or item["kind"] == "deadline"))):
                raise ValueError("安排字段无效")
        except (ValueError, OverflowError) as exc:
            raise tagged(ValueError(f"第 {item['id']} 项安排的数据有误"), "STORE-004") from exc
        item["done"] = bool(item["done"])
        by_id[item["id"]] = item
    if by_id and "event_reminders" in tables:
        for key, delivered in db.execute("SELECT event_id,notified_at FROM event_reminders" +
                                         (" WHERE event_id=?" if args else ""), args):
            if key in by_id:
                by_id[key].update(remind=True, notified_at=delivered)
    if by_id and "event_repeats" in tables:
        where = " WHERE event_id=?" if args else ""
        for key, mode, steps, remind in db.execute("SELECT event_id,mode,steps,remind FROM event_repeats" + where, args):
            if key not in by_id:
                continue
            if (mode not in ("monthly", "progress") or remind not in (0, 1) or by_id[key]["done"]
                    or (mode == "monthly" and steps is not None)
                    or (mode == "progress" and (type(steps) is not int or not 1 <= steps <= 9999))):
                raise tagged(ValueError(f"第 {key} 项安排的重复规则有误"), "STORE-004")
            by_id[key].update(repeat=mode, steps=steps, remind=bool(remind), completed={}, notified={})
        for key, number, completed, notified in db.execute(
                "SELECT event_id,number,completed_at,notified_on FROM event_marks" + where, args):
            if key not in by_id or "completed" not in by_id[key]:
                continue
            try:
                if type(number) is not int or number < 1:
                    raise ValueError("期数无效")
                if completed is not None:
                    if local_stamp(completed) != completed:
                        raise ValueError("完成时间无效")
                    by_id[key]["completed"][number] = completed
                if notified is not None:
                    if date.fromisoformat(notified).isoformat() != notified:
                        raise ValueError("提醒日期无效")
                    by_id[key]["notified"][number] = notified
            except (ValueError, TypeError, OverflowError) as exc:
                raise tagged(ValueError(f"第 {key} 项安排的进度记录有误"), "STORE-004") from exc
        for item in by_id.values():
            if item.get("repeat") == "progress" and item["completed"]:
                last = max(item["completed"])
                if last != len(item["completed"]) or last > item["steps"]:
                    raise tagged(ValueError(f"第 {item['id']} 项安排的步骤不连续"), "STORE-004")
    return list(by_id.values())


def read_events(path):
    try:
        path.stat()
    except FileNotFoundError:
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return _read_events(db)


def _repeat_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS event_repeats (
        event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
        mode TEXT NOT NULL CHECK(mode IN ('progress','monthly')), steps INTEGER,
        remind INTEGER NOT NULL CHECK(remind IN (0,1)),
        CHECK((mode='monthly' AND steps IS NULL) OR (mode='progress' AND steps IS NOT NULL AND steps BETWEEN 1 AND 9999)))""")
    db.execute("""CREATE TABLE IF NOT EXISTS event_marks (
        event_id INTEGER NOT NULL REFERENCES event_repeats(event_id) ON DELETE CASCADE,
        number INTEGER NOT NULL CHECK(number>=1), completed_at TEXT, notified_on TEXT,
        PRIMARY KEY(event_id,number))""")


def _reference(value):
    parts = str(value).split("/")
    if (len(parts) > 2 or any(not s.isascii() or not s.isdecimal() or len(s) > 19
                              or not 1 <= int(s) <= 2**63-1 for s in parts)):
        raise ValueError("请使用日程列表里的编号")
    return int(parts[0]), int(parts[1]) if len(parts) == 2 else None


def _mark_occurrence(db, series, number, done, now):
    if series["repeat"] == "progress":
        item = next((r for r in progress_items(series) if r["number"] == number), None)
    else:
        item = monthly_item(series, number)
    if item is None:
        raise tagged(ValueError("这一步还没有开始或已经撤回"), "AGENDA-006")
    if item["done"] == done:
        return item
    if not done and series["repeat"] == "progress":
        if number != max(series["completed"]):
            raise ValueError("请先撤销最近完成的一步")
        db.execute("DELETE FROM event_marks WHERE event_id=? AND number>?", (series["id"], number))
    stamp = local_stamp(now.isoformat()) if done else None
    if (done and series["repeat"] == "progress" and number < series["steps"]
            and max(item["start"][:10], stamp[:10]) == date.max.isoformat()):
        raise ValueError("下一步的日期超出范围")
    db.execute("""INSERT INTO event_marks(event_id,number,completed_at) VALUES(?,?,?)
                  ON CONFLICT(event_id,number) DO UPDATE SET completed_at=excluded.completed_at""",
               (series["id"], number, stamp))
    return {**item, "done": done, "completed_at": stamp}


def write_event(path, values, event_id=None, *, remove=False, now=None, from_todo=None):
    uid, number = _reference(event_id) if event_id is not None else (None, None)
    if uid is not None and not path.exists():
        raise tagged(ValueError("找不到这项安排"), "AGENDA-006")
    if values.keys() - {"title", "kind", "start", "end", "place", "done", "repeat", "steps", "remind"}:
        raise ValueError("安排包含无法识别的字段")
    if any(type(values[k]) is not bool for k in ("done", "remind") if k in values):
        raise ValueError("完成状态和提醒开关须为布尔值")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, kind TEXT NOT NULL,
            start TEXT NOT NULL, end TEXT, place TEXT NOT NULL, done INTEGER NOT NULL)""")
        old = None
        if from_todo is not None:
            if uid is not None or remove:
                raise ValueError("请选择一条待办安排日期")
            has_todos = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='todos'").fetchone()
            source = db.execute("SELECT text,done FROM todos WHERE id=?", (from_todo,)).fetchone() if has_todos else None
            if source is None:
                raise tagged(ValueError("这条待办已删除或已安排日期"), "AGENDA-006")
            values = {"title": source["text"], **values, "done": bool(source["done"])}
            # The original stays intact if validating or saving the dated item fails.
            db.execute("DELETE FROM todos WHERE id=?", (from_todo,))
        if uid is not None:
            rows = _read_events(db, uid)
            if not rows:
                raise tagged(ValueError("这项安排已删除"), "AGENDA-006")
            old = rows[0]
            if number is not None:
                if not old.get("repeat") or remove or values.keys() != {"done"}:
                    raise ValueError("每期编号用于完成或撤销。修改、删除整组请使用 series_id")
                return _mark_occurrence(db, old, number, values["done"], now or campus_now())
            if remove:
                db.execute("DELETE FROM events WHERE id=?", (uid,))
                return {"id": uid, "removed": True}
            if old.get("repeat") and "done" in values:
                raise ValueError("请选择要完成或撤销的那一期，如 3/1")
        item = {"title": "", "kind": "event", "start": None, "end": None, "place": "", "done": False}
        item.update(old or {})
        item.update(values)
        for key in ("title", "place"):
            if not isinstance(item[key], str):
                raise ValueError("名称和地点须为文字")
            item[key] = " ".join(item[key].splitlines()).strip()
        if not item["title"]:
            raise ValueError("请填写名称")
        if item["kind"] not in ("event", "deadline"):
            raise ValueError("类型应为日程或截止事项")
        item["start"] = local_stamp(item["start"])
        item["end"] = local_stamp(item["end"]) if item["end"] else None
        if item["kind"] == "deadline" and item["end"]:
            raise ValueError("截止事项只需填写截止时间")
        if item["end"] and item["end"] <= item["start"]:
            raise ValueError("结束时间须晚于开始时间")
        mode = item.get("repeat", "once")
        if mode not in ("once", "progress", "monthly"):
            raise ValueError("请选择单次、每日递进或每月重复")
        steps = item.get("steps") if mode == "progress" else None
        if mode == "progress" and (type(steps) is not int or not 1 <= steps <= 9999):
            raise ValueError("总步数须在 1 至 9999 之间")
        if mode != "progress" and values.get("steps") is not None:
            raise ValueError("只有每日递进需要总步数")
        history = item.get("completed", {})
        if history and (mode != old["repeat"] or item["start"][:10] != old["start"][:10]
                        or (steps is not None and steps < max(history))):
            raise ValueError("已有完成记录，请保留重复方式、首次日期和已完成的步骤")
        if mode != "once" and item["done"]:
            raise ValueError("请先将这项安排改回未完成，再设置重复方式")
        if uid is None:
            uid = db.execute("""INSERT INTO events (title,kind,start,end,place,done)
                                VALUES (:title,:kind,:start,:end,:place,:done)""", item).lastrowid
        else:
            db.execute("""UPDATE events SET title=:title,kind=:kind,start=:start,end=:end,place=:place,
                          done=:done WHERE id=:id""", item)
        if mode == "once":
            if old and old.get("repeat"):
                db.execute("DELETE FROM event_repeats WHERE event_id=?", (uid,))
            if item.get("remind"):
                db.execute("""CREATE TABLE IF NOT EXISTS event_reminders (
                    event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, notified_at TEXT)""")
                db.execute("INSERT OR IGNORE INTO event_reminders(event_id) VALUES(?)", (uid,))
            elif old and "notified_at" in old:
                db.execute("DELETE FROM event_reminders WHERE event_id=?", (uid,))
            return _read_events(db, uid)[0]
        if old and "notified_at" in old:
            db.execute("DELETE FROM event_reminders WHERE event_id=?", (uid,))
        _repeat_tables(db)
        if old and old.get("repeat") and (mode != old["repeat"] or item["start"][:10] != old["start"][:10]):
            db.execute("DELETE FROM event_marks WHERE event_id=?", (uid,))
        db.execute("""INSERT INTO event_repeats(event_id,mode,steps,remind) VALUES(?,?,?,?)
                      ON CONFLICT(event_id) DO UPDATE SET mode=excluded.mode,steps=excluded.steps,remind=excluded.remind""",
                   (uid, mode, steps, item.get("remind", True)))
        series = _read_events(db, uid)[0]
        if mode == "monthly":
            return monthly_item(series, 1)
        return list(progress_items(series))[-1]


def claim_reminders(path, moment):
    # Ordinary polling is read-only. Recheck completions and delivery receipts under the writer lock.
    if not any(due_reminders(read_events(path), moment)):
        return []
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        alerts = list(due_reminders(_read_events(db), moment))
        for item, day in alerts:
            if "series_id" not in item:
                db.execute("UPDATE event_reminders SET notified_at=? WHERE event_id=?", (item["start"], item["id"]))
                continue
            db.execute("""INSERT INTO event_marks(event_id,number,notified_on) VALUES(?,?,?)
                          ON CONFLICT(event_id,number) DO UPDATE SET notified_on=excluded.notified_on""",
                       (item["series_id"], item["number"], day))
        return [item for item, _ in alerts]


def events_on(events, day, *, today=None):
    return items_on(events, day, today or campus_now().date())


def phase(item, stamp):
    if item["done"]:
        return "done"
    if item["start"] > stamp:
        return "upcoming"
    if item.get("repeat") == "progress":
        return "step_due"
    if item["kind"] == "deadline":
        return "due" if item["start"] == stamp else "overdue"
    if item.get("repeat") == "monthly" and not item["end"]:
        return "cycle_due"
    if item["start"] == stamp or (item["end"] and stamp < item["end"]):
        return "active"
    return "past"


PHASE_LABELS = {"done": "已完成", "upcoming": "未开始", "due": "现在截止", "overdue": "已过截止时间",
                "cycle_due": "待完成", "step_due": "待推进", "active": "进行中", "past": "已结束"}


def event_times(item):
    start = datetime.fromisoformat(item["start"])
    date_text = f"{start:%m/%d} {WEEKDAYS[start.weekday()]}"
    clock = f"{start:%H:%M}"
    if item["end"]:
        end = datetime.fromisoformat(item["end"])
        clock += f"–{end:%H:%M}"
        if end.date() != start.date():
            date_text = f"{start:%m/%d}–{end:%m/%d}"
    return date_text, clock


def personal_summary(course_status, events, moment, *, include_agenda=False):
    """Choose a headline and a separate reminder from unfinished personal items."""
    return _summarize_items(course_status, agenda_items(events, moment), moment, include_agenda)


def _summarize_items(course_status, items, moment, include_agenda):
    stamp = local_stamp(moment.isoformat())
    relevant = [(item, phase(item, stamp)) for item in items]
    relevant = [(item, state) for item, state in relevant if state not in ("done", "past")]
    if not relevant:
        return {}
    relevant.sort(key=lambda pair: occurrence_key(pair[0]))
    future = [(item, state) for item, state in relevant if state != "overdue"]
    upcoming_class = course_status.get("next")
    class_start = (upcoming_class["date"] + "T" + upcoming_class["start"]) if upcoming_class else None
    featured = None
    if not course_status.get("current"):
        if future and (not class_start or future[0][0]["start"] < class_start):
            featured = future[0]
        elif not future and not class_start:
            featured = relevant[0]
    choices = [pair for pair in relevant if pair != featured]
    note = next((pair for pair in choices if pair[1] in ("overdue", "due")), choices[0] if choices else None)
    result = {}
    if include_agenda:
        overdue = [pair for pair in relevant if pair[1] == "overdue"][:1]
        result["agenda_events"] = [item for item, _ in overdue + future[:4]]
    for key, chosen in (("featured_event", featured), ("event_note", note)):
        if chosen:
            item, state = chosen
            day, clock = event_times(item)
            label = PHASE_LABELS[state]
            if state == "upcoming":
                label = "下一项安排"
                if item["kind"] == "deadline":
                    label = "今天截止" if item["start"][:10] == stamp[:10] else "截止时间"
            result[key] = {**item, "label": label, "date_text": day, "time_text": clock}
    return result


def read_checklist(store, moment):
    with store.snapshot() as (db, todos):
        events = _read_events(db) if db is not None else []
    return agenda_items(events, moment), todos


def screen_snapshot(path, moment):
    summary = screen_record(read_store(path), moment)
    dated, todos = read_checklist(TodoStore(path.parent), moment)
    total = len(dated) + len(todos)
    done = sum(item["done"] for item in dated) + sum(item["done"] for item in todos)
    return {**summary, **_summarize_items(summary, dated, moment, include_agenda=True),
            "todo_counts": {"pending": total - done, "total": total}, "todos": screen_todos(todos)}
