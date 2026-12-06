import json
import sys
from datetime import datetime, timedelta

from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from agenda.recurrence import agenda_items
from agenda.personal import events_on, personal_summary, read_events, screen_snapshot, write_event
from agenda.timetable import (WEEKDAYS, campus_now, change_lesson, database_path, day_record,
                       import_file, parse_date, read_store, screen_record)
from shared_todos import TodoStore, add_todo_commands
from terminal_errors import JsonParser, catalog_result, code_for, describe, tagged


def add_event_commands(commands):
    quick = commands.add_parser("add", help="记一件事，可选日期和重复方式")
    quick.set_defaults(action="add")
    actions = commands.add_parser("event", help="管理个人日程和截止事项").add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="列出所有安排，或只看指定日期")
    listing.add_argument("--date")
    for action, sub in (("add", quick), ("add", actions.add_parser("add", help="添加安排")),
                        ("edit", actions.add_parser("edit", help="修改安排"))):
        if action == "add":
            sub.add_argument("title", help="名称")
        else:
            sub.add_argument("id", help="单次或整组编号")
            sub.add_argument("--title")
        sub.add_argument("--kind", choices=("event", "deadline"))
        sub.add_argument("--at", dest="start", required=action == "add" and sub is not quick,
                         help="开始或截止时间，如 2026-12-01T14:00")
        end_options = sub.add_mutually_exclusive_group()
        end_options.add_argument("--end", help="可选的结束日期和时间")
        if action == "edit":
            end_options.add_argument("--clear-end", action="store_true", help="清除结束时间")
        sub.add_argument("--place", help="地点")
        sub.add_argument("--repeat", choices=("once", "progress", "monthly"), help="单次、按完成逐日递进、每月固定日")
        sub.add_argument("--steps", type=int, help="每日递进的总步数")
        alert = sub.add_mutually_exclusive_group()
        alert.add_argument("--remind", dest="remind", action="store_true", help="到点提醒")
        alert.add_argument("--no-remind", dest="remind", action="store_false", help="关闭到点提醒")
        sub.set_defaults(remind=None)
    for action, desc in (("done", "标为完成"), ("undo", "改回未完成"), ("remove", "删除安排")):
        actions.add_parser(action, help=desc).add_argument("id", help="单次编号、某一期的编号，或删除整组用的 series_id")


def event_command(args, path):
    if args.action == "list":
        events = read_events(path)
        return {"events": events_on(events, parse_date(args.date)) if args.date else agenda_items(events, campus_now())}
    if args.action in ("done", "undo", "remove"):
        return write_event(path, {"done": args.action == "done"}, args.id, remove=args.action == "remove")
    values = {key: value for key, value in vars(args).items()
              if key in ("title", "start", "end", "place", "kind", "repeat", "steps", "remind") and value is not None}
    if getattr(args, "clear_end", False) or (values.get("kind") == "deadline" and "end" not in values):
        values["end"] = None
    if not values:
        raise ValueError("请指定要修改的内容")
    if args.command == "add" and not args.start:
        if values.keys() != {"title"}:
            raise ValueError("指定时间、重复或提醒时，请填写 --at")
        return TodoStore(path.parent).apply("add", text=args.title)[-1]
    return write_event(path, values, getattr(args, "id", None))


