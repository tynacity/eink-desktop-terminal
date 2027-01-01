"""Inspect the e-paper controller or push a local image. Output is one JSON object."""

import base64
from collections import deque
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
import zlib

from PIL import Image
from PySide6.QtCore import QCoreApplication, QLockFile, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from shiboken6 import isValid

import main as backend
import peripheral_battery as battery
from app_runtime import DATA_DIR, DRAFT_FILE, LOG_FILE, FrameWorker, RefreshState, Settings, recent_uploads, remember_upload
from app_runtime import write_json
from control_commands import OPTIONS, add_controls, image_options, settings_record, todo_reply
from shared_todos import TodoStore
from image_processing import image_frame, load_image
from offline_day import export_day, simulate
from offline_term import export_term, render_term, MAX_BYTES
from terminal_errors import CATALOG, JsonParser, catalog_result, code_for, describe, tagged


EXIT_CODES = {"confirmed": 0, "invalid_image": 2, "busy": 3, "cooldown": 3,
              "not_sent": 4, "unconfirmed": 5}
PIPE_ACCESS_ERROR = {"reason": "ipc_access_denied",
                     "message": "Windows denied access to the panel's local pipe. Run einkctl in the same user context as the panel."}
CONTROL_LIMIT = 65536


def pipe_name(folder, command="push"):
    key = hashlib.sha256(str(folder.resolve()).lower().encode()).hexdigest()[:16]
    return f"EInkTerminal-{key}-{command}-v1"


def diagnostic_result(result):
    """Enrich both local and IPC replies, including replies from older panels."""
    code = result.get("code")
    if not code:
        code = {"ipc_access_denied": "CTL-003", "unsaved_settings": "CTL-005",
                "initializing": "CTL-006"}.get(result.get("reason"))
    if not code:
        code = {"invalid_request": "INPUT-001", "invalid_image": "INPUT-002", "busy": "CTL-001",
                "cooldown": "CTL-002", "unconfirmed": "FRAME-001", "offline": "USB-001",
                "port_required": "USB-002", "not_sent": "CTL-008", "unknown": "SYS-001"}.get(result["status"])
    if isinstance(code, str) and code in CATALOG and "summary" not in result:
        return {**result, **describe(code)}
    return result


def worker_reply(kind, message, elapsed, payload, issue_code=None, retry_after_s=0):
    if kind == "confirmed":
        return {"status": "confirmed", "crc32": f"{zlib.crc32(payload):08X}",
                "elapsed_s": round(elapsed, 3), "message": message,
                **({"warning": describe(issue_code)} if issue_code else {})}
    if kind == "waiting" and issue_code == "CTL-002":
        return {"status": "cooldown", "code": issue_code, "message": message, "retry_after_s": retry_after_s}
    return {"status": "unconfirmed" if kind == "unconfirmed" else "not_sent",
            "message": message, **({"code": issue_code} if issue_code else {})}


def listen_local(parent, folder, command, handle):
    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def accept():
        sock = server.nextPendingConnection()
        sock.disconnected.connect(sock.deleteLater)

        def reply(result):
            if isValid(sock) and sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
                sock.write(json.dumps(diagnostic_result(result)).encode("ascii") + b"\n")
                sock.disconnectFromServer()

        handle(sock, reply)

    server.newConnection.connect(accept)
    if not server.listen(pipe_name(folder, command)):
        raise OSError(server.errorString())
    return server


def listen_for_pushes(parent, folder, push):
    """The local client sends exactly one packed frame per connection."""
    def handle(sock, reply):
        sock.setReadBufferSize(backend.FRAME_BYTES + 1)
        timer = QTimer(sock)
        timer.setSingleShot(True)
        timer.timeout.connect(sock.abort)

        def receive():
            if sock.bytesAvailable() < backend.FRAME_BYTES:
                return
            timer.stop()
            sock.readyRead.disconnect(receive)
            payload = bytes(sock.readAll())
            if len(payload) != backend.FRAME_BYTES:
                reply({"status": "not_sent", "message": "Invalid frame length."})
                return
            try:
                push(payload, reply)
            except Exception as error:
                # The handler may already have handed the frame to its worker.
                reply({"status": "unconfirmed", "message": str(error)})

        timer.start(5000)
        sock.readyRead.connect(receive)
        receive()

    return listen_local(parent, folder, "push", handle)


