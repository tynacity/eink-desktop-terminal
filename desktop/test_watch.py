from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import sys
from unittest.mock import MagicMock, patch

import serial

import main


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds


class WatchTimingTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stop_file = folder / "stop"
        self.clock = Clock()
        self.transmissions = []
        self.args = SimpleNamespace(
            port="auto", interval=180, image=None, output=folder / "preview.png", max_updates=2,
            refresh="full",
            baudrate=main.BAUDRATE,
        )
        self.stack.enter_context(redirect_stdout(StringIO()))
        self.stack.enter_context(patch.object(main, "STOP_FILE", self.stop_file))
        self.stack.enter_context(patch.object(main, "WATCH_LOCK", folder / "watcher.lock"))
        self.stack.enter_context(patch.object(main.time, "monotonic", lambda: self.clock.now))
        self.stack.enter_context(patch.object(main.time, "sleep", self.clock.sleep))
        self.stack.enter_context(patch.object(main, "prepare_frame", return_value=b"snapshot"))
        self.stack.enter_context(patch.object(main, "save_preview"))
        self.ports = self.stack.enter_context(patch.object(main, "resolve_port", return_value="COM3"))
        self.sender = self.stack.enter_context(patch.object(main, "send_frame", side_effect=self.send))

    def send(self, port, payload, **kwargs):
        self.transmissions.append((self.clock.now, port))
        self.clock.now += 2

    def test_waits_180_seconds_after_completion(self):
        main.run_watch(self.args)
        self.assertEqual(self.transmissions, [(0, "COM3"), (182, "COM3")])

    def test_waits_for_initial_usb_connection(self):
        def ports(_):
            if self.clock.now < 10:
                raise serial.SerialException("disconnected")
            return "COM9"
        self.ports.side_effect = ports
        self.args.max_updates = 1
        main.run_watch(self.args)
        self.assertEqual(self.transmissions, [(10, "COM9")])

    def test_changed_com_port_does_not_bypass_refresh_interval(self):
        def ports(_):
            if 10 <= self.clock.now < 20:
                raise serial.SerialException("disconnected")
            return "COM3" if self.clock.now < 10 else "COM7"
        self.ports.side_effect = ports
        main.run_watch(self.args)
        self.assertEqual(self.transmissions, [(0, "COM3"), (182, "COM7")])

    def test_unknown_frame_result_waits_full_interval_before_retry(self):
        def send(port, _, **kwargs):
            self.transmissions.append((self.clock.now, port))
            self.clock.now += 3
            if len(self.transmissions) == 1:
                raise main.FrameUnconfirmedError("completion reply lost")
        self.sender.side_effect = send
        self.args.max_updates = 1
        main.run_watch(self.args)
        self.assertEqual(self.transmissions, [(0, "COM3"), (183, "COM3")])

    def test_failure_before_payload_can_retry_after_five_seconds(self):
        def send(port, _, **kwargs):
            self.transmissions.append((self.clock.now, port))
            if len(self.transmissions) == 1:
                raise serial.SerialException("port became unavailable")
        self.sender.side_effect = send
        self.args.max_updates = 1
        main.run_watch(self.args)
        self.assertEqual(self.transmissions, [(0, "COM3"), (5, "COM3")])

    def test_stop_during_wait_does_not_send_another_frame(self):
        def sleep(seconds):
            self.clock.sleep(seconds)
            if self.clock.now >= 6:
                self.stop_file.touch()
        with patch.object(main.time, "sleep", sleep):
            main.run_watch(self.args)
        self.assertEqual(self.transmissions, [(0, "COM3")])
        self.assertEqual(self.clock.now, 6)


