#!/usr/bin/env python3
"""Actual trial-level interleaved paired pilot for M4.

Each task/rep runs both profiles as independent DSH processes; the profile order
is deterministically randomized per trial (AB/BA), and each run starts/resets its
own target fixture. This closes the trial-level-order limitation of the earlier
profile-blocked batch pilot for the tested slice. It is still a reduced
simulated-policy pilot, not real-VLM capability or the full 120 paired run.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK_FILE = ROOT / "eval" / "ablations" / "m3" / "frozen-slice8.jsonl"
OUT = Path(os.environ.get("M4_TRIAL_PAIR_OUT", str(ROOT / "reports" / "M4" / "trial-pair")))


def read_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def order_for(task_id: str, rep: int) -> str:
    digest = hashlib.sha256(f"m4-pair-order:{task_id}:{rep}".encode()).hexdigest()
    return "graphic_first" if int(digest[:8], 16) % 2 == 0 else "command_first"


def run_profile(profile: str, task_file: Path, label: str, port: int, out_dir: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "M2_CLEAN_STATE": "1", "M2_WORKERS": "1", "M2_REPS": "1", "M2_LIMIT": "0",
        "M2_PERCEPTION_PROFILE": "p1_scaffolded", "M2_TIPS_VERSION": "v1",
        "M2_HISTORY_IMAGES": "2", "M2_TOOL_RESULT_WINDOW": "8", "M2_COMPRESS_EVERY": "8",
        "M2_BUNDLE_ALLOWANCE": "6000", "M2_TASK_PROVIDER": "m2sim",
        "M2_EXPOSURE_PROVIDER": "m2sim", "M2_SIM_APPROVAL": "allowed-once",
        "M2_DISPLAY": os.environ.get("M4_TRIAL_PAIR_DISPLAY", ":99"), "M2_PORT": str(port), "M2_OUT_DIR": str(out_dir),
        "M4_CLEAN_STATE": "1", "M4_REPS": "1", "M4_LIMIT": "0",
        "M4_TASK_PROVIDER": "m2sim", "M4_TASK_MODEL": "m2-sim-policy",
        "M4_DISPLAY": os.environ.get("M4_TRIAL_PAIR_DISPLAY", ":99"), "M4_PORT": str(port), "M4_OUT_DIR": str(out_dir),
    })
    if profile == "graphic":
        script = ROOT / "scripts" / "m2_run_sim.sh"
    else:
        script = ROOT / "scripts" / "m4_run_command.sh"
    command_args = [str(task_file), label] if profile == "graphic" else [label, str(task_file)]
    proc = subprocess.run(["bash", str(script), *command_args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise SystemExit(f"{profile} trial failed rc={proc.returncode}: {proc.stdout[-1000:]} {proc.stderr[-1000:]}")
    if profile == "graphic":
        rows = read_jsonl(out_dir / "trials.jsonl")
    else:
        rows = read_jsonl(out_dir / "command-trials.jsonl")
    if len(rows) != 1:
        raise SystemExit(f"{profile} expected 1 trial, got {len(rows)} in {out_dir}")
    return rows[0]


def main():
    tasks = read_jsonl(TASK_FILE)
    reps = int(os.environ.get("M4_TRIAL_PAIR_REPS", "1"))
    limit = int(os.environ.get("M4_TRIAL_PAIR_LIMIT", "0"))
    if limit > 0:
        tasks = tasks[:limit]
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    index = 0
    for task in tasks:
        for rep in range(reps):
            order = order_for(task["task_id"], rep)
            with tempfile.TemporaryDirectory(prefix="m4-pair-task-") as temp:
                task_file = Path(temp) / "task.jsonl"
                task_file.write_text(json.dumps(task) + "\n")
                sequence = ["graphic", "command"] if order == "graphic_first" else ["command", "graphic"]
                pair = {"task_id": task["task_id"], "category": task["category"], "rep": rep,
                        "pair_index": index, "pair_order": sequence, "order_label": order}
                for position, profile in enumerate(sequence, start=1):
                    label = f"trial-pair-{index}-{profile}"
                    out_dir = OUT / "trials" / f"trial-{index}-{profile}"
                    row = run_profile(profile, task_file, label, int(os.environ.get("M4_TRIAL_PAIR_PORT_BASE", "3090")) + (index % 3), out_dir)
                    pair[f"{profile}_success"] = bool(row.get("success"))
                    pair[f"{profile}_oracle_ok"] = bool(row.get("oracle_ok"))
                    pair[f"{profile}_record"] = row
                    pair[f"{profile}_position"] = position
                rows.append(pair)
            index += 1
    (OUT / "trial-pairs.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    summary = {
        "schema_version": "gui.m4-trial-pair-summary/v0",
        "status": "trial-level-interleaved-reduced-pilot",
        "task_file": "eval/ablations/m3/frozen-slice8.jsonl",
        "reps": reps, "tasks": len(tasks), "pairs": len(rows),
        "order_counts": {label: sum(1 for row in rows if row["order_label"] == label) for label in ("graphic_first", "command_first")},
        "graphic_success": sum(1 for row in rows if row["graphic_success"]),
        "command_success": sum(1 for row in rows if row["command_success"]),
        "observed_gap": (sum(1 for row in rows if row["command_success"]) - sum(1 for row in rows if row["graphic_success"])) / len(rows) if rows else None,
        "limitations": ["reduced frozen slice, not full 120", "simulated policy, not real-VLM", "separate DSH processes/targets per trial; no cross-profile memory"],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
