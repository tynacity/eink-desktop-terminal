from datetime import datetime
import unittest

from PIL import Image, ImageDraw, ImageFont

import main as backend
from app_runtime import Settings


class DashboardTests(unittest.TestCase):
    def test_pre_term_week_header_does_not_repeat_the_start_date(self):
        record = dict(state="unrecorded", week=15, week_start="2026-11-30",
                      week_end="2026-12-06", today_count=0, lessons=[])
        when = datetime(2026, 11, 28, 8)
        def caption():
            image = backend.render_dashboard({}, when, style="timetable", timetable=record, show_metrics=False)
            return image.crop((400, 163, 625, 197)).convert("L").getextrema()
        self.assertEqual(caption(), (255, 255))
        record.update(state="free", today_count=2)
        self.assertEqual(caption(), (0, 255))

    def test_timetable_updates_course_room_in_featured_and_week_rows(self):
        lesson = dict(id="2026-12-01/a", date="2026-12-01", course="课程", room="A201",
                      start="09:00", end="12:00", cancelled=False, changed=False)
        record = dict(state="break", resume_at="10:10", current=lesson, next=None, today_count=1,
                      week=15, week_start="2026-11-30", week_end="2026-12-06", lessons=[lesson])
        def render():
            return backend.render_dashboard({"cpu": 10, "gpu": None, "ram": 53}, datetime(2026, 12, 1, 10),
                                            style="timetable", timetable=record, codex_state="confirm")
        initial = render()
        lesson["room"] = "B203"
        updated = render()
        self.assertEqual((updated.mode, updated.size, len(backend.encode_image(updated))),
                         ("1", (648, 480), 38880))
        for rectangle in ((490, 110, 625, 157), (495, 200, 625, 238)):
            self.assertNotEqual(initial.crop(rectangle).tobytes(), updated.crop(rectangle).tobytes())
        self.assertEqual(initial.crop((0, 0, 648, 77)).tobytes(), updated.crop((0, 0, 648, 77)).tobytes())

    def test_long_text_fits_available_width(self):
        draw = ImageDraw.Draw(Image.new("1", (648, 480), 1))
        font = ImageFont.truetype(str(backend.FONT), 28)
        text = "待办内容很长 Mixed text 12345 " * 5
        result = backend.fit_text(draw, text, font, 558)
        self.assertTrue(result.endswith("…"))
        self.assertLessEqual(draw.textlength(result, font=font), 558)
        self.assertEqual(backend.fit_text(draw, "今日待办", font, 558), "今日待办")

    def test_information_templates_and_art_options_produce_valid_frames(self):
        status = {"cpu": 15, "gpu": None, "ram": 45}
        todos = [{"text": "阅读文档与整理实验结果" * 5, "done": i % 2 == 0} for i in range(6)]
        frames = []
        for style in ("minimal", "cards"):
            image = backend.render_dashboard(status, datetime(2026, 11, 26, 18, 30),
                                             style=style, font_size=28, dark_header=True, todos=todos)
            frames.append(backend.encode_image(image))
            self.assertEqual(len(frames[-1]), 38880)
            self.assertEqual(image.getpixel((20, 20)), 0)
            self.assertEqual(image.getpixel((0, 479)), 1)
        self.assertNotEqual(*frames)

    def test_todo_and_style_settings_reject_invalid_content(self):
        settings = Settings(dashboard_style="cards", todos=[{"text": "检查图片", "done": True}])
        settings.validate()
        settings.todos *= 7
        with self.assertRaises(ValueError):
            settings.validate()


if __name__ == "__main__":
    unittest.main()
