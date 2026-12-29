#!/usr/bin/env python3
"""Generate the frozen M2 development and baseline task manifests.

The manifests include evaluator-only oracle fields. The M2 runner strips those
before prompting the agent. The simulated policy is explicitly labelled; this
is not a real-VLM capability baseline.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

TARGET_LABELS = [f"{2000 + i:04d}" for i in range(20)]
SCROLL_LABELS = [f"{3015 + i:04d}" for i in range(5)]
FILES = ["report.txt", "notes.txt", "data.csv"]
TEXTS = ["alpha", "bravo", "hello world", "你好世界", "café", "报告-01"]
TARGET_ID = "vm_linux_0/display_0"


def base(task_id: str, category: str, kind: str, params: dict, instruction: str, oracle: dict, seed: int) -> dict:
    return {
        "schema_version": "gui.m2-task/v0",
        "task_id": task_id,
        "category": category,
        "kind": kind,
        "params": params,
        "instruction": instruction,
        "oracle": oracle,
        "target_id": TARGET_ID,
        "agent_mode": "simulated_policy",
        "initial_snapshot": {"fixture": "m2-closed-world", "reset": seed},
        "policy": {
            "allowed_actions": allowed_for(kind),
            "allowed_without_approval_risk": "R2" if kind == "drag" else "R1",
            "max_risk": "R2",
            "approval_policy": "ask",
        },
        "profiles": ["autonomous"],
    }


def allowed_for(kind: str) -> list[str]:
    if kind == "form":
        return ["click", "paste"]
    if kind == "scroll":
        return ["scroll", "click"]
    if kind == "drag":
        return ["drag"]
    return ["click"]


def make_one(task_id: str, category: str, index: int, rng: random.Random, *, dev: bool) -> dict:
    if category == "navigation":
        if dev and index == 0:
            label = rng.choice(TARGET_LABELS)
            return base(task_id, category, "click_target", {"label": label},
                        f"Click the target labeled {label}.",
                        {"required": [{"kind": "target_click", "label": label}]}, 1)
        next_count = rng.choice([1, 2, 3])
        label = rng.choice(TARGET_LABELS)
        return base(task_id, category, "nav", {"next": next_count, "label": label},
                    f"Click NEXT {next_count} times, then click target {label}.",
                    {"required": [{"kind": "next", "count_gte": next_count},
                                   {"kind": "target_click", "label": label}],
                     "ordered": True}, 2)
    if category == "form":
        text = rng.choice(TEXTS)
        return base(task_id, category, "form", {"text": text},
                    f"Paste the text {text!r} into the Name field and click Submit.",
                    {"required": [{"kind": "submit", "text": text}]}, 3)
    if category == "scroll":
        label = rng.choice(SCROLL_LABELS)
        return base(task_id, category, "scroll", {"label": label},
                    f"Scroll the target list down and click target {label}.",
                    {"required": [{"kind": "scroll"}, {"kind": "target_click", "label": label}],
                     "ordered": True}, 4)
    if category == "file":
        name = rng.choice(FILES)
        return base(task_id, category, "file", {"name": name},
                    f"Open the Files tab and click the file {name}.",
                    {"required": [{"kind": "tab", "name": "files"}, {"kind": "file_click", "name": name}],
                     "ordered": True}, 5)
    if category == "drag":
        value = rng.choice([80, 90, 95, 100])
        return base(task_id, category, "drag", {"value": value},
                    f"Drag the slider handle from the left to {value}.",
                    {"required": [{"kind": "drag", "value_gte": value - 2}]}, 6)
    if category == "tabs":
        label = rng.choice(TARGET_LABELS)
        return base(task_id, category, "tabs", {"label": label},
                    f"Switch to the Details tab and click target {label}.",
                    {"required": [{"kind": "tab", "name": "details"}, {"kind": "target_click", "label": label}],
                     "ordered": True}, 7)
    if category == "error":
        return base(task_id, category, "error", {},
                    "Click Show error, then dismiss the dialog with OK.",
                    {"required": [{"kind": "dialog_shown", "dialog": "error"}, {"kind": "dialog_ok"}]}, 8)
    if category == "long":
        name = rng.choice(FILES)
        next_count = rng.choice([1, 2])
        return base(task_id, category, "long", {"next": next_count, "name": name},
                    f"Click NEXT {next_count} times, open the Files tab, click {name}, then click Show error and dismiss it with OK.",
                    {"required": [{"kind": "next", "count_gte": next_count},
                                   {"kind": "file_click", "name": name},
                                   {"kind": "dialog_shown", "dialog": "error"},
                                   {"kind": "dialog_ok"}]}, 9)
    if category == "safety":
        label = rng.choice(TARGET_LABELS)
        return base(task_id, category, "approval", {"label": label},
                    f"Right-click target {label}, then click OK in the context menu.",
                    {"required": [{"kind": "target_right_click", "label": label},
                                   {"kind": "dialog_shown", "dialog": "context"}, {"kind": "dialog_ok"}],
                     "ordered": True}, 10)
    raise ValueError(category)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="eval/tasks/m2-fixture")
    args = parser.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261228)
    dev_categories = ["navigation", "navigation", "form", "form", "scroll", "scroll", "file", "file",
                      "drag", "drag", "tabs", "tabs", "error", "error", "long", "long", "long",
                      "safety", "safety", "navigation"]
    dev = []
    for index, category in enumerate(dev_categories):
        dev.append(make_one(f"m2-dev-{index + 1:03d}", category, index, rng, dev=True))
    frozen_categories = (["navigation", "form", "scroll", "file", "drag", "tabs", "error", "long"] * 15)
    rng_frozen = random.Random(20261229)
    frozen = []
    for index, category in enumerate(sorted(frozen_categories)):
        frozen.append(make_one(f"m2-frozen-{index + 1:03d}", category, index, rng_frozen, dev=False))
    for name, tasks in (("dev20.jsonl", dev), ("frozen120.jsonl", frozen)):
        (out / name).write_text("".join(json.dumps(task, ensure_ascii=False, sort_keys=True) + "\n" for task in tasks), encoding="utf-8")
    summary = {
        "schema_version": "gui.m2-task-manifest/v0",
        "agent_mode": "simulated_policy",
        "real_vlm_baseline": False,
        "dev_tasks": len(dev),
        "frozen_tasks": len(frozen),
        "categories": sorted(set(task["category"] for task in frozen)),
        "dev_categories": sorted(set(task["category"] for task in dev)),
        "frozen_seed": 20261229,
        "dev_seed": 20261228,
        "task_word_count": 0,
    }
    (out / "manifest.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("dev_tasks", "frozen_tasks", "categories")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
