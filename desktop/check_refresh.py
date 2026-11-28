"""Run one short vendor-style refresh comparison, leaving the last image for inspection."""

import argparse
from pathlib import Path
import time

from PIL import Image, ImageDraw, ImageFont
import serial

import main
from check_device import expect


def render_test(sequence, count, mode):
    image = Image.new("1", (main.WIDTH, main.HEIGHT), 1)
    draw = ImageDraw.Draw(image)
    normal = ImageFont.truetype(str(main.FONT), 22)
    small = ImageFont.truetype(str(main.FONT), 19)
    title = ImageFont.truetype(str(main.BOLD_FONT), 34)
    large = ImageFont.truetype(str(main.BOLD_FONT), 72)
    label = "快刷" if mode == "fast" else "全屏局刷"
    draw.text((24, 18), "刷新模式验证", font=title, fill=0)
    stage = "全刷底图 00" if sequence == 0 else f"{label}  {sequence:02d} / {count:02d}"
    draw.text((26, 74), stage, font=normal, fill=0)
    draw.line((24, 116, 624, 116), fill=0, width=2)
    draw.text((26, 141), f"{sequence:02d}", font=large, fill=0)
    draw.text((26, 240), f"测试时钟  12:34:{sequence:02d}", font=normal, fill=0)
    for index, x in enumerate((452, 538)):
        draw.rectangle((x, 159, x + 60, 219), outline=0, width=2,
                       fill=0 if index == sequence % 2 else 1)
    draw.text((442, 240), "黑白交替", font=normal, fill=0)
    draw.line((24, 292, 624, 292), fill=0, width=1)
    draw.text((26, 312), "中文边缘：桌面墨水屏终端", font=normal, fill=0)
    draw.text((26, 354), "观察数字旧影、细线和黑白方块。", font=normal, fill=0)
    draw.line((24, 420, 624, 420), fill=0, width=1)
    draw.text((26, 440), "测试结束后保留本页，等待目视确认。", font=small, fill=0)
    return image


def finish_partial(port, check_limit, baudrate, wait_for_idle=False):
    device = serial.Serial(port=None, baudrate=baudrate, timeout=0.2, write_timeout=5)
    device.dtr = False
    device.rts = False
    device.port = port
    try:
        device.open()
        main.handshake(device)
        if wait_for_idle:
            main.wait_for_line(device,
                              "[EPD] Partial session timed out; sleeping. Send BASE to resume.", 20)
            print("PASS: partial session automatically slept after 15s idle.", flush=True)
        if check_limit:
            device.write(f"PART 99 {main.FRAME_BYTES} 00000000\n".encode("ascii"))
            expect(device, "ERR BASE 99")
            print("PASS: partial frame refused after session ended; a new baseline is required.", flush=True)
    finally:
        try:
            if device.is_open:
                device.write(b"SLEEP\n")
                main.wait_for_line(device, "SLEEPING", 5)
        finally:
            device.close()


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fast", "partial", "idle"), required=True,
                        help="idle sends one status baseline and checks automatic sleep")
    parser.add_argument("--port", default="auto")
    parser.add_argument("--baud", type=int, default=main.BAUDRATE)
    parser.add_argument("--preview-only", action="store_true")
    args = parser.parse_args()
    count = 0 if args.mode == "idle" else 5
    partial_session = args.mode in ("partial", "idle")
    folder = Path(__file__).resolve().parent / "output"
    folder.mkdir(exist_ok=True)
    frames = []
    for sequence in range(count + 1):
        image = (Image.frombytes("1", (main.WIDTH, main.HEIGHT), main.prepare_frame(interval=180))
                 if args.mode == "idle" else render_test(sequence, count, args.mode))
        image.save(folder / f"refresh-{args.mode}-{sequence:02d}.png")
        frames.append(main.encode_image(image))
    if args.preview_only:
        print(f"Prepared {len(frames)} preview images in {folder}.")
        return
    with main.acquire_watch_lock():
        main.require_transfers_enabled()
        port = main.resolve_port(args.port)
        completed = False
        try:
            for sequence, payload in enumerate(frames):
                mode = ("base" if partial_session else "full") if sequence == 0 else args.mode
                main.watch_log(f"TEST {mode} sequence={sequence:02d}/{count:02d} port={port}")
                elapsed = main.send_frame(port, payload, refresh=mode, baudrate=args.baud)
                print(f"RESULT mode={mode} sequence={sequence} elapsed={elapsed:.3f}s", flush=True)
                if sequence < count:
                    time.sleep(2)  # Short, finite demonstration, as in the vendor sample.
            completed = True
        finally:
            if partial_session:
                try:
                    finish_partial(port, check_limit=completed, baudrate=args.baud,
                                   wait_for_idle=completed and args.mode == "idle")
                except (OSError, RuntimeError) as error:
                    print(f"Sleep reply unavailable: {error}. Firmware also has a 15s idle timeout.", flush=True)
                    if completed:
                        raise
    print(f"Test finished. Inspect refresh-{args.mode}-{count:02d}.png against the screen.", flush=True)


if __name__ == "__main__":
    run()
