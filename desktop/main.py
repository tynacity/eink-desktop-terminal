"""Send a Windows status snapshot, or keep updating it over USB."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import msvcrt
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import zlib

from PIL import Image, ImageDraw, ImageFont
import psutil
import serial
from serial.tools import list_ports

if not getattr(sys, "frozen", False):
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from terminal_errors import code_for, notice, tagged
from timetable_home import render_home
from shared_todos import screen_todos

WIDTH, HEIGHT = 648, 480
FRAME_BYTES = WIDTH * HEIGHT // 8
BAUDRATE = 460800
READY = f"READY EINK1 {WIDTH} {HEIGHT} {FRAME_BYTES}"
CAPABILITIES = "CAPS EINK1 FAST BASE PART SLEEP"
MINUTE_CAPABILITIES = "MINUTE EINK1 WAKE 5"
REFRESH_COMMANDS = {"full": "FRAME", "fast": "FAST", "base": "BASE", "partial": "PART",
                    "minute_full": "MBASE", "minute_partial": "MPART"}
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
OUTPUT = APP_DIR / "output" / "dashboard.png"
FONT = Path("C:/Windows/Fonts/msyh.ttc")
BOLD_FONT = Path("C:/Windows/Fonts/msyhbd.ttc")
MIN_UPDATE_INTERVAL = 180
RECONNECT_DELAY = 5
WATCH_LOCK = OUTPUT.parent / "watcher.lock"
STOP_FILE = OUTPUT.parent / "watcher.stop"
CODEX_LABELS = {"idle": "无动态", "working": "工作中", "confirm": "需要确认"}


class FrameUnconfirmedError(RuntimeError):
    """Payload transmission began, but the final display result is unknown."""


class DeviceCooldown(RuntimeError):
    code = "CTL-002"

    def __init__(self, state):
        self.seconds = state["retry_after_s"]
        super().__init__(f"设备将在 {self.seconds} 秒后允许刷新。")


def removal_file():
    return WATCH_LOCK.with_name("safe-removal.json")


def removal_record():
    try:
        record = json.loads(removal_file().read_text(encoding="utf-8"))
        if isinstance(record, dict) and type(record.get("blocked")) is bool:
            return record
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    return {"blocked": True}


def require_transfers_enabled():
    if removal_record().get("blocked"):
        raise tagged(RuntimeError("传输已暂停。请先恢复连接。"), "CTL-010")


def collect_status():
    cpu = psutil.cpu_percent(interval=1)
    ram = psutil.virtual_memory()
    gpu, temperature = None, None
    try:
        result = subprocess.run(
            ["nvidia-smi", "--id=0", "--query-gpu=utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        fields = result.stdout.strip().split(",")
        gpu, temperature = float(fields[0]), float(fields[1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return {
        "cpu": cpu, "threads": psutil.cpu_count(),
        "ram": ram.percent, "ram_used": ram.used / 2**30, "ram_total": ram.total / 2**30,
        "gpu": gpu, "gpu_temperature": temperature,
    }


def codex_avatar(state):
    return Path(__file__).resolve().parent / "avatars" / f"{state}.png"


def draw_codex(image, state, dark=False):
    with Image.open(codex_avatar(state)) as avatar:
        image.paste(avatar, (449, 14))
    draw = ImageDraw.Draw(image)
    draw.text((442, 42), "Codex", font=ImageFont.truetype(str(FONT), 17),
              fill=int(dark), anchor="rm")
    if state == "confirm":
        draw.rounded_rectangle((513, 24, 620, 59), radius=5, fill=int(dark))
    ink = int(not dark) if state == "confirm" else int(dark)
    draw.text((566, 41), CODEX_LABELS[state], font=ImageFont.truetype(str(BOLD_FONT), 22),
              fill=ink, anchor="mm")


def render_dashboard(status, captured_at, interval=None, title="桌面墨水屏终端",
                     subtitle="来自你的电脑", note=None, *, style="classic", font_size=22,
                     dark_header=False, border=True, show_metrics=True, todos=(), codex_state=None,
                     timetable=None):
    if style == "timetable":
        return render_timetable(status, captured_at, timetable, font_size, dark_header, border,
                                show_metrics, todos, codex_state)
    if style != "classic":
        todos = screen_todos(todos)
        return render_information(status, captured_at, title, subtitle, note or "", style,
                                  font_size, dark_header, border, show_metrics, todos, codex_state)
    image = Image.new("1", (WIDTH, HEIGHT), 1)
    draw = ImageDraw.Draw(image)
    fonts = {size: ImageFont.truetype(str(FONT), size) for size in (17, 19, 21, 25)}
    title_font = ImageFont.truetype(str(BOLD_FONT), 34)
    value_font = ImageFont.truetype(str(BOLD_FONT), 48)

    draw.text((24, 17), fit_text(draw, title, title_font, 360) if codex_state else title,
              font=title_font, fill=0)
    if codex_state:
        draw_codex(image, codex_state)
    else:
        draw.rounded_rectangle((513, 25, 624, 58), radius=5, outline=0, width=2)
        draw.text((568, 41), "定时快照" if interval else "USB 测试",
                  font=fonts[19], fill=0, anchor="mm")
    weekday = "一二三四五六日"[captured_at.weekday()]
    draw.text((26, 72), captured_at.strftime("%Y年%m月%d日") + f"  周{weekday}  " +
              captured_at.strftime("%H:%M:%S"), font=fonts[19], fill=0)
    draw.line((24, 111, 624, 111), fill=0, width=2)

    columns = [
        ("CPU", f'{status["cpu"]:.0f}%', f'{status["threads"]} 线程'),
        ("GPU", "--" if status["gpu"] is None else f'{status["gpu"]:.0f}%',
         "暂不可读" if status["gpu_temperature"] is None
         else f'温度 {status["gpu_temperature"]:.0f}°C'),
        ("内存", f'{status["ram"]:.0f}%',
         f'{status["ram_used"]:.1f} / {status["ram_total"]:.1f} GB'),
    ]
    for index, (label, value, detail) in enumerate(columns):
        x = 26 + index * 207
        draw.text((x, 133), label, font=fonts[21], fill=0)
        draw.text((x, 165), value, font=value_font, fill=0)
        draw.text((x, 233), detail, font=fonts[17], fill=0)
    for x in (219, 426):
        draw.line((x, 137, x, 257), fill=0, width=1)
    draw.line((24, 282, 624, 282), fill=0, width=2)

    draw.text((26, 304), subtitle, font=fonts[25], fill=0)
    detail = f"每次完成后等待 {interval} 秒" if interval else "中文显示与 USB 传图测试"
    note = note or ("断线时保留最后画面，插回后继续。" if interval else "本页为单次快照，尚未开启定时更新。")
    draw.text((26, 349), detail, font=fonts[21], fill=0)
    draw.text((26, 386), note, font=fonts[19], fill=0)
    draw.line((24, 430, 624, 430), fill=0, width=1)
    draw.text((26, 443), "Windows  →  USB  →  墨水屏", font=fonts[17], fill=0)
    draw.text((622, 443), "648 × 480", font=fonts[17], fill=0, anchor="ra")
    return image


def fit_text(draw, text, font, width):
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def render_timetable(status, captured_at, timetable, font_size, dark_header, border, show_metrics, todos, codex_state):
    return render_home(status, captured_at, timetable or {"state": "unavailable"}, font_size, dark_header,
                       border, show_metrics, todos, codex_avatar(codex_state) if codex_state else None,
                       CODEX_LABELS.get(codex_state))


def render_information(status, captured_at, title, subtitle, note, style, font_size,
                       dark_header, border, show_metrics, todos, codex_state=None):
    image = Image.new("1", (WIDTH, HEIGHT), 1)
    draw = ImageDraw.Draw(image)
    body = ImageFont.truetype(str(FONT), font_size)
    small = ImageFont.truetype(str(FONT), 18)
    heading = ImageFont.truetype(str(BOLD_FONT), 32)
    metric = ImageFont.truetype(str(BOLD_FONT), 30)
    if border:
        draw.rounded_rectangle((8, 8, 639, 471), radius=8 if style == "cards" else 0, outline=0, width=2)
    if dark_header:
        draw.rectangle((18, 14 if codex_state else 18, 629, 69 if codex_state else 64), fill=0)
    draw.text((28, 23), fit_text(draw, title, heading, 357 if codex_state else 592), font=heading,
              fill=1 if dark_header else 0, anchor="lt")
    if codex_state:
        draw_codex(image, codex_state, dark_header)
    date = captured_at.strftime("%Y年%m月%d日") + f"  周{'一二三四五六日'[captured_at.weekday()]}"
    draw.text((28, 76), date, font=small, fill=0, anchor="lt")
    draw.text((620, 76), captured_at.strftime("%H:%M:%S"), font=small, fill=0, anchor="rt")
    y = 112
    if show_metrics:
        for i, (name, value) in enumerate((("CPU", status["cpu"]), ("GPU", status["gpu"]), ("内存", status["ram"]))):
            x = 28 + i * 202
            if style == "cards":
                draw.rounded_rectangle((x, y, x + 188, y + 68), radius=7, outline=0)
            draw.text((x + 10, y + 8), name, font=small, fill=0, anchor="lt")
            draw.text((x + 177, y + 30), "--" if value is None else f"{value:.0f}%",
                      font=metric, fill=0, anchor="rt")
        y = 196
    draw.text((28, y), fit_text(draw, subtitle or "今日待办", body, 510), font=body, fill=0, anchor="lt")
    if todos:
        draw.text((620, y + 2), f"{sum(t['done'] for t in todos)}/{len(todos)}",
                  font=small, fill=0, anchor="rt")
    draw.line((28, y + 30, 620, y + 30), fill=0)
    y += 40
    if not todos:
        draw.text((28, y), "暂无待办", font=body, fill=0, anchor="lt")
    for todo in todos:
        draw.rectangle((30, y + 3, 45, y + 18), outline=0, width=2)
        if todo["done"]:
            draw.line((33, y + 10, 37, y + 15, 43, y + 6), fill=0, width=2)
        text = fit_text(draw, todo["text"], body, 558)
        draw.text((58, y), text, font=body, fill=0, anchor="lt")
        if todo["done"]:
            draw.line((58, y + font_size // 2, 58 + int(draw.textlength(text, font=body)), y + font_size // 2), fill=0)
        y += 33
    draw.text((28, 444), fit_text(draw, note, small, 592), font=small, fill=0, anchor="lt")
    return image


def encode_image(image):
    if image.size != (WIDTH, HEIGHT):
        raise ValueError(f"Expected a {WIDTH} × {HEIGHT} image, got {image.size}.")
    monochrome = image.convert("L").point(lambda pixel: 255 if pixel >= 128 else 0, "1")
    return monochrome.tobytes()


def prepare_frame(image_path=None, interval=None):
    if image_path:
        with Image.open(image_path) as source:
            image = source.copy()
    else:
        status = collect_status()
        print(f"Status snapshot: {status}", flush=True)
        captured_at = datetime.now(timezone(timedelta(hours=8)))
        image = render_dashboard(status, captured_at, interval)
    return encode_image(image)


def save_preview(payload, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    Image.frombytes("1", (WIDTH, HEIGHT), payload).save(output)
    print(f"Preview: {output.resolve()}", flush=True)


def resolve_port(requested):
    ports = list(list_ports.comports())
    if requested.lower() != "auto":
        if any(port.device.lower() == requested.lower() for port in ports):
            return requested
        raise tagged(serial.SerialException(f"{requested} is not connected."), "USB-001")
    matches = [port.device for port in ports if (port.vid, port.pid) == (0x1A86, 0x7523)]
    if not matches:
        raise tagged(serial.SerialException("No CH340 device connected; waiting for USB."), "USB-001")
    if len(matches) != 1:
        raise tagged(ValueError("Multiple CH340 devices found; select one with --port COMx."), "USB-002")
    return matches[0]


def wait_for_line(device, expected, timeout, should_abort=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if should_abort and should_abort():
            raise tagged(RuntimeError("System interrupted the transfer; display result is unconfirmed."), "CTL-007")
        line = device.readline().decode("ascii", errors="replace").strip()
        if line:
            print(f"[ESP32] {line}", flush=True)
        if line.startswith(("ERR ", "[ERROR]")):
            parts = line.split()
            if (len(parts) == 3 and parts[0] == "ERR" and expected.startswith(("DONE ", "SEND "))
                    and parts[2].isdigit() and parts[2] != expected.split()[1]):
                continue
            code = {"HEADER": "EPD-004", "LENGTH": "EPD-005", "CRC": "EPD-006",
                    "TIMEOUT": "EPD-007", "BASE": "EPD-008", "INTERVAL": "CTL-002"}.get(parts[1] if len(parts) > 1 else "")
            if expected == MINUTE_CAPABILITIES and code == "EPD-004":
                code = "EPD-011"
            if parts[:2] == ["[ERROR]", "BUSY"]:
                code = "EPD-009"
            raise tagged(RuntimeError(f"Device rejected the frame: {line}"), code or "EPD-010")
        if line == expected:
            return
        if expected.startswith("DONE ") and line.split()[:2] == expected.split()[:2]:
            raise tagged(RuntimeError(f"Unexpected device checksum: {line}"), "FRAME-003")
    code = "FRAME-001" if expected.startswith("DONE ") else "EPD-003"
    raise tagged(TimeoutError(f"No '{expected}' reply."), code)


def handshake(device):
    deadline = time.monotonic() + 15
    next_hello = 0
    offline = False
    while time.monotonic() < deadline:
        if time.monotonic() >= next_hello:
            device.write(b"\nHELLO\n")
            next_hello = time.monotonic() + 0.5
        line = device.readline().decode("ascii", errors="replace").strip()
        if line == "SENSOR EINK1 SHT4X":
            device.sht4x_capable = True
        elif line == "OFFLINE EINK1 LINK1":
            device.link_capable = True
        elif line == "OFFLINE EINK1 TERM1":
            device.term_capable = True
        elif line == "OFFLINE EINK1 DAY1":
            offline = True
        elif line == READY:
            print(f"[ESP32] {line}", flush=True)
            return offline
        if line.startswith("[ERROR] BUSY"):
            raise tagged(RuntimeError(line), "EPD-009")
        if line.startswith("READY "):
            raise tagged(RuntimeError(f"Incompatible firmware: {line}"), "EPD-002")
    raise tagged(TimeoutError("No EINK1 handshake. Check the port, baud rate and receiver firmware."), "EPD-001")


def read_environment(device):
    """One optional SHT4x conversion, with the two original CRC-8 bytes."""
    if getattr(device, "sht4x_capable", False) is not True:
        return None
    device.write(b"ENV?\n")
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        line = device.readline().strip()
        if not line.startswith(b"ENV "):
            continue
        if not re.fullmatch(rb"ENV [0-9A-Fa-f]{12}", line):
            return None
        data = bytes.fromhex(line[4:].decode("ascii"))
        for hi, lo, checksum in (data[:3], data[3:]):
            crc = 0xFF
            for byte in (hi, lo):
                crc ^= byte
                for _ in range(8):
                    crc = ((crc << 1) ^ (0x31 if crc & 0x80 else 0)) & 0xFF
            if crc != checksum:
                print("温湿度校验失败，本次留空。", flush=True)
                return None
        temperature = -45 + 175 * int.from_bytes(data[:2], "big") / 65535
        humidity = -6 + 125 * int.from_bytes(data[3:5], "big") / 65535
        return {"temperature_c": round(temperature, 1), "humidity_pct": round(max(0, min(100, humidity))),
                "measured_at": datetime.now().astimezone().isoformat(timespec="seconds")}


def day_response(device, prefix, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = device.readline().decode("ascii", errors="replace").strip()
        if line.startswith(prefix + " "):
            return line.split()[1:]
        if line.startswith(("ERR ", "[ERROR]")):
            code = {"ERR DAYDATE": "DAY-004", "ERR DAYSTORE": "DAY-003", "ERR CRC": "EPD-006",
                    "ERR LENGTH": "EPD-005", "ERR TIMEOUT": "EPD-007"}.get(line, "EPD-010")
            detail = {"ERR DAYDATE": "请先写入今天或未来一天的课表。",
                      "ERR DAYSTORE": "设备的课表存储区不可用。"}.get(line, line)
            raise tagged(RuntimeError(detail), code)
    raise tagged(TimeoutError("未收到设备回复 " + prefix), "EPD-003")


def query_day_state(device, command="DAY?"):
    device.write((command + "\n").encode("ascii"))
    fields = day_response(device, "DAYSTATE")
    if (len(fields) != 9 or fields[0] not in ("0", "1")
            or not all(re.fullmatch(r"[0-9]{1,10}", fields[i]) for i in (1, 2, 4, 5, 7, 8))
            or not all(re.fullmatch(r"(?:-|[0-9A-Fa-f]{8})", fields[i]) for i in (3, 6))
            or int(fields[7]) > 86435 or int(fields[8]) > 32):
        raise tagged(ValueError("设备返回的离线状态无效。"), "EPD-003")
    state = {"playing": fields[0] == "1", "clock_epoch": int(fields[1]), "day_start": int(fields[2]),
            "package_crc32": None if fields[3] == "-" else fields[3].upper(), "page_from": int(fields[4]),
            "displayed_at": int(fields[5]), "displayed_crc32": None if fields[6] == "-" else fields[6].upper(),
            "retry_after_s": int(fields[7]), "capacity_pages": int(fields[8])}
    if getattr(device, "term_capable", False) is True:
        device.write(b"TERM?\n")
        details = day_response(device, "TERMSTATE")
        if (len(details) != 4 or details[2] not in ("NONE", "PART", "FULL")
                or any(not re.fullmatch(r"[0-9]{1,10}", details[i]) for i in (0, 1, 3))):
            raise tagged(ValueError("设备返回的学期课表状态无效。"), "EPD-003")
        state.update(term_end=int(details[0]), course_count=int(details[1]),
                     term_refresh=details[2], term_state=int(details[3]))
    if getattr(device, "link_capable", False) is True:
        device.write(b"LINK?\n")
        mode = day_response(device, "LINKSTATE")
        if (len(mode) != 2 or mode[0] not in ("FOLLOW", "AUTO", "MANUAL", "OFF")
                or not re.fullmatch(r"[0-9]{1,5}", mode[1])):
            raise tagged(ValueError("设备返回的联机状态无效。"), "EPD-003")
        state.update(link_mode=mode[0].lower(), link_remaining_s=int(mode[1]))
    return state


def serial_device(port_name, baudrate):
    device = serial.Serial(port=None, baudrate=baudrate, timeout=0.2, write_timeout=5)
    device.dtr = False
    device.rts = False
    device.port = port_name
    return device


def sleep_display(port_name, baudrate):
    device = serial_device(port_name, baudrate)
    try:
        device.open()
        handshake(device)
        device.write(b"CAPS\n")
        wait_for_line(device, CAPABILITIES, 3)
        device.write(b"SLEEP\n")
        wait_for_line(device, "SLEEPING", 20)
    finally:
        device.close()


def send_frame(port_name, payload, refresh="full", baudrate=BAUDRATE, on_payload_start=None,
               should_abort=None, previous_crc=None, before_header=None, follow_home=False, prepare_full=None):
    if len(payload) != FRAME_BYTES:
        raise ValueError(f"Expected {FRAME_BYTES} payload bytes.")
    if refresh not in REFRESH_COMMANDS:
        raise ValueError(f"Unknown refresh mode: {refresh}")
    suffix = f" {previous_crc:08X}" if refresh == "minute_partial" else ""
    require_transfers_enabled()
    frame_id = secrets.randbits(32)
    device = serial_device(port_name, baudrate)
    payload_started = False
    try:
        device.open()
        if handshake(device) is True:
            command = f"LINK {int(time.time())}" if follow_home and getattr(device, "link_capable", False) is True else "DAYLIVE"
            state = query_day_state(device, command)
            if state["page_from"]:
                print(f"[ESP32] 设备最近显示 {state['displayed_crc32']}，剩余等待 {state['retry_after_s']} 秒。", flush=True)
            if state["retry_after_s"]:
                raise DeviceCooldown(state)
        if refresh in ("minute_full", "minute_partial"):
            device.write(b"MINUTE?\n")
            try:
                wait_for_line(device, MINUTE_CAPABILITIES, 3)
            except RuntimeError as error:
                if code_for(error) != "EPD-011":
                    raise
                # The boot READY can precede a leftover ERR HEADER. Ask again after our own HELLO.
                handshake(device)
                device.write(b"MINUTE?\n")
                wait_for_line(device, MINUTE_CAPABILITIES, 3)
        elif refresh != "full":
            device.write(b"CAPS\n")
            wait_for_line(device, CAPABILITIES, 3)
        command = REFRESH_COMMANDS[refresh]
        require_transfers_enabled()
        if prepare_full is not None and refresh in ("full", "minute_full"):
            payload = prepare_full(read_environment(device))
            if len(payload) != FRAME_BYTES:
                raise ValueError(f"Expected {FRAME_BYTES} payload bytes.")
            require_transfers_enabled()
        crc = zlib.crc32(payload)
        if before_header is not None:
            before_header()
        device.write(f"{command} {frame_id} {len(payload)} {crc:08X}{suffix}\n".encode("ascii"))
        wait_for_line(device, f"SEND {frame_id}", 3)
        started = time.monotonic()
        if on_payload_start is not None:
            on_payload_start()
        payload_started = True
        for offset in range(0, len(payload), 1024):
            if should_abort and should_abort():
                raise tagged(RuntimeError("System interrupted the transfer; display result is unconfirmed."), "CTL-007")
            chunk = payload[offset:offset + 1024]
            if device.write(chunk) != len(chunk):
                raise tagged(RuntimeError("Incomplete serial write; frame result is unconfirmed."), "FRAME-002")
        wait_for_line(device, f"DONE {frame_id} {crc:08X}", 30, should_abort)
        elapsed = time.monotonic() - started
        print(f"Displayed {len(payload)} bytes, CRC32={crc:08X}, elapsed={elapsed:.2f}s.", flush=True)
        return elapsed
    except (OSError, RuntimeError) as error:
        if payload_started:
            raise tagged(FrameUnconfirmedError(str(error)), getattr(error, "code", "FRAME-001")) from error
        raise
    finally:
        try:
            device.close()
        except OSError as error:
            # A cleanup failure cannot undo DONE or replace an in-flight error.
            print(f"Serial close warning: {error}", flush=True)


def watch_log(message):
    stamp = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    print(f"[{stamp}] {message}", flush=True)


def acquire_watch_lock():
    WATCH_LOCK.parent.mkdir(parents=True, exist_ok=True)
    handle = WATCH_LOCK.open("a+b")
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as error:
        handle.close()
        raise BlockingIOError("A watcher is already running. Use --stop before starting another.") from error
    return handle


def request_stop():
    try:
        handle = acquire_watch_lock()
    except BlockingIOError:
        STOP_FILE.touch()
        print("Stop requested; an active transfer will finish before exit.", flush=True)
    else:
        handle.close()
        STOP_FILE.unlink(missing_ok=True)
        print("No watcher is running.", flush=True)


def wait_or_stop(seconds):
    deadline = time.monotonic() + seconds
    while not STOP_FILE.exists() and not removal_record().get("blocked"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(1, remaining))


def run_watch(args):
    updates = 0
    next_send = 0.0
    connection = None
    last_error = None
    watch_log(f"WATCH START pid={os.getpid()} interval={args.interval}s port={args.port}")
    while not STOP_FILE.exists() and not removal_record().get("blocked"):
        try:
            port = resolve_port(args.port)
        except serial.SerialException as error:
            connection = None
            if str(error) != last_error:
                watch_log(f"WAITING: {notice(code_for(error, 'USB-003'), error)}")
                last_error = str(error)
            wait_or_stop(RECONNECT_DELAY)
            continue
        if port != connection:
            watch_log(f"USB found on {port}; next frame will respect the refresh interval.")
            connection = port
            last_error = None
        remaining = next_send - time.monotonic()
        if remaining > 0:
            wait_or_stop(min(RECONNECT_DELAY, remaining))
            continue

        payload = prepare_frame(args.image, args.interval)
        if STOP_FILE.exists() or removal_record().get("blocked"):
            break
        try:
            send_frame(port, payload, refresh=args.refresh, baudrate=args.baudrate)
        except DeviceCooldown as error:
            next_send = time.monotonic() + error.seconds
            watch_log(str(error))
        except FrameUnconfirmedError as error:
            next_send = time.monotonic() + args.interval
            watch_log(f"UNCONFIRMED: {notice(code_for(error, 'FRAME-001'), error)} Waiting {args.interval}s before a new frame.")
        except (serial.SerialException, TimeoutError) as error:
            if str(error) != last_error:
                watch_log(f"WAITING: {notice(code_for(error, 'USB-003'), error)}")
                last_error = str(error)
            next_send = time.monotonic() + RECONNECT_DELAY
        else:
            next_send = time.monotonic() + args.interval
            last_error = None
            updates += 1
            save_preview(payload, args.output)
            watch_log(f"UPDATE {updates} confirmed on {port}; next frame in {args.interval}s.")
            if args.max_updates and updates >= args.max_updates:
                watch_log("Requested update count completed.")
                return
    watch_log("WATCH STOP requested.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="auto", help="Serial port, or auto for a single CH340 device")
    parser.add_argument("--baud", dest="baudrate", type=int, default=BAUDRATE,
                        help="Serial baud rate; must match firmware (default: 460800)")
    parser.add_argument("--preview-only", action="store_true", help="Render without opening a serial port")
    parser.add_argument("--image", type=Path, help="Send an existing 648 × 480 image")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="PNG preview path")
    parser.add_argument("--refresh", choices=("full", "fast"), default="full",
                        help="Refresh mode; fast firmware inserts a full refresh after 5 fast frames")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", action="store_true", help="Keep updating; recover after USB reconnects")
    modes.add_argument("--stop", action="store_true", help="Stop this project's running watcher")
    parser.add_argument("--interval", type=int, default=MIN_UPDATE_INTERVAL,
                        help="Seconds after each completed update (minimum: 180)")
    parser.add_argument("--max-updates", type=int, default=0,
                        help="Stop watch mode after N confirmed updates; 0 means continuous")
    args = parser.parse_args()
    if args.watch and args.interval < MIN_UPDATE_INTERVAL:
        parser.error("Watch mode currently requires --interval >= 180 seconds.")
    if args.max_updates < 0 or (args.max_updates and not args.watch):
        parser.error("--max-updates must be nonnegative and used with --watch.")
    try:
        if args.stop:
            request_stop()
            return
        if not args.preview_only:
            require_transfers_enabled()
        if args.watch and not args.preview_only:
            with acquire_watch_lock():
                STOP_FILE.unlink(missing_ok=True)
                try:
                    run_watch(args)
                finally:
                    STOP_FILE.unlink(missing_ok=True)
            return
        if args.preview_only:
            payload = prepare_frame(args.image, args.interval if args.watch else None)
            save_preview(payload, args.output)
        else:
            with acquire_watch_lock():
                payload = prepare_frame(args.image)
                save_preview(payload, args.output)
                send_frame(resolve_port(args.port), payload, refresh=args.refresh, baudrate=args.baudrate)
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    except (OSError, ValueError, RuntimeError, serial.SerialException) as error:
        parser.exit(1, notice(code_for(error), error) + "\n")


if __name__ == "__main__":
    main()
