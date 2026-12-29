"""Non-Gateway physical X11 human input detection (M2-T09).

The sidecar's own actuator injects input through the XTEST extension.  XInput2
raw events expose the source slave device, so an event from any non-XTEST
source is a human/OS input that must suspend the agent target independently of
the Host or the target application.  This monitor never sends input and has no
Host RPC dependency.
"""

from __future__ import annotations

import select
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from Xlib import X, display as xdisplay
from Xlib.ext import xinput

from .errors import GuiError

# X11 GenericEvent wire type (the Xlib export intentionally omits the constant).
GENERIC_EVENT = 35
RAW_EVENT_KINDS = {
    13: "key_press",
    14: "key_release",
    15: "button_press",
    16: "button_release",
    17: "motion",
}
HUMAN_EVENT_KINDS = frozenset({"key_press", "button_press", "motion"})


@dataclass(frozen=True)
class RawHumanInput:
    kind: str
    device_id: int
    source_id: int
    detail: int
    time_ms: int

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "device_id": self.device_id,
            "source_id": self.source_id,
            "detail": self.detail,
            "time_ms": self.time_ms,
        }


def parse_raw_event(evtype: int, data: bytes) -> RawHumanInput | None:
    """Decode the XInput2 raw-event payload (device/time/detail/source)."""
    kind = RAW_EVENT_KINDS.get(int(evtype))
    if kind is None or len(data) < 16:
        return None
    device_id, time_ms, detail, source_id, _valuators_len = struct.unpack_from("<HIIHH", data, 0)
    return RawHumanInput(
        kind=kind,
        device_id=int(device_id),
        source_id=int(source_id),
        detail=int(detail),
        time_ms=int(time_ms),
    )


def xtest_source_ids(display: Any) -> set[int]:
    """Find the XTEST slave devices whose input must not be treated as human."""
    ids: set[int] = set()
    for device_id in range(0, 128):
        try:
            reply = display.xinput_query_device(device_id)
        except Exception:
            continue
        for device in getattr(reply, "devices", []):
            name = str(getattr(device, "name", ""))
            if "XTEST" in name.upper():
                ids.add(int(getattr(device, "deviceid", device_id)))
    return ids


def device_names(display: Any) -> dict[int, str]:
    names: dict[int, str] = {}
    for device_id in range(0, 128):
        try:
            reply = display.xinput_query_device(device_id)
        except Exception:
            continue
        for device in getattr(reply, "devices", []):
            names[int(getattr(device, "deviceid", device_id))] = str(getattr(device, "name", "unknown"))
    return names


