"""Desktop settings and one serial worker, sharing the tested EINK1 transport."""

from collections import Counter, deque
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
import io
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import threading
import zlib

from PIL import Image
from PySide6.QtCore import QThread, Signal

import main as backend
from control_commands import OPTIONS
from offline_transfer import device_action, pending_sync
from shared_todos import TodoStore
from terminal_errors import CATALOG, code_for, notice, tagged

DATA_DIR = backend.OUTPUT.parent
SETTINGS_FILE = DATA_DIR / "settings.json"
RUNTIME_FILE = DATA_DIR / "refresh-state.json"
LOG_FILE = DATA_DIR / "desktop.log"
DRAFT_FILE = DATA_DIR / "preview.png"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def recent_uploads(directory):
    try:
        records = json.loads((directory / "recent-uploads.json").read_text(encoding="utf8"))
    except FileNotFoundError:
        return []
    if not isinstance(records, list):
        raise ValueError("上传记录格式无效")
    recent = []
    seen = set()
    for record in records:
        key = record.get("id") if isinstance(record, dict) else None
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key) or key in seen:
            continue
        if isinstance(record.get("time"), str) and (directory / "recent-uploads" / (key + ".png")).is_file():
            recent.append({"id": key, "time": record["time"]})
            seen.add(key)
            if len(recent) == 5:
                break
    return recent


def remember_upload(directory, payload, stamp, previous):
    key = hashlib.sha256(payload).hexdigest()[:24]
    recent = [{"id": key, "time": stamp}] + [item for item in previous if item["id"] != key]
    folder = directory / "recent-uploads"
    backend.save_preview(payload, folder / (key + ".png"))
    write_json(directory / "recent-uploads.json", recent[:5])
    for item in recent[5:]:
        (folder / (item["id"] + ".png")).unlink(missing_ok=True)
    return recent[:5]


@dataclass
class Settings:
    port: str = "auto"
    baudrate: int = backend.BAUDRATE
    interval: int = 180
    refresh: str = "fast"
    content: str = "status"
    image: str = ""
    title: str = "桌面墨水屏终端"
    subtitle: str = "来自你的电脑"
    note: str = "断线时保留最后画面，插回后继续。"
    close_to_tray: bool = True
    start_updates: bool = False
    image_resume_updates: bool = False
    dashboard_style: str = "classic"
    dashboard_font_size: int = 22
    dark_header: bool = False
    dashboard_border: bool = True
    show_metrics: bool = True
    todos: list = field(default_factory=list)

    def validate(self):
        if type(self.interval) is not int or not 180 <= self.interval <= 86400:
            raise ValueError("更新间隔应在 180～86400 秒之间。")
        if type(self.baudrate) is not int or self.baudrate not in (115200, 460800):
            raise ValueError("串口速率不受支持。")
        if self.refresh not in OPTIONS["refresh"]["choices"] or self.content not in ("status", "image"):
            raise ValueError("画面或刷新类型不受支持。")
        if not isinstance(self.port, str) or not self.port.strip():
            raise ValueError("请选择串口。")
        for key, limit in (("title", 13), ("subtitle", 23), ("note", 30)):
            value = getattr(self, key)
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError(f"{key} 超出画面可显示的长度。")
        if not isinstance(self.image, str):
            raise ValueError("图片路径无效。")
        if any(type(value) is not bool for value in
               (self.close_to_tray, self.start_updates, self.image_resume_updates,
                self.dark_header, self.dashboard_border, self.show_metrics)):
            raise ValueError("启动选项无效。")
        if self.dashboard_style not in OPTIONS["dashboard_style"]["choices"]:
            raise ValueError("状态页版式无效。")
        if type(self.dashboard_font_size) is not int or not 18 <= self.dashboard_font_size <= 28:
            raise ValueError("正文字号应在 18～28 之间。")
        if not isinstance(self.todos, list) or len(self.todos) > 6:
            raise ValueError("最多保存 6 条待办。")
        for todo in self.todos:
            if (not isinstance(todo, dict) or not isinstance(todo.get("text"), str)
                    or not 1 <= len(todo["text"].strip()) <= 100 or type(todo.get("done")) is not bool):
                raise ValueError("待办应包含 1～100 字的内容和完成状态。")

    @classmethod
    def load(cls, path=SETTINGS_FILE):
        if not path.exists():
            return cls()
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            names = {field.name for field in fields(cls)}
            settings = cls(**{key: item for key, item in value.items() if key in names})
            settings.validate()
        except (ValueError, TypeError, AttributeError) as error:
            raise tagged(ValueError(str(error)), "INPUT-003") from error
        return settings

    def save(self, path=SETTINGS_FILE):
        self.validate()
        write_json(path, asdict(self))


