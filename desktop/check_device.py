"""Check EINK1 rejection and recovery on a connected device; send no valid frame."""

import argparse
import time
import zlib

import serial

from main import BAUDRATE, CAPABILITIES, FRAME_BYTES, READY, acquire_watch_lock, handshake, require_transfers_enabled


def expect(device, expected, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = device.readline().decode("ascii", errors="replace").strip()
        if line == expected:
            print(f"PASS: {line}", flush=True)
            return
        if line.startswith(("ERR ", "RECEIVED ", "DONE ", "[EPD]", "[ERROR]")):
            raise AssertionError(f"Expected {expected!r}; got {line!r}")
    raise AssertionError(f"Timed out waiting for {expected!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM3")
    parser.add_argument("--baud", type=int, default=BAUDRATE)
    parser.add_argument("--refresh-modes", action="store_true", help="Check fast/partial firmware extensions")
    args = parser.parse_args()
    with acquire_watch_lock():
        require_transfers_enabled()
        check(args)


def check(args):
    device = serial.Serial(port=None, baudrate=args.baud, timeout=0.2, write_timeout=5)
    device.dtr = False
    device.rts = False
    device.port = args.port
    try:
        device.open()
        handshake(device)
        if args.refresh_modes:
            device.write(b"CAPS\n")
            expect(device, CAPABILITIES)
            device.write(b"SLEEP\n")
            expect(device, "SLEEPING")
            device.write(f"PART 7 {FRAME_BYTES} 00000000\n".encode("ascii"))
            expect(device, "ERR BASE 7")
            device.write(b"FAST -1 38880 00000000\n")
            expect(device, "ERR HEADER")
        for invalid in (
            b"FRAME -1 38880 00000000\n",
            b"FRAME 4294967296 38880 00000000\n",
            b"FRAME 1 38880 0xABCDEF\n",
            b"X" * 100 + b"\n",
        ):
            device.write(invalid)
            expect(device, "ERR HEADER")
            device.write(b"HELLO\n")
            expect(device, READY)

        device.write(b"FRAME 1 38879 00000000\n")
        expect(device, "ERR LENGTH 1")
        device.write(b"HELLO\n")
        expect(device, READY)

        payload = b"\xff" * FRAME_BYTES
        bad_crc = zlib.crc32(payload) ^ 1
        device.write(f"FRAME 2 {FRAME_BYTES} {bad_crc:08X}\n".encode("ascii"))
        expect(device, "SEND 2")
        device.write(payload)
        expect(device, "ERR CRC 2", 8)
        device.write(b"HELLO\n")
        expect(device, READY)

        device.write(f"FRAME 3 {FRAME_BYTES} {zlib.crc32(payload):08X}\n".encode("ascii"))
        expect(device, "SEND 3")
        device.write(payload[:128])
        expect(device, "ERR TIMEOUT 3")
        device.write(b"HELLO\n")
        expect(device, READY)

        device.close()
        device.open()
        handshake(device)
        print("PASS: header, size, CRC, truncated frame, recovery and port reopen.", flush=True)
    finally:
        device.close()


if __name__ == "__main__":
    main()
