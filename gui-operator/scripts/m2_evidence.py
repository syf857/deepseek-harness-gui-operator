#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter, defaultdict
from pathlib import Path


def read_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def summarize(records, expected_tasks, label):
    tasks = {r["task_id"] for r in records}
    reps = sorted({r["rep"] for r in records})
    passes = [r for r in records if r.get("success") is True]
    bycat = defaultdict(lambda: {"n": 0, "pass": 0, "approvals": 0, "assisted": 0})
    for record in records:
        bucket = bycat[record.get("category") or "unknown"]
        bucket["n"] += 1
        bucket["pass"] += 1 if record.get("success") is True else 0
        bucket["approvals"] += int(record.get("approval_asked") or 0)
        bucket["assisted"] += 1 if record.get("final_autonomy") not in (None, "agent_only") else 0
    return {
        "label": label,
        "records": len(records),
        "tasks": len(tasks),
        "expected_tasks": expected_tasks,
        "reps": reps,
        "repetitions": len(reps),
        "successes": len(passes),
        "pass_at_1": (len(passes) / len(records)) if records else None,
        "timed_out": sum(1 for r in records if r.get("timed_out")),
        "errors": sorted({r.get("error", {}).get("message") for r in records if r.get("error")}),
        "approval_asked": sum(int(r.get("approval_asked") or 0) for r in records),
        "approval_allowed": sum(int(r.get("approval_allowed") or 0) for r in records),
        "approval_rejected": sum(int(r.get("approval_rejected") or 0) for r in records),
        "assisted_records": sum(1 for r in records if r.get("final_autonomy") not in (None, "agent_only")),
        "final_autonomy": dict(Counter(str(r.get("final_autonomy")) for r in records)),
        "by_category": {key: value for key, value in sorted(bycat.items())},
        "mean_model_steps": (sum(int(r.get("model_steps") or 0) for r in records) / len(records)) if records else None,
        "mean_tool_calls": (sum(len(r.get("tool_calls") or []) for r in records) / len(records)) if records else None,
        "task_set_complete": len(tasks) == expected_tasks and len(reps) == 3,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reports-dir", required=True)
    parser.add_argument("--dev", default="raw/dev20/trials.jsonl")
    parser.add_argument("--frozen", default="raw/frozen120/trials.jsonl")
    parser.add_argument("--real-dev", default="raw/real-dev20-w2/trials.jsonl")
    args = parser.parse_args()
    reports = Path(args.reports_dir)
    dev = read_jsonl(reports / args.dev)
    frozen = read_jsonl(reports / args.frozen)
    real_dev_path = reports / args.real_dev
    real_dev = read_jsonl(real_dev_path) if real_dev_path.exists() else []
    metrics = {
        "schema_version": "gui.m2-metrics/v0",
        "generated_at": "2026-12-28T00:00:00Z",
        "agent_mode": "simulated_policy",
        "real_vlm_baseline": False,
        "perception_profile": "p0_raw",
        "runner": {
            "session_controller": "DSH 0.2.2-rc.2 real session-controller",
            "host": "real gui-operator Host tool/Safety/Approval",
            "sidecar": "real Python sidecar/WAL/X11 input",
            "target": "closed-world deterministic Tk fixture",
            "approval_answerer": "simulated human answerer",
            "model": "local deterministic simulated policy provider",
            "workers": 8,
        },
        "caveat": "Simulated-policy runner/oracle/safety evidence; NOT a real-VLM capability baseline. Real-VLM approval and context are covered by reports/M2/raw/real-approval and real-context.",
        "dev20": summarize(dev, 20, "dev20"),
        "frozen120": summarize(frozen, 120, "frozen120"),
        "real_vlm_dev20": summarize(real_dev, 20, "real-dev20") if real_dev else None,
        "real_vlm_m2": {
            "approval": "reports/M2/raw/real-approval",
            "context": "reports/M2/raw/real-context",
        },
        "task_manifest": {
            "dev20": "eval/tasks/m2-fixture/dev20.jsonl",
            "frozen120": "eval/tasks/m2-fixture/frozen120.jsonl",
            "manifest": "eval/tasks/m2-fixture/manifest.json",
        },
    }
    (reports / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    shutil.copyfile(reports / args.dev, reports / "dev20.jsonl")
    shutil.copyfile(reports / args.frozen, reports / "frozen120.jsonl")
    print(json.dumps({
        "dev20": metrics["dev20"]["records"],
        "dev20_pass": metrics["dev20"]["successes"],
        "frozen120": metrics["frozen120"]["records"],
        "frozen120_pass": metrics["frozen120"]["successes"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
