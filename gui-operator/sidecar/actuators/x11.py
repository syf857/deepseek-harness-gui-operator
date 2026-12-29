"""X11 input through XTest for the M0 reference backend."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from Xlib import X, XK, display as xdisplay
from Xlib.ext import xtest

from ..errors import (
    GuiError,
    INPUT_METHOD_UNSUPPORTED,
    SCHEMA_UNSUPPORTED,
    SENSOR_UNAVAILABLE,
    STALE_LEASE,
    TRANSFORM_MISMATCH,
)
from .clipboard import ClipboardManager


_MODIFIERS = {
    "ctrl": "Control_L",
    "control": "Control_L",
    "shift": "Shift_L",
    "alt": "Alt_L",
    "super": "Super_L",
    "meta": "Super_L",
}

_KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pagedown": "Next",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
}
for _n in range(1, 13):
    _KEY_ALIASES[f"f{_n}"] = f"F{_n}"

_BUTTONS = {"left": 1, "middle": 2, "right": 3}


@dataclass(frozen=True)
class _KeyChord:
    code: int
    shift: bool


class X11Actuator:
    version = "xtest/0.2"
    channels = frozenset({"pointer", "keyboard", "clipboard"})

    def __init__(self, config) -> None:
        self.config = config
        try:
            self.display = xdisplay.Display(config.display)
        except Exception as exc:
            raise GuiError(
                SENSOR_UNAVAILABLE,
                f"cannot connect to X11 display: {type(exc).__name__}: {exc}",
            ) from exc
        if not self.display.has_extension("XTEST"):
            raise GuiError(SENSOR_UNAVAILABLE, "X11 display lacks XTEST extension")
        self._screen = self.display.screen()
        self.width = self._screen.width_in_pixels
        self.height = self._screen.height_in_pixels
        self._lease_guard = None
        self.clipboard = ClipboardManager(config)
        if self.width != config.width or self.height != config.height:
            raise GuiError(
                SENSOR_UNAVAILABLE,
                "XTest screen geometry does not match configured display",
                details={"actual": [self.width, self.height]},
            )

    def _assert_guard(self) -> None:
        if self._lease_guard is not None and not self._lease_guard():
            raise GuiError(STALE_LEASE, "lease guard rejected input dispatch")

    def close(self) -> None:
        try:
            self.clipboard.close()
        except Exception:
            pass
        try:
            self.display.close()
        except Exception:
            pass

    def _require_xtest(self) -> None:
        if not self.display.has_extension("XTEST"):
            raise GuiError(SENSOR_UNAVAILABLE, "X11 display lacks XTEST extension")

    def _drain(self) -> None:
        self.display.sync()

    def _sleep_ms(self, ms: int) -> None:
        if ms > 0:
            time.sleep(ms / 1000.0)

    def _keycode_for(self, keysym: int) -> _KeyChord | None:
        # The reference X11 display is the standard US layout.  Search both
        # unshifted and shifted levels so digits, letters and common ASCII
        # punctuation resolve without guesswork.
        for keycode in range(8, 256):
            for level in (0, 1):
                try:
                    candidate = self.display.keycode_to_keysym(keycode, level)
                except Exception:
                    continue
                if candidate == keysym and level <= 1:
                    return _KeyChord(code=keycode, shift=level == 1)
        return None

    def _keysym_for_name(self, name: str) -> int:
        alias = _KEY_ALIASES.get(name.lower(), name)
        keysym = XK.string_to_keysym(alias)
        if keysym == 0 and len(alias) == 1:
            keysym = ord(alias)
        if keysym == 0:
            raise GuiError(INPUT_METHOD_UNSUPPORTED, f"unknown key {name!r}")
        return keysym

    def _resolve_char(self, char: str) -> _KeyChord:
        if char == "\n":
            return self._require_key("Return")
        if char == "\t":
            return self._require_key("Tab")
        if ord(char) < 32 or ord(char) >= 127:
            raise GuiError(INPUT_METHOD_UNSUPPORTED, f"non-ASCII character {char!r}")
        keysym = XK.string_to_keysym(char)
        if keysym == 0:
            raise GuiError(INPUT_METHOD_UNSUPPORTED, f"cannot map character {char!r}")
        chord = self._keycode_for(keysym)
        if chord is None:
            raise GuiError(INPUT_METHOD_UNSUPPORTED, f"no X11 keycode for {char!r}")
        return chord

    def _require_key(self, name: str) -> _KeyChord:
        keysym = self._keysym_for_name(name)
        chord = self._keycode_for(keysym)
        if chord is None:
            raise GuiError(INPUT_METHOD_UNSUPPORTED, f"no X11 keycode for key {name!r}")
        return chord

    def _mod_keycodes(self, mods: list[str]) -> list[int]:
        result: list[int] = []
        for mod in mods:
            key_name = _MODIFIERS.get(mod.lower())
            if key_name is None:
                raise GuiError(SCHEMA_UNSUPPORTED, f"unknown modifier {mod!r}")
            result.append(self._require_key(key_name).code)
        return result

    def preflight(self, action: dict) -> None:
        """Resolve every key code before crossing the dispatch boundary."""
        self._require_xtest()
        kind = action.get("type")
        if kind == "key":
            self._mod_keycodes(list(action.get("mods", [])))
            self._require_key(action["key"])
        elif kind == "type":
            for char in action["text"]:
                self._resolve_char(char)
        elif kind in ("move", "click", "scroll"):
            if not (0 <= action["x"] < self.width and 0 <= action["y"] < self.height):
                raise GuiError(TRANSFORM_MISMATCH, "coordinate outside display")
        elif kind == "drag":
            for point in (action["from"], action["to"]):
                if not (0 <= point["x"] < self.width and 0 <= point["y"] < self.height):
                    raise GuiError(TRANSFORM_MISMATCH, "drag endpoint outside display")
        elif kind == "paste":
            if not self.clipboard.probe():
                raise GuiError(INPUT_METHOD_UNSUPPORTED, "X11 clipboard backend is unavailable")
        else:
            raise GuiError(INPUT_METHOD_UNSUPPORTED, f"unsupported M2 action {kind!r}")

    def _move_pointer(self, x: int, y: int) -> None:
        self._assert_guard()
        xtest.fake_input(self.display, X.MotionNotify, x=x, y=y)
        self._drain()

    def _button(self, button: int, pressed: bool) -> None:
        self._assert_guard()
        xtest.fake_input(
            self.display,
            X.ButtonPress if pressed else X.ButtonRelease,
            detail=button,
        )
        self._drain()

    def _chord(self, keycode: int, mods: list[int]) -> None:
        try:
            for code in mods:
                self._key_event(code, True)
            self._key_event(keycode, True)
            self._key_event(keycode, False)
        finally:
            for code in reversed(mods):
                self._key_event(code, False)

    def _key_event(self, keycode: int, pressed: bool) -> None:
        self._assert_guard()
        xtest.fake_input(
            self.display,
            X.KeyPress if pressed else X.KeyRelease,
            detail=keycode,
        )
        self._drain()

    def execute(self, action: dict, lease, guard=None) -> dict:
        if lease is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "executor requires a lease")
        self.preflight(action)
        self._lease_guard = guard
        try:
            return self._execute(action)
        finally:
            self._lease_guard = None

    def _execute(self, action: dict) -> dict:
        kind = action["type"]
        if kind == "move":
            self._move_pointer(action["x"], action["y"])
            return {"input": "move", "x": action["x"], "y": action["y"]}
        if kind == "click":
            button = _BUTTONS[action.get("button", "left")]
            clicks = int(action.get("clicks", 1))
            self._move_pointer(action["x"], action["y"])
            self._sleep_ms(self.config.click_pre_ms)
            for _ in range(clicks):
                self._button(button, True)
                self._button(button, False)
                self._sleep_ms(self.config.click_post_ms)
            return {
                "input": "click",
                "x": action["x"],
                "y": action["y"],
                "button": action.get("button", "left"),
                "clicks": clicks,
            }
        if kind == "type":
            interval = int(action.get("interval_ms", 40))
            for char in action["text"]:
                chord = self._resolve_char(char)
                shift = chord.shift
                try:
                    if shift:
                        self._key_event(self._require_key("Shift_L").code, True)
                    self._key_event(chord.code, True)
                    self._key_event(chord.code, False)
                finally:
                    if shift:
                        self._key_event(self._require_key("Shift_L").code, False)
                self._sleep_ms(interval)
            return {"input": "type", "characters": len(action["text"])}
        if kind == "drag":
            self._drag(action)
            return {
                "input": "drag",
                "from": action["from"],
                "to": action["to"],
                "duration_ms": action["duration_ms"],
                "steps": action["steps"],
                "trajectory": {
                    "path": "linear",
                    "interpolation_version": "drag-linear/1",
                    "duration_ms": action["duration_ms"],
                    "steps": action["steps"],
                },
                "button_held_after": False,
            }
        if kind == "scroll":
            wheel = self._scroll(action)
            return {
                "input": "scroll",
                "x": action["x"],
                "y": action["y"],
                "dx": action["dx"],
                "dy": action["dy"],
                "unit": action["unit"],
                "wheel_events": wheel,
                "approximation": "wheel lines" if action["unit"] == "pixel" else "line",
            }
        if kind == "paste":
            return self._paste(action)
        if kind == "key":
            mods = list(action.get("mods", []))
            mod_codes = self._mod_keycodes(mods)
            chord = self._require_key(action["key"])
            shifted = False
            try:
                for code in mod_codes:
                    self._key_event(code, True)
                if chord.shift and "shift" not in [m.lower() for m in mods]:
                    self._key_event(self._require_key("Shift_L").code, True)
                    shifted = True
                self._key_event(chord.code, True)
                self._key_event(chord.code, False)
            finally:
                if shifted:
                    self._key_event(self._require_key("Shift_L").code, False)
                for code in reversed(mod_codes):
                    self._key_event(code, False)
            return {"input": "key", "mods": mods, "key": action["key"]}
        raise GuiError(INPUT_METHOD_UNSUPPORTED, f"unsupported M2 action {kind!r}")

    def _drag(self, action: dict) -> None:
        source = action["from"]
        destination = action["to"]
        steps = max(1, int(action.get("steps", 12)))
        duration_ms = max(0, int(action.get("duration_ms", 500)))
        self._move_pointer(source["x"], source["y"])
        self._sleep_ms(self.config.click_pre_ms)
        self._button(_BUTTONS["left"], True)
        try:
            for index in range(1, steps + 1):
                ratio = index / steps
                x = int(math.floor(source["x"] + (destination["x"] - source["x"]) * ratio + 0.5))
                y = int(math.floor(source["y"] + (destination["y"] - source["y"]) * ratio + 0.5))
                x = max(0, min(self.width - 1, x))
                y = max(0, min(self.height - 1, y))
                self._move_pointer(x, y)
                if duration_ms > 0:
                    time.sleep(duration_ms / 1000.0 / steps)
            self._sleep_ms(self.config.click_post_ms)
        finally:
            self._button(_BUTTONS["left"], False)

    def _scroll(self, action: dict) -> dict[str, int]:
        self._move_pointer(action["x"], action["y"])
        unit = action.get("unit", "line")
        if unit == "pixel":
            factor = max(1, int(self.config.scroll_px_per_line))
            horizontal_steps = int(math.ceil(abs(action["dx"]) / factor))
            vertical_steps = int(math.ceil(abs(action["dy"]) / factor))
        else:
            horizontal_steps = abs(int(action["dx"]))
            vertical_steps = abs(int(action["dy"]))
        horizontal = 7 if action["dx"] > 0 else 6
        vertical = 5 if action["dy"] > 0 else 4
        counts = {"horizontal": horizontal_steps, "vertical": vertical_steps}
        for _ in range(horizontal_steps):
            self._button(horizontal, True)
            self._button(horizontal, False)
            self._sleep_ms(15)
        for _ in range(vertical_steps):
            self._button(vertical, True)
            self._button(vertical, False)
            self._sleep_ms(15)
        return counts

    def _paste(self, action: dict) -> dict:
        backup = self.clipboard.read()
        backup_available = backup is not None
        ctrl = self._require_key("Control_L").code
        v = self._require_key("v").code
        restore_error: str | None = None
        self.clipboard.set(action["text"])
        try:
            self._chord(v, [ctrl])
            self._sleep_ms(max(250, self.config.click_post_ms))
        finally:
            # Best-effort restore. A non-text/image clipboard owner cannot be
            # recreated by this text-only Tk bridge; the isolated test VM is
            # the supported environment for strict clipboard experiments.
            try:
                self.clipboard.set(backup if backup is not None else "")
            except Exception as exc:
                restore_error = f"{type(exc).__name__}: {exc}"
        return {
            "input": "paste",
            "characters": len(action["text"]),
            "clipboard_backup_available": backup_available,
            "clipboard_restored": backup_available and restore_error is None,
            "clipboard_restore_error": restore_error,
            "clipboard_restore_policy": "best-effort-text-only",
            "lease_serial": True,
        }
