#!/usr/bin/env python3
"""Deterministic M5 animation fixture.

The screen has a short-period visual pulse; a video frame sequence must observe
capture_seq advance and at least two pulse states without waiting for stability.
It does not produce audio; M5 audio is the deterministic WAV/ASR fixture.
"""
from __future__ import annotations

import json
import os
import time
import tkinter as tk
from pathlib import Path

EVENTS = os.environ.get("M5_TARGET_EVENTS", "/tmp/m5-target-events.jsonl")
READY = os.environ.get("M5_TARGET_READY", "/tmp/m5-target-ready")
RESET = os.environ.get("M5_TARGET_RESET", "/tmp/m5-target-reset")


def record(kind: str, **extra) -> None:
    with open(EVENTS, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"t": time.time(), "kind": kind, **extra}, sort_keys=True) + "\n")


def main() -> int:
    root = tk.Tk()
    root.title("M5 animation fixture")
    root.geometry("640x480+0+0")
    root.overrideredirect(True)
    root.configure(bg="#111822")
    canvas = tk.Canvas(root, width=640, height=480, bg="#111822", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    pulse = canvas.create_oval(230, 150, 410, 330, fill="#2a6f97", outline="#8ecae6", width=4)
    label = canvas.create_text(320, 360, text="PULSE 0", fill="white", font=("DejaVu Sans", 22, "bold"))
    state = {"index": 0, "phase": 0}

    def tick() -> None:
        state["index"] += 1
        state["phase"] = state["index"] % 2
        color = "#ffb703" if state["phase"] else "#2a6f97"
        canvas.itemconfigure(pulse, fill=color)
        canvas.itemconfigure(label, text=f"PULSE {state['index']}")
        record("visual_pulse", index=state["index"], phase=state["phase"], color=color)
        root.after(180, tick)

    canvas.create_text(320, 40, text="M5 ANIMATION: short visual pulse", fill="white", font=("DejaVu Sans", 18, "bold"))
    last_reset = {"stamp": 0.0}

    def poll_reset() -> None:
        try:
            stamp = Path(RESET).stat().st_mtime
        except FileNotFoundError:
            stamp = 0.0
        if stamp > last_reset["stamp"]:
            last_reset["stamp"] = stamp
            state["index"] = 0
            state["phase"] = 0
            canvas.itemconfigure(pulse, fill="#2a6f97")
            canvas.itemconfigure(label, text="PULSE 0")
            record("reset")
        root.after(40, poll_reset)

    root.after(300, tick)
    root.after(400, poll_reset)
    Path(READY).write_text(str(os.getpid()), encoding="utf-8")
    record("ready", fixture="m5-animation")
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
