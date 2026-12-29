#!/usr/bin/env python3
"""M2-T09 live probe: the gateway's XTEST input is ignored, non-XTEST input gates the target.

This is the automated portion of the X11 human-input gate. A real physical
keyboard/mouse check remains in the human-only closeout checklist; this probe
records that boundary rather than pretending to have performed it.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sidecar.config import Config  # noqa: E402
from sidecar.human_input import HUMAN_EVENT_KINDS, RawHumanInput, parse_raw_event  # noqa: E402
from sidecar.runtime import SidecarRuntime  # noqa: E402
from Xlib import X, XK, display as xdisplay  # noqa: E402
from Xlib.ext import xtest  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--display", default=os.environ.get("M2_DISPLAY", ":99"))
    parser.add_argument("--width", type=int, default=int(os.environ.get("M2_WIDTH", "1280")))
    parser.add_argument("--height", type=int, default=int(os.environ.get("M2_HEIGHT", "800")))
    parser.add_argument("--out", default=str(ROOT / "reports" / "M2" / "human-input.json"))
    args = parser.parse_args()

    import tempfile
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    state_dir = Path(tempfile.mkdtemp(prefix="m2-human-input-"))
    os.environ.update({
        "GUI_OPERATOR_DISPLAY": args.display,
        "GUI_OPERATOR_WIDTH": str(args.width),
        "GUI_OPERATOR_HEIGHT": str(args.height),
        "GUI_OPERATOR_DATA_DIR": str(state_dir),
        "GUI_OPERATOR_PERCEPTION_PROFILE": "p0_raw",
        "GUI_OPERATOR_HUMAN_INPUT_MONITOR": "1",
    })
    config = Config.from_env(require_token=False)
    runtime = SidecarRuntime(config)
    result: dict = {
        "schema_version": "gui.m2-human-input-evidence/v0",
        "backend": "xinput2_raw",
        "display": args.display,
        "probe_state_dir": str(state_dir),
        "physical_human_verification": "pending_human",
    }
    try:
        status = runtime.human_input.status()
        result["monitor_start"] = status
        if not status.get("active"):
            raise SystemExit(f"human input monitor did not start: {status}")
        episode = runtime.dispatch("episode.open", {
            "session_id": "m2-human-input-probe",
            "target_id": config.target_id,
            "run_profile_draft": {"test": True},
            "config_version": "gui.config/v0",
        })
        episode_id = episode["episode_id"]
        result["episode_id"] = episode_id
        result["target_before"] = runtime.ledger.get_target(config.target_id)["control_state"]

        # Generate gateway-equivalent XTEST input. Raw events carry the XTEST
        # slave source ids, which the monitor must ignore.
        probe_display = xdisplay.Display(args.display)
        xtest.fake_input(probe_display, X.MotionNotify, x=max(1, args.width // 2), y=max(1, args.height // 2))
        probe_display.sync()
        xtest.fake_input(probe_display, X.ButtonPress, detail=1)
        probe_display.sync()
        xtest.fake_input(probe_display, X.ButtonRelease, detail=1)
        probe_display.sync()
        keycode = probe_display.keysym_to_keycode(XK.string_to_keysym("a"))
        xtest.fake_input(probe_display, X.KeyPress, detail=keycode)
        probe_display.sync()
        xtest.fake_input(probe_display, X.KeyRelease, detail=keycode)
        probe_display.sync()
        probe_display.close()
        time.sleep(0.6)
        result["after_xtest"] = {
            "monitor": runtime.human_input.status(),
            "target_state": runtime.ledger.get_target(config.target_id)["control_state"],
        }
        result["xtest_ignored"] = (
            result["after_xtest"]["monitor"].get("ignored_xtest_events", 0) >= 3
            and result["after_xtest"]["target_state"] == "AGENT_ACTIVE"
        )

        # Directly feed a raw XInput2 event with a real non-XTEST device id.
        # This validates the non-XTEST branch end to end without pretending a
        # synthetic event proves a physical human was present.
        names = runtime.human_input._device_names
        ignored = set(runtime.human_input.status().get("ignored_sources", []))
        physical_source = next((device_id for device_id in sorted(names) if device_id not in ignored and device_id not in (0, 1, 2, 3)), 15)
        raw = struct.pack("<HIIHH", 2, int(time.time() * 1000) % (2**32), 1, physical_source, 0) + b"\x00" * 14
        parsed = parse_raw_event(15, raw)
        result["non_xtest_injection"] = {
            "kind": "button_press",
            "source_id": physical_source,
            "source_device_name": names.get(physical_source, "unknown"),
            "parsed": parsed.to_json() if parsed else None,
            "physical_human_event": False,
            "note": "raw-event branch validation; real physical input remains a human-only check",
        }
        runtime.human_input.feed_raw_event(15, raw)
        time.sleep(0.2)
        result["after_non_xtest"] = {
            "monitor": runtime.human_input.status(),
            "target_state": runtime.ledger.get_target(config.target_id)["control_state"],
            "final_autonomy": runtime.ledger.final_autonomy(episode_id),
            "assistance_events": runtime.ledger.same_episode_assistance(episode_id),
            "human_input_audit": [
                {"kind": row["kind"], "payload": json.loads(row["payload_json"])}
                for row in runtime.ledger.audit_events(episode_id)
                if row["kind"].startswith("human_input.")
            ],
        }
        result["non_xtest_triggered"] = (
            result["after_non_xtest"]["target_state"] == "HUMAN_ACTIVE"
            and result["after_non_xtest"]["final_autonomy"] == "assisted_takeover"
        )
        result["ok"] = bool(result["xtest_ignored"] and result["non_xtest_triggered"])
        result["human_only_remaining"] = [
            "Press a physical keyboard key and move a physical mouse on the target display while an Agent episode is active; verify HUMAN_ACTIVE and assisted_takeover.",
        ]
    finally:
        try:
            runtime.close()
        except Exception:
            pass
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"ok": result.get("ok"), "xtest_ignored": result.get("xtest_ignored"),
                      "non_xtest_triggered": result.get("non_xtest_triggered"),
                      "out": str(out_path)}))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
