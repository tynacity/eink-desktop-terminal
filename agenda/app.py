"""Compatibility launcher for the timetable and compact-window shortcuts."""

from pathlib import Path
import subprocess
import sys


def main():
    frozen = getattr(sys, "frozen", False)
    root = Path(sys.executable if frozen else __file__).resolve().parents[1]
    cmd = ([str(root / "desktop" / "EInkTerminal.exe")] if frozen else
           [sys.executable, str(root / "desktop" / "app.py")])
    subprocess.Popen([*cmd, "--page", "agenda", *sys.argv[1:]])


if __name__ == "__main__":
    main()
