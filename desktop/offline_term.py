"""Export dated lessons and reusable glyphs for the native offline home."""

import ctypes
from datetime import datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
import struct
import sys
from tempfile import NamedTemporaryFile
import zlib

from PIL import Image, ImageDraw

from agenda.timetable import CAMPUS_TIME, database_path, read_store
from shared_todos import TodoStore
from timetable_home import BOLD, NUMBERS, REGULAR, font


HEADER = struct.Struct("<4s8I")
MAX_BYTES = 700 * 1024
STATES = ("unrecorded", "next_class", "in_class", "classes_finished", "free", "ended")
STYLES = ((REGULAR, 17), (REGULAR, 22), (BOLD, 22), (BOLD, 42), (NUMBERS, 58))
LABELS = ("周一二三四五六日月 ·第余分钟后今天明调课暂无安排待办", "本周已上 次课–",
          "年月日离线课表正在上课下一节课接下来待办", "还没有今天的课表本学期已结课今天的课已上完今天没课", "")


def _stamp(moment):
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CAMPUS_TIME)
    value = int(moment.timestamp())
    if not 0 <= value <= 0xffffffff:
        raise ValueError("日期超出设备支持的范围。")
    return value


def _catalog(styles):
    entries, bits = bytearray(), bytearray()
    for cp, style in sorted((ord(ch), i) for i, chars in enumerate(styles) for ch in chars):
        face, size = STYLES[style]
        f = font(face, size)
        ch = chr(cp)
        left, top, right, bottom = f.getbbox(ch, anchor="ls")
        w, h = right-left, bottom-top
        entries.extend(struct.pack("<IIBBBBbbxx", cp, len(bits), style, w, h,
                                   round(f.getlength(ch)), left, top))
        if w and h:
            mask = Image.new("L", (w, h))
            ImageDraw.Draw(mask).text((-left,-top), ch, font=f, fill=255, anchor="ls")
            bits.extend(mask.point(lambda p: 255 if p >= 120 else 0, mode="1").tobytes())
    return bytes(entries), bytes(bits)


def make_term(data_dir=None, interval=180):
    import main as backend
    folder = data_dir if data_dir is not None else backend.APP_DIR.parent / "agenda" / "data"
    table = read_store(database_path(folder))
    if table is None:
        raise ValueError("请先在个人终端录入课表。")
    if not 180 <= interval <= 86400:
        raise ValueError("全刷间隔须为 180～86400 秒。")
    lessons = [item for item in table.lessons if not item.cancelled]
    tasks = sorted(TodoStore(folder).list(), key=lambda item: item["done"])
    styles = [set(chars + "0123456789:/+ ?…") for chars in LABELS]
    strings, indexes, rows, todo_rows = bytearray(), {}, bytearray(), bytearray()

    def store(value):
        if "\0" in value:
            raise ValueError("课程或待办中含有无法显示的字符。")
        if value not in indexes:
            indexes[value] = len(strings)
            strings.extend(value.encode("utf-8") + b"\0")
        return indexes[value]

    store("")
    for item in lessons:
        a, b = (_stamp(datetime.combine(item.date, time.fromisoformat(t), CAMPUS_TIME))
                for t in (item.start, item.end))
        rows.extend(struct.pack("<5I", a, b, store(item.course), store(item.room), int(item.changed)))
        styles[0].update(item.room)
        styles[1].update(item.room + item.course)
        styles[3].update(item.course)
    for task in tasks:
        title = " ".join(task["text"].splitlines())
        styles[1].update(title)
        todo_rows.extend(struct.pack("<II", store(title), int(task["done"])))
    glyphs, pixels = _catalog(styles)
    start = _stamp(datetime.combine(table.start_date, time.min, CAMPUS_TIME))
    end = _stamp(datetime.combine(table.end_date + timedelta(days=1), time.min, CAMPUS_TIME))
    data = (HEADER.pack(b"ETS1", start, end, table.first_week, interval, len(lessons), len(tasks),
                        len(glyphs)//16, len(strings)) + rows + todo_rows + glyphs + strings + pixels)
    if len(data) > MAX_BYTES:
        raise ValueError("课表和所用字形超出设备的单份存储容量。")
    return bytes(data)


def source_revision(interval):
    import main as backend
    folder = backend.APP_DIR.parent / "agenda" / "data"
    revision = [interval]
    for name in ("timetable.sqlite3", "events.sqlite3"):
        for suffix in ("", "-wal"):
            try:
                st = (folder / (name + suffix)).stat()
                revision.extend((st.st_mtime_ns, st.st_size))
            except FileNotFoundError:
                revision.extend((0, 0))
    return revision


def summary(data):
    if len(data)<HEADER.size or len(data)>MAX_BYTES or data[:4]!=b"ETS1":
        raise ValueError("学期课表文件无效。")
    _, start, end, week, interval, count, tasks, chars, _ = HEADER.unpack_from(data)
    return {"format":"ETS1", "from": datetime.fromtimestamp(start,CAMPUS_TIME).date().isoformat(),
            "through": datetime.fromtimestamp(end-1,CAMPUS_TIME).date().isoformat(), "first_week":week,
            "courses":count, "todos":tasks, "glyphs":chars, "interval":interval, "bytes":len(data),
            "package_crc32":f"{zlib.crc32(data):08X}"}


def export_term(destination, data_dir=None, interval=180):
    path = Path(destination).resolve()
    if path.suffix.lower() != ".einkterm":
        raise ValueError("请选择 .einkterm 文件作为导出位置。")
    data = make_term(data_dir, interval)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"status":"ok", "output":str(path), **summary(data)}


@lru_cache(maxsize=1)
def renderer():
    file = Path(__file__).with_name("term-preview.dll" if sys.platform=="win32" else "libterm-preview.so")
    try:
        lib = ctypes.CDLL(str(file))
    except OSError as exc:
        raise ValueError("学期课表预览组件无法加载，请重新构建控制台。") from exc
    lib.term_frame.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.c_uint32)]
    lib.term_frame.restype = ctypes.c_bool
    return lib


def render_term(data, moment):
    frame = ctypes.create_string_buffer(38880)
    scene = (ctypes.c_uint32 * 7)()
    stamp = _stamp(moment)
    if not renderer().term_frame(data, len(data), stamp, frame, scene):
        raise ValueError("学期课表内容或字形无法校验。")
    def index(i):
        return None if i == 0xffffffff else i
    return frame.raw, {"simulation":True, "at":datetime.fromtimestamp(stamp,CAMPUS_TIME).isoformat(),
                       "state":STATES[scene[0]], "current":index(scene[2]), "next":index(scene[3]),
                       "week":scene[4] or None, "week_done":scene[5], "week_total":scene[6]}
