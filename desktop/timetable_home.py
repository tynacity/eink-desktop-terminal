"""Fill the approved 648 × 480 home page with the current timetable snapshot."""

from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from shared_todos import screen_todos

from PIL import Image, ImageDraw, ImageFont, ImageOps

from minute_refresh import BATTERY_AREA, ENVIRONMENT_AREA


BASE = Path(__file__).with_name("home-base-648x480.png")
REGULAR, BOLD = "msyh.ttc", "msyhbd.ttc"
LATIN, SEMIBOLD, NUMBERS = "segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"
DAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
LEFT, RIGHT = 24, 623


@lru_cache(maxsize=64)
def font(face, size):
    return ImageFont.truetype(str(Path("C:/Windows/Fonts") / face), size)


def text(page, x, middle, value, size, face=REGULAR, *, width=None, right=False, white=False):
    if not value or (width is not None and width <= 0):
        return x
    letters = font(face, size)
    if width is not None and letters.getlength(value) > width:
        while value and letters.getlength(value + "…") > width:
            value = value[:-1]
        if not value:
            return x
        value += "…"
    left, top, r, bottom = letters.getbbox(value)
    mask = Image.new("L", (r - left + 4, bottom - top + 4))
    ImageDraw.Draw(mask).text((2 - left, 2 - top), value, font=letters, fill=255)
    mask = mask.point(lambda v: 255 if v >= 120 else 0, mode="1")
    box = mask.getbbox()
    if not box:
        return x
    mask = mask.crop(box)
    if right:
        x -= mask.width - 1
    y = middle - mask.height // 2
    page.paste(int(white), (x, y, x + mask.width, y + mask.height), mask)
    return x if right else x + mask.width


def course_row(lesson):
    return {"kind": "course", "title": lesson["course"], "place": lesson["room"],
            "start": lesson["date"] + "T" + lesson["start"], "end": lesson["date"] + "T" + lesson["end"],
            "changed": lesson.get("changed", False), "id": lesson.get("id")}


def day_label(day, today):
    if day == today:
        return "今天"
    if day == today + timedelta(days=1):
        return "明天"
    if today < day < today + timedelta(days=7):
        return DAYS[day.weekday()]
    return f"{day.month}/{day.day}"


def headline(data, now):
    if data.get("current"):
        return course_row(data["current"])
    candidate = data.get("featured_event")
    if not candidate and data.get("next"):
        candidate = course_row(data["next"])
    if candidate and (data["state"] != "free" or candidate["start"][:10] <= now.date().isoformat()):
        return candidate
    return None


def duration(minutes):
    hours, mins = divmod(minutes, 60)
    if not hours:
        return f"{mins} min"
    return f"{hours}h {mins}m" if mins else f"{hours}h"