def listen_for_status(parent, folder, snapshot):
    def handle(sock, reply):
        try:
            reply(snapshot())
        except (OSError, ValueError, TypeError, AttributeError) as error:
            reply({"status": "unknown", "controller": "panel", "message": str(error)})

    return listen_local(parent, folder, "status", handle)


def listen_for_controls(parent, folder, execute):
    def handle(sock, reply):
        sock.setReadBufferSize(CONTROL_LIMIT + 1)
        timer = QTimer(sock)
        timer.setSingleShot(True)
        timer.timeout.connect(sock.abort)

        def receive():
            if not sock.canReadLine() and sock.bytesAvailable() <= CONTROL_LIMIT:
                return
            timer.stop()
            sock.readyRead.disconnect(receive)
            try:
                if sock.bytesAvailable() > CONTROL_LIMIT:
                    raise ValueError("Control request is too large.")
                request = json.loads(bytes(sock.readLine()))
                if not isinstance(request, dict) or not isinstance(request.get("command"), str):
                    raise ValueError("Invalid control request.")
            except (TypeError, ValueError) as error:
                reply({"status": "invalid_request", "message": str(error)})
                return
            try:
                execute(request, reply)
            except Exception as error:
                reply({"status": "unconfirmed", "message": str(error)})

        timer.start(5000)
        sock.readyRead.connect(receive)
        receive()

    return listen_local(parent, folder, "control", handle)


def start_background_panel():
    if getattr(sys, "frozen", False):
        command = [str(Path(sys.executable).with_name("EInkTerminal.exe"))]
    else:
        command = [sys.executable, str(Path(__file__).with_name("app.py"))]
    return subprocess.Popen(command + ["--background"], cwd=backend.APP_DIR,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})


def control(request):
    wire = json.dumps(request).encode("ascii") + b"\n"
    if len(wire) > CONTROL_LIMIT:
        return {"status": "invalid_request", "message": "Control request is too large."}
    path = DATA_DIR / "control-panel.lock"
    started = None
    deadline = time.monotonic() + (75 if request["command"] == "eject" else 15)
    while True:
        sock = QLocalSocket()
        sock.connectToServer(pipe_name(DATA_DIR, "control"))
        if sock.waitForConnected(250):
            break
        if sock.error() == QLocalSocket.LocalSocketError.SocketAccessError:
            return {"status": "not_sent", **PIPE_ACCESS_ERROR}
        if started is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            probe = QLockFile(str(path))
            if probe.tryLock(0):
                probe.unlock()
                if request["command"] in ("pause", "cancel", "quit"):
                    if transport_in_use():
                        return {"status": "busy", "message": "Another watcher owns the transport."}
                    return {"status": "ok", "automatic": False, "controller": "standalone"}
                try:
                    started = start_background_panel()
                except OSError as error:
                    return {"status": "not_sent", "code": "CTL-004", "message": str(error)}
            elif probe.error() == QLockFile.LockError.LockFailedError:
                # Allow a concurrently starting panel to publish its command endpoint.
                if request["command"] != "eject":
                    deadline = min(deadline, time.monotonic() + 4)
            else:
                return {"status": "not_sent", "code": "CTL-004", "message": "Cannot inspect the controller lock."}
        if time.monotonic() >= deadline:
            return {"status": "busy", "code": "CTL-004", "message": "Control endpoint unavailable. Check the running panel version."}
        time.sleep(0.1)
    try:
        if sock.write(wire) != len(wire):
            raise OSError("Incomplete control request.")
        return read_reply(sock, 260)
    except (ValueError, OSError) as error:
        return {"status": "unconfirmed", "message": str(error), "code": code_for(error, "FRAME-001")}
    finally:
        sock.abort()


def read_reply(sock, seconds):
    deadline = time.monotonic() + seconds
    while not sock.canReadLine():
        ms = int((deadline - time.monotonic()) * 1000)
        if ms <= 0 or (not sock.waitForReadyRead(ms) and not sock.canReadLine()):
            raise tagged(OSError("No final reply from the control panel."), "CTL-004")
    try:
        result = json.loads(bytes(sock.readLine()))
        if not isinstance(result, dict) or not isinstance(result.get("status"), str):
            raise ValueError("Invalid control panel reply.")
    except ValueError as error:
        raise tagged(ValueError(str(error)), "CTL-004") from error
    return result


