"""Stable public diagnostic codes shared by the two independently packaged apps."""

import argparse
import errno
import json
import sqlite3
import sys


# Codes are append-only. Keep action text about the cause; delivery status governs resending.
CATALOG = {
    "INPUT-001": ("命令或输入有误", "核对参数、日期和取值范围，可用 --help 查看用法。"),
    "INPUT-002": ("图片无法使用", "检查图片路径、文件格式和尺寸，再重新导入。"),
    "INPUT-003": ("设置无效", "检查控制台中的设置和取值范围。"),
    "AGENDA-001": ("读取课表超时", "自动更新会稍后重试。反复出现时，在桌面终端打开课表。"),
    "AGENDA-002": ("课表程序无法启动", "检查 agenda 文件夹中的 agendactl.exe 是否可用。"),
    "AGENDA-003": ("课表程序返回了无效数据", "检查桌面终端和控制台的版本，并用 agendactl screen 检查返回结果。"),
    "AGENDA-004": ("课表内容有误", "核对节次、课程日期、教室和课程之间的时间冲突。"),
    "AGENDA-005": ("导入会替换已有课表", "核对原课表和单次调整，确定要替换时再确认导入。"),
    "AGENDA-006": ("找不到这项安排", "重新查看课程或日程列表，使用当前的场次或日程编号。"),
    "AGENDA-007": ("尚未导入课表", "先在桌面终端导入课表，再调整课程。"),
    "AGENDA-008": ("个人安排填写有误", "检查名称、类型和起止时间。"),
    "STORE-001": ("文件不存在", "核对文件位置和名称。"),
    "STORE-002": ("访问被拒绝", "检查文件夹权限和文件的只读属性。"),
    "STORE-003": ("数据库正被占用", "等待当前读写结束后重试。"),
    "STORE-004": ("保存的数据无法读取", "保留原文件，检查数据库或从已核实的备份恢复。"),
    "STORE-005": ("文件读写失败", "检查文件夹、剩余空间和文件是否被占用。"),
    "STORE-006": ("上次刷新记录无法读取", "等待保护间隔结束后再刷新。"),
    "STORE-007": ("设备已确认，电脑记录未保存完整", "屏幕已刷新。检查输出目录的空间和权限。"),
    "STORE-008": ("存储空间已满", "释放数据目录所在磁盘的空间后重试。"),
    "CTL-001": ("控制台正忙", "等待当前任务完成，再查看控制台状态。"),
    "CTL-002": ("正在等待刷新间隔", "按 retry_after_s 指定的秒数等待。"),
    "CTL-003": ("控制台拒绝了本地连接", "在启动控制台的同一 Windows 用户会话中运行命令。"),
    "CTL-004": ("无法连接控制台", "确认控制台已启动，并使用与其配套的 CLI。"),
    "CTL-005": ("控制台有未保存的设置", "先在窗口中保存或撤销修改。"),
    "CTL-006": ("任务状态正在加载", "稍后再次查看状态。"),
    "CTL-007": ("操作已中断", "恢复运行后先检查当前状态和最近一次确认时间。"),
    "CTL-008": ("尚未发送", "查看操作详情，处理提示后再试。"),
    "CTL-009": ("无法读取任务状态", "检查当前用户的 Codex 桌面对话记录是否可读。"),
    "CTL-010": ("屏幕传输已暂停", "需要再次更新时，点击「恢复连接」或运行 einkctl resume。"),
    "USB-001": ("未连接设备", "检查 USB 线和串口选择，插回设备后可继续。"),
    "USB-002": ("需要选择串口", "在控制台中选择这块屏幕对应的 COM 口。"),
    "USB-003": ("串口通信失败", "检查连接、端口权限，以及其他程序是否占用串口。"),
    "EPD-001": ("设备握手超时", "检查端口、波特率和接收固件。"),
    "EPD-002": ("设备协议不兼容", "核对接收固件的协议版本和分辨率。"),
    "EPD-003": ("未收到设备预期回复", "检查连接和固件支持的刷新模式。"),
    "EPD-004": ("设备拒绝了指令头", "核对接收固件和控制台版本。"),
    "EPD-005": ("设备拒绝了画面长度", "使用 648 × 480 单色画面和配套控制台。"),
    "EPD-006": ("设备校验画面失败", "检查 USB 连接，等待保护间隔后重新生成画面。"),
    "EPD-007": ("设备接收画面超时", "检查 USB 连接是否稳定。"),
    "EPD-008": ("局部刷新缺少底图", "先发送底图，再进行局部刷新。"),
    "EPD-009": ("屏幕长时间忙碌", "检查屏幕连接和供电，再复位设备。"),
    "EPD-010": ("设备报告了其他错误", "查看运行日志中 ESP32 的原始回复。"),
    "EPD-011": ("设备尚未支持分钟局刷", "安装配套固件，或在控制台选择普通全刷。"),
    "DAY-001": ("离线课表无法使用", "重新导出当天的课表，检查日期、页数和文件完整性。"),
    "DAY-002": ("设备尚未支持离线课表", "安装支持离线换页的配套固件。"),
    "DAY-003": ("设备无法保存或读取课表", "检查供电和设备存储区，保留上次成功写入的课表。"),
    "DAY-004": ("设备上没有可开始的课表", "先写入今天或未来一天的课表，再开始离线显示。"),
    "DAY-005": ("离线操作结果未确认", "恢复连接后读取离线状态，核对已保存的课表和显示模式。"),
    "FRAME-001": ("画面发送结果未确认", "先查看屏幕和最近确认记录，等保护间隔结束后再决定是否重发。"),
    "FRAME-002": ("画面未完整写入串口", "检查 USB 连接，等保护间隔结束后再查看状态。"),
    "FRAME-003": ("画面校验不一致", "重新生成预览并核对最近一次设备确认。"),
    "SYS-001": ("程序遇到了未分类的问题", "保留命令、发生时间和错误详情，查看运行日志。"),
}


