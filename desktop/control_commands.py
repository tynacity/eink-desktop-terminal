"""Command-line options and validated edits shared by the CLI and desktop owner."""

import argparse
from dataclasses import replace


OPTIONS = {
    "port": {}, "baudrate": {"type": int, "choices": (115200, 460800)},
    "refresh": {"choices": ("fast", "full")}, "interval": {"type": int},
    "title": {}, "subtitle": {}, "note": {},
    "dashboard_style": {"choices": ("classic", "minimal", "cards", "timetable")},
    "dashboard_font_size": {"type": int},
    **{name: {"action": argparse.BooleanOptionalAction} for name in
       ("dark_header", "dashboard_border", "show_metrics", "close_to_tray", "start_updates")},
}


def image_options(parser):
    parser.add_argument("--fit", choices=("contain", "crop"), default="contain")
    parser.add_argument("--conversion", choices=("dither", "threshold"), default="dither")
    parser.add_argument("--rotation", type=int, choices=(0, 90, 180, 270), default=0)
    parser.add_argument("--invert", action="store_true")
    for name, default in (("threshold", 128), ("brightness", 100), ("contrast", 100), ("gamma", 100),
                          ("sharpness", 0), ("crop-x", 50), ("crop-y", 50)):
        parser.add_argument("--" + name, type=int, default=default)


def add_controls(commands):
    for name, help_text in (
        ("follow", "Switch to the live Codex dashboard and start automatic updates"),
        ("pause", "Pause updates and cancel queued work; an active transfer can finish"),
        ("restore", "Return from an image to the dashboard and restore the previous update mode"),
        ("cancel", "Cancel a queued frame"), ("quit", "Gracefully exit the desktop controller"),
        ("takeover", "Request that the legacy watcher stop and observe its handover cooldown"),
        ("ports", "List available serial ports"), ("history", "List recent confirmed image uploads"),
    ):
        commands.add_parser(name, help=help_text)
    refresh = commands.add_parser("refresh", help="Refresh the current content once and wait for device DONE")
    refresh.add_argument("--wait", type=int, default=0, metavar="SECONDS")
    preview = commands.add_parser("preview", help="Render/export a monochrome PNG without sending it")
    preview.add_argument("--output", required=True, help="Destination PNG on the caller's computer")
    src = preview.add_mutually_exclusive_group()
    src.add_argument("--image", metavar="FILE", help="Render a local image using the push options")
    src.add_argument("--confirmed", action="store_true", help="Export the last device-confirmed frame")
    src.add_argument("--dashboard", action="store_true", help="Preview the dashboard even in image mode")
    src.add_argument("--editor", action="store_true", help="Export the current image-editor preview")
    src.add_argument("--draft", action="store_true", help="Preview the panel's unsaved dashboard design")
    image_options(preview)
    for key in ("title", "subtitle", "note", "dashboard_style", "dashboard_font_size",
                "dark_header", "dashboard_border", "show_metrics"):
        preview.add_argument("--" + key.replace("_", "-"), default=argparse.SUPPRESS, **OPTIONS[key])
    settings = commands.add_parser("settings", help="Read or update saved device, layout and startup settings")
    subs = settings.add_subparsers(dest="operation", required=True)
    subs.add_parser("get")
    edit = subs.add_parser("set")
    for key, options in OPTIONS.items():
        edit.add_argument("--" + key.replace("_", "-"), default=argparse.SUPPRESS, **options)
    todo = commands.add_parser("todo", help="Manage dashboard tasks by their one-based position")
    actions = todo.add_subparsers(dest="operation", required=True)
    actions.add_parser("list")
    actions.add_parser("add").add_argument("text")
    for name in ("edit", "done", "undo", "remove"):
        sub = actions.add_parser(name)
        sub.add_argument("index", type=int)
        if name == "edit":
            sub.add_argument("text")
    login = commands.add_parser("login", help="Read or change the current-user login startup setting")
    login.add_argument("operation", choices=("get", "on", "off"))
    logs = commands.add_parser("logs", help="Read recent controller log lines")
    logs.add_argument("--lines", type=int, default=30)


def edited_settings(settings, request):
    if request["command"] == "settings":
        updates = request["values"]
        if not isinstance(updates, dict) or not updates or updates.keys() - OPTIONS.keys():
            raise ValueError("Specify supported settings to change.")
        updates = {key: value.strip() if isinstance(value, str) else value for key, value in updates.items()}
        updated = replace(settings, **updates)
    else:
        items = [dict(todo) for todo in settings.todos]
        op = request["operation"]
        if op == "add":
            items.append({"text": request["text"].strip(), "done": False})
        else:
            index = request["index"]
            if type(index) is not int or not 1 <= index <= len(items):
                raise ValueError("No task at that position.")
            if op == "remove":
                items.pop(index - 1)
            elif op == "edit":
                items[index - 1]["text"] = request["text"].strip()
            elif op in ("done", "undo"):
                items[index - 1]["done"] = op == "done"
            else:
                raise ValueError("Unknown task operation.")
        updated = replace(settings, todos=items)
    updated.validate()
    return updated