def push_via_panel(payload, folder):
    sock = QLocalSocket()
    sock.connectToServer(pipe_name(folder))
    if not sock.waitForConnected(1000):
        if sock.error() == QLocalSocket.LocalSocketError.SocketAccessError:
            return {"status": "not_sent", **PIPE_ACCESS_ERROR}
        return {"status": "busy", "code": "CTL-004", "message": "Another CLI owns the controller, or the open panel does not support CLI push. Retry or reopen the updated panel."}
    try:
        if sock.write(payload) != len(payload):
            raise OSError("Incomplete control request.")
        result = read_reply(sock, 260)  # bounds serial writes, handshake and DONE wait
        if result["status"] not in EXIT_CODES:
            raise ValueError("Invalid control panel reply.")
        if result["status"] == "confirmed" and result.get("crc32") != f"{zlib.crc32(payload):08X}":
            raise tagged(ValueError("Control panel acknowledged a different image."), "FRAME-003")
        return result
    except (ValueError, OSError) as error:
        return {"status": "unconfirmed", "message": str(error), "code": code_for(error, "FRAME-001")}
    finally:
        sock.abort()


def transport_in_use():
    # Windows denies reads of byte zero while the existing watcher's byte-range lock is held.
    try:
        with backend.WATCH_LOCK.open("rb") as stream:
            try:
                stream.read(1)
            except PermissionError:
                return True
    except FileNotFoundError:
        pass
    return False


def status_snapshot(settings, state, controller, busy=False, owns_transport=False):
    with state.lock:
        remaining = state.remaining()
        result = {"controller": controller, "port": None, "retry_after_s": remaining,
                  "content": settings.content, "automatic": False if controller == "standalone" else None,
                  "last_confirmed": state.last_confirmed or None, "last_crc32": state.last_crc32,
                  "last_displayed_codex": state.last_codex_state}
    try:
        result["port"] = backend.resolve_port(settings.port)
        status = "ready"
    except backend.serial.SerialException as error:
        status, result["message"] = "offline", str(error)
    except ValueError as error:
        status, result["message"] = "port_required", str(error)
    if status in ("offline", "port_required"):
        result["connection_issue"] = describe("USB-001" if status == "offline" else "USB-002")
    if busy or (not owns_transport and transport_in_use()):
        status = "busy"
    elif state.warning and controller == "standalone":
        status, result["message"], result["code"] = "unknown", state.warning, "STORE-006"
    elif remaining:
        status = "cooldown"
    if backend.removal_record().get("blocked"):
        status = "eject_unconfirmed"
        result["safe_to_unplug"] = False
    return dict(result, status=status)


def get_status():
    path = DATA_DIR / "control-panel.lock"
    if path.exists():
        sock = QLocalSocket()
        try:
            sock.connectToServer(pipe_name(DATA_DIR, "status"))
            if sock.waitForConnected(1000):
                result = read_reply(sock, 3)
                if result["status"] not in ("ready", "busy", "cooldown", "offline", "port_required", "unknown",
                                            "ejecting", "safe_to_unplug", "eject_unconfirmed"):
                    raise ValueError("Invalid controller status.")
                return result
            if sock.error() == QLocalSocket.LocalSocketError.SocketAccessError:
                return {"status": "unknown", "controller": "occupied", **PIPE_ACCESS_ERROR}
        finally:
            sock.abort()
        # The owner may have exited during the query. Qt also recognizes stale instance locks.
        instance = QLockFile(str(path))
        if not instance.tryLock(0):
            if instance.error() != QLockFile.LockError.LockFailedError:
                raise tagged(OSError("Cannot inspect the desktop control lock."), "CTL-004")
            result = status_snapshot(Settings.load(), RefreshState(), "occupied", busy=True)
            result["code"] = "CTL-004"
            result["message"] = "Another client owns the controller or the open panel has no status endpoint."
            return result
        instance.unlock()
    return status_snapshot(Settings.load(), RefreshState(), "standalone")


