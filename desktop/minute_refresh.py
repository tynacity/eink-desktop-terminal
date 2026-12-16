"""Minute slots and confirmed display state for the 648 × 480 timetable home."""

ROW_BYTES = 648 // 8
FOOTER = 421 * ROW_BYTES
# Exclusive bounds on byte boundaries. Only the battery rings can change in the footer during a partial.
BATTERY_AREA = (544, 432, 624, 464)
ENVIRONMENT_AREA = (352, 16, 448, 72)
MAX_CHANGED_PIXELS = 648 * 480 * 4 // 100


class MinuteQueue:
    def __init__(self, wall_time):
        self.slot = int(wall_time // 60)
        self.frame = None
        self.layout = None
        self.partials = 0
        self.full_at = None
        self.last_ack = None
        self.last_mode = None

    def due(self, wall_time):
        slot = int(wall_time // 60)
        previous = self.slot
        self.slot = slot
        return slot > previous and wall_time % 60 < 5

    def plan(self, candidate, layout, now, interval):
        if self.frame is None:
            return "minute_full", candidate
        if self.partials < 5 and layout == self.layout:
            frozen = bytearray(candidate[:FOOTER] + self.frame[FOOTER:])
            # Battery rings follow the minute. The header sensor follows the full frame.
            for (left, top, right, bottom), source in ((BATTERY_AREA, candidate), (ENVIRONMENT_AREA, self.frame)):
                for row in range(top, bottom):
                    start, end = row * ROW_BYTES + left // 8, row * ROW_BYTES + right // 8
                    frozen[start:end] = source[start:end]
            frozen = bytes(frozen)
            if frozen == self.frame:
                return "unchanged", None
            changed = int.from_bytes(frozen, "big") ^ int.from_bytes(self.frame, "big")
            if changed.bit_count() <= MAX_CHANGED_PIXELS:
                return "minute_partial", frozen
        if now - self.full_at < interval:
            return "wait_full", None
        return "minute_full", candidate

    def confirm(self, mode, frame, layout, now):
        self.frame = frame
        self.layout = layout
        self.last_mode = mode
        self.last_ack = now
        if mode == "minute_full":
            self.full_at = now
            self.partials = 0
        else:
            self.partials += 1
