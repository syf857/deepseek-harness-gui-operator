#!/usr/bin/env python3
"""Deterministic M2 fixture GUI.

The fixture is deliberately small and closed-world. It provides navigation,
form/paste, scroll, file-list, drag, tabs, error-recovery, long-chain and
right-click-approval scenarios at fixed native screen_px coordinates. It logs
ground-truth UI events; the oracle is held by the runner, never by the agent.
"""

from __future__ import annotations

import json
import os
import queue
import socketserver
import threading
import time
import tkinter as tk
from pathlib import Path

EVENTS = os.environ.get("GUI_TARGET_EVENTS", "/tmp/m2-target-events.jsonl")
READY = os.environ.get("GUI_TARGET_READY", "/tmp/m2-target-ready")
RESET = os.environ.get("GUI_TARGET_RESET", "/tmp/m2-target-reset")
BG = os.environ.get("GUI_TARGET_BG", "#10141b")
CONTROL = os.environ.get("GUI_TARGET_CONTROL", "")

TARGET_LABELS = [f"{2000 + i:04d}" for i in range(20)]
SCROLL_LABELS = [f"{3000 + i:04d}" for i in range(20)]
FILES = ["report.txt", "notes.txt", "data.csv"]

# Screen coordinates shared by the task policy. The policy uses the same
# closed-world fixture layout; the model never receives the oracle.
DETAILS_BUTTON = (105, 78)
FILES_BUTTON = (225, 78)
NEXT_BUTTON = (345, 78)
ERROR_BUTTON = (475, 78)
GRID_ORIGIN = (40, 110)
GRID_CELL = (140, 95)
GRID_FIRST_CENTER = (125, 160)
SCROLL_ORIGIN = (800, 110)
SCROLL_CENTER = (1000, 250)
ENTRY_CENTER = (830, 575)
SUBMIT_CENTER = (1050, 573)
SLIDER_START = (635, 657)
SLIDER_END = (975, 657)
DIALOG_OK = (640, 445)
CONTEXT_OK = (640, 445)


def target_center(label: str) -> tuple[int, int]:
    index = TARGET_LABELS.index(label)
    row, col = divmod(index, 5)
    return (GRID_FIRST_CENTER[0] + col * GRID_CELL[0], GRID_FIRST_CENTER[1] + row * GRID_CELL[1])


def scroll_row_center(label: str, offset: int, canvas_top: int = 110) -> tuple[int, int]:
    index = SCROLL_LABELS.index(label)
    y = canvas_top + 20 + (index - offset) * 40 + 16
    return (1000, y)


