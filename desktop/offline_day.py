"""Prepare and replay one day of course pages without a connection to the panel."""

from bisect import bisect_right
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import struct
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile
import zlib

from main import FRAME_BYTES
from timetable_home import render_home


CAMPUS = timezone(timedelta(hours=8))


def campus_time(value):
    return value.astimezone(CAMPUS) if value.tzinfo else value.replace(tzinfo=CAMPUS)


def export_day(day, destination, data_dir=None):
    from app_runtime import load_timetable
    path = Path(destination).resolve()
    if path.suffix.lower() != ".einkday":
        raise ValueError("请选择 .einkday 文件作为导出位置。")
    start = datetime.combine(day, time.min, CAMPUS)
    synced = datetime.now(CAMPUS)
    first = load_timetable(start, data_dir=data_dir)
    minutes = {0}
    for lesson in first.get("lessons", ()):
        if lesson["date"] == day.isoformat() and not lesson.get("cancelled"):
            for key in ("start", "end"):
                clock = time.fromisoformat(lesson[key])
                minutes.add(clock.hour * 60 + clock.minute)
    minutes = sorted(minutes)
    manifest = {"version": 1, "date": day.isoformat(), "synced_at": synced.isoformat(timespec="seconds"),
                "minutes": minutes}
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        with ZipFile(temporary, "w") as archive:
            for minute in minutes:
                stamp = start + timedelta(minutes=minute)
                record = load_timetable(stamp, data_dir=data_dir) if minute else first
                if any(record.get(key) != first.get(key) for key in ("lessons", "todos")):
                    raise ValueError("导出过程中课表或待办已更新，请重新导出。")
                # Pages change at lesson boundaries. Personal events have their own schedule.
                courses = {k: v for k, v in record.items() if k not in ("agenda_events", "featured_event", "event_note")}
                page = render_home({}, stamp, courses, 22, False, False, False, first.get("todos", []),
                                   None, "", offline_synced_at=synced)
                archive.writestr(f"{minute:04d}.bin", page.tobytes())
            archive.writestr("manifest.json", json.dumps(manifest))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"status": "ok", **manifest, "output": str(path), "pages": len(minutes)}


def read_manifest(archive):
    if archive.getinfo("manifest.json").file_size > 16384:
        raise ValueError("离线课表目录过大。")
    info = json.loads(archive.read("manifest.json"))
    if not isinstance(info, dict) or info.get("version") != 1:
        raise ValueError("离线课表版本无效。")
    date.fromisoformat(info["date"])
    datetime.fromisoformat(info["synced_at"])
    minutes = info["minutes"]
    if (not isinstance(minutes, list) or not minutes
            or any(type(m) is not int or not 0 <= m < 1440 for m in minutes)
            or minutes != sorted(set(minutes)) or minutes[0] != 0):
        raise ValueError("离线课表的换页时间无效。")
    return info


def read_page(archive, minute):
    name = f"{minute:04d}.bin"
    if archive.getinfo(name).file_size != FRAME_BYTES:
        raise ValueError("离线页面尺寸无效。")
    return archive.read(name)


def device_package(package, interval, capacity):
    if not 180 <= interval <= 86400:
        raise ValueError("全刷间隔须为 180～86400 秒。")
    try:
        with ZipFile(package) as archive:
            info = read_manifest(archive)
            minutes = info["minutes"]
            if len(minutes) > capacity:
                raise ValueError(f"这份课表有 {len(minutes)} 页，设备最多可保存 {capacity} 页。")
            midnight = int(datetime.combine(date.fromisoformat(info["date"]), time.min, CAMPUS).timestamp())
            if not 0 < midnight <= 0xFFFFFFFF - 86400:
                raise ValueError("课表日期超出设备范围。")
            pages = [read_page(archive, m) for m in minutes]
            header = struct.pack("<4sIII", b"EDY1", midnight, interval, len(pages))
            entries = b"".join(struct.pack("<II", m, zlib.crc32(p)) for m, p in zip(minutes, pages))
            return header + entries + b"".join(pages), info
    except (BadZipFile, KeyError, TypeError, UnicodeError) as error:
        raise ValueError("离线课表无法读取或校验失败。") from error


def simulate(package, moment, *, start_at=None, interval=180):
    now = campus_time(moment)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = campus_time(start_at) if start_at else midnight
    if not midnight <= start <= now or not 180 <= interval <= 86400:
        raise ValueError("开始时间须在模拟当日且早于或等于查看时间，全刷间隔为 180～86400 秒。")
    try:
        with ZipFile(package) as archive:
            info = read_manifest(archive)
            if info.get("date") != now.date().isoformat():
                raise ValueError("这份离线课表只适用于 " + str(info.get("date")) + "。")
            minutes = info["minutes"]
            times = [m * 60 for m in minutes]
            shown = int((start - midnight).total_seconds())
            elapsed = int((now - midnight).total_seconds())
            index = bisect_right(times, shown) - 1
            next_change = None
            while index + 1 < len(times):
                due = max(times[index + 1], ((shown + interval + 59) // 60) * 60)
                if due > elapsed:
                    next_change = due if due < 86400 else None
                    break
                # If several changes fell inside the cooldown, show only the latest one.
                index = bisect_right(times, due) - 1
                shown = due
            frame = read_page(archive, minutes[index])
    except (BadZipFile, KeyError, TypeError, UnicodeError) as error:
        raise ValueError("离线课表无法读取或校验失败。") from error
    def timestamp(seconds):
        return (midnight + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    return frame, {"simulation": True, "at": now.isoformat(timespec="seconds"), "synced_at": info["synced_at"],
                   "page_from": timestamp(times[index]), "displayed_at": timestamp(shown),
                   "next_change_at": timestamp(next_change) if next_change is not None else None,
                   "retry_after_s": max(0, shown + interval - elapsed)}
