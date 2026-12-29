"""Local timetable shared by the desktop window and agendactl."""

import json
import re
import sqlite3
import sys
from copy import deepcopy
from dataclasses import asdict, dataclass
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


if not getattr(sys, "frozen", False):
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from terminal_errors import tagged


CAMPUS_TIME = timezone(timedelta(hours=8))
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class ImportConflict(ValueError):
    code = "AGENDA-005"


def database_path(directory=None):
    if directory is None:
        program = Path(sys.executable if getattr(sys, "frozen", False) else __file__)
        directory = program.resolve().parent / "data"
    return Path(directory).resolve() / "timetable.sqlite3"


def parse_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    return date.fromisoformat(value)


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}不能为空")
    return value.strip()


def _number(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}应在 {low} 至 {high} 之间")
    return value


@dataclass(frozen=True)
class Lesson:
    id: str
    course: str
    room: str
    date: date
    first: int
    last: int
    start: str
    end: str
    changed: bool
    cancelled: bool

    def record(self):
        return {**asdict(self), "date": self.date.isoformat()}


class Timetable:
    def __init__(self, document):
        if not isinstance(document, dict) or type(document.get("version")) is not int or document["version"] != 1:
            raise ValueError("课表需要 version 为 1 的 JSON 对象")
        self.document = {"changes": {}, **document}
        try:
            self._read(self.document)
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            raise ValueError(f"课表结构或字段有误（{exc}）") from exc

    def _read(self, doc):
        term = doc["term"]
        self.name = _text(term["name"], "学期名称")
        self.first_week = _number(term["first_week"], 1, 53, "起始周")
        self.last_week = _number(term["last_week"], self.first_week, 53, "结束周")
        self.start_date = parse_date(term["start_date"])
        if self.start_date.weekday() != 0:
            raise ValueError("录入范围须从周一开始")
        self.end_date = self.start_date + timedelta(weeks=self.last_week - self.first_week + 1, days=-1)
        self.vacation_start = parse_date(term["vacation_start"]) if "vacation_start" in term else None
        self.periods = []
        for pair in doc["periods"]:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("每节课需要开始和结束时间")
            for clock in pair:
                if not isinstance(clock, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
                    raise ValueError("节次时间格式应为 HH:MM")
            start, end = pair
            if start >= end or (self.periods and start < self.periods[-1][1]):
                raise ValueError("节次时间须递增且不能重叠")
            self.periods.append((start, end))
        if not self.periods:
            raise ValueError("请至少录入一个节次")
        self.lessons = []
        courses = doc["courses"]
        if not isinstance(courses, list):
            raise ValueError("courses 应为课程列表")
        keys = set()
        changes = doc.get("changes", {})
        if not isinstance(changes, dict):
            raise ValueError("changes 应为单次课程调整记录")
        used = set()
        for course in courses:
            key = _text(course["key"], "课程标识")
            if key != course["key"] or not re.fullmatch(r"[a-zA-Z0-9_-]+", key) or key in keys:
                raise ValueError(f"课程标识无效或重复（{key}）")
            keys.add(key)
            name = _text(course["name"], "课程名称")
            room = _text(course["room"], "教室")
            weekday = _number(course["weekday"], 1, 7, "星期")
            first, last = self._slots(course["first"], course["last"])
            for offset in range(self.last_week - self.first_week + 1):
                original = self.start_date + timedelta(weeks=offset, days=weekday - 1)
                uid = f"{original.isoformat()}/{key}"
                change = changes.get(uid, {})
                if not isinstance(change, dict) or change.keys() - {"date", "first", "last", "room", "cancelled"}:
                    raise ValueError(f"单次调整字段无效（{uid}）")
                if uid in changes:
                    used.add(uid)
                day = parse_date(change["date"]) if "date" in change else original
                if self.coverage(day) != "covered":
                    raise ValueError("调整后的日期超出已录入范围")
                a, b = self._slots(change.get("first", first), change.get("last", last))
                place = _text(change.get("room", room), "教室")
                cancelled = change.get("cancelled", False)
                if type(cancelled) is not bool:
                    raise ValueError("cancelled 应为布尔值")
                self.lessons.append(Lesson(uid, name, place, day, a, b, self.periods[a-1][0],
                                           self.periods[b-1][1], bool(change), cancelled))
        if changes.keys() - used:
            raise ValueError("单次调整引用了不存在的课程")
        self.lessons.sort(key=lambda item: (item.date, item.first, item.id))
        previous = None
        for item in self.lessons:
            if item.cancelled:
                continue
            if previous and previous.date == item.date and previous.last >= item.first:
                raise tagged(ValueError(f"{item.date} 的「{previous.course}」与「{item.course}」节次重叠"), "AGENDA-004")
            previous = item

    def _slots(self, first, last):
        return (_number(first, 1, len(self.periods), "起始节次"),
                _number(last, first, len(self.periods), "结束节次"))

    def coverage(self, day):
        if day < self.start_date:
            return "unrecorded"
        return "ended" if day > self.end_date else "covered"

    def week_number(self, day):
        if self.coverage(day) == "covered":
            return self.first_week + (day - self.start_date).days // 7
        return None

    def day(self, day):
        return [item for item in self.lessons if item.date == day]

    def status(self, moment):
        if moment.tzinfo is not None:
            moment = moment.astimezone(CAMPUS_TIME)
        day = moment.date()
        clock = moment.strftime("%H:%M")
        current, upcoming = None, None
        state = self.coverage(day)
        if state == "covered":
            state = "free"
        period = None
        for item in self.lessons:
            if item.cancelled or item.date < day:
                continue
            if item.date > day or item.start > clock:
                upcoming = item
                break
            if clock < item.end:
                current = item
                state = "in_class"
                for number in range(item.first, item.last + 1):
                    start, end = self.periods[number - 1]
                    if start <= clock < end:
                        period = number
                        break
        return {"state": state, "coverage": self.coverage(day), "period": period,
                "resume_at": None, "current": current.record() if current else None,
                "next": upcoming.record() if upcoming else None}


def read_store(path):
    try:
        path.stat()
    except FileNotFoundError:
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        row = con.execute("SELECT document FROM timetable WHERE id=1").fetchone()
    if row is None:
        return None
    try:
        return Timetable(json.loads(row[0]))
    except (TypeError, ValueError, OverflowError) as exc:
        raise tagged(ValueError(str(exc)), "STORE-004") from exc


def _write(path, transform):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    try:
        with con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("CREATE TABLE IF NOT EXISTS timetable (id INTEGER PRIMARY KEY CHECK(id=1), document TEXT NOT NULL)")
            row = con.execute("SELECT document FROM timetable WHERE id=1").fetchone()
            try:
                old = json.loads(row[0]) if row else None
            except (TypeError, ValueError) as exc:
                raise tagged(ValueError(str(exc)), "STORE-004") from exc
            new = transform(old)
            try:
                result = Timetable(new)
            except (ValueError, OverflowError) as exc:
                raise tagged(ValueError(str(exc)), "AGENDA-004") from exc
            if old != new:
                con.execute("INSERT OR REPLACE INTO timetable VALUES (1, ?)", (json.dumps(new, ensure_ascii=False),))
            return result
    finally:
        con.close()


def import_file(path, source, replace=False):
    try:
        with Path(source).open(encoding="utf-8-sig") as stream:
            document = Timetable(json.load(stream)).document
    except (ValueError, OverflowError) as exc:
        raise tagged(ValueError(str(exc)), "AGENDA-004") from exc

    def select(old):
        if old is not None and old != document and not replace:
            raise ImportConflict("已有不同的课表或单次调整。")
        return document

    return _write(path, select)


def change_lesson(path, uid, updates=None):
    try:
        path.stat()
    except FileNotFoundError as exc:
        raise tagged(ValueError("尚未导入课表"), "AGENDA-007") from exc

    def update(old):
        if old is None:
            raise tagged(ValueError("尚未导入课表"), "AGENDA-007")
        try:
            table = Timetable(old)
        except (TypeError, ValueError, OverflowError) as exc:
            raise tagged(ValueError(str(exc)), "STORE-004") from exc
        target = next((item for item in table.lessons if item.id == uid), None)
        if target is None:
            raise tagged(ValueError(f"找不到课程场次（{uid}）"), "AGENDA-006")
        new = deepcopy(table.document)
        changes = new["changes"]
        if updates is None:
            changes.pop(uid, None)
        else:
            original_date, key = uid.split("/")
            rule = next(course for course in new["courses"] if course["key"] == key)
            original = {"date": original_date, "room": rule["room"].strip(), "first": rule["first"],
                        "last": rule["last"], "cancelled": False}
            combined = {**changes.get(uid, {}), **updates}
            delta = {k: v for k, v in combined.items() if k not in original or v != original[k]}
            if delta:
                changes[uid] = delta
            else:
                changes.pop(uid, None)
        return new

    return _write(path, update)


def day_record(table, day):
    return {"date": day.isoformat(), "weekday": WEEKDAYS[day.weekday()], "week": table.week_number(day),
            "coverage": table.coverage(day), "lessons": [item.record() for item in table.day(day)]}


def screen_record(table, moment):
    if table is None:
        return {"state": "not_configured"}
    if moment.tzinfo is not None:
        moment = moment.astimezone(CAMPUS_TIME)
    day = moment.date()
    status = table.status(moment)
    if status["state"] == "ended" and table.vacation_start and day <= table.vacation_start:
        status["days_until_vacation"] = (table.vacation_start - day).days
    anchor = max(day, table.start_date)
    monday = anchor - timedelta(days=anchor.weekday())
    sunday = monday + timedelta(days=6)
    week = table.week_number(anchor)
    now = (day, moment.strftime("%H:%M"))
    upcoming = [item for item in table.lessons if not item.cancelled and (item.date, item.start) > now]
    return {**status, "end_date": table.end_date.isoformat(), "week": week,
            "week_start": monday.isoformat() if week else None, "week_end": sunday.isoformat() if week else None,
            "today_count": sum(not item.cancelled for item in table.day(day)),
            "upcoming_lessons": [item.record() for item in upcoming[:4]],
            "lessons": [item.record() for item in table.lessons if monday <= item.date <= sunday] if week else []}


def campus_now():
    return datetime.now(CAMPUS_TIME)
