import ctypes
from ctypes import wintypes
import unittest
from unittest.mock import MagicMock, patch

import windows_integration as windows


class WindowsIntegrationTests(unittest.TestCase):
    def test_login_command_quotes_executable_and_uses_login_mode(self):
        with patch.object(windows.sys, "frozen", True, create=True), \
                patch.object(windows.sys, "executable", r"F:\My Screen\EInkTerminal.exe"):
            self.assertEqual(windows.startup_command(), '"F:\\My Screen\\EInkTerminal.exe" --login')

    def test_startup_changes_only_this_apps_current_user_run_value(self):
        with patch.object(windows, "winreg") as registry, \
                patch.object(windows, "startup_command", return_value='"F:\\Screen.exe" --login'):
            key = registry.CreateKeyEx.return_value.__enter__.return_value
            windows.set_login_startup(True)
            registry.CreateKeyEx.assert_called_with(registry.HKEY_CURRENT_USER, windows.RUN_KEY, 0, registry.KEY_SET_VALUE)
            registry.SetValueEx.assert_called_once_with(key, windows.RUN_NAME, 0, registry.REG_SZ, '"F:\\Screen.exe" --login')
            windows.set_login_startup(False)
            registry.DeleteValue.assert_called_once_with(key, windows.RUN_NAME)

    def test_native_notifications_pause_resume_and_respect_cancelled_shutdown(self):
        window = MagicMock()
        handler = windows.WindowsEvents(window)
        msg = wintypes.MSG()
        def dispatch(message, parameter):
            msg.message, msg.wParam = message, parameter
            return handler.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
        dispatch(0x218, 4)
        window.system_pause.assert_called_with("sleep")
        dispatch(0x218, 18)
        window.system_resume.assert_called_with("sleep")
        self.assertEqual(dispatch(0x11, 0), (True, 1))
        dispatch(0x16, 0)
        window.system_resume.assert_called_with("session")
        window.quit_app.assert_not_called()
        dispatch(0x16, 1)
        window.quit_app.assert_called_once()


if __name__ == "__main__":
    unittest.main()
