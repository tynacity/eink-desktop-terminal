import unittest

from minute_refresh import MinuteQueue


WHITE = bytes([255]) * 38880


class MinuteRefreshTests(unittest.TestCase):
    def test_only_the_current_minute_is_due_once(self):
        queue = MinuteQueue(101)
        self.assertFalse(queue.due(119.9))
        self.assertTrue(queue.due(120.3))
        self.assertFalse(queue.due(121))
        self.assertFalse(queue.due(249))  # Missed the start of a minute while asleep.
        self.assertTrue(queue.due(300.4))
        self.assertFalse(queue.due(240.3))  # Clock adjusted backwards.

    def test_five_confirmed_partials_keep_the_exact_footer_then_full(self):
        queue = MinuteQueue(0)
        self.assertEqual(queue.plan(WHITE, "home", 0, 180), ("minute_full", WHITE))
        queue.confirm("minute_full", WHITE, "home", 6)
        for minute in range(1, 6):
            render = bytes([minute]) + WHITE[1:-1] + b"\x00"
            mode, payload = queue.plan(render, "home", minute * 60, 180)
            self.assertEqual((mode, payload), ("minute_partial", render[:-1] + b"\xff"))
            self.assertEqual(queue.partials, minute - 1)
            queue.confirm(mode, payload, "home", minute * 60 + 2)
        self.assertEqual(queue.plan(render, "home", 360, 180), ("minute_full", render))
        queue.confirm("minute_full", render, "home", 366)
        self.assertEqual(queue.partials, 0)

    def test_recompute_large_changes_and_skip_identical_content(self):
        queue = MinuteQueue(0)
        queue.confirm("minute_full", WHITE, "home", 6)
        heavy = bytes(20000) + WHITE[20000:]
        self.assertEqual(queue.plan(heavy, "home", 60, 180)[0], "wait_full")
        self.assertEqual(queue.plan(WHITE, "new layout", 120, 180)[0], "wait_full")
        self.assertEqual(queue.plan(WHITE[:-1] + b"\x00", "home", 125, 180)[0], "unchanged")
        self.assertEqual(queue.plan(heavy, "home", 240, 180), ("minute_full", heavy))