def describe(code):
    summary, action = CATALOG[code]
    return {"code": code, "summary": summary, "action": action}


def catalog_result(code):
    if code is None:
        return {"codes": [describe(key) for key in CATALOG]}
    if code not in CATALOG:
        raise ValueError(f"未知错误码 {code}，使用 errors 查看全部。")
    return describe(code)


def tagged(error, code):
    """Keep exception types used for existing control flow."""
    error.code = code
    return error


def code_for(error, default="SYS-001"):
    if getattr(error, "code", None) in CATALOG:
        return error.code
    if isinstance(error, sqlite3.Error):
        primary = (getattr(error, "sqlite_errorcode", 0) or 0) & 255
        if primary in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY):
            return "STORE-003"
        if primary in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_AUTH):
            return "STORE-002"
        if primary == sqlite3.SQLITE_FULL:
            return "STORE-008"
        if primary in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_IOERR):
            return "STORE-005"
        return "STORE-004"
    if isinstance(error, PermissionError):
        return "STORE-002"
    if isinstance(error, FileNotFoundError):
        return "STORE-001"
    if isinstance(error, OSError):
        if error.errno == errno.ENOSPC:
            return "STORE-008"
        if default in ("SYS-001", "INPUT-003", "AGENDA-004", "AGENDA-008", "STORE-004"):
            return "STORE-005"
    return default


def notice(code, detail=""):
    summary, action = CATALOG[code]
    message = f"[{code}] {summary}。{action}"
    return f"{message}（{detail}）" if detail else message


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        # Syntax errors stay on stderr with argparse's traditional exit code.
        print(json.dumps({"status": "invalid_request", "error": message, "message": message,
                          **describe("INPUT-001")}, ensure_ascii=True), file=sys.stderr)
        self.exit(2)