class X11HumanInputMonitor:
    """Watch raw XInput2 events and gate the target for true human input."""

    def __init__(
        self,
        runtime: Any,
        *,
        display_name: str | None = None,
        ignore_source_ids: set[int] | None = None,
        on_human_input: Callable[[RawHumanInput], Any] | None = None,
        poll_s: float = 0.05,
    ) -> None:
        self.runtime = runtime
        self.config = runtime.config
        self.display_name = self.config.display if display_name is None else display_name
        self._ignore_source_ids = set(ignore_source_ids or set())
        self._on_human_input = on_human_input
        self.poll_s = max(0.01, float(poll_s))
        self._display: Any = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._trigger_lock = threading.Lock()
        self._status: dict[str, Any] = {
            "enabled": False,
            "active": False,
            "backend": "xinput2_raw",
            "display": self.display_name,
            "ignored_sources": sorted(self._ignore_source_ids),
            "detections": 0,
            "ignored_xtest_events": 0,
            "last_detection": None,
            "reason": "not started",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {**self._status, "ignored_sources": list(self._status.get("ignored_sources", []))}

    def _set_status(self, **values: Any) -> None:
        with self._lock:
            self._status.update(values)

    def start(self) -> dict[str, Any]:
        if not getattr(self.config, "human_input_monitor", True):
            self._set_status(enabled=False, active=False, reason="disabled by GUI_OPERATOR_HUMAN_INPUT_MONITOR")
            return self.status()
        if not self.display_name:
            self._set_status(enabled=False, active=False, reason="no X11 display configured")
            return self.status()
        try:
            self._display = xdisplay.Display(self.display_name)
            major = self._display.query_extension(xinput.extname).major_opcode
            self._xinput_major = int(major)
            self._ignore_source_ids |= xtest_source_ids(self._display)
            self._device_names = device_names(self._display)
            mask = (
                xinput.RawKeyPressMask
                | xinput.RawButtonPressMask
                | xinput.RawMotionMask
            )
            self._display.screen().root.xinput_select_events([(xinput.AllMasterDevices, mask)])
            self._display.sync()
        except Exception as exc:  # noqa: BLE001 - capability failure is recorded, not hidden
            self._display = None
            self._set_status(
                enabled=False,
                active=False,
                reason=f"XInput2 monitor unavailable: {type(exc).__name__}: {exc}",
            )
            return self.status()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gui-human-input", daemon=True)
        self._thread.start()
        self._set_status(
            enabled=True,
            active=True,
            reason="listening for non-XTEST X11 raw input",
            ignored_sources=sorted(self._ignore_source_ids),
            start_time_ms=int(time.time() * 1000),
        )
        return self.status()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=1.0)
        display, self._display = self._display, None
        if display is not None:
            try:
                display.close()
            except Exception:
                pass
        self._set_status(active=False, reason="stopped")

    def _run(self) -> None:
        display = self._display
        if display is None:
            return
        try:
            while not self._stop.is_set():
                try:
                    ready, _, _ = select.select([display.fileno()], [], [], self.poll_s)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                # next_event can block only if select missed a spurious wakeup;
                # the X connection is local and the stop path closes it.
                event = display.next_event()
                self._handle_event(event)
                while display.pending_events():
                    self._handle_event(display.next_event())
        except Exception as exc:  # noqa: BLE001 - keep monitor failure visible in status
            if not self._stop.is_set():
                self._set_status(active=False, reason=f"monitor stopped: {type(exc).__name__}: {exc}")

    def _handle_event(self, event: Any) -> bool:
        if getattr(event, "type", None) != GENERIC_EVENT:
            return False
        if getattr(event, "extension", None) != getattr(self, "_xinput_major", None):
            return False
        return self.feed_raw_event(int(getattr(event, "evtype", -1)), getattr(event, "data", b""))

    def feed_raw_event(self, evtype: int, data: bytes) -> bool:
        """Process one raw event; returns True when it is a human trigger."""
        parsed = parse_raw_event(evtype, data)
        if parsed is None or parsed.kind not in HUMAN_EVENT_KINDS:
            return False
        if parsed.source_id in self._ignore_source_ids:
            with self._lock:
                self._status["ignored_xtest_events"] += 1
            return False
        self._trigger(parsed)
        return True

    def _trigger(self, event: RawHumanInput) -> None:
        episodes = self.runtime.episodes
        target_id = self.config.target_id
        # Only an active Agent episode is interrupted.  Idle desktop use must
        # not leave a target permanently human-owned for the next Agent run.
        if self.runtime.ledger.active_episode(target_id) is None:
            return
        with self._trigger_lock:
            episode = self.runtime.ledger.active_episode(target_id)
            if episode is None:
                return
            target = self.runtime.ledger.get_target(target_id) or {}
            if target.get("control_state") == "HUMAN_ACTIVE":
                return
            name = getattr(self, "_device_names", {}).get(event.source_id, "unknown")
            reason = f"physical X11 {event.kind} from source {event.source_id} ({name})"
            started = time.monotonic()
            detected_ms = int(time.time() * 1000)
            callback = self._on_human_input
            result: dict[str, Any]
            try:
                if callback is not None:
                    result = callback(event)
                else:
                    result = episodes.human_active(
                        target_id=target_id,
                        reason=reason,
                        takeover_ref="x11_human_input",
                        source="x11_input",
                        actor="human",
                    )
                latency_ms = round((time.monotonic() - started) * 1000.0, 3)
                self.runtime.ledger.append_audit(
                    "human_input.detected",
                    {
                        **event.to_json(),
                        "source_device_name": name,
                        "takeover_ref": "x11_human_input",
                        "takeover_latency_ms": latency_ms,
                        "detected_at_ms": detected_ms,
                        "target_state": result.get("control_state", "HUMAN_ACTIVE"),
                    },
                    episode_id=episode["id"],
                )
                with self._lock:
                    self._status["detections"] += 1
                    self._status["last_detection"] = {
                        **event.to_json(),
                        "source_device_name": name,
                        "takeover_latency_ms": latency_ms,
                        "detected_at_ms": detected_ms,
                    }
            except GuiError as exc:
                self.runtime.ledger.append_audit(
                    "human_input.detect_error",
                    {**event.to_json(), "source_device_name": name, "error": str(exc), "code": getattr(exc, "code", None)},
                    episode_id=episode["id"],
                )
            except Exception as exc:  # noqa: BLE001
                self.runtime.ledger.append_audit(
                    "human_input.detect_error",
                    {**event.to_json(), "source_device_name": name, "error": f"{type(exc).__name__}: {exc}"},
                    episode_id=episode["id"],
                )
