"""Personal appointments and deadlines, kept separately from imported courses."""

import sqlite3
from contextlib import closing
from datetime import datetime

from agenda.timetable import CAMPUS_TIME, WEEKDAYS, read_store, screen_record
from shared_todos import TodoStore, screen_todos
from terminal_errors import tagged


def local_stamp(value):
    if not isinstance(value, str) or len(value) < 16 or value[10:11] not in ("T", " "):
        raise ValueError("请填写日期和时间，例如 2026-12-01 14:00")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        moment = moment.astimezone(CAMPUS_TIME)
    return moment.replace(tzinfo=None).isoformat(timespec="minutes")


def _record(row):
    item = dict(row)
    item["done"] = bool(item["done"])
    return item


def read_events(path):
    try:
        path.stat()
    except FileNotFoundError:
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
            return []
        rows = db.execute("SELECT id,title,kind,start,end,place,done FROM events ORDER BY start, id")
        items = []
        for row in rows:
            try:
                if (not isinstance(row["title"], str) or not row["title"].strip()
                        or not isinstance(row["place"], str) or row["kind"] not in ("event", "deadline")
                        or row["done"] not in (0, 1) or local_stamp(row["start"]) != row["start"]
                        or (row["end"] is not None and (local_stamp(row["end"]) != row["end"]
                            or row["end"] <= row["start"] or row["kind"] == "deadline"))):
                    raise ValueError("安排字段无效")
            except (ValueError, OverflowError) as exc:
                raise tagged(ValueError(f"第 {row['id']} 项安排的数据有误"), "STORE-004") from exc
            items.append(_record(row))
        return items


def write_event(path, values, event_id=None, *, remove=False):
    if event_id is not None:
        try:
            path.stat()
        except FileNotFoundError as exc:
            raise tagged(ValueError("找不到这项安排"), "AGENDA-006") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, kind TEXT NOT NULL,
            start TEXT NOT NULL, end TEXT, place TEXT NOT NULL, done INTEGER NOT NULL)""")
        item = {"title": "", "kind": "event", "start": None, "end": None, "place": "", "done": False}
        if event_id is not None:
            row = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                raise tagged(ValueError("这项安排已删除"), "AGENDA-006")
            item.update(_record(row))
            if remove:
                db.execute("DELETE FROM events WHERE id=?", (event_id,))
                return {"id": event_id, "removed": True}
        if values.keys() - {"title", "kind", "start", "end", "place", "done"}:
            raise ValueError("安排包含无法识别的字段")
        item.update(values)
        for key in ("title", "place"):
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
        if event_id is None:
            event_id = db.execute("""INSERT INTO events (title,kind,start,end,place,done)
                                 VALUES (:title,:kind,:start,:end,:place,:done)""", item).lastrowid
        else:
            db.execute("""UPDATE events SET title=:title,kind=:kind,start=:start,end=:end,place=:place,
                          done=:done WHERE id=:id""", item)
        return {**item, "id": event_id}


def events_on(events, day):
    start = day.isoformat() + "T00:00"
    return [item for item in events if item["start"][:10] == start[:10] or
            (item["end"] and item["start"] < start < item["end"])]


def phase(item, stamp):
    if item["done"]:
        return "done"
    if item["start"] > stamp:
        return "upcoming"
    if item["kind"] == "deadline":
        return "due" if item["start"] == stamp else "overdue"
    if item["start"] == stamp or (item["end"] and stamp < item["end"]):
        return "active"
    return "past"


PHASE_LABELS = {"done": "已完成", "upcoming": "未开始", "due": "现在截止", "overdue": "已过截止时间",
                "active": "进行中", "past": "已结束"}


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
    stamp = local_stamp(moment.isoformat())
    relevant = [(item, phase(item, stamp)) for item in events]
    relevant = [(item, state) for item, state in relevant if state not in ("done", "past")]
    if not relevant:
        return {}
    relevant.sort(key=lambda pair: (pair[0]["start"], pair[0]["id"]))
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


def screen_snapshot(path, moment):
    summary = screen_record(read_store(path), moment)
    events = read_events(path.with_name("events.sqlite3"))
    return {**summary, **personal_summary(summary, events, moment, include_agenda=True),
            "todos": screen_todos(TodoStore(path.parent).list())}
