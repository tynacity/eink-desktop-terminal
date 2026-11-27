"""Draw the project's original monochrome status glyphs on a 28-pixel grid."""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]


def draw_terminal(state):
    image = Image.new("1", (28, 28), 1)
    pen = ImageDraw.Draw(image)
    # The little desk terminal sits lower when asleep.
    top = 10 if state == "idle" else 7
    pen.rounded_rectangle((2, top, 24, 23), radius=3, fill=0)
    pen.rounded_rectangle((4, top + 2, 22, 20), radius=2, fill=1)
    pen.rectangle((6, 24, 9, 25), fill=0)
    pen.rectangle((18, 24, 21, 25), fill=0)
    if state == "idle":
        pen.line([(6, 15), (8, 17), (11, 15)], fill=0, width=2)
        pen.line([(14, 15), (16, 17), (19, 15)], fill=0, width=2)
        pen.line([(17, 2), (22, 2), (17, 7), (22, 7)], fill=0, width=2)
    elif state == "working":
        pen.line([(7, 11), (11, 14), (7, 17)], fill=0, width=2)
        pen.rectangle((13, 16, 18, 17), fill=0)
        pen.line((5, 2, 8, 5), fill=0, width=2)
        pen.line((11, 1, 12, 4), fill=0, width=2)
    elif state == "confirm":
        pen.rectangle((6, 13, 7, 15), fill=0)
        pen.rectangle((11, 13, 12, 15), fill=0)
        pen.rounded_rectangle((14, 0, 27, 15), radius=3, fill=0)
        pen.polygon([(16, 14), (16, 18), (21, 14)], fill=0)
        pen.line([(17, 5), (19, 3), (22, 3), (24, 5), (24, 6),
                  (21, 8), (20, 10)], fill=1, width=2)
        pen.rectangle((20, 12, 21, 13), fill=1)
    else:
        raise ValueError(state)
    return image.resize((56, 56), Image.Resampling.NEAREST)


if __name__ == "__main__":
    for state in ("idle", "working", "confirm"):
        icon = draw_terminal(state)
        icon.save(ROOT / "desktop" / "avatars" / f"{state}.png")
    # Standalone app icons use the same artwork as the monochrome screen.
    calendar = Image.new("1", (28, 28), 1)
    pen = ImageDraw.Draw(calendar)
    pen.rounded_rectangle((2, 4, 25, 25), radius=3, fill=0)
    pen.rectangle((4, 10, 23, 22), fill=1)
    for x in (8, 17):
        pen.rectangle((x, 2, x + 2, 6), fill=0)
    for x, y in ((7, 13), (12, 13), (17, 13), (7, 18), (12, 18)):
        pen.rectangle((x, y, x + 2, y + 1), fill=0)
    for path, artwork in (("desktop/app.ico", draw_terminal("working")), ("agenda/agenda.ico", calendar)):
        artwork.convert("RGB").resize((64, 64), Image.Resampling.NEAREST).save(
            ROOT / path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])