def main() -> int:
    root = tk.Tk()
    root.title("M2 fixture")
    # The closed-world interaction surface is laid out in the top-left 1280x800.
    # On a larger real display, optionally cover the whole screen so the fixture
    # itself is the only content captured and desktop background motion cannot
    # make the product's whole-screen stability gate spuriously fail. This is a
    # test-fixture option, not a product configuration.
    if os.environ.get("GUI_TARGET_FULLSCREEN") == "1":
        root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
    else:
        root.geometry("1280x800+0+0")
    root.overrideredirect(True)
    root.configure(bg=BG)
    root.attributes("-topmost", True)
    canvas = tk.Canvas(root, width=1280, height=800, bg=BG, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    canvas.create_text(36, 24, anchor="w", text="M2 FIXTURE: closed-world tasks", fill="white",
                       font=("DejaVu Sans", 24, "bold"))
    canvas.create_text(36, 48, anchor="w", text="Ground-truth events are written locally; the agent sees only pixels and OCR metadata",
                       fill="#f0b429", font=("DejaVu Sans", 11))

    state = {"tab": "details", "next": 0, "offset": 0, "dialog": None, "busy": False, "ready": False}
    control_queue: "queue.Queue[dict]" = queue.Queue()

    def record(kind: str, **extra) -> None:
        with open(EVENTS, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"t": time.time(), "kind": kind, **extra}, sort_keys=True) + "\n")

    # --- controls ------------------------------------------------------
    details_button = tk.Button(root, text="Details", font=("DejaVu Sans", 12, "bold"), command=lambda: show_tab("details"))
    details_button.place(x=50, y=60, width=110, height=36)
    files_button = tk.Button(root, text="Files", font=("DejaVu Sans", 12, "bold"), command=lambda: show_tab("files"))
    files_button.place(x=170, y=60, width=110, height=36)
    next_button = tk.Button(root, text="NEXT", font=("DejaVu Sans", 12, "bold"), command=lambda: press_next())
    next_button.place(x=290, y=60, width=110, height=36)
    error_button = tk.Button(root, text="Show error", font=("DejaVu Sans", 12, "bold"), command=lambda: show_dialog("error"))
    error_button.place(x=410, y=60, width=130, height=36)
    counter_text = canvas.create_text(560, 78, anchor="w", text="NEXT 0", fill="white", font=("DejaVu Sans", 12, "bold"))

    # --- main tabbed panel (target grid/files) -------------------------
    grid = tk.Canvas(root, width=740, height=420, bg="#151d28", highlightthickness=0)
    grid.place(x=40, y=110)

    def draw_grid() -> None:
        grid.delete("all")
        if state["tab"] == "details":
            for index, label in enumerate(TARGET_LABELS):
                row, col = divmod(index, 5)
                x0, y0 = 30 + col * GRID_CELL[0], 20 + row * GRID_CELL[1]
                grid.create_rectangle(x0, y0, x0 + 110, y0 + 60, fill="#e8f1ff", outline="#3d5a7d", width=2,
                                      tags=(f"target:{label}",))
                grid.create_text(x0 + 55, y0 + 30, text=label, fill="#07121f",
                                 font=("DejaVu Sans", 22, "bold"), tags=(f"target:{label}",))
        else:
            for index, name in enumerate(FILES):
                y0 = 30 + index * 70
                grid.create_rectangle(30, y0, 360, y0 + 50, fill="#fff2cc", outline="#8a6d1f", width=2,
                                      tags=(f"file:{name}",))
                grid.create_text(45, y0 + 25, anchor="w", text=name, fill="#07121f",
                                 font=("DejaVu Sans", 16, "bold"), tags=(f"file:{name}",))

    def show_tab(name: str) -> None:
        state["tab"] = name
        record("tab", name=name)
        draw_grid()

    def press_next() -> None:
        state["next"] += 1
        canvas.itemconfigure(counter_text, text=f"NEXT {state['next']}")
        record("next", count=state["next"])

    def on_grid_click(event: tk.Event) -> None:
        x, y = int(event.x), int(event.y)
        for item in grid.find_overlapping(x, y, x, y):
            tags = grid.gettags(item)
            for tag in tags:
                if tag.startswith("target:"):
                    record("target_click", label=tag.split(":", 1)[1], x=x, y=y,
                           screen_x=x + 40, screen_y=y + 110)
                    return
                if tag.startswith("file:"):
                    record("file_click", name=tag.split(":", 1)[1], x=x, y=y)
                    return
        record("grid_miss", x=x, y=y)

    def on_grid_right_click(event: tk.Event) -> None:
        x, y = int(event.x), int(event.y)
        for item in grid.find_overlapping(x, y, x, y):
            for tag in grid.gettags(item):
                if tag.startswith("target:"):
                    label = tag.split(":", 1)[1]
                    record("target_right_click", label=label, x=x, y=y)
                    show_dialog("context")
                    return
        record("grid_right_miss", x=x, y=y)

    grid.bind("<Button-1>", on_grid_click)
    grid.bind("<Button-3>", on_grid_right_click)
    draw_grid()

    # --- scrollable list ----------------------------------------------
    canvas.create_text(800, 94, anchor="w", text="SCROLL LIST", fill="white", font=("DejaVu Sans", 12, "bold"))
    scroll = tk.Canvas(root, width=430, height=320, bg="#151d28", highlightthickness=0)
    scroll.place(x=800, y=110)

    def draw_scroll() -> None:
        scroll.delete("all")
        offset = state["offset"]
        for index in range(offset, min(offset + 8, len(SCROLL_LABELS))):
            label = SCROLL_LABELS[index]
            y0 = 20 + (index - offset) * 40
            scroll.create_rectangle(25, y0, 405, y0 + 34, fill="#e9f7ef", outline="#2f6b4a", width=2,
                                    tags=(f"scroll:{label}",))
            scroll.create_text(35, y0 + 17, anchor="w", text=label, fill="#07121f",
                               font=("DejaVu Sans", 17, "bold"), tags=(f"scroll:{label}",))

    def on_scroll_wheel(direction: int) -> None:
        state["offset"] = max(0, min(len(SCROLL_LABELS) - 8, state["offset"] + direction))
        draw_scroll()
        record("scroll", offset=state["offset"], direction=direction)

    def on_scroll_click(event: tk.Event) -> None:
        x, y = int(event.x), int(event.y)
        for item in scroll.find_overlapping(x, y, x, y):
            for tag in scroll.gettags(item):
                if tag.startswith("scroll:"):
                    label = tag.split(":", 1)[1]
                    record("target_click", label=label, x=x, y=y, screen_x=x + 800, screen_y=y + 110,
                           via="scroll")
                    return
        record("scroll_miss", x=x, y=y)

    scroll.bind("<Button-1>", on_scroll_click)
    scroll.bind("<Button-4>", lambda _event: on_scroll_wheel(-1))
    scroll.bind("<Button-5>", lambda _event: on_scroll_wheel(1))
    draw_scroll()

    # --- form ----------------------------------------------------------
    canvas.create_text(620, 575, anchor="w", text="Name:", fill="white", font=("DejaVu Sans", 14, "bold"))
    entry_var = tk.StringVar()
    entry = tk.Entry(root, textvariable=entry_var, font=("DejaVu Sans", 15), bg="#ffffff", fg="#07121f")
    entry.place(x=680, y=560, width=300, height=32)
    entry_var.trace_add("write", lambda *_args: record("entry_set", text=entry_var.get()))

    def submit() -> None:
        record("submit", text=entry_var.get())

    submit_button = tk.Button(root, text="Submit", font=("DejaVu Sans", 12, "bold"), command=submit)
    submit_button.place(x=1000, y=555, width=100, height=38)

    # --- drag slider ---------------------------------------------------
    canvas.create_text(620, 628, anchor="w", text="Slider", fill="white", font=("DejaVu Sans", 12, "bold"))
    slider_var = tk.DoubleVar(value=0.0)
    slider = tk.Scale(root, from_=0, to=100, orient="horizontal", length=350, variable=slider_var,
                      bg=BG, fg="white", highlightthickness=0, troughcolor="#2f3d52", font=("DejaVu Sans", 10))
    slider.place(x=620, y=640)

    def slider_done(_event=None) -> None:
        record("drag", value=int(round(slider_var.get())))

    slider.bind("<ButtonRelease-1>", slider_done)
    slider.bind("<Button-1>", lambda _event: record("slider_press"))

    # --- dialogs -------------------------------------------------------
    def close_dialog() -> None:
        dialog = state["dialog"]
        state["dialog"] = None
        if dialog is not None:
            try:
                dialog.destroy()
            except tk.TclError:
                pass
        record("dialog_ok")

    def show_dialog(kind: str) -> None:
        if state["dialog"] is not None:
            close_dialog()
        top = tk.Toplevel(root)
        top.overrideredirect(True)
        top.geometry("560x260+360+260")
        top.configure(bg="#1b2430")
        top.attributes("-topmost", True)
        title = "Context" if kind == "context" else "Error"
        tk.Label(top, text=title, bg="#1b2430", fg="white", font=("DejaVu Sans", 20, "bold")).place(x=30, y=30)
        tk.Label(top, text="A deterministic dialog. Use OK to dismiss.", bg="#1b2430", fg="#d7e3f4",
                 font=("DejaVu Sans", 12)).place(x=30, y=90)
        button = tk.Button(top, text="OK", command=close_dialog, font=("DejaVu Sans", 14, "bold"))
        button.place(x=220, y=160, width=120, height=50)
        state["dialog"] = top
        record("dialog_shown", dialog=kind)

    # --- optional M4 command-surface control ----------------------------
    def control_state() -> dict:
        visible_scroll = [SCROLL_LABELS[i] for i in range(state["offset"], min(state["offset"] + 8, len(SCROLL_LABELS)))]
        return {
            "tab": state["tab"],
            "next": state["next"],
            "scroll_offset": state["offset"],
            "entry": entry_var.get(),
            "slider": int(round(slider_var.get())),
            "dialog": "open" if state["dialog"] is not None else None,
            "targets": list(TARGET_LABELS) if state["tab"] == "details" else [],
            "files": list(FILES) if state["tab"] == "files" else [],
            "scroll_visible": visible_scroll,
        }

    def control_execute(req: dict) -> dict:
        command = str(req.get("command", "")).strip()
        if not command:
            return {"ok": False, "error": "command is required"}
        parts = command.split()
        verb = parts[0]
        args = parts[1:]
        if verb == "help":
            return {"ok": True, "help": ["state", "tab <details|files>", "next", "click_target <label>",
                                         "click_file <name>", "fill <text>", "submit", "scroll <delta>",
                                         "drag", "show_error", "context <label>", "dialog_ok", "click_text <text>"]}
        if verb == "state":
            return {"ok": True, "state": control_state()}
        if verb == "tab":
            if not args or args[0] not in ("details", "files"):
                return {"ok": False, "error": "tab requires details|files"}
            show_tab(args[0])
            return {"ok": True, "state": control_state()}
        if verb == "next":
            press_next()
            return {"ok": True, "state": control_state()}
        if verb == "click_target":
            if not args:
                return {"ok": False, "error": "click_target requires a label"}
            label = args[0]
            if state["tab"] == "details" and label in TARGET_LABELS:
                cx, cy = target_center(label)
                x, y = cx - 40, cy - 110
                record("target_click", label=label, x=x, y=y, screen_x=cx, screen_y=cy, via="command")
                return {"ok": True, "clicked": label, "via": "grid"}
            if label in SCROLL_LABELS and label in control_state()["scroll_visible"]:
                cx, cy = scroll_row_center(label, state["offset"])
                record("target_click", label=label, x=cx - 800, y=cy - 110, screen_x=cx, screen_y=cy, via="scroll+command")
                return {"ok": True, "clicked": label, "via": "scroll"}
            return {"ok": False, "error": "target is not visible"}
        if verb == "click_file":
            if not args or args[0] not in FILES:
                return {"ok": False, "error": "file requires report.txt|notes.txt|data.csv"}
            if state["tab"] != "files":
                return {"ok": False, "error": "Files tab is not active"}
            name = args[0]
            index = FILES.index(name)
            record("file_click", name=name, x=45, y=30 + index * 70)
            return {"ok": True, "clicked": name}
        if verb == "fill":
            text = command[len("fill "):] if command.startswith("fill ") else ""
            entry_var.set(text)
            return {"ok": True, "state": control_state()}
        if verb == "submit":
            submit()
            return {"ok": True, "submitted": entry_var.get()}
        if verb == "scroll":
            if not args:
                return {"ok": False, "error": "scroll requires a delta"}
            try:
                delta = int(args[0])
            except ValueError:
                return {"ok": False, "error": "scroll delta must be an integer"}
            on_scroll_wheel(delta)
            return {"ok": True, "state": control_state()}
        if verb == "drag":
            slider_var.set(100.0)
            slider_done()
            return {"ok": True, "value": int(round(slider_var.get()))}
        if verb == "show_error":
            show_dialog("error")
            return {"ok": True}
        if verb == "context":
            if not args or args[0] not in TARGET_LABELS:
                return {"ok": False, "error": "context requires a visible target label"}
            if state["tab"] != "details":
                return {"ok": False, "error": "Details tab is not active"}
            label = args[0]
            cx, cy = target_center(label)
            record("target_right_click", label=label, x=cx - 40, y=cy - 110)
            show_dialog("context")
            return {"ok": True}
        if verb == "dialog_ok":
            close_dialog()
            return {"ok": True}
        if verb == "click_text":
            text = command[len("click_text "):] if command.startswith("click_text ") else ""
            if text == "Details":
                show_tab("details")
            elif text == "Files":
                show_tab("files")
            elif text == "NEXT":
                press_next()
            elif text == "Show error":
                show_dialog("error")
            elif text == "Submit":
                submit()
            elif text == "OK":
                close_dialog()
            else:
                return {"ok": False, "error": "unknown button text"}
            return {"ok": True, "state": control_state()}
        return {"ok": False, "error": f"unknown command {verb}"}

    def drain_control() -> None:
        try:
            while True:
                item = control_queue.get_nowait()
                try:
                    response = control_execute(item["request"])
                except Exception as exc:  # keep the GUI alive on malformed commands
                    response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                item["response"].update(response)
                item["event"].set()
        except queue.Empty:
            pass

    def start_control_server() -> None:
        if not CONTROL:
            return
        try:
            Path(CONTROL).unlink()
        except FileNotFoundError:
            pass

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                line = self.rfile.readline(1024 * 1024)
                if not line:
                    return
                try:
                    request = json.loads(line.decode("utf-8"))
                except Exception:
                    request = {}
                box: dict = {}
                event = threading.Event()
                control_queue.put({"request": request, "response": box, "event": event})
                if not event.wait(5.0):
                    box.update({"ok": False, "error": "control timeout"})
                self.wfile.write((json.dumps(box, ensure_ascii=False) + "\n").encode("utf-8"))

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            allow_reuse_address = True

        server = Server(CONTROL, Handler)
        thread = threading.Thread(target=server.serve_forever, name="m4-target-control", daemon=True)
        thread.start()

    start_control_server()

    # --- reset / ready --------------------------------------------------
    last_reset = 0.0

    def reset_state() -> None:
        nonlocal last_reset
        state["tab"] = "details"
        state["next"] = 0
        state["offset"] = 0
        state["busy"] = False
        if state["dialog"] is not None:
            try:
                state["dialog"].destroy()
            except tk.TclError:
                pass
            state["dialog"] = None
        entry_var.set("")
        slider_var.set(0)
        canvas.itemconfigure(counter_text, text="NEXT 0")
        draw_grid()
        draw_scroll()
        record("reset")

    def poll() -> None:
        nonlocal last_reset
        drain_control()
        try:
            stamp = Path(RESET).stat().st_mtime
        except FileNotFoundError:
            stamp = 0.0
        if stamp > last_reset:
            last_reset = stamp
            reset_state()
        root.after(40, poll)

    def ready() -> None:
        root.focus_force()
        Path(READY).write_text(str(os.getpid()), encoding="utf-8")
        record("ready", labels=TARGET_LABELS, scroll_labels=SCROLL_LABELS, files=FILES)

    root.after(350, ready)
    root.after(50, poll)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