def run():
    parser = JsonParser(description="桌面终端 · 课程与日程，结果为 UTF-8 JSON")
    parser.add_argument("--data-dir", help="指定本地数据目录")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("errors", help="查询错误码").add_argument("code", nargs="?")
    commands.add_parser("info", help="查看数据位置、教学周范围与节次")
    for cmd, desc in (("day", "查询一天的课程，默认今天"), ("week", "查询指定日期所在的教学周")):
        sub = commands.add_parser(cmd, help=desc)
        sub.add_argument("date", nargs="?", help="YYYY-MM-DD")
    for cmd, desc in (("now", "查看正在做什么、下一节课和个人安排"), ("screen", "查看墨水屏的日程与周课表")):
        sub = commands.add_parser(cmd, help=desc)
        sub.add_argument("--at", help="北京时间，例如 2026-12-01T10:15，可附时区")
    sub = commands.add_parser("import", help="从课表 JSON 导入")
    sub.add_argument("file")
    sub.add_argument("--replace", action="store_true", help="用该文件替换已有课表及单次调整")
    sub = commands.add_parser("move", help="调整一次课程，id 来自 day 或 week")
    sub.add_argument("id")
    sub.add_argument("--date", help="目标日期")
    sub.add_argument("--periods", nargs=2, metavar=("FIRST", "LAST"), type=int, help="起止节次")
    sub.add_argument("--room", help="教室")
    for cmd, desc in (("cancel", "停开一次课程"), ("reset", "恢复这一次的原课表安排")):
        commands.add_parser(cmd, help=desc).add_argument("id")
    add_event_commands(commands)
    add_todo_commands(commands)
    args = parser.parse_args()
    if args.command == "errors":
        return catalog_result(args.code)
    path = database_path(args.data_dir)
    event_path = path.with_name("events.sqlite3")
    if args.command == "todo":
        store = TodoStore(path.parent)
        rows = (store.list() if args.operation == "list" else
                store.apply(args.operation, text=getattr(args, "text", None), uid=getattr(args, "uid", None)))
        return {"todos": rows}
    if args.command in ("add", "event"):
        try:
            return event_command(args, event_path)
        except ValueError as exc:
            if getattr(exc, "code", None):
                raise
            raise tagged(ValueError(str(exc)), "AGENDA-008") from exc
    if args.command == "screen":
        moment = datetime.fromisoformat(args.at) if args.at else campus_now()
        return screen_snapshot(path, moment)
    if args.command == "import":
        table = import_file(path, args.file, args.replace)
    elif args.command in ("move", "cancel", "reset"):
        if args.command == "move":
            updates = {}
            if args.date:
                updates["date"] = args.date
            if args.periods:
                updates["first"], updates["last"] = args.periods
            if args.room is not None:
                updates["room"] = args.room
            if not updates:
                raise ValueError("请指定 --date、--periods 或 --room")
        else:
            updates = {"cancelled": True} if args.command == "cancel" else None
        table = change_lesson(path, args.id, updates)
        return next(item.record() for item in table.lessons if item.id == args.id)
    else:
        table = read_store(path)
    if args.command in ("info", "import"):
        if table is None:
            return {"database": str(path), "term": None}
        return {"database": str(path), "term": table.name, "from": str(table.start_date),
                "through": str(table.end_date), "first_week": table.first_week, "last_week": table.last_week,
                "courses": len(table.document["courses"]), "occurrences": len(table.lessons),
                "periods": table.periods}
    events = read_events(event_path)
    if args.command == "now":
        moment = datetime.fromisoformat(args.at) if args.at else campus_now()
        summary = table.status(moment) if table else screen_record(table, moment)
        return {**summary, **personal_summary(summary, events, moment)}

    def daily(day):
        record = day_record(table, day) if table else {"date": day.isoformat(), "weekday": WEEKDAYS[day.weekday()],
                                                      "week": None, "coverage": "not_configured", "lessons": []}
        return {**record, "events": events_on(events, day)}

    day = parse_date(args.date) if args.date else campus_now().date()
    if args.command == "day":
        return daily(day)
    monday = day - timedelta(days=day.weekday())
    return {"term": table.name if table else None, "week": table.week_number(monday) if table else None,
            "days": [daily(monday + timedelta(days=i)) for i in range(7)]}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(run(), ensure_ascii=False, indent=2))
    except Exception as error:
        default = "INPUT-001" if isinstance(error, (ValueError, OverflowError)) else (
            "STORE-005" if isinstance(error, OSError) else "SYS-001")
        print(json.dumps({"error": str(error), "status": "error", "message": str(error),
                          **describe(code_for(error, default))}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