class RefreshState:
    """Persist the cooldown before payload transmission, even across app restarts."""

    def __init__(self, path=RUNTIME_FILE):
        self.lock = threading.RLock()
        self.path = path
        self.offline_mode = path.with_name("offline-mode")
        self.deadline = 0.0
        self.last_confirmed = ""
        self.last_crc32 = None
        self.last_codex_state = None
        self.last_elapsed = 0.0
        self.warning = ""
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            remaining = float(value["until"]) - time.time()
            if not math.isfinite(remaining):
                raise ValueError("Invalid refresh deadline")
            self.deadline = time.monotonic() + max(0, min(remaining, 86435))
            self.last_confirmed = str(value.get("last_confirmed", ""))
            self.last_elapsed = float(value.get("last_elapsed", 0))
            crc = value.get("last_crc32")
            if self.last_confirmed and isinstance(crc, str) and re.fullmatch(r"[0-9A-Fa-f]{8}", crc):
                self.last_crc32 = crc.upper()
            if value.get("last_codex_state") in backend.CODEX_LABELS:
                self.last_codex_state = value["last_codex_state"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            self.deadline = time.monotonic() + backend.MIN_UPDATE_INTERVAL
            self.warning = notice("STORE-006", "先等待 180 秒再传图。")

    def remaining(self):
        return max(0, math.ceil(self.deadline - time.monotonic()))

    def hold(self, seconds, confirmed=False, elapsed=0, crc32=None, codex_state=None):
        with self.lock:
            self.deadline = time.monotonic() + seconds
            if confirmed:
                self.last_confirmed = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
                self.last_elapsed = elapsed
                self.last_crc32 = crc32
                self.last_codex_state = codex_state
            write_json(self.path, {"until": time.time() + seconds,
                                  "last_confirmed": self.last_confirmed,
                                  "last_crc32": self.last_crc32,
                                  "last_codex_state": self.last_codex_state,
                                  "last_elapsed": self.last_elapsed})


class LogStream(io.TextIOBase):
    def __init__(self, emit):
        self.emit = emit
        self.pending = ""

    def write(self, text):
        self.pending += text
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line.strip():
                self.emit(line.rstrip())
        return len(text)

    def flush(self):
        pass


def load_timetable(captured_at, *, data_dir=None):
    folder = backend.APP_DIR.parent / "agenda"
    command = ([str(folder / "agendactl.exe")] if getattr(sys, "frozen", False) else
               [sys.executable, str(folder / "agendactl.py")])
    if data_dir is not None:
        command.extend(["--data-dir", str(data_dir)])
    result = subprocess.run([*command, "screen", "--at", captured_at.isoformat(timespec="seconds")],
                            capture_output=True, encoding="utf-8", timeout=12,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        detail = result.stderr.strip()
        try:
            report = json.loads(detail)
        except ValueError:
            report = None
        if isinstance(report, dict) and isinstance(report.get("code"), str) and report["code"] in CATALOG:
            raise tagged(ValueError(report.get("message") or report.get("error")), report["code"])
        raise tagged(ValueError(detail[:500] or f"课表 CLI 退出码 {result.returncode}"), "AGENDA-003")
    record = json.loads(result.stdout)
    if not isinstance(record, dict) or record.get("state") not in (
            "not_configured", "unrecorded", "in_class", "break", "free", "ended"):
        raise ValueError("课表 CLI 返回的状态无效")
    if record["state"] == "ended" and not record.get("end_date"):
        raise ValueError("课表缺少结课日期")
    return record


class EjectWorker(QThread):
    def __init__(self, settings, refresh_state, parent):
        super().__init__(parent)
        self.settings = settings
        self.refresh_state = refresh_state
        self.port = None
        self.error = None
        self.suspended = False

    def run(self):
        # A legacy watcher may still be finishing a frame under the same lock.
        deadline = time.monotonic() + 55
        waited = False
        try:
            while True:
                try:
                    handle = backend.acquire_watch_lock()
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise tagged(TimeoutError("另一个程序仍在使用设备。"), "CTL-001")
                    backend.STOP_FILE.touch()
                    waited = True
                    time.sleep(0.2)
            with handle:
                backend.STOP_FILE.unlink(missing_ok=True)
                if waited:
                    self.refresh_state.hold(max(self.refresh_state.remaining(), self.settings.interval))
                self.port = backend.resolve_port(self.settings.port)
                backend.sleep_display(self.port, self.settings.baudrate)
        except Exception as error:
            self.error = error


class LoadSamples(QThread):
    """Sample between frames so the average and peak describe the display interval."""
    spacing = 15

    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = deque(maxlen=86400 // self.spacing + 1)
        self.lock = threading.Lock()
        self.next_sample = 0
        self.minute_sampling = False
        self.cycle = {name: Counter() for name in ("cpu", "gpu")}

    def sample_if_due(self, minute=False):
        with self.lock:
            if minute and not self.minute_sampling:
                for counts in self.cycle.values():
                    counts.clear()
            self.minute_sampling = minute
        now = time.monotonic()
        if now >= self.next_sample and not self.isRunning():
            self.next_sample = now + (5 if minute else self.spacing)
            self.start()

    def run(self):
        try:
            sample = backend.collect_status()
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        with self.lock:
            self.history.append((time.monotonic(), sample["cpu"], sample["gpu"]))
            if self.minute_sampling:
                self.add_to_cycle(sample)

    def add_to_cycle(self, sample):
        for name, counts in self.cycle.items():
            if sample.get(name) is not None:
                counts[sample[name]] += 1

    def include_cycle(self, snapshot):
        with self.lock:
            self.add_to_cycle(snapshot)
            captured = {name: counts.copy() for name, counts in self.cycle.items()}
        for name, counts in captured.items():
            if counts:
                snapshot[name + "_avg"] = sum(value * count for value, count in counts.items()) / counts.total()
                snapshot[name + "_peak"] = max(counts)
        return captured

    def finish_cycle(self, captured):
        # Subtract only readings represented on this confirmed full frame.
        with self.lock:
            for name, counts in captured.items():
                self.cycle[name] -= counts

    def include_in(self, snapshot, interval):
        cutoff = time.monotonic() - interval
        with self.lock:
            recent = [row for row in self.history if row[0] >= cutoff]
        for column, name in ((1, "cpu"), (2, "gpu")):
            current = snapshot.get(name)
            values = [row[column] for row in recent if row[column] is not None]
            if current is not None and values:
                values.append(current)
                snapshot[name + "_avg"] = sum(values) / len(values)
                snapshot[name + "_peak"] = max(values)


class FrameWorker(QThread):
    log = Signal(str)
    phase = Signal(str)
    prepared = Signal(bytes, object)
    result = Signal(str, str, float)
    offline_result = Signal(object)

    def __init__(self, settings, refresh_state, send=False, parent=None, payload=None):
        super().__init__(parent)
        self.settings = settings
        self.refresh_state = refresh_state
        self.send = send
        self.port = None
        self.payload = payload
        self.codex_monitor = None
        self.load_samples = None
        self.battery_samples = None
        self.todo_store = TodoStore()
        self.rendered_codex = None
        self.issue_code = None
        self.retry_delay = backend.RECONNECT_DELAY
        self.system_interrupted = threading.Event()
        self.minute_queue = None
        self.minute_slot = None
        self.lost_base = False
        self.offline_request = None
        self.follow_home = False

    def begin_payload(self):
        with self.refresh_state.lock:
            if self.system_interrupted.is_set():
                raise RuntimeError("系统暂停，已取消本次发送。")
            self.refresh_state.hold(self.settings.interval + 35)

    def check_minute_slot(self):
        # At 115200 the previous full transfer can finish several seconds into its minute.
        last_ack = self.minute_queue.last_ack
        while last_ack is not None and time.monotonic() - last_ack < 54.1:
            if time.monotonic() - last_ack < 44 or self.isInterruptionRequested():
                break
            time.sleep(0.1)
        if (self.isInterruptionRequested() or int(time.time() // 60) != self.minute_slot
                or (last_ack is not None and time.monotonic() - last_ack < 54)):
            raise tagged(RuntimeError("等待下一整分钟。"), "CTL-002")

    def interrupt_for_system(self):
        with self.refresh_state.lock:
            self.system_interrupted.set()
            self.requestInterruption()

    def fail(self, kind, code, detail):
        self.issue_code = code
        self.result.emit(kind, notice(code, detail), 0)

    def sync_changed_timetable(self):
        update = pending_sync(self.refresh_state, self.settings.interval)
        if update and not self.isInterruptionRequested():
            sync = device_action(update, self.port, self.settings, self.refresh_state, self.isInterruptionRequested)
            if sync["status"] != "skipped":
                self.log.emit(sync["message"])

    def run(self):
        settings = self.settings
        if self.offline_request is not None:
            try:
                with redirect_stdout(LogStream(self.log.emit)):
                    self.port = backend.resolve_port(settings.port)
                    result = device_action(self.offline_request, self.port, settings, self.refresh_state,
                                           self.isInterruptionRequested)
                    if self.offline_request["operation"] == "link" and result["status"] == "ok":
                        self.sync_changed_timetable()
            except Exception as error:
                result = {"status": "not_sent", "code": code_for(error, "USB-003"), "message": str(error)}
            self.offline_result.emit(result)
            return
        queue = self.minute_queue
        mode = "full" if settings.refresh == "minute" else settings.refresh
        cycle = None
        layout = None
        transport_options = {}
        try:
            with redirect_stdout(LogStream(self.log.emit)):
                port = backend.resolve_port(settings.port) if self.send else None
                self.port = port
                if self.send and settings.content == "status" and settings.dashboard_style == "timetable":
                    self.sync_changed_timetable()
                if queue and queue.frame is not None and port != queue.layout[0]:
                    raise tagged(RuntimeError("设备已切换，等待重新全刷。"), "EPD-008")
                self.phase.emit("正在生成画面")
                status = None
                if self.payload is not None:
                    if len(self.payload) != backend.FRAME_BYTES:
                        raise tagged(ValueError("图片数据长度不正确，请重新生成预览。"), "INPUT-002")
                elif settings.content == "image":
                    if not settings.image:
                        raise tagged(ValueError("请先在「图片」页面导入图片并确认预览。"), "INPUT-002")
                    try:
                        with Image.open(settings.image) as image:
                            self.payload = backend.encode_image(image)
                    except (ValueError, OSError, Image.DecompressionBombError) as error:
                        self.fail("error", "INPUT-002", error)
                        return
                else:
                    status = backend.collect_status()
                    zone = timezone(timedelta(hours=8))
                    captured_at = (datetime.fromtimestamp(self.minute_slot * 60, zone) if queue
                                   else datetime.now(zone))
                    timetable = None
                    if settings.dashboard_style == "timetable":
                        if self.battery_samples is not None:
                            if not self.send and self.battery_samples.isRunning():
                                self.battery_samples.wait(12000)
                            status["batteries"] = self.battery_samples.latest or {}
                        if settings.show_metrics and self.load_samples:
                            if queue:
                                cycle = self.load_samples.include_cycle(status)
                            else:
                                self.load_samples.include_in(status, settings.interval)
                        try:
                            timetable = load_timetable(captured_at)
                        except subprocess.TimeoutExpired as error:
                            self.fail("waiting", "AGENDA-001", error)
                            return
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            code = ("AGENDA-002" if isinstance(error, FileNotFoundError)
                                    else code_for(error, "AGENDA-003"))
                            if code != "STORE-003":
                                self.retry_delay = settings.interval
                            self.fail("waiting", code, error)
                            return
                    todos = []
                    if settings.dashboard_style != "classic":
                        try:
                            todos = (timetable["todos"] if timetable is not None and "todos" in timetable
                                     else self.todo_store.list())
                        except (OSError, ValueError, sqlite3.Error) as error:
                            self.fail("waiting", code_for(error, "STORE-004"), error)
                            return
                    if self.codex_monitor is not None:
                        self.rendered_codex = self.codex_monitor.latest.state
                    try:
                        image = backend.render_dashboard(
                            status, captured_at, settings.interval,
                            settings.title or "桌面墨水屏终端", settings.subtitle, settings.note,
                            style=settings.dashboard_style, font_size=settings.dashboard_font_size,
                            dark_header=settings.dark_header, border=settings.dashboard_border,
                            show_metrics=settings.show_metrics, todos=todos, codex_state=self.rendered_codex,
                            timetable=timetable,
                        )
                    except (KeyError, ValueError, IndexError, TypeError, AttributeError) as error:
                        if timetable is None:
                            raise
                        self.retry_delay = settings.interval
                        self.fail("waiting", "AGENDA-003", error)
                        return
                    self.payload = backend.encode_image(image)
                    if queue:
                        layout = (port, captured_at.date(), timetable["state"], bool(todos), settings.dark_header,
                                  settings.dashboard_border, settings.dashboard_font_size, settings.show_metrics)
                        mode, self.payload = queue.plan(self.payload, layout, time.monotonic(), settings.interval)
                        if mode in ("unchanged", "wait_full") or int(time.time() // 60) != self.minute_slot:
                            self.result.emit("deferred", {"unchanged": "画面没有变化。", "wait_full": "画面变化较大，等待全刷。"}
                                             .get(mode, "已跳过上一分钟的画面。"), 0)
                            return
                        if mode == "minute_partial":
                            transport_options["previous_crc"] = zlib.crc32(queue.frame)
                        transport_options["before_header"] = self.check_minute_slot
                backend.save_preview(self.payload, DRAFT_FILE)
                self.prepared.emit(self.payload, status)
                if not self.send or self.isInterruptionRequested():
                    self.result.emit("preview", "预览已生成，尚未发送到墨水屏。", 0)
                    return
                self.phase.emit(f"正在刷新 · {port}")
                if self.follow_home:
                    transport_options["follow_home"] = True
                elapsed = backend.send_frame(
                    port, self.payload, mode, settings.baudrate,
                    on_payload_start=self.begin_payload, should_abort=self.system_interrupted.is_set,
                    **transport_options,
                )
                with self.refresh_state.lock:
                    if self.system_interrupted.is_set():
                        raise backend.FrameUnconfirmedError("系统中断期间的刷新不标记为成功。")
                    message = f"{port} 刷新完成 · {elapsed:.2f} 秒"
                    if queue:
                        queue.confirm(mode, self.payload, layout, time.monotonic())
                        if mode == "minute_full" and cycle is not None:
                            self.load_samples.finish_cycle(cycle)
                    try:
                        self.refresh_state.hold(settings.interval, confirmed=True, elapsed=elapsed,
                                                crc32=f"{zlib.crc32(self.payload):08X}", codex_state=self.rendered_codex)
                        backend.save_preview(self.payload, backend.OUTPUT)
                    except OSError as error:
                        self.issue_code = "STORE-007"
                        message += " · " + notice(self.issue_code, error)
                self.result.emit("confirmed", message, elapsed)
        except backend.DeviceCooldown as error:
            self.lost_base = True
            self.retry_delay = error.seconds
            try:
                self.refresh_state.hold(max(self.refresh_state.remaining(), error.seconds))
            except OSError as storage_error:
                self.log.emit(notice(code_for(storage_error, "STORE-005"), storage_error))
            self.fail("waiting", "CTL-002", error)
        except backend.FrameUnconfirmedError as error:
            self.lost_base = True
            try:
                self.refresh_state.hold(settings.interval)
            except OSError as storage_error:
                self.log.emit(notice(code_for(storage_error, "STORE-005"), storage_error))
            self.fail("unconfirmed", code_for(error, "FRAME-001"), f"画面结果未确认，等待完整刷新间隔。{error}")
        except (backend.serial.SerialException, TimeoutError) as error:
            self.lost_base = True
            self.fail("waiting", code_for(error, "USB-003"), error)
        except Exception as error:
            if queue and code_for(error, "") in ("EPD-008", "CTL-002"):
                self.lost_base = code_for(error, "") == "EPD-008"
                self.fail("waiting", code_for(error, ""), error)
            elif self.system_interrupted.is_set():
                self.fail("suspended", "CTL-007", error)
            else:
                default = "STORE-005" if isinstance(error, OSError) else "SYS-001"
                self.fail("error", code_for(error, default), error)
