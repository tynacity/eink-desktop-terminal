from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import MagicMock, patch
import zlib

from PIL import Image

import main as backend
from app_runtime import FrameWorker, LoadSamples, RefreshState, Settings
from minute_refresh import MinuteQueue


class DesktopRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(TemporaryDirectory()))
        self.state = RefreshState(self.folder / "refresh-state.json")
        self.settings = Settings(content="image", image=str(self.folder / "image.png"))
        Image.new("1", (648, 480), 1).save(self.settings.image)
        self.stack.enter_context(patch("app_runtime.DRAFT_FILE", self.folder / "preview.png"))
        self.stack.enter_context(patch.object(backend, "OUTPUT", self.folder / "confirmed.png"))

    def worker(self, send=True):
        worker = FrameWorker(self.settings, self.state, send)
        results = []
        worker.result.connect(lambda *result: results.append(result))
        return worker, results

    def test_settings_roundtrip_and_interval_boundary(self):
        path = self.folder / "settings.json"
        self.settings.title = "我的桌面"
        self.settings.save(path)
        self.assertEqual(Settings.load(path), self.settings)
        self.settings.interval = 179
        with self.assertRaises(ValueError):
            self.settings.save(path)

    def test_sensor_full_frame_matches_serial_crc_and_local_preview(self):
        self.settings = Settings(dashboard_style="timetable", refresh="minute", show_metrics=False, dark_header=True)
        self.enterContext(patch("app_runtime.time.time", return_value=1800000060))
        self.enterContext(patch.object(backend, "collect_status", side_effect=lambda: {"cpu": 1}))
        self.enterContext(patch("app_runtime.load_timetable", return_value={"state": "free", "todos": []}))
        self.enterContext(patch.object(backend, "resolve_port", return_value="COM9"))
        self.enterContext(patch.object(backend, "WATCH_LOCK", self.folder / "watcher.lock"))
        device = MagicMock()
        self.enterContext(patch.object(backend, "serial_device", return_value=device))
        lines = [b"SENSOR EINK1 SHT4X", backend.READY.encode(), backend.MINUTE_CAPABILITIES.encode(),
                 b"ENV 6666938000A2"]
        device.write.side_effect = len

        def receive():
            if lines:
                return lines.pop(0)
            writes = [args[0] for args, _ in device.write.call_args_list]
            header = next(i for i, packet in enumerate(writes) if packet.startswith(b"MBASE "))
            token = writes[header].split()[1]
            frame = b"".join(writes[header+1:])
            if not frame:
                return b"SEND " + token
            return b"DONE " + token + b" " + f"{zlib.crc32(frame):08X}".encode()

        device.readline.side_effect = receive
        worker, results = self.worker()
        worker.minute_queue = MinuteQueue(time.time())
        worker.minute_slot = worker.minute_queue.slot
        worker.run()
        self.assertEqual(results[0][0], "confirmed", results)
        sample = self.state.last_environment
        self.assertEqual((sample["temperature_c"], sample["humidity_pct"]), (25.0, 57))
        self.assertEqual(self.state.last_crc32, f"{zlib.crc32(worker.payload):08X}")
        self.assertEqual(worker.minute_queue.frame, worker.payload)
        preview, _ = self.worker(send=False)
        preview.run()
        self.assertEqual([args[0] for args, _ in device.write.call_args_list].count(b"ENV?\n"), 1)
        def header(frame):
            return Image.frombytes("1", (648, 480), frame).crop((352, 16, 448, 72)).convert("L")
        self.assertEqual(header(worker.payload).getextrema(), (0, 255))
        self.assertEqual(header(worker.payload).tobytes(), header(preview.payload).tobytes())

    def test_footer_uses_valid_samples_in_the_current_refresh_interval(self):
        samples = LoadSamples()
        with patch.object(backend, "collect_status", side_effect=[{"cpu": 100, "gpu": 99}, {"cpu": 25, "gpu": None}]), \
             patch("app_runtime.time.monotonic", side_effect=[10, 195, 200]):
            samples.run()
            samples.run()
            frame = {"cpu": 75, "gpu": 2}
            samples.include_in(frame, 180)
        self.assertEqual((frame["cpu_avg"], frame["cpu_peak"]), (50, 75))
        self.assertNotIn("gpu_peak", frame)

    def test_preview_never_opens_serial_or_marks_confirmed(self):
        worker, results = self.worker(send=False)
        with patch.object(backend, "send_frame") as send, patch.object(backend, "resolve_port") as port:
            worker.run()
        send.assert_not_called()
        port.assert_not_called()
        self.assertEqual(results[0][0], "preview")
        self.assertTrue((self.folder / "preview.png").exists())
        self.assertFalse((self.folder / "confirmed.png").exists())
        self.assertEqual(self.state.remaining(), 0)

    def test_only_confirmed_full_consumes_the_samples_it_displayed(self):
        samples = LoadSamples()
        samples.minute_sampling = True
        with patch.object(backend, "collect_status", side_effect=[
                {"cpu": 60, "gpu": None}, {"cpu": 90, "gpu": 12}, {"cpu": 90, "gpu": 33}]):
            samples.run()
            samples.include_cycle({"cpu": None, "gpu": None})  # Partial or failed transfer.
            samples.run()
            status = {"cpu": None, "gpu": None}
            sent = samples.include_cycle(status)
            self.assertEqual((status["cpu_avg"], status["cpu_peak"], status["gpu_peak"]), (75, 90, 12))
            samples.run()  # Arrives while the panel is drawing the full frame.
            samples.finish_cycle(sent)
        following = {"cpu": 20, "gpu": None}
        samples.include_cycle(following)
        self.assertEqual((following["cpu_avg"], following["cpu_peak"], following["gpu_avg"]), (55, 90, 33))

    def test_confirmed_frame_is_saved_and_cooldown_survives_restart(self):
        def send(port, payload, mode, baud, on_payload_start, should_abort=None):
            self.assertEqual(port, "COM9")
            self.assertEqual(len(payload), 38880)
            on_payload_start()
            self.assertGreaterEqual(RefreshState(self.state.path).remaining(), 214)
            return 2.6
        worker, results = self.worker()
        with patch.object(backend, "resolve_port", return_value="COM9"), \
                patch.object(backend, "send_frame", side_effect=send):
            worker.run()
        self.assertEqual(results[0][0], "confirmed")
        self.assertTrue((self.folder / "confirmed.png").exists())
        restored = RefreshState(self.state.path)
        self.assertTrue(179 <= restored.remaining() <= 180)
        self.assertTrue(restored.last_confirmed)

    def test_unconfirmed_frame_waits_and_preserves_last_confirmed_preview(self):
        confirmed = self.folder / "confirmed.png"
        confirmed.write_bytes(b"previous confirmed image")
        def send(*args, on_payload_start, should_abort=None):
            on_payload_start()
            raise backend.FrameUnconfirmedError("ACK lost")
        worker, results = self.worker()
        with patch.object(backend, "resolve_port", return_value="COM9"), \
                patch.object(backend, "send_frame", side_effect=send):
            worker.run()
        self.assertEqual(results[0][0], "unconfirmed")
        self.assertGreaterEqual(self.state.remaining(), 179)
        self.assertEqual(confirmed.read_bytes(), b"previous confirmed image")
        self.assertEqual(self.state.last_confirmed, "")

    def test_unreadable_timetable_reports_database_error_without_sending(self):
        self.settings.content = "status"
        self.settings.dashboard_style = "timetable"
        (self.folder / "timetable.sqlite3").write_bytes(b"damaged database")
        with patch("app_runtime.database_path", return_value=self.folder / "timetable.sqlite3"), \
                patch.object(backend, "collect_status", return_value={}), \
                patch.object(backend, "resolve_port", return_value="COM9"), patch.object(backend, "send_frame") as send:
            worker, results = self.worker()
            worker.run()
            self.assertEqual((results[0][0], worker.issue_code), ("waiting", "STORE-004"))
            send.assert_not_called()
            self.assertEqual(self.state.remaining(), 0)

    def test_missing_usb_does_not_start_cooldown(self):
        worker, results = self.worker()
        with patch.object(backend, "resolve_port", side_effect=backend.serial.SerialException("missing")):
            worker.run()
        self.assertEqual(results[0][0], "waiting")
        self.assertEqual(self.state.remaining(), 0)

    def test_failed_cooldown_write_aborts_before_payload(self):
        def send(*args, on_payload_start, should_abort=None):
            on_payload_start()
            self.fail("Payload should not be written without persisting the cooldown")
        worker, results = self.worker()
        with patch.object(backend, "resolve_port", return_value="COM9"), \
                patch.object(backend, "send_frame", side_effect=send), \
                patch("app_runtime.write_json", side_effect=PermissionError("read only")):
            worker.run()
        self.assertEqual(results[0][0], "error")
        self.assertFalse((self.folder / "confirmed.png").exists())

    def test_corrupt_runtime_falls_back_to_conservative_wait(self):
        self.state.path.write_text("not JSON", encoding="utf-8")
        restored = RefreshState(self.state.path)
        self.assertGreaterEqual(restored.remaining(), 179)
        self.assertTrue(restored.warning)

    def test_system_interrupt_after_payload_never_marks_confirmed(self):
        worker, results = self.worker()
        def send(*args, on_payload_start, should_abort):
            on_payload_start()
            worker.interrupt_for_system()
            self.assertTrue(should_abort())
            return 2.5
        with patch.object(backend, "resolve_port", return_value="COM9"), \
                patch.object(backend, "send_frame", side_effect=send):
            worker.run()
        self.assertEqual(results[0][0], "unconfirmed")
        self.assertEqual(self.state.last_confirmed, "")
        self.assertGreaterEqual(self.state.remaining(), 179)
        self.assertFalse((self.folder / "confirmed.png").exists())


if __name__ == "__main__":
    unittest.main()