def focus(page, data, now, item, *, offline=False):
    draw = ImageDraw.Draw(page)
    state = data["state"]
    intro = detail = relative = place = when = ""
    today = now.date().isoformat()
    if item:
        start = datetime.fromisoformat(item["start"])
        end = datetime.fromisoformat(item["end"]) if item.get("end") else None
        when = start.strftime("%H:%M")
        if end:
            when += "–" + (end.strftime("%H:%M") if start.date() == end.date() else end.strftime("%m/%d %H:%M"))
        title, place = item["title"], item["place"]
        current = item["kind"] == "course" and data.get("current") is not None
        if item["kind"] == "course":
            intro = "正在上课" if current else "下一节课"
            if current and data.get("period") is not None and not offline:
                detail = f"第 {data['period']} 节"
            if item.get("changed"):
                detail = (detail + " · 调课").lstrip(" ·")
        else:
            intro = item.get("label", "个人日程")
            if intro == "下一项安排":
                intro = "个人日程"
            if state == "free" and start.date() == now.date():
                if data.get("today_count") == 0:
                    detail = "今天没课"
                elif not data.get("next") or data["next"]["date"] > today:
                    detail = "课已上完"
        if start.date() != now.date():
            detail = f"{start.month}/{start.day} {DAYS[start.weekday()]}" + (f" · {detail}" if detail else "")
        if not offline and end and start <= now < end:
            relative = "余 " + duration(int((end - now).total_seconds() // 60))
            elapsed = (now - start) / (end - start)
            draw.rectangle((LEFT, 221, LEFT + round((RIGHT - LEFT) * elapsed), 224), fill=0)
        elif not offline and start.date() == now.date() and now < start:
            distance = duration(int((start - now).total_seconds() // 60))
            if item["kind"] == "course":
                relative = distance + " 后"
            elif item["kind"] == "deadline":
                relative = "余 " + distance
    else:
        intro = "课程安排"
        title = {"unavailable": "课表暂时打不开", "not_configured": "还没有课表",
                 "unrecorded": "还没有今天的课表", "ended": "本学期已结课"}.get(state)
        if title is None:
            intro = ""
            draw.rectangle((LEFT, 103, LEFT + 4, 124), fill=1)
            title = "今天的课已上完" if data.get("today_count") else "今天没课"
            week = [s for s in data.get("lessons", []) if not s.get("cancelled")]
            if week:
                done = sum((s["date"], s["end"]) <= (today, now.strftime("%H:%M")) for s in week)
                when = f"本周已上 {done}/{len(week)} 次课"
        elif state == "ended" and data.get("end_date"):
            end_date = date.fromisoformat(data["end_date"])
            when = f"{end_date.month} 月 {end_date.day} 日结课"
    edge = text(page, 38, 114, intro, 20, BOLD)
    right = text(page, RIGHT, 114, relative, 19, right=True)
    text(page, edge + 14, 114, detail, 18, width=right - edge - 25)
    text(page, LEFT, 160, title, 44, BOLD, width=600)
    # Only scheduled items have a clock time here. A Chinese date can also start with digits.
    edge = text(page, LEFT, 202, when, 23, SEMIBOLD if item else REGULAR)
    if place:
        draw.line((edge + 15, 194, edge + 15, 210), fill=0)
        text(page, edge + 31, 202, place, 22, width=RIGHT - edge - 30)


def identity(item):
    return item["kind"], item.get("id"), item["start"], item["title"]


def following(data, stamp, hero):
    # Older agenda clients provide the displayed week, the next course and one personal reminder.
    courses = list(data.get("upcoming_lessons", data.get("lessons", ())))
    if data.get("next"):
        courses.append(data["next"])
    rows = [course_row(course) for course in courses if not course.get("cancelled")
            and course["date"] + "T" + course["start"] > stamp]
    rows.extend(data.get("agenda_events", ()))
    rows.extend(data[k] for k in ("featured_event", "event_note") if data.get(k))
    unique = {identity(row): row for row in rows if not row.get("done")}
    if hero:
        unique.pop(identity(hero), None)
    return sorted(unique.values(), key=lambda row: (row["start"], row["kind"] != "course"))[:3]


def draw_agenda(page, rows, now, wide, size):
    previous = None
    for i, row in enumerate(rows):
        y = 286 + (47 if wide else 50) * i
        day = date.fromisoformat(row["start"][:10])
        stamp = row["start"][11:16]
        if day != previous:
            text(page, LEFT, y, day_label(day, now.date()), 17, width=51 if wide else 41)
        previous = day
        place = row.get("place", "")
        if row.get("changed"):
            place = "调课" + (" · " + place if place else "")
        if row["kind"] == "deadline":
            tag = "已过截止时间" if row["start"] < now.isoformat(timespec="minutes") else "截止"
            place = tag + (" · " + place if place else "")
        if wide:
            if row.get("end"):
                stamp += "–" + row["end"][11:16]
            text(page, 78, y, stamp, 22, SEMIBOLD, width=165)
            room_left = text(page, RIGHT, y, place, 19, right=True, width=130)
            text(page, 255, y, row["title"], size + 1, width=room_left - 263)
        else:
            text(page, 68, y, stamp, 22, SEMIBOLD)
            text(page, 150, y, row["title"], min(size, 24), width=199)
            text(page, 150, y + 21, place, 16, width=199)
    if not rows:
        text(page, LEFT, 286, "暂无安排", 19)


def show_todo_column(todos):
    return any(not todo["done"] for todo in todos)


def draw_todos(page, todos, size, counts=None):
    todos = screen_todos(todos)
    draw = ImageDraw.Draw(page)
    if not todos:
        draw.rectangle((354, 237, RIGHT, 408), fill=1)
        pending = counts["pending"] if counts is not None else 0
        text(page, RIGHT, 253, f"待办  {pending}", 18, right=True)
        return
    if counts is None:
        text(page, RIGHT, 253, f"{sum(t['done'] for t in todos)}/{len(todos)}", 18, SEMIBOLD, right=True)
    else:
        pending, total = counts["pending"], counts["total"]
        text(page, 439, 253, str(pending), 19, SEMIBOLD, width=65)
        text(page, RIGHT, 253, f"已完成 {total - pending}/{total}", 16, right=True, width=116)
    remaining = sum(not t["done"] for t in todos[3:])
    for i, item in enumerate(todos[:3]):
        y = 287 + 43 * i
        done = item["done"]
        draw.rectangle((384, y - 8, 400, y + 8), fill=0 if done else 1, outline=0, width=2)
        if done:
            draw.line((387, y, 391, y + 4, 398, y - 5), fill=1, width=2)
        title, *notes = item["text"].split(" · ")
        text(page, 413, y, title, min(size, 25), width=211)
        if len(todos) == 1:
            for n, note in enumerate(notes[:3]):
                text(page, 413, y + 31 + 26 * n, note, 18, width=211)
        elif notes and (i < 2 or not remaining):
            text(page, 413, y + 21, " · ".join(notes), 15, width=211)
    if remaining:
        text(page, 413, 402, f"+{remaining}", 17, SEMIBOLD)


def draw_metrics(page, status):
    draw = ImageDraw.Draw(page)
    for left, right, name, label in ((24, 178, "cpu", "CPU"), (196, 350, "gpu", "GPU"),
                                     (368, 535, "ram", "内存")):
        text(page, left, 442, label, 16, BOLD)
        draw.line((left, 460, right, 460), fill=0)
        value = status.get(name + "_avg", status.get(name))
        peak = status.get(name + "_peak")
        suffix = ""
        if name == "ram" and status.get("ram_used") is not None:
            used = status["ram_used"]
            suffix = f"{used / 1024:.1f} TiB" if used >= 1024 else f"{used:.1f} GiB"
        elif peak is not None:
            suffix = f"({peak:.0f}%)"
        edge = text(page, right, 442, suffix, 16, LATIN, right=True)
        gap = (12 if name == "ram" else 6) if suffix else 0
        text(page, edge - gap, 442, "—" if value is None else f"{value:.0f}%",
             22, SEMIBOLD, right=True)
        if value is not None and value > 0:
            draw.rectangle((left, 458, left + round((right - left) * min(value, 100) / 100), 462), fill=0)
        if peak is not None:
            marker = left + round((right - left) * min(100, max(0, peak)) / 100)
            draw.rectangle((max(left, marker - 1), 455, marker, 465), fill=0)


def draw_batteries(page, batteries):
    draw = ImageDraw.Draw(page)
    left, top, right, bottom = BATTERY_AREA
    y = (top + bottom) // 2
    for key, x in (("headset", left + 22), ("mouse", right - 17)):
        device = batteries.get(key, {})
        level = None if device.get("last_known") else device.get("percent")
        box = (x - 15, y - 15, x + 15, y + 15)
        if level is not None:
            segments = (level + 9) // 10
            for segment in range(10):
                angle = -90 + segment * 36
                draw.arc(box, angle + 3, angle + 32, fill=0, width=4 if segment < segments else 1)
        if key == "headset":
            draw.arc((x - 7, y - 7, x + 7, y + 7), 180, 360, fill=0, width=2)
            for side in (x - 8, x + 5):
                draw.rounded_rectangle((side, y - 1, side + 3, y + 6), radius=1, fill=0)
        else:
            draw.rounded_rectangle((x - 6, y - 8, x + 6, y + 8), radius=6, outline=0, width=2)
            draw.line((x - 5, y - 1, x + 5, y - 1), fill=0)
            draw.line((x, y - 7, x, y - 1), fill=0)
            draw.rectangle((x - 1, y - 5, x + 1, y - 3), fill=0)
        if level is None:
            slash = (x - 12, y + 12, x + 12, y - 12)
            draw.line(slash, fill=1, width=4)
            draw.line(slash, fill=0, width=2)


def draw_environment(page, reading, dark_header=False):
    left, top, _, _ = ENVIRONMENT_AREA
    x, y = left + 12, top + 14
    ink = int(dark_header)
    draw = ImageDraw.Draw(page)
    # Thermometer and drop remain legible in one bit, including the reversed header.
    draw.rounded_rectangle((x - 3, y - 10, x + 3, y + 4), radius=3, outline=ink, width=2)
    draw.ellipse((x - 5, y, x + 5, y + 10), fill=1 - ink, outline=ink, width=2)
    draw.line((x, y - 4, x, y + 5), fill=ink, width=2)
    draw.ellipse((x - 2, y + 3, x + 2, y + 7), fill=ink)
    text(page, x + 14, y, f"{reading['temperature_c']:.1f}°C", 19, SEMIBOLD, white=dark_header)
    y += 27
    draw.line((x - 6, y, x, y - 8, x + 6, y), fill=ink, width=2)
    draw.line((x, y - 9, x, y - 6), fill=ink)
    draw.arc((x - 7, y - 5, x + 7, y + 9), 340, 560, fill=ink, width=2)
    text(page, x + 14, y, f"{reading['humidity_pct']}%", 19, SEMIBOLD, white=dark_header)


def render_home(status, now, data, size, dark_header, border, show_metrics, todos, avatar_path, agent_label,
                *, offline_synced_at=None):
    with Image.open(BASE) as template:
        page = template.copy()
    now = now.replace(tzinfo=None, second=0, microsecond=0)
    draw = ImageDraw.Draw(page)
    if not border:
        draw.rectangle((6, 6, 641, 473), outline=1)
    weekday = DAYS[now.weekday()]
    if data.get("week") and data["state"] not in ("unrecorded", "ended"):
        weekday += f"  ·  第 {data['week']} 周"
    if offline_synced_at is not None:
        draw.rectangle((12, 10, 636, 78), fill=1)
        text(page, LEFT, 44, f"{now.month}月{now.day}日", 44, BOLD)
        text(page, 270, 47, weekday, 20)
        text(page, RIGHT, 44, "离线课表", 22, BOLD, right=True)
    else:
        text(page, LEFT, 44, now.strftime("%H:%M"), 60, NUMBERS)
        text(page, 220, 30, f"{now.month}月{now.day}日", 24, BOLD)
        text(page, 220, 57, weekday, 17)
        if status.get("environment"):
            draw_environment(page, status["environment"])
    if offline_synced_at is None and avatar_path:
        with Image.open(avatar_path) as avatar:
            page.paste(avatar, (458, 16))
        confirm = agent_label == "需要确认"
        if confirm:
            draw.rounded_rectangle((525, 42, RIGHT, 70), radius=3, fill=0)
        text(page, 532, 56, agent_label, 22, BOLD, white=confirm)
    elif offline_synced_at is None:
        draw.rectangle((525, 16, RIGHT, 71), fill=1)
        text(page, RIGHT, 44, "课程表", 22, BOLD, right=True)
    if dark_header:
        box = (12, 10, 636, 78)
        page.paste(ImageOps.invert(page.crop(box).convert("L")).convert("1"), box)
    hero = headline(data, now)
    focus(page, data, now, hero, offline=offline_synced_at is not None)
    split = show_todo_column(todos)
    draw_todos(page, todos if split else (), size, data.get("todo_counts") if offline_synced_at is None else None)
    draw_agenda(page, following(data, now.isoformat(timespec="minutes"), hero), now, not split, size)
    metrics = show_metrics and offline_synced_at is None
    # The original artwork has full-width meter labels and tracks here.
    draw.rectangle((LEFT, 426 if metrics else 420, RIGHT, 468), fill=1)
    if metrics:
        draw_metrics(page, status)
    if offline_synced_at is None:
        draw_batteries(page, status.get("batteries") or {})
    else:
        text(page, LEFT, 446, f"上次同步  {offline_synced_at:%m/%d %H:%M}", 19)
    return page
