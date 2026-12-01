"""Transfer one verified course-day package over the controller's existing serial connection."""

import secrets
import time
import zlib

import main as backend
from offline_day import device_package
from terminal_errors import code_for, tagged


def device_action(request, port, settings, refresh_state, interrupted):
    operation = request["operation"]
    uncertain = False
    extra = {}
    try:
        backend.require_transfers_enabled()
        with backend.serial_device(port, settings.baudrate) as device:
            if not backend.handshake(device):
                raise tagged(RuntimeError("请升级设备固件后再使用离线课表。"), "DAY-002")
            state = backend.query_day_state(device)
            if operation == "install":
                try:
                    wire, info = device_package(request["package"], settings.interval, state["capacity_pages"])
                except (ValueError, KeyError, OSError) as error:
                    raise tagged(ValueError(str(error)), code_for(error, "DAY-001")) from error
                checksum = f"{zlib.crc32(wire):08X}"
                extra = {"date": info["date"], "pages": len(info["minutes"]), "synced_at": info["synced_at"]}
                if state["package_crc32"] != checksum:
                    transfer = secrets.randbits(32)
                    backend.require_transfers_enabled()
                    device.write(f"DAYPUT {transfer} {len(wire)} {checksum}\n".encode("ascii"))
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
                message = f"{info['date']} 的 {extra['pages']} 页课表已保存到设备。"
            elif operation == "start":
                stamp = int(time.time())
                if not state["package_crc32"] or stamp >= state["day_start"] + 86400:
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
        return {"status": "ok", "operation": operation, "message": message, **state, **extra}
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        code = code_for(error, "USB-003")
        ambiguous = uncertain and code not in ("DAY-003", "DAY-004", "EPD-006", "EPD-007")
        return {"status": "unconfirmed" if ambiguous else "not_sent",
                "code": "DAY-005" if ambiguous else code, "message": str(error), "operation": operation}