def push_frame(payload):
    if backend.removal_record().get("blocked"):
        return {"status": "not_sent", "code": "CTL-010"}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Use the same instance lock as the GUI. Only its owner may access the
    # desktop refresh state; otherwise submit to that owner's local endpoint.
    instance = QLockFile(str(DATA_DIR / "control-panel.lock"))
    if not instance.tryLock(0):
        if instance.error() != QLockFile.LockError.LockFailedError:
            return {"status": "not_sent", "code": "CTL-004", "message": "Cannot acquire the desktop control lock."}
        return push_via_panel(payload, DATA_DIR)
    try:
        with backend.acquire_watch_lock():
            state = RefreshState()
            remaining = state.remaining()
            if remaining:
                if state.warning:
                    # A new one-shot process must see the same recovery deadline.
                    state.hold(remaining)
                return {"status": "cooldown", "retry_after_s": remaining,
                        **({"warning": describe("STORE-006")} if state.warning else {})}
            settings = replace(Settings.load(), content="image")
            worker = FrameWorker(settings, state, send=True, payload=payload)
            result = {}
            worker.log.connect(lambda line: print(line, file=sys.stderr, flush=True))
            worker.result.connect(lambda kind, msg, sec: result.update(
                worker_reply(kind, msg, sec, payload, worker.issue_code, worker.refresh_state.remaining())))
            worker.run()
            if result.get("status") == "confirmed":
                try:
                    remember_upload(DATA_DIR, payload, state.last_confirmed, recent_uploads(DATA_DIR))
                except (OSError, ValueError) as error:
                    result["message"] += f"; recent upload history could not be saved: {error}"
                    result["warning"] = describe("STORE-007")
            return result
    except BlockingIOError as error:
        return {"status": "busy", "message": str(error)}
    finally:
        instance.unlock()


def push_image(path, fit, wait=0, queue=False, **options):
    try:
        payload = image_frame(load_image(path), fit=fit, **options)
    except (ValueError, OSError, Image.DecompressionBombError) as error:
        return {"status": "invalid_image", "message": str(error)}
    if queue:
        return control({"command": "queue", "frame": base64.b64encode(payload).decode("ascii")})
    return with_wait(lambda: push_frame(payload), wait)


def with_wait(attempt, wait):
    generation = backend.removal_record().get("generation")
    deadline = time.monotonic() + wait
    while True:
        current = backend.removal_record()
        if current.get("blocked"):
            return {"status": "not_sent", "code": "CTL-010"}
        if current.get("generation") != generation:
            return {"status": "not_sent", "code": "CTL-010", "message": "安全拔出时已取消此前的刷新请求。"}
        result = attempt()
        if result["status"] not in ("busy", "cooldown"):
            return result
        delay = max(1, result.get("retry_after_s", 1))
        budget = deadline - time.monotonic()
        if budget <= 0 or delay > math.ceil(budget):
            return result
        try:
            time.sleep(min(delay, budget))
        except KeyboardInterrupt:
            return {"status": "not_sent", "code": "CTL-007", "message": "Interrupted while waiting to send."}


def save_export(frame, destination):
    if len(frame) != backend.FRAME_BYTES:
        raise ValueError("Invalid preview frame length.")
    path = Path(destination).resolve()
    if path.suffix.lower() != ".png":
        raise ValueError("Use a .png destination.")
    managed = [DATA_DIR / "images", DATA_DIR / "recent-uploads"]
    if path in (DRAFT_FILE.resolve(), backend.OUTPUT.resolve()) or any(path.is_relative_to(d.resolve()) for d in managed):
        raise ValueError("Choose a destination outside the controller's managed image files.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".png", delete=False) as temp:
        temporary = Path(temp.name)
    try:
        backend.save_preview(frame, temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"status": "ok", "output": str(path), "crc32": f"{zlib.crc32(frame):08X}"}


def configure_peripherals(args):
    if args.operation == "list":
        profiles = battery.load_profiles()
        devices = [{"kind": kind, "usb_id": d["usb_id"], "product": d["product"]}
                   for kind in battery.INTERFACES for d in battery.candidates(kind)]
        return {"status": "ok", "enabled": sorted(profiles), "candidates": devices}

    path = battery.PROFILE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path) + ".lock")
    if not lock.tryLock(1000):
        if lock.error() != QLockFile.LockError.LockFailedError:
            raise OSError("无法锁定外设配置。")
        return {"status": "busy", "message": "正在保存外设设置，请稍后重试。"}
    try:
        profiles = battery.load_profiles()
        if args.operation == "enable":
            matches = battery.candidates(args.kind, args.usb_id)
            if len(matches) != 1:
                return {"status": "invalid_request", "code": "INPUT-001",
                        "message": "请确认只连接了一个与所选类型和 USB 编号匹配的接收器。"}
            selected = matches[0]
            profiles[args.kind] = {"usb_id": selected["usb_id"], "product": selected["product"]}
        else:
            profiles.pop(args.kind, None)
        write_json(path, profiles)
        return {"status": "ok", "enabled": sorted(profiles)}
    finally:
        lock.unlock()


