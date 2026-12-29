"""Canonical graphical action validation, normalization, and channel mapping."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..config import ENVIRONMENT_ACTIONS
from ..errors import (
    ACTION_UNAVAILABLE,
    SCHEMA_UNSUPPORTED,
    TRANSFORM_MISMATCH,
    GuiError,
)

_KNOWN_NONSIDECAR = {"zoom", "ask_user", "wait", "note", "finish"}
_ALL_KNOWN = set(ENVIRONMENT_ACTIONS) | _KNOWN_NONSIDECAR


def _int(value: Any, field: str, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise GuiError(SCHEMA_UNSUPPORTED, f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise GuiError(SCHEMA_UNSUPPORTED, f"{field} is below minimum")
    if maximum is not None and value > maximum:
        raise GuiError(SCHEMA_UNSUPPORTED, f"{field} is above maximum")
    return value


def _reject_extra(action: dict[str, Any], allowed: set[str]) -> None:
    extra = set(action) - allowed
    if extra:
        raise GuiError(
            SCHEMA_UNSUPPORTED,
            "unexpected action fields",
            details={"fields": sorted(extra)},
        )


def _point(value: Any, field: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise GuiError(SCHEMA_UNSUPPORTED, f"{field} must be an object")
    _reject_extra(value, {"x", "y"})
    return {"x": _int(value.get("x"), f"{field}.x"), "y": _int(value.get("y"), f"{field}.y")}


def normalize_action(action: Any, width: int, height: int) -> dict[str, Any]:
    if not isinstance(action, dict):
        raise GuiError(SCHEMA_UNSUPPORTED, "action must be an object")
    kind = action.get("type")
    if not isinstance(kind, str):
        raise GuiError(SCHEMA_UNSUPPORTED, "action.type must be a string")
    if kind not in _ALL_KNOWN:
        raise GuiError(SCHEMA_UNSUPPORTED, f"unknown action type {kind!r}")
    if kind not in ENVIRONMENT_ACTIONS:
        raise GuiError(
            ACTION_UNAVAILABLE,
            "action is not an M2 sidecar environment input",
            details={"action": kind, "handled_by": "host" if kind in _KNOWN_NONSIDECAR else "unknown"},
        )

    if kind == "move":
        _reject_extra(action, {"type", "x", "y", "ref", "ref_view_id", "ref_bbox"})
        x = _int(action.get("x"), "x")
        y = _int(action.get("y"), "y")
        normalized = {"type": "move", "x": x, "y": y}
    elif kind == "click":
        _reject_extra(action, {"type", "x", "y", "button", "clicks", "ref", "ref_view_id", "ref_bbox"})
        x = _int(action.get("x"), "x")
        y = _int(action.get("y"), "y")
        button = action.get("button", "left")
        if button not in ("left", "middle", "right"):
            raise GuiError(SCHEMA_UNSUPPORTED, "button must be left, middle, or right")
        clicks = _int(action.get("clicks", 1), "clicks", 1, 2)
        normalized = {"type": "click", "x": x, "y": y, "button": button, "clicks": clicks}
    elif kind == "drag":
        _reject_extra(action, {"type", "from", "to", "duration_ms", "steps"})
        source = _point(action.get("from"), "from")
        destination = _point(action.get("to"), "to")
        duration = _int(action.get("duration_ms", 500), "duration_ms", 0, 5000)
        steps = _int(action.get("steps", 12), "steps", 1, 100)
        normalized = {
            "type": "drag",
            "from": source,
            "to": destination,
            "duration_ms": duration,
            "steps": steps,
        }
    elif kind == "scroll":
        _reject_extra(action, {"type", "x", "y", "dx", "dy", "unit"})
        x = _int(action.get("x"), "x")
        y = _int(action.get("y"), "y")
        dx = _int(action.get("dx", 0), "dx", -10000, 10000)
        dy = _int(action.get("dy", 0), "dy", -10000, 10000)
        unit = action.get("unit", "line")
        if unit not in ("line", "pixel"):
            raise GuiError(SCHEMA_UNSUPPORTED, "scroll.unit must be line or pixel")
        normalized = {"type": "scroll", "x": x, "y": y, "dx": dx, "dy": dy, "unit": unit}
    elif kind == "type":
        _reject_extra(action, {"type", "text", "interval_ms"})
        text = action.get("text")
        if not isinstance(text, str) or not text:
            raise GuiError(SCHEMA_UNSUPPORTED, "text must be a non-empty string")
        if len(text) > 500:
            raise GuiError(SCHEMA_UNSUPPORTED, "M2 type is limited to 500 characters")
        if any(ord(ch) >= 127 for ch in text):
            raise GuiError(
                ACTION_UNAVAILABLE,
                "M2 type accepts ASCII only; use paste for CJK/Unicode text",
            )
        interval = _int(action.get("interval_ms", 40), "interval_ms", 0, 1000)
        normalized = {"type": "type", "text": text, "interval_ms": interval}
    elif kind == "paste":
        _reject_extra(action, {"type", "text"})
        text = action.get("text")
        if not isinstance(text, str) or not text:
            raise GuiError(SCHEMA_UNSUPPORTED, "text must be a non-empty string")
        if len(text) > 10000:
            raise GuiError(SCHEMA_UNSUPPORTED, "M2 paste is limited to 10000 characters")
        normalized = {"type": "paste", "text": text}
    elif kind == "key":
        _reject_extra(action, {"type", "mods", "key"})
        key = action.get("key")
        if not isinstance(key, str) or not key:
            raise GuiError(SCHEMA_UNSUPPORTED, "key must be a non-empty string")
        mods = action.get("mods", [])
        if not isinstance(mods, list) or any(not isinstance(m, str) for m in mods):
            raise GuiError(SCHEMA_UNSUPPORTED, "mods must be a string array")
        normalized_mods = sorted({m.lower() for m in mods})
        allowed_mods = {"ctrl", "shift", "alt", "super"}
        if any(m not in allowed_mods for m in normalized_mods):
            raise GuiError(SCHEMA_UNSUPPORTED, "unsupported key modifier")
        normalized = {"type": "key", "mods": normalized_mods, "key": key}
    else:  # pragma: no cover - guarded above
        raise GuiError(ACTION_UNAVAILABLE, f"action {kind} is unavailable")

    if kind in ("move", "click") and "ref" in action:
        ref = action.get("ref")
        if not isinstance(ref, str) or not ref:
            raise GuiError(SCHEMA_UNSUPPORTED, "ref must be a non-empty string")
        normalized["ref"] = ref
        if "ref_view_id" in action:
            if not isinstance(action["ref_view_id"], str) or not action["ref_view_id"]:
                raise GuiError(SCHEMA_UNSUPPORTED, "ref_view_id must be a non-empty string")
            normalized["ref_view_id"] = action["ref_view_id"]
        if "ref_bbox" in action:
            bbox = action["ref_bbox"]
            if not isinstance(bbox, list) or len(bbox) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in bbox):
                raise GuiError(SCHEMA_UNSUPPORTED, "ref_bbox must be four integers")
            normalized["ref_bbox"] = bbox

    if kind in ("move", "click", "scroll"):
        if not (0 <= normalized["x"] < width and 0 <= normalized["y"] < height):
            raise GuiError(
                TRANSFORM_MISMATCH,
                "action coordinate is outside screen_px bounds",
                details={
                    "x": normalized["x"],
                    "y": normalized["y"],
                    "width": width,
                    "height": height,
                },
            )
    if kind == "drag":
        for point in (normalized["from"], normalized["to"]):
            if not (0 <= point["x"] < width and 0 <= point["y"] < height):
                raise GuiError(
                    TRANSFORM_MISMATCH,
                    "drag coordinate is outside screen_px bounds",
                    details={"point": point, "width": width, "height": height},
                )
    return normalized


def action_hash(action: dict[str, Any]) -> str:
    encoded = json.dumps(action, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def channels_for(action: dict[str, Any]) -> set[str]:
    kind = action.get("type")
    if kind in ("move", "click", "drag", "scroll"):
        return {"pointer"}
    if kind in ("type", "key"):
        return {"keyboard"}
    if kind == "paste":
        return {"keyboard", "clipboard"}
    raise GuiError(SCHEMA_UNSUPPORTED, f"no channel mapping for action {kind!r}")
