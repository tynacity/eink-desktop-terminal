"""Current-user login startup and Windows power/session notifications."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys
import winreg

from PySide6.QtCore import QAbstractNativeEventFilter

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "EInkDesktopTerminalCommunity"


def startup_command():
    if getattr(sys, "frozen", False):
        args = [sys.executable, "--login"]
    else:
        args = [str(Path(sys.executable).with_name("pythonw.exe")),
                str(Path(__file__).with_name("app.py")), "--login"]
    command = subprocess.list2cmdline(args)
    if len(command) > 260:
        raise ValueError("程序路径太长，无法设置登录自启；请将项目放到较短的路径。")
    return command


def login_startup_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
            return value == startup_command()
    except FileNotFoundError:
        return False


def set_login_startup(enabled):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


class WindowsEvents(QAbstractNativeEventFilter):
    def __init__(self, window):
        super().__init__()
        self.window = window

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x0218:  # WM_POWERBROADCAST
            if msg.wParam == 4:  # PBT_APMSUSPEND
                self.window.system_pause("sleep")
            elif msg.wParam in (6, 7, 18):
                if msg.wParam == 6:
                    self.window.system_pause("sleep")
                self.window.system_resume("sleep")
        elif msg.message == 0x0011:  # WM_QUERYENDSESSION
            self.window.system_pause("session")
            return True, 1
        elif msg.message == 0x0016:  # WM_ENDSESSION
            if msg.wParam:
                self.window.system_pause("session")
                self.window.quit_app()
            else:
                self.window.system_resume("session")
            return True, 0
        return False, 0