def run_command(args):
    name = args.command
    if name == "peripherals":
        try:
            return configure_peripherals(args)
        except OSError:
            return {"status": "not_sent", "code": "STORE-005",
                    "message": "无法访问本机外设配置或接收器，请检查文件权限和设备连接。"}
        except (ValueError, RecursionError):
            return {"status": "invalid_request", "code": "INPUT-001",
                    "message": "请检查本机外设配置和 USB 编号的格式。"}
    if name == "offline":
        try:
            if args.operation == "export":
                return export_day(args.date, args.output, args.data_dir)
            if args.operation == "export-term":
                return export_term(args.output, args.data_dir, args.interval)
            if args.operation in ("install", "sync", "start", "status"):
                request = {"command": name, "operation": args.operation}
                if args.operation == "install":
                    request["package"] = str(args.package.resolve())
                return control(request)
            if args.package.resolve() == args.output.resolve():
                raise ValueError("请将预览图保存到另一个文件。")
            if args.package.suffix.lower() == ".einkterm":
                if args.start is not None:
                    raise ValueError("学期课表按指定时刻预览，无需指定开始时间。")
                if args.package.stat().st_size > MAX_BYTES:
                    raise ValueError("学期课表超出设备容量。")
                frame, playback = render_term(args.package.read_bytes(), args.at)
            else:
                frame, playback = simulate(args.package, args.at, start_at=args.start, interval=args.interval)
            return {**save_export(frame, args.output), **playback}
        except ValueError as error:
            code = code_for(error, "INPUT-001")
            return {"status": "invalid_request" if code.startswith("INPUT-") else "not_sent",
                    "code": code, "message": str(error)}
    if name == "errors":
        try:
            return {"status": "ok", **catalog_result(args.code)}
        except ValueError as error:
            return {"status": "invalid_request", "message": str(error)}
    if name == "status":
        return get_status()
    if name in ("push", "preview"):
        options = {k: getattr(args, k) for k in ("fit", "conversion", "rotation", "invert", "threshold",
                   "brightness", "contrast", "gamma", "sharpness", "crop_x", "crop_y")}
        if name == "push":
            return push_image(args.image, wait=args.wait or 0, queue=args.queue, **options)
        overrides = {k: v for k, v in vars(args).items() if k in OPTIONS}
        if overrides and not (args.dashboard or args.draft):
            raise ValueError("Use --dashboard or --draft for layout overrides.")
        if args.image:
            if Path(args.image).resolve() == Path(args.output).resolve():
                raise ValueError("Use a different path for the output PNG.")
            try:
                frame = image_frame(load_image(args.image), **options)
            except (OSError, ValueError, Image.DecompressionBombError) as error:
                raise tagged(ValueError(str(error)), "INPUT-002") from error
        elif args.confirmed:
            crc = RefreshState().last_crc32
            with Image.open(backend.OUTPUT) as im:
                frame = backend.encode_image(im)
            if crc and crc != f"{zlib.crc32(frame):08X}":
                raise tagged(ValueError("Cached image differs from the last device confirmation."), "FRAME-003")
        else:
            result = control({"command": name, "dashboard": args.dashboard, "editor": args.editor,
                              "draft": args.draft, "values": overrides})
            if result["status"] != "preview":
                return result
            frame = base64.b64decode(result["frame"], validate=True)
            if result["crc32"] != f"{zlib.crc32(frame):08X}":
                raise tagged(ValueError("Preview checksum mismatch."), "FRAME-003")
        return save_export(frame, args.output)
    if name == "ports":
        return {"status": "ok", "ports": [{"port": p.device, "description": p.description}
                                           for p in backend.list_ports.comports()]}
    if name == "history":
        return {"status": "ok", "images": [
            {**item, "path": str(DATA_DIR / "recent-uploads" / (item["id"] + ".png"))}
            for item in recent_uploads(DATA_DIR)]}
    if name == "logs":
        if not 1 <= args.lines <= 1000:
            raise ValueError("Use between 1 and 1000 lines.")
        lines = []
        if LOG_FILE.exists():
            with LOG_FILE.open(encoding="utf8", errors="replace") as f:
                lines = [line.rstrip() for line in deque(f, maxlen=args.lines)]
        return {"status": "ok", "lines": lines}
    if name == "settings":
        if args.operation == "get":
            return {"status": "ok", "settings": settings_record(Settings.load(), TodoStore().list())}
        values = {k: v for k, v in vars(args).items() if k in OPTIONS}
        if not values:
            raise ValueError("Specify at least one setting.")
        return control({"command": name, "values": values})
    if name == "todo":
        store = TodoStore()
        if args.operation == "list":
            return {"status": "ok", "todos": [{"text": row["text"], "done": row["done"]} for row in store.list()]}
        try:
            return todo_reply(Settings.load(), store, vars(args))
        except ValueError as error:
            return {"status": "invalid_request", "code": code_for(error, "INPUT-001"), "message": str(error)}
    if name == "refresh":
        return with_wait(lambda: control({"command": name}), args.wait)
    return control(vars(args))


