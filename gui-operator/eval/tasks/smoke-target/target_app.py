#!/usr/bin/env python3
"""Deterministic local X11/Tk target for the M0 smoke gate.

This is an out-of-band test target only.  It does not expose DOM/URL/accessibility
data to the controller; the controller can only read its pixels and inject
ordinary X11 pointer/keyboard input.
"""

from __future__ import annotations

import json
import os
import sys
import time
import tkinter as tk


def main() -> int:
    events_path = os.environ.get("GUI_TARGET_EVENTS", "/tmp/gui-target-events.jsonl")
    ready_path = os.environ.get("GUI_TARGET_READY", "/tmp/gui-target-ready")
    count = 0
    root = tk.Tk()
    root.title("M0 deterministic target")
    root.geometry("1280x800+0+0")
    root.overrideredirect(True)
    root.configure(bg="#20242c")
    root.attributes("-topmost", True)

    def record(kind: str, **extra) -> None:
        payload = {"t": time.time(), "kind": kind, **extra}
        with open(events_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")

    canvas = tk.Canvas(root, width=1280, height=800, bg="#20242c", highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    canvas.create_text(40, 38, anchor="w", text="M0 SMOKE TARGET", fill="white", font=("DejaVu Sans", 28, "bold"))
    canvas.create_text(40, 78, anchor="w", text="Pixel-only target. Click START once, click FIELD, type hello, click READ.", fill="#f0b429", font=("DejaVu Sans", 16))

    start = tk.Button(root, text="START", bg="#1677ff", fg="white", activebackground="#0958d9",
                      font=("DejaVu Sans", 26, "bold"), relief="flat", takefocus=0)
    start.place(x=100, y=120, width=300, height=130)
    field = tk.Entry(root, font=("DejaVu Sans", 28), bg="white", fg="black", insertbackground="black")
    field.place(x=100, y=310, width=650, height=110)
    read = tk.Button(root, text="READ", bg="#52c41a", fg="white", activebackground="#389e0d",
                     font=("DejaVu Sans", 24, "bold"), relief="flat", takefocus=0)
    read.place(x=100, y=500, width=240, height=100)
    status = tk.Label(root, text="STATUS idle", bg="#20242c", fg="white", anchor="w",
                      font=("DejaVu Sans", 20))
    status.place(x=100, y=650, width=900, height=60)

    def start_clicked() -> None:
        nonlocal count
        count += 1
        start.configure(text=f"START {count}", bg="#faad14")
        status.configure(text=f"STATUS count={count}")
        record("start_click", count=count)

    def read_clicked() -> None:
        value = field.get()
        status.configure(text=f"STATUS text={value}")
        record("read_click", text=value)

    start.configure(command=start_clicked)
    read.configure(command=read_clicked)

    def on_key(event) -> None:
        if event.char:
            record("key", char=event.char)
            root.after(1, lambda v=field.get(): record("entry", text=v))

    field.bind("<KeyRelease>", on_key)
    root.bind("<Button-1>", lambda event: record("root_click", x=event.x, y=event.y))

    def ready() -> None:
        root.focus_force()
        start.focus_set()
        with open(ready_path, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        record("ready")

    root.after(400, ready)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
