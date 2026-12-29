#!/usr/bin/env python3
"""Drive one fixed 100-target calibration screen through the M1 sidecar pipeline.

The target app is started out of band on the isolated display. This script
does not inspect the target app's internal state to choose coordinates: the
coordinates come from the synthetic target geometry, and the target's own
pixel-side click log is the oracle. It verifies the full
observe -> action -> lease -> XTest -> post-observe path 100 times.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sidecar.config import Config  # noqa: E402
from sidecar.runtime import SidecarRuntime  # noqa: E402


def load_target_module():
    path = ROOT / "eval" / "tasks" / "m1-targets" / "target_app.py"
    spec = importlib.util.spec_from_file_location("m1_target_app", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def main() -> int:
    display = os.environ.get("GUI_OPERATOR_DISPLAY", os.environ.get("DISPLAY", ":99"))
    target_events = Path(os.environ.get("GUI_TARGET_EVENTS", "/tmp/m1-target-events.jsonl"))
    ready = Path(os.environ.get("GUI_TARGET_READY", "/tmp/m1-target-ready"))
    if not ready.exists():
        raise SystemExit(f"target app is not ready: {ready}")
    module = load_target_module()
    targets = module.TARGETS
    if len(targets) != 100:
        raise SystemExit(f"expected 100 targets, got {len(targets)}")

    data_dir = Path(os.environ.get("GUI_OPERATOR_DATA_DIR", "/tmp/gui-operator-m1-direct"))
    if data_dir.exists():
        # This evidence run is intentionally a fresh sidecar ledger.
        for child in sorted(data_dir.rglob("*"), reverse=True):
            if child.is_file() or child.is_symlink():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        data_dir.rmdir()
    config = Config(
        target_id=os.environ.get("GUI_OPERATOR_TARGET_ID", "vm_linux_0/display_0"),
        display=display,
        width=1280,
        height=800,
        data_dir=data_dir,
        lease_ttl_s=30.0,
        observation_ttl_s=20.0,
        controller_heartbeat_ttl_s=60.0,
        blob_max_bytes=32 * 1024 * 1024,
        click_pre_ms=0,
        click_post_ms=0,
        perception_profile="p1_scaffolded",
        stable_frames=2,
        stable_timeout_ms=3000,
        stable_diff_threshold=0.01,
        require_stable_before_input=True,
        ocr_min_confidence=0.6,
        ocr_max_items=150,
    )
    runtime = SidecarRuntime(config)
    start_time = time.time()
    results: list[dict] = []
    errors: list[dict] = []
    episode = None
    observation = None
    try:
        episode = runtime.episodes.open(
            session_id="m1-direct-injection",
            target_id=config.target_id,
            config_version="gui.config/v0",
            run_profile_draft={
                "schema_version": "gui.run-profile/v0",
                "preset": "graphic",
                "provider": "synthetic",
                "model": "synthetic",
                "perception_profile": "p1_scaffolded",
                "rendering": "scaffolded",
                "visual_purity": "P1",
                "stable_frames": 2,
                "ocr_engine": "rapidocr_onnxruntime",
                "ocr_max_items": 150,
            },
        )
        observation = runtime.episodes.observe(episode_id=episode["episode_id"])
        for index, target in enumerate(targets):
            label = target["display_label"]
            x, y = target["center"]
            record = {
                "index": index + 1,
                "label": label,
                "target_id": target["label"],
                "expected_screen_px": [x, y],
            }
            try:
                received = runtime.pipeline.receive(
                    episode_id=episode["episode_id"],
                    observation_id=observation["observation_id"],
                    client_action_id=f"m1-inject-{label}",
                    action={"type": "click", "x": x, "y": y},
                )
                executed = runtime.pipeline.execute(action_id=received["action_id"])
                observation = executed["observation"]
                record.update(
                    {
                        "action_id": received["action_id"],
                        "state": received.get("state"),
                        "outcome": executed.get("outcome"),
                        "observation_id": observation["observation_id"],
                        "changed": executed.get("changed"),
                        "stable": observation["bundle"]["stability"]["stable"],
                        "visual_purity": observation["bundle"]["visual_purity"],
                    }
                )
            except Exception as exc:  # noqa: BLE001 - the evidence must retain the failure
                record["error"] = f"{type(exc).__name__}: {exc}"
                errors.append(record)
                break
            results.append(record)
            if (index + 1) % 10 == 0:
                print(f"injected {index + 1}/100", flush=True)
    finally:
        if episode is not None:
            try:
                runtime.episodes.close(episode_id=episode["episode_id"], reason="DIRECT_INJECTION_COMPLETE")
            except Exception:
                pass
        runtime.close()

    time.sleep(0.2)
    target_clicks: list[dict] = []
    if target_events.exists():
        for line in target_events.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("kind") == "target_click" and float(event.get("t", 0)) >= start_time:
                target_clicks.append(event)
    clicked_labels = [event.get("label") for event in target_clicks]
    wanted = [target["display_label"] for target in targets]
    missing = sorted(set(wanted) - set(clicked_labels))
    unexpected = sorted(set(clicked_labels) - set(wanted))
    summary = {
        "schema_version": "gui.m1-direct-injection/v0",
        "display": display,
        "resolution": [1280, 800],
        "target_count": len(targets),
        "labels": wanted,
        "config": {
            "perception_profile": config.perception_profile,
            "rendering": config.rendering,
            "visual_purity": config.observation_visual_purity,
            "stable_frames": config.stable_frames,
            "stable_timeout_ms": config.stable_timeout_ms,
            "stable_diff_threshold": config.stable_diff_threshold,
            "ocr_max_items": config.ocr_max_items,
            "ocr_min_confidence": config.ocr_min_confidence,
            "require_stable_before_input": config.require_stable_before_input,
        },
        "actions_recorded": len(results),
        "actions_succeeded": sum(1 for item in results if item.get("error") is None and item.get("outcome") == "EFFECT_OBSERVED"),
        "target_click_events": len(target_clicks),
        "clicked_unique": len(set(clicked_labels)),
        "missing_labels": missing,
        "unexpected_labels": unexpected,
        "target_clicks": target_clicks,
        "actions": results,
        "errors": errors,
        "episode_id": episode["episode_id"] if episode else None,
        "data_dir": str(data_dir),
        "ok": (
            len(results) == 100
            and not errors
            and len(set(clicked_labels)) == 100
            and not missing
            and not unexpected
            and all(item.get("outcome") == "EFFECT_OBSERVED" for item in results)
        ),
    }
    out = ROOT / "reports" / "M1" / "direct-injection.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in (
        "ok", "actions_succeeded", "clicked_unique", "missing_labels", "unexpected_labels"
    )}, ensure_ascii=False), flush=True)
    return 0 if summary["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
