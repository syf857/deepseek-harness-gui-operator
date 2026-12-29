#!/usr/bin/env python3
"""Tk X11 clipboard owner/reader used by the M2 paste actuator.

This helper is an implementation detail of the sidecar's paste channel. It is
started with the same Python interpreter as the sidecar and the private display.
It never receives provider credentials or model data beyond the paste text.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import tkinter as tk


def read_clipboard() -> int:
    root = tk.Tk()
    root.withdraw()
    text = None
    try:
        text = root.clipboard_get()
    except Exception:
        try:
            text = root.clipboard_get(type="UTF8_STRING")
        except Exception:
            text = None
    print(json.dumps({"text": text}, ensure_ascii=False))
    root.destroy()
    return 0


def own_clipboard(text_path: str, ready_path: str, stop_path: str) -> int:
    text = Path(text_path).read_text(encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    root.clipboard_clear()
    root.clipboard_append(text)
    root.update()
    Path(ready_path).write_text(str(os.getpid()), encoding="ascii")
    try:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            root.update()
            if Path(stop_path).exists():
                break
            time.sleep(0.02)
    finally:
        root.destroy()
    return 0


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "read":
        return read_clipboard()
    if len(sys.argv) >= 5 and sys.argv[1] == "own":
        return own_clipboard(sys.argv[2], sys.argv[3], sys.argv[4])
    print("usage: clipboard_helper.py read | own <text-file> <ready-file> <stop-file>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
