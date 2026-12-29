#!/usr/bin/env python3
"""Deterministic 100-target X11/Tk grid for the M1 geometry gate.

The target exposes no DOM/URL/accessibility data to the controller. It draws
100 labelled rectangles (T001..T100) at fixed 1280x800 screen_px centres and
logs pointer hits. A click does not alter the drawing, so the page remains
stable for repeated pipeline observations.
"""

from __future__ import annotations

import json
import os
import time
import tkinter as tk

COLS = 10
ROWS = 10
LEFT = 40
TOP = 80
CELL_W = 120
CELL_H = 70
TARGET_W = 100
TARGET_H = 50
FONT = ("DejaVu Sans", 23, "bold")

# 100 unique four-digit labels. The synthetic target deliberately avoids
# labels ending in 4/9, which the calibration OCR detector confuses with 0/6
# at this text size. This is a property of the fixed calibration target, not a
# rewrite of OCR output.
LABELS = []
_candidate = 1000
while len(LABELS) < 100:
    if str(_candidate)[-1] not in ("4", "9"):
        LABELS.append(f"{_candidate:04d}")
    _candidate += 1

TARGETS = []
for row in range(ROWS):
    for col in range(COLS):
        number = row * COLS + col + 1
        label = f"T{number:03d}"
        display_label = LABELS[number - 1]
        x0 = LEFT + col * CELL_W
        y0 = TOP + row * CELL_H
        TARGETS.append(
            {
                "label": label,
                "display_label": display_label,
                "x0": x0,
                "y0": y0,
                "x1": x0 + TARGET_W,
                "y1": y0 + TARGET_H,
                "center": [x0 + TARGET_W // 2, y0 + TARGET_H // 2],
            }
        )


def main() -> int:
    events_path = os.environ.get("GUI_TARGET_EVENTS", "/tmp/gui-target-events.jsonl")
    ready_path = os.environ.get("GUI_TARGET_READY", "/tmp/gui-target-ready")
    background = os.environ.get("GUI_TARGET_BG", "#11151c")
    title = os.environ.get("GUI_TARGET_TITLE", "M1 100 TARGETS")
    root = tk.Tk()
    root.title("M1 hundred deterministic targets")
    root.geometry("1280x800+0+0")
    root.overrideredirect(True)
    root.configure(bg=background)
    root.attributes("-topmost", True)

    canvas = tk.Canvas(root, width=1280, height=800, bg=background, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    canvas.create_text(36, 26, anchor="w", text=title, fill="white",
                       font=("DejaVu Sans", 26, "bold"))
    canvas.create_text(36, 58, anchor="w", text="Deterministic grid, native screen_px, 100 labels",
                       fill="#f0b429", font=("DejaVu Sans", 13))

    palette = ["#f7f7f7", "#e8f1ff", "#fff2cc", "#e9f7ef", "#fde9f0",
               "#eef0ff", "#fff5e6", "#e6f7ff", "#f3e8ff", "#f0f0f0"]
    for target in TARGETS:
        color = palette[int(target["label"][1:]) % len(palette)]
        canvas.create_rectangle(
            target["x0"], target["y0"], target["x1"], target["y1"],
            fill=color, outline="#38506f", width=2,
        )
        canvas.create_text(
            (target["x0"] + target["x1"]) // 2,
            (target["y0"] + target["y1"]) // 2,
            text=target["display_label"], fill="#07121f", font=FONT,
        )

    clicked: set[str] = set()

    def record(kind: str, **extra) -> None:
        payload = {"t": time.time(), "kind": kind, **extra}
        with open(events_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")

    def on_click(event: tk.Event) -> None:
        x, y = int(event.x), int(event.y)
        hit = next(
            (
                target for target in TARGETS
                if target["x0"] <= x < target["x1"] and target["y0"] <= y < target["y1"]
            ),
            None,
        )
        if hit is None:
            record("target_miss", x=x, y=y)
            return
        first = hit["label"] not in clicked
        clicked.add(hit["label"])
        record("target_click", label=hit["display_label"], target_id=hit["label"],
               x=x, y=y, center=hit["center"], first=first, count=len(clicked))

    canvas.bind("<Button-1>", on_click)

    def ready() -> None:
        root.focus_force()
        with open(ready_path, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        record("ready", targets=len(TARGETS), screen=[1280, 800])

    root.after(400, ready)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