def main(argv=None):
    parser = JsonParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("errors", help="查询错误码").add_argument("code", nargs="?")
    commands.add_parser("status", help="Report port, availability, cooldown and last confirmed frame")
    peripherals = commands.add_parser("peripherals", help="在本机选择要读取电量的接收器")
    actions = peripherals.add_subparsers(dest="operation", required=True)
    actions.add_parser("list", help="查看符合接口条件的候选设备及名称")
    enable = actions.add_parser("enable", help="仅为已确认兼容的接收器开启电量读取")
    enable.add_argument("kind", choices=battery.INTERFACES)
    enable.add_argument("usb_id", metavar="VID:PID", help="列表中对应的 USB 编号")
    disable = actions.add_parser("disable", help="移除本机配置，停止读取该类设备")
    disable.add_argument("kind", choices=battery.INTERFACES)
    offline = commands.add_parser("offline", help="同步、预览和显示离线课表")
    modes = offline.add_subparsers(dest="operation", required=True)
    modes.add_parser("install", help="将课表保存到设备").add_argument("package", type=Path)
    modes.add_parser("sync", help="把个人终端当前的学期课表和待办同步到设备")
    term = modes.add_parser("export-term", help="导出已确认的整个学期和待办")
    term.add_argument("--output", type=Path, required=True, metavar="FILE.einkterm")
    term.add_argument("--data-dir", type=Path, help="读取个人终端的其他数据目录")
    term.add_argument("--interval", type=int, default=180, help="全刷最短间隔（秒）")
    modes.add_parser("start", help="同步北京时间并开始离线换页")
    modes.add_parser("status", help="读取设备上已存的课表、当前画面和剩余等待时间")
    export = modes.add_parser("export", help="导出指定日期的课程与已同步的待办")
    export.add_argument("date", type=date.fromisoformat, metavar="YYYY-MM-DD")
    export.add_argument("--output", type=Path, required=True, metavar="FILE.einkday")
    export.add_argument("--data-dir", type=Path, help="读取个人终端的其他数据目录")
    replay = modes.add_parser("simulate", help="按模拟时间选页并导出预览")
    replay.add_argument("package", type=Path)
    replay.add_argument("--at", type=datetime.fromisoformat, required=True)
    replay.add_argument("--start", type=datetime.fromisoformat, help="从该时刻开始离线显示，默认当日零点")
    replay.add_argument("--interval", type=int, default=180, help="两次全刷之间的秒数")
    replay.add_argument("--output", type=Path, required=True, metavar="FILE.png")
    push = commands.add_parser("push", help="Push one image")
    push.add_argument("image", type=Path)
    image_options(push)
    group = push.add_mutually_exclusive_group()
    group.add_argument("--queue", action="store_true", help="Queue this exact frame in the background controller")
    group.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                      help="Retry only busy/cooldown within this time (default: return immediately)")
    add_controls(commands)
    args = parser.parse_args(argv)
    if getattr(args, "wait", 0) < 0:
        parser.error("--wait must be non-negative")
    qt = QCoreApplication.instance() or QCoreApplication(["einkctl"])
    try:
        with redirect_stdout(sys.stderr):
            result = run_command(args)
    except Exception as error:
        default = ("STORE-005" if isinstance(error, OSError) else
                   "INPUT-001" if isinstance(error, ValueError) else "SYS-001")
        result = {"status": "unknown" if args.command == "status" else "not_sent",
                  "message": str(error), "code": code_for(error, default)}
    except KeyboardInterrupt:
        result = {"status": "unknown" if args.command == "status" else "unconfirmed",
                  "message": "Interrupted before a final result.", "code": "CTL-007"}
    result = diagnostic_result(result)
    print(json.dumps(result, ensure_ascii=True), flush=True)
    if args.command == "status":
        return 4 if result["status"] == "unknown" else 0
    if result["status"] in ("ok", "accepted"):
        return 0
    if result["status"] == "invalid_request":
        return 2
    return EXIT_CODES.get(result["status"], 4)


if __name__ == "__main__":
    raise SystemExit(main())