class ConnectionTests(unittest.TestCase):
    def test_environment_requires_capability_and_two_valid_checksums(self):
        legacy = MagicMock()
        self.assertIsNone(main.read_environment(legacy))
        legacy.write.assert_not_called()
        for reply in (b"ENV -", b"ENV 6666", b"ENV 6666928000A2", b"ENV 6666938000A3"):
            with self.subTest(reply=reply):
                device = MagicMock(sht4x_capable=True)
                device.readline.return_value = reply
                self.assertIsNone(main.read_environment(device))

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(main, "WATCH_LOCK", Path(directory) / "watcher.lock"))

    def test_single_frame_refuses_to_interrupt_running_watcher(self):
        with TemporaryDirectory() as temporary:
            with patch.object(main, "WATCH_LOCK", Path(temporary) / "lock"), \
                 patch.object(sys, "argv", ["main.py"]), \
                 patch.object(main, "prepare_frame") as prepare, \
                 patch.object(main, "send_frame") as send, \
                 patch.object(main.argparse.ArgumentParser, "exit", side_effect=SystemExit(1)):
                with main.acquire_watch_lock(), self.assertRaises(SystemExit):
                    main.main()
                prepare.assert_not_called()
                send.assert_not_called()

    def test_auto_selects_only_ch340_and_refuses_ambiguity(self):
        other = SimpleNamespace(device="COM2", vid=0x1234, pid=0x5678)
        board = SimpleNamespace(device="COM9", vid=0x1A86, pid=0x7523)
        second = SimpleNamespace(device="COM10", vid=0x1A86, pid=0x7523)
        with patch.object(main.list_ports, "comports", return_value=[other, board]):
            self.assertEqual(main.resolve_port("auto"), "COM9")
        with patch.object(main.list_ports, "comports", return_value=[board, second]):
            with self.assertRaises(ValueError):
                main.resolve_port("auto")
        with patch.object(main.list_ports, "comports", return_value=[]):
            with self.assertRaises(serial.SerialException):
                main.resolve_port("auto")

    def test_failed_open_is_not_classified_as_a_sent_frame(self):
        device = MagicMock()
        device.open.side_effect = serial.SerialException("unplugged")
        with patch.object(main.serial, "Serial", return_value=device):
            with self.assertRaises(serial.SerialException):
                main.send_frame("COM3", b"\xff" * main.FRAME_BYTES)

    def test_missing_done_after_payload_is_unconfirmed(self):
        device = MagicMock()
        device.write.side_effect = len
        def response(_, expected, timeout, should_abort=None):
            if expected.startswith("DONE "):
                raise TimeoutError("ACK lost")
        with patch.object(main.serial, "Serial", return_value=device), \
             patch.object(main, "handshake"), \
             patch.object(main, "wait_for_line", side_effect=response), \
             redirect_stdout(StringIO()):
            with self.assertRaises(main.FrameUnconfirmedError):
                main.send_frame("COM3", b"\xff" * main.FRAME_BYTES)

    def test_minute_query_recovers_boot_noise_and_binds_the_previous_crc(self):
        import zlib
        frame = bytes(main.FRAME_BYTES)
        crc = f"{zlib.crc32(frame):08X}"
        device = MagicMock()
        device.write.side_effect = len
        device.readline.side_effect = [line.encode() + b"\n" for line in (
            "SENSOR EINK1 SHT4X", main.READY, "ERR HEADER", main.READY, main.MINUTE_CAPABILITIES,
            "SEND 42", f"DONE 42 {crc}")]
        with patch.object(main.serial, "Serial", return_value=device), patch.object(main.secrets, "randbits", return_value=42), redirect_stdout(StringIO()):
            main.send_frame("COM3", frame, "minute_partial", previous_crc=0x12345678)
        headers = [args[0] for args, _ in device.write.call_args_list if args[0].startswith(b"MPART ")]
        self.assertEqual(headers, [f"MPART 42 38880 {crc} 12345678\n".encode()])
        self.assertNotIn(b"ENV?\n", [args[0] for args, _ in device.write.call_args_list])

    def test_legacy_firmware_rejects_minute_mode_before_any_frame(self):
        device = MagicMock()
        device.readline.side_effect = [line.encode() + b"\n" for line in (
            main.READY, "ERR HEADER", main.READY, "ERR HEADER")]
        with patch.object(main.serial, "Serial", return_value=device), redirect_stdout(StringIO()), self.assertRaises(RuntimeError) as result:
            main.send_frame("COM3", bytes(main.FRAME_BYTES), "minute_full")
        self.assertEqual(result.exception.code, "EPD-011")
        self.assertFalse(any(args[0].startswith(b"MBASE ") for args, _ in device.write.call_args_list))

    def test_system_interrupt_stops_remaining_payload_and_reports_unknown(self):
        device = MagicMock()
        chunks = []
        interrupted = False
        def write(data):
            nonlocal interrupted
            if len(data) > 1000:
                chunks.append(data)
                interrupted = True
            return len(data)
        device.write.side_effect = write
        with patch.object(main.serial, "Serial", return_value=device), \
                patch.object(main, "handshake"), patch.object(main, "wait_for_line"), \
                redirect_stdout(StringIO()):
            with self.assertRaises(main.FrameUnconfirmedError):
                main.send_frame("COM3", b"\xff" * main.FRAME_BYTES, should_abort=lambda: interrupted)
        self.assertLess(sum(map(len, chunks)), main.FRAME_BYTES)
        device.close.assert_called_once()

    def test_single_instance_and_stop_request(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            with patch.object(main, "WATCH_LOCK", folder / "lock"), \
                 patch.object(main, "STOP_FILE", folder / "stop"), \
                 redirect_stdout(StringIO()):
                with main.acquire_watch_lock():
                    with self.assertRaises(BlockingIOError):
                        main.acquire_watch_lock()
                    main.request_stop()
                    self.assertTrue(main.STOP_FILE.exists())
                main.request_stop()
                self.assertFalse(main.STOP_FILE.exists())


if __name__ == "__main__":
    unittest.main()
