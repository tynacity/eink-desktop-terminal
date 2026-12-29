from datetime import datetime
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

import main as backend
import timetable_home
from app_runtime import Settings


class DashboardTests(unittest.TestCase):
    def test_ended_term_caption_shows_only_the_vacation_countdown(self):
        for days, label in [(12, "还有 12 天放假"), (1, "还有 1 天放假"), (0, "今天放假"), (None, "")]:
            with self.subTest(days=days):
                record = {"state": "ended", "end_date": "2026-11-29"}
                if days is not None:
                    record["days_until_vacation"] = days
                page = backend.render_dashboard({}, datetime(2026, 11, 30), style="timetable", timetable=record)
                caption = page.crop((24, 186, 274, 218))
                expected = Image.new("1", caption.size, 1)
                timetable_home.text(expected, 0, 16, label, 23, timetable_home.REGULAR)
                self.assertEqual(caption.tobytes(), expected.tobytes())

    def test_pre_term_header_does_not_claim_the_upcoming_week_is_current(self):
        record = dict(state="unrecorded", week=15, week_start="2026-11-30",
                      week_end="2026-12-06", today_count=0, lessons=[])
        when = datetime(2026, 11, 28, 8)
        def caption():
            image = backend.render_dashboard({}, when, style="timetable", timetable=record, show_metrics=False)
            return image.crop((262, 44, 435, 71)).convert("L").getextrema()
        self.assertEqual(caption(), (255, 255))
        record.update(state="free", today_count=2)
        self.assertEqual(caption(), (0, 255))

    def test_home_updates_current_room_and_lists_the_next_course_once(self):
        lesson = dict(id="2026-12-01/a", date="2026-12-01", course="课程", room="A201",
                      start="09:00", end="12:00", cancelled=False, changed=False)
        next_lesson = {**lesson, "id": "b", "start": "14:00", "end": "16:00", "room": "C301"}
        record = dict(state="in_class", current=lesson, next=next_lesson, today_count=2,
                      week=15, week_start="2026-11-30", week_end="2026-12-06", lessons=[lesson, next_lesson])
        def render():
            return backend.render_dashboard({"cpu": 10, "gpu": None, "ram": 53}, datetime(2026, 12, 1, 10),
                                            style="timetable", timetable=record, codex_state="confirm")
        initial = render()
        lesson["room"] = "B203"
        updated = render()
        self.assertEqual((updated.mode, updated.size, len(backend.encode_image(updated))),
                         ("1", (648, 480), 38880))
        location = (140, 185, 624, 218)
        self.assertNotEqual(initial.crop(location).tobytes(), updated.crop(location).tobytes())
        self.assertEqual(initial.crop((24, 272, 624, 418)).tobytes(), updated.crop((24, 272, 624, 418)).tobytes())
        self.assertEqual(updated.crop((24, 313, 624, 418)).convert("L").getextrema(), (255, 255))
        next_lesson["room"] = "C302"
        room = (500, 270, 624, 305)
        self.assertNotEqual(render().crop(room).tobytes(), updated.crop(room).tobytes())
        self.assertEqual(initial.crop((0, 0, 648, 77)).tobytes(), updated.crop((0, 0, 648, 77)).tobytes())

    def test_todo_column_collapses_and_only_hidden_unfinished_items_count(self):
        todos = [{"text": str(i), "done": i >= 5} for i in range(6)]
        def render(items):
            return backend.render_dashboard({}, datetime(2026, 12, 5, 10), style="timetable",
                        timetable={"state": "free", "today_count": 0}, todos=items)
        full = render(todos)
        wide = render([])
        self.assertEqual((full.getpixel((363, 340)), wide.getpixel((363, 340))), (0, 1))
        counter = (411, 393, 462, 416)
        todos[4]["done"] = True
        self.assertNotEqual(full.crop(counter).tobytes(), render(todos).crop(counter).tobytes())
        todos[3]["done"] = True
        self.assertEqual(render(todos).crop(counter).convert("L").getextrema(), (255, 255))
        for todo in todos:
            todo["done"] = True
        self.assertEqual(render(todos).tobytes(), wide.tobytes())

    def test_home_displays_the_unified_pending_count_with_each_layout(self):
        at = datetime(2026, 12, 6, 19, 16)
        event = dict(id=1, kind="deadline", title="还书", start="2026-12-07T18:00", place="", done=False)
        record = dict(state="free", today_count=0, agenda_events=[event], todo_counts={"pending": 1, "total": 1})

        def labels(todos):
            with patch.object(timetable_home, "text", wraps=timetable_home.text) as draw:
                backend.render_dashboard({}, at, style="timetable", timetable=record, todos=todos)
            return [call.args[3] for call in draw.call_args_list]

        wide = labels([])
        self.assertIn("待办  1", wide)
        self.assertEqual(wide.count("还书"), 1)
        todos = [{"text": "带卡", "done": False}, {"text": "整理书架", "done": True}]
        record["todo_counts"] = {"pending": 2, "total": 3}
        split = labels(todos)
        self.assertIn("2", split)
        self.assertIn("已完成 1/3", split)
        self.assertIn("带卡", split)
        self.assertEqual(split.count("还书"), 1)
        todos[0]["done"] = True
        record["todo_counts"]["pending"] = 1
        self.assertEqual(labels(todos), wide)
        record.update(agenda_events=[], todo_counts={"pending": 0, "total": 3})
        self.assertIn("待办  0", labels(todos))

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
        settings.validate()
        settings.todos.append({"text": "   ", "done": True})
        with self.assertRaises(ValueError):
            settings.validate()


if __name__ == "__main__":
    unittest.main()
