#!/usr/bin/env python3
"""M0 fixed-target X11 smoke: 10 independent click trials plus text input."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sidecar.config import Config  # noqa: E402
from sidecar.runtime import SidecarRuntime  # noqa: E402


def count_events(path: Path, kind: str) -> int:
    if not path.exists():
        return 0
    count = 0
    for line in path.read_text().splitlines():
        try:
            if json.loads(line).get("kind") == kind:
                count += 1
        except json.JSONDecodeError:
            continue
    return count


def click(runtime: SidecarRuntime, session: str, x: int, y: int) -> dict:
    episode = runtime.dispatch(
        "episode.open",
        {
            "session_id": session,
            "target_id": runtime.config.target_id,
            "config_version": "gui.config/v0",
            "run_profile_draft": {"test": True},
        },
    )
    observation = runtime.dispatch("observe.get", {"episode_id": episode["episode_id"]})
    action = runtime.dispatch(
        "act.receive",
        {
            "episode_id": episode["episode_id"],
            "observation_id": observation["observation_id"],
            "client_action_id": f"{session}-click",
            "action": {"type": "click", "x": x, "y": y, "button": "left", "clicks": 1},
        },
    )
    result = runtime.dispatch("act.execute", {"action_id": action["action_id"]})
    runtime.dispatch("episode.close", {"episode_id": episode["episode_id"]})
    return result


def type_and_read(runtime: SidecarRuntime, session: str, events: Path) -> dict:
    episode = runtime.dispatch(
        "episode.open",
        {
            "session_id": session,
            "target_id": runtime.config.target_id,
            "config_version": "gui.config/v0",
            "run_profile_draft": {"test": True},
        },
    )
    observation = runtime.dispatch("observe.get", {"episode_id": episode["episode_id"]})
    steps = [
        {"type": "click", "x": 400, "y": 365, "button": "left", "clicks": 1},
        {"type": "type", "text": "hello"},
        {"type": "click", "x": 220, "y": 550, "button": "left", "clicks": 1},
    ]
    for index, payload in enumerate(steps):
        action = runtime.dispatch(
            "act.receive",
            {
                "episode_id": episode["episode_id"],
                "observation_id": observation["observation_id"],
                "client_action_id": f"{session}-{index}",
                "action": payload,
            },
        )
        result = runtime.dispatch("act.execute", {"action_id": action["action_id"]})
        observation = result["observation"]
    runtime.dispatch("episode.close", {"episode_id": episode["episode_id"]})
    read_text = None
    for line in events.read_text().splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("kind") == "read_click":
            read_text = item.get("text")
    return {"read_text": read_text}


def main() -> int:
    events = Path(os.environ.get("GUI_TARGET_EVENTS", "/tmp/gui-target-events.jsonl"))
    before = count_events(events, "start_click")
    runtime = SidecarRuntime(Config.from_env(require_token=False))
    outcomes: list[str] = []
    try:
        for index in range(10):
            result = click(runtime, f"smoke-click-{index}", 250, 185)
            outcomes.append(result["outcome"])
            time.sleep(0.05)
        time.sleep(0.2)
        after = count_events(events, "start_click")
        text = type_and_read(runtime, "smoke-text", events)
        summary = {
            "click_trials": 10,
            "click_successes": sum(1 for outcome in outcomes if outcome == "EFFECT_OBSERVED"),
            "target_event_delta": after - before,
            "text_readback": text["read_text"],
            "target_events_path": str(events),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        ok = (
            summary["click_successes"] >= 8
            and summary["target_event_delta"] == summary["click_successes"]
            and summary["text_readback"] == "hello"
        )
        return 0 if ok else 1
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
