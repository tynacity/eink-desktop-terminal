"""Transfer one verified course-day package over the controller's existing serial connection."""

import secrets
import time
import zlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import main as backend
from offline_day import device_package
from offline_term import make_term, summary, MAX_BYTES, source_revision
from terminal_errors import code_for, tagged


def pending_sync(refresh_state, interval):
    try:
        saved = json.loads(refresh_state.path.with_name("term-follow.json").read_text(encoding="utf8"))
        if saved["revision"] != source_revision(interval):
            return {"operation": "sync", "previous": saved["crc"]}
    except (OSError, KeyError, TypeError, ValueError):
        pass


def remember_sync(path, checksum, revision):
    with NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as temp:
        temporary = Path(temp.name)
        json.dump({"crc":checksum,"revision":revision},temp)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def device_action(request, port, settings, refresh_state, interrupted):
    operation = request["operation"]
    uncertain = False
    extra = {}
    try:
        backend.require_transfers_enabled()
        with backend.serial_device(port, settings.baudrate) as device:
            offline = backend.handshake(device)
            if operation in ("link", "unlink"):
                if getattr(device, "link_capable", False) is not True:
                    return {"status": "unsupported"}
                if interrupted():
                    return {"status": "cancelled"}
                backend.require_transfers_enabled()
                command = f"LINK {int(time.time())}" if operation == "link" else "LINKOFF"
                return {"status": "ok", **backend.query_day_state(device, command)}
            if not offline:
                raise tagged(RuntimeError("请升级设备固件后再使用离线课表。"), "DAY-002")
            state = backend.query_day_state(device)
            if operation in ("install", "sync"):
                revision = None
                try:
                    package = Path(request["package"]) if operation == "install" else None
                    term = package is None or package.suffix.lower() == ".einkterm"
                    if term:
                        if getattr(device,"term_capable",False) is not True:
                            raise tagged(ValueError("请升级固件后同步整学期课表。"), "DAY-002")
                        if package and package.stat().st_size > MAX_BYTES:
                            raise ValueError("学期课表超出设备容量。")
                        if package is None:
                            for attempt in range(2):
                                revision = source_revision(settings.interval)
                                wire = make_term(interval=settings.interval)
                                if revision == source_revision(settings.interval):
                                    break
                            else:
                                raise ValueError("同步期间课表或待办持续变化，请再同步一次。")
                        else:
                            wire = package.read_bytes()
                        extra = summary(wire)
                        label = f"{extra['from']} 至 {extra['through']} 的 {extra['courses']} 次课"
                    else:
                        wire, info = device_package(package, settings.interval, state["capacity_pages"])
                        extra = {"date": info["date"], "pages": len(info["minutes"]), "synced_at": info["synced_at"]}
                        label = f"{info['date']} 的 {extra['pages']} 页课表"
                except (ValueError, KeyError, OSError) as error:
                    raise tagged(ValueError(str(error)), code_for(error, "DAY-001")) from error
                checksum = f"{zlib.crc32(wire):08X}"
                if "previous" in request and state["package_crc32"] not in (request["previous"],checksum):
                    # A different board or manually installed package belongs to its owner.
                    return {"status":"skipped", "operation":operation, "message":"设备中的课表来自另一份同步。"}
                if state["package_crc32"] != checksum:
                    transfer = secrets.randbits(32)
                    backend.require_transfers_enabled()
                    command = "TERMSYNC" if operation=="sync" else ("TERMPUT" if term else "DAYPUT")
                    device.write(f"{command} {transfer} {len(wire)} {checksum}\n".encode("ascii"))
                    offset = 0
                    while offset < len(wire):
                        fields = backend.day_response(device, "DAYWRITE")
                        count = min(8192, len(wire) - offset)
                        if fields != [str(transfer), str(offset), str(count)]:
                            raise tagged(RuntimeError("设备请求的课表片段无效。"), "EPD-003")
                        backend.require_transfers_enabled()
                        if interrupted():
                            raise tagged(RuntimeError("已中断写入，设备保留原课表。"), "CTL-007")
                        uncertain = offset + count == len(wire)
                        if device.write(wire[offset:offset + count]) != count:
                            raise tagged(RuntimeError("串口写入不完整。"), "USB-003")
                        offset += count
                    if backend.day_response(device, "DAYSTORED") != [str(transfer), checksum]:
                        raise tagged(RuntimeError("设备的课表回执不匹配。"), "DAY-005")
                    state = backend.query_day_state(device)
                    if state["package_crc32"] != checksum:
                        raise tagged(RuntimeError("设备保存的课表校验值不匹配。"), "DAY-005")
                message = f"{label}已保存到设备。"
                try:
                    if operation=="sync":
                        remember_sync(refresh_state.path.with_name("term-follow.json"), checksum, revision)
                    elif isinstance(getattr(refresh_state,"path",None), Path):
                        refresh_state.path.with_name("term-follow.json").unlink(missing_ok=True)
                except OSError:
                    extra["warning"] = "STORE-007"
                    message += " 电脑未能保存自动同步记录，请在下次修改后再点同步。"
            elif operation == "start":
                stamp = int(time.time())
                if not state["package_crc32"] or (not state.get("term_end") and stamp >= state["day_start"] + 86400):
                    raise tagged(ValueError("请写入今天或未来一天的课表。"), "DAY-004")
                backend.require_transfers_enabled()
                if interrupted():
                    raise tagged(RuntimeError("已取消离线显示。"), "CTL-007")
                refresh_state.offline_mode.touch()
                uncertain = True
                state = backend.query_day_state(device, f"DAYPLAY {stamp} {refresh_state.remaining()}")
                if not state["playing"]:
                    raise tagged(RuntimeError("设备尚未确认离线显示。"), "DAY-005")
                message = "已开始离线显示，设备会按课表换页。"
            else:
                message = "设备正在离线显示。" if state["playing"] else "设备已暂停离线换页。"
                if state.get("link_mode") == "follow":
                    message = "正在跟随电脑。电脑断开后，设备会显示离线课表。"
                elif state.get("link_mode") == "auto":
                    message = "电脑连接已中断，设备正在显示离线课表。"
        return {"status": "ok", "operation": operation, "message": message, **state, **extra}
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        code = code_for(error, "USB-003")
        ambiguous = uncertain and code not in ("DAY-003", "DAY-004", "EPD-006", "EPD-007")
        return {"status": "unconfirmed" if ambiguous else "not_sent",
                "code": "DAY-005" if ambiguous else code, "message": str(error), "operation": operation}
