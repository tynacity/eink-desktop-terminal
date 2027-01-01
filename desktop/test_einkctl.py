from collections import deque
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
import zlib

from PIL import Image
from PySide6.QtWidgets import QApplication

import einkctl
import main as backend
from app_runtime import RefreshState, Settings

# Mixed test runs may construct widgets after the CLI first asks for a Qt instance.
qt_app = QApplication.instance() or QApplication(["test_einkctl", "-platform", "offscreen"])


class PeripheralConfigTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local" / "peripherals.json"
        self.enterContext(patch.object(einkctl.battery, "PROFILE_FILE", self.path))
        self.scan = self.enterContext(patch.object(einkctl.battery.hid, "enumerate"))
        self.device = dict(vendor_id=0xabcd, product_id=1, interface_number=2, usage_page=0xff01, usage=1,
                           product_string="Demo Mouse", path=b"private path", serial_number="private serial")

    def invoke(self, *args, expected=0):
        out = StringIO()
        with redirect_stdout(out):
            code = einkctl.main(["peripherals", *args])
        self.assertEqual(code, expected, out.getvalue())
        return json.loads(out.getvalue())

    def test_only_explicit_selection_persists_and_never_saves_device_paths(self):
        self.scan.return_value = [self.device]
        result = self.invoke("list")
        self.assertEqual(result["candidates"], [{"kind": "mouse", "usb_id": "abcd:0001", "product": "Demo Mouse"}])
        self.assertFalse(self.path.exists())
        result = self.invoke("enable", "mouse", "ABCD:0001")
        self.assertEqual(result["enabled"], ["mouse"])
        self.assertNotIn("Demo Mouse", str(result))
        self.assertEqual(einkctl.battery.load_profiles(), {"mouse": {"usb_id": "abcd:0001", "product": "Demo Mouse"}})
        self.scan.return_value = [dict(self.device, interface_number=3, usage_page=0xff02, usage=2,
                                       product_id=2, product_string="Demo Audio")]
        self.assertEqual(self.invoke("enable", "headset", "abcd:0002")["enabled"], ["headset", "mouse"])
        self.scan.reset_mock()
        self.assertEqual(self.invoke("disable", "mouse")["enabled"], ["headset"])
        self.assertEqual(self.invoke("disable", "headset")["enabled"], [])
        self.assertEqual(einkctl.battery.load_profiles(), {})
        self.scan.assert_not_called()

    def test_reject_wildcards_and_ambiguous_receivers_without_overwriting(self):
        for invalid in ("*", "0000:0001", "ABCD:0000", "abcd:*"):
            self.invoke("enable", "mouse", invalid, expected=2)
        self.scan.assert_not_called()
        self.scan.return_value = [self.device]
        self.invoke("enable", "mouse", "abcd:0001")
        previous = self.path.read_bytes()
        for found in ([], [self.device, self.device], [dict(self.device, product_string="")]):
            self.scan.return_value = found
            self.invoke("enable", "mouse", "abcd:0001", expected=2)
            self.assertEqual(self.path.read_bytes(), previous)

    def test_configuration_errors_do_not_disclose_paths_or_content(self):
        for failure, code, expected in [(PermissionError("PRIVATE_PATH"), "STORE-005", 4),
                                        (ValueError("PRIVATE_PRODUCT"), "INPUT-001", 2)]:
            with patch.object(einkctl.battery, "load_profiles", side_effect=failure):
                result = self.invoke("list", expected=expected)
                self.assertEqual(result["code"], code)
                self.assertNotIn("PRIVATE_", str(result))


class PushTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(TemporaryDirectory()))
        self.state_path = folder / "state.json"
        self.confirmed = folder / "confirmed.png"
        self.path = folder / "输入 图.png"
        Image.new("RGB", (20, 20), "black").save(self.path)
        for target, value in (
            ("einkctl.DATA_DIR", folder), ("main.WATCH_LOCK", folder / "watcher.lock"),
            ("app_runtime.DRAFT_FILE", folder / "preview.png"), ("main.OUTPUT", self.confirmed),
        ):
            stack.enter_context(patch(target, value))
        stack.enter_context(patch.object(einkctl, "RefreshState", lambda: RefreshState(self.state_path)))
        stack.enter_context(patch.object(Settings, "load", return_value=Settings()))
        stack.enter_context(patch.object(backend, "resolve_port", return_value="COM9"))
        self.device = MagicMock()
        self.serial = stack.enter_context(patch.object(backend.serial, "Serial", return_value=self.device))

    def receiver(self, ack):
        replies = deque()
        received = bytearray()
        frame_id = None

        def write(data):
            nonlocal frame_id
            if data == b"\nHELLO\n":
                replies.append(backend.READY)
            elif data == b"CAPS\n":
                replies.append(backend.CAPABILITIES)
            elif frame_id is None:
                command, frame_id, length, _ = data.decode().split()
                self.assertEqual((command, length), ("FAST", "38880"))
                replies.append(f"SEND {frame_id}")
            else:
                received.extend(data)
                if len(received) == 38880:
                    replies.append(f"RECEIVED {frame_id}")
                    crc = zlib.crc32(received)
                    if ack == "wrong_crc":
                        crc ^= 1
                    if ack == "wrong_id":
                        frame_id = str(int(frame_id) ^ 1)
                    if ack != "missing":
                        replies.append(f"DONE {frame_id} {crc:08X}")
            return len(data)

        def read():
            if not replies:
                raise backend.serial.SerialException("Device disconnected")
            return replies.popleft().encode() + b"\n"

        self.device.write.side_effect = write
        self.device.readline.side_effect = read
        return received

    def invoke(self, *args):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = einkctl.main(list(args))
        return code, json.loads(out.getvalue())

    def push(self, path=None):
        return self.invoke("push", str(path or self.path))

    def test_safe_removal_blocks_standalone_and_cancels_old_wait_after_resume(self):
        gate = backend.removal_file()
        gate.write_text('{"blocked":true,"generation":"a"}', encoding="utf8")
        self.assertEqual(self.invoke("status")[1]["status"], "eject_unconfirmed")
        self.assertEqual(self.invoke("push", str(self.path), "--wait", "120")[1]["code"], "CTL-010")
        self.serial.assert_not_called()
        gate.write_text('{"blocked":false,"generation":"a"}', encoding="utf8")
        with patch.object(einkctl.time, "sleep", side_effect=lambda _: gate.write_text(
            '{"blocked":false,"generation":"b"}', encoding="utf8"
        )), patch.object(einkctl, "push_frame", return_value={"status": "cooldown", "retry_after_s": 1}) as push:
            self.assertEqual(self.invoke("push", str(self.path), "--wait", "120")[1]["code"], "CTL-010")
            push.assert_called_once()

    def test_sleep_requires_device_reply_and_successful_close(self):
        self.device.readline.side_effect = [s.encode() for s in (backend.READY, backend.CAPABILITIES, "SLEEPING")]
        backend.sleep_display("COM9", backend.BAUDRATE)
        self.assertEqual([c.args[0] for c in self.device.write.call_args_list], [b"\nHELLO\n", b"CAPS\n", b"SLEEP\n"])
        self.device.close.assert_called_once()
        self.device.readline.side_effect = [s.encode() for s in (backend.READY, backend.CAPABILITIES, "SLEEPING")]
        self.device.close.side_effect = OSError("port still open")
        with self.assertRaises(OSError):
            backend.sleep_display("COM9", backend.BAUDRATE)

    def test_status_observes_port_and_transport_without_creating_state(self):
        code, result = self.invoke("status")
        self.assertEqual((code, result["status"], result["controller"], result["port"]),
                         (0, "ready", "standalone", "COM9"))
        self.assertIsNone(result["last_crc32"])
        self.assertFalse(backend.WATCH_LOCK.exists())
        self.assertFalse(self.state_path.exists())
        with backend.acquire_watch_lock():
            self.assertEqual(self.invoke("status")[1]["status"], "busy")
        self.assertEqual(self.invoke("status")[1]["status"], "ready")
        with patch.object(backend, "resolve_port", side_effect=backend.serial.SerialException("unplugged")):
            self.assertEqual(self.invoke("status")[1]["status"], "offline")
        with patch.object(backend, "resolve_port", side_effect=ValueError("multiple ports")):
            self.assertEqual(self.invoke("status")[1]["status"], "port_required")
        self.serial.assert_not_called()

    def test_firmware_rejections_expose_the_wire_cause_and_delivery_boundary(self):
        for line, expected in (("ERR HEADER", "EPD-004"), ("ERR LENGTH 7", "EPD-005"),
                               ("ERR BASE 7", "EPD-008"), ("ERR CRC 7", "EPD-006"),
                               ("ERR TIMEOUT 7", "EPD-007"), ("[ERROR] BUSY stayed low", "EPD-009"),
                               ("ERR NEW", "EPD-010")):
            with self.subTest(line=line), patch.object(backend.secrets, "randbits", return_value=7):
                RefreshState(self.state_path).hold(0)
                after_send = expected in ("EPD-006", "EPD-007", "EPD-009")
                lines = [backend.READY, backend.CAPABILITIES]
                if after_send:
                    lines.append("SEND 7")
                self.device.write.side_effect = len
                self.device.readline.side_effect = [(s + "\n").encode() for s in [*lines, line]]
                exit_code, result = self.push()
                self.assertEqual((exit_code, result["status"], result["code"]),
                                 (5 if after_send else 4, "unconfirmed" if after_send else "not_sent", expected))
                self.assertEqual(RefreshState(self.state_path).remaining() > 0, after_send)

    def test_status_preserves_legacy_and_corrupt_records(self):
        legacy = '{"until": 0, "last_confirmed": "2026-11-26 19:05:59"}'
        self.state_path.write_text(legacy)
        code, result = self.invoke("status")
        self.assertEqual((code, result["last_confirmed"], result["last_crc32"]),
                         (0, "2026-11-26 19:05:59", None))
        self.assertEqual(self.state_path.read_text(), legacy)
        self.state_path.write_text("broken")
        self.assertEqual(self.invoke("status")[0], 4)
        self.assertEqual(self.state_path.read_text(), "broken")
        self.serial.assert_not_called()

    def test_denied_pipe_access_is_reported_without_waiting_or_sending(self):
        owner = einkctl.QLockFile(str(self.path.parent / "control-panel.lock"))
        self.assertTrue(owner.tryLock(0))
        self.addCleanup(owner.unlock)
        denied = einkctl.QLocalSocket.LocalSocketError.SocketAccessError
        with patch.object(einkctl.QLocalSocket, "error", return_value=denied), patch("einkctl.time.sleep") as wait:
            code, result = self.invoke("status")
            self.assertEqual(result["code"], "CTL-003")
            self.assertEqual((code, result["status"], result["reason"]), (4, "unknown", "ipc_access_denied"))
            code, result = self.invoke("push", str(self.path), "--wait", "185")
            self.assertEqual((code, result["status"], result["reason"]), (4, "not_sent", "ipc_access_denied"))
        wait.assert_not_called()
        self.serial.assert_not_called()

    def test_matching_done_confirms_actual_converted_frame(self):
        received = self.receiver("ok")
        code, result = self.push()
        self.assertEqual((code, result["status"]), (0, "confirmed"))
        self.assertEqual(result["crc32"], f"{zlib.crc32(received):08X}")
        state_bytes = self.state_path.read_bytes()
        code, status = self.invoke("status")
        self.assertEqual((code, status["status"], status["last_crc32"]), (0, "cooldown", result["crc32"]))
        self.assertGreater(status["retry_after_s"], 0)
        self.assertEqual(self.state_path.read_bytes(), state_bytes)
        with Image.open(self.confirmed) as im:
            self.assertEqual(im.tobytes(), received)
            self.assertEqual((im.getpixel((0, 0)), im.getpixel((324, 240))), (255, 0))
        code, result = self.push()
        self.assertEqual((code, result["status"]), (3, "cooldown"))
        self.assertGreater(result["retry_after_s"], 0)
        self.serial.assert_called_once()

    def test_adjusted_preview_and_confirmed_history_work_without_panel(self):
        target = self.path.with_name("output.png")
        arguments = ["--conversion", "threshold", "--invert", "--rotation", "90"]
        code, preview = self.invoke("preview", "--image", str(self.path), "--output", str(target), *arguments)
        self.assertEqual(code, 0)
        self.assertFalse(self.state_path.exists())
        self.serial.assert_not_called()
        self.receiver("ok")
        code, sent = self.invoke("push", str(self.path), *arguments)
        self.assertEqual((code, sent["crc32"]), (0, preview["crc32"]))
        code, history = self.invoke("history")
        self.assertEqual((code, len(history["images"])), (0, 1))
        with Image.open(history["images"][0]["path"]) as im, Image.open(target) as exported:
            self.assertEqual(im.tobytes(), exported.tobytes())
        self.assertEqual(self.invoke("preview", "--confirmed", "--output", str(target))[1]["crc32"], sent["crc32"])
        Image.new("1", (648, 480), 0).save(self.confirmed)
        self.assertEqual(self.invoke("preview", "--confirmed", "--output", str(target))[0], 4)
        self.serial.assert_called_once()

    def test_received_or_unrelated_done_never_confirms(self):
        for ack in ("missing", "wrong_id", "wrong_crc"):
            with self.subTest(ack=ack):
                RefreshState(self.state_path).hold(0, confirmed=True, crc32="12345678")
                self.receiver(ack)
                code, result = self.push()
                self.assertEqual((code, result["status"]), (5, "unconfirmed"))
                self.assertEqual(result["code"], "FRAME-003" if ack == "wrong_crc" else "FRAME-001")
                self.assertFalse(self.confirmed.exists())
                self.assertGreater(RefreshState(self.state_path).remaining(), 0)
                self.assertEqual(self.invoke("status")[1]["last_crc32"], "12345678")

    def test_wait_freezes_image_and_retries_only_within_budget(self):
        clock = [0.0]
        frames = []

        def sleep(delay):
            clock[0] += delay

        def attempt(payload):
            frames.append(payload)
            if len(frames) == 1:
                Image.new("RGB", (20, 20), "white").save(self.path)
                return {"status": "busy"}
            return {"status": "cooldown", "retry_after_s": 10}

        with patch.object(einkctl, "push_frame", side_effect=attempt), \
                patch("einkctl.time.monotonic", side_effect=lambda: clock[0]), \
                patch("einkctl.time.sleep", side_effect=sleep):
            code, result = self.invoke("push", str(self.path), "--wait", "2")
        self.assertEqual((code, result["status"], clock[0]), (3, "cooldown", 1))
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0], frames[1])
        self.serial.assert_not_called()

    def test_wait_allows_full_cooldown_and_never_retries_unknown_delivery(self):
        responses = [{"status": "cooldown", "retry_after_s": 180}, {"status": "unconfirmed"}]
        with patch.object(einkctl, "push_frame", side_effect=responses) as send, \
                patch("einkctl.time.monotonic", side_effect=[0, 0.01]), patch("einkctl.time.sleep") as sleep:
            code, result = self.invoke("push", str(self.path), "--wait", "180")
        self.assertEqual((code, result["status"], send.call_count), (5, "unconfirmed", 2))
        sleep.assert_called_once()

    def test_invalid_path_and_occupied_transport_do_not_open_port(self):
        code, result = self.push(self.path.with_suffix(".absent"))
        self.assertEqual((code, result["status"]), (2, "invalid_image"))
        with backend.acquire_watch_lock():
            code, result = self.push()
        self.assertEqual((code, result["status"]), (3, "busy"))
        self.serial.assert_not_called()

    def test_missing_device_is_not_sent(self):
        with patch.object(backend, "resolve_port", side_effect=backend.serial.SerialException("USB unplugged")):
            code, result = self.push()
        self.assertEqual((code, result["status"]), (4, "not_sent"))
        self.assertEqual(RefreshState(self.state_path).remaining(), 0)
        self.serial.assert_not_called()

    def test_corrupt_cooldown_is_repaired_for_the_next_invocation(self):
        self.state_path.write_text("broken")
        code, result = self.push()
        self.assertEqual((code, result["status"]), (3, "cooldown"))
        self.assertEqual(RefreshState(self.state_path).warning, "")
        self.assertGreater(RefreshState(self.state_path).remaining(), 0)
        self.serial.assert_not_called()

    def test_local_save_failure_after_done_still_reports_device_confirmation(self):
        self.receiver("ok")
        self.device.close.side_effect = OSError("port disappeared after DONE")
        save = backend.save_preview

        def save_except_confirmed(payload, path):
            if path == self.confirmed:
                raise PermissionError("read only")
            save(payload, path)

        with patch.object(backend, "save_preview", side_effect=save_except_confirmed):
            code, result = self.push()
        self.assertEqual((code, result["status"]), (0, "confirmed"))
        self.assertIn("read only", result["message"])
        self.assertEqual(result["warning"]["code"], "STORE-007")
        self.assertNotIn("code", result)
        self.assertGreater(RefreshState(self.state_path).remaining(), 0)


if __name__ == "__main__":
    unittest.main()
