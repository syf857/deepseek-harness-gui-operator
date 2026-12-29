#!/usr/bin/env python3
"""Aggregate the pre-registered M3 reduced frozen-slice ablation.

First rep is primary; repeats are secondary. Simulated-policy only: this is not
real-VLM capability pass@1.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "M3"
CONFIGS = ["p1_baseline", "p0_raw", "p1_no_tips", "p1_history1"]


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summarize(rows):
    tasks = sorted({row["task_id"] for row in rows})
    first = [row for row in rows if int(row.get("rep", 0)) == 0]
    by_category = defaultdict(lambda: {"n": 0, "pass": 0, "timed_out": 0})
    for row in rows:
        cat = row.get("category") or "unknown"
        by_category[cat]["n"] += 1
        by_category[cat]["pass"] += 1 if row.get("success") else 0
        by_category[cat]["timed_out"] += 1 if row.get("timed_out") else 0
    return {
        "records": len(rows),
        "tasks": len(tasks),
        "reps": sorted({int(row.get("rep", 0)) for row in rows}),
        "successes": sum(1 for row in rows if row.get("success")),
        "pass_at_1": (sum(1 for row in rows if row.get("success")) / len(rows)) if rows else None,
        "first_rep": {
            "records": len(first),
            "successes": sum(1 for row in first if row.get("success")),
            "pass_at_1": (sum(1 for row in first if row.get("success")) / len(first)) if first else None,
        },
        "timed_out": sum(1 for row in rows if row.get("timed_out")),
        "by_category": dict(sorted(by_category.items())),
        "approval_asked": sum(int(row.get("approval_asked") or 0) for row in rows),
        "approval_allowed": sum(int(row.get("approval_allowed") or 0) for row in rows),
        "final_autonomy": dict(Counter(row.get("final_autonomy") or "unknown" for row in rows)),
        "mean_model_steps": round(sum(int(row.get("model_steps") or 0) for row in rows) / len(rows), 3) if rows else None,
        "mean_tool_calls": round(sum(len(row.get("tool_calls") or []) for row in rows) / len(rows), 3) if rows else None,
        "error_kinds": dict(Counter((row.get("error") or {}).get("code") if isinstance(row.get("error"), dict) else row.get("error") for row in rows if row.get("error"))),
    }


def budget_summary(config_id: str) -> dict:
    chunk_dir = REPORTS / "raw" / "ablations" / config_id / "chunks"
    grants = 0
    drops = Counter()
    statuses = Counter()
    usage = 0
    usage_tokens = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "missing": 0}
    for ledger in sorted(chunk_dir.glob("chunk-*/ledger.sqlite3")):
        conn = sqlite3.connect(ledger)
        try:
            for (status, plan_json) in conn.execute("SELECT status,plan_json FROM budget_grants"):
                grants += 1
                statuses[status] += 1
                plan = json.loads(plan_json or "{}")
                for item in plan.get("dropped", []):
                    drops[item.get("slot") or "unknown"] += 1
            usage += conn.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]
            for (inp, out, total) in conn.execute("SELECT input_tokens,output_tokens,total_tokens FROM usage_events"):
                usage_tokens["input_tokens"] += int(inp or 0)
                usage_tokens["output_tokens"] += int(out or 0)
                usage_tokens["total_tokens"] += int(total or 0)
                if inp is None or out is None:
                    usage_tokens["missing"] += 1
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return {"grants": grants, "statuses": dict(statuses), "dropped_slots": dict(drops),
            "usage_events": usage, "usage_tokens": usage_tokens}


def main():
    configs = json.loads((ROOT / "eval" / "ablations" / "m3" / "configs.json").read_text())
    result = {}
    for config_id in CONFIGS:
        rows = read_jsonl(REPORTS / "raw" / "ablations" / config_id / "trials.jsonl")
        result[config_id] = summarize(rows)
        result[config_id]["budget"] = budget_summary(config_id)
        result[config_id]["config"] = next((item for item in configs["configs"] if item["id"] == config_id), None)
    baseline = result["p1_baseline"]
    def delta(key, metric="pass_at_1"):
        left = baseline.get(metric)
        right = result[key].get(metric)
        if left is None or right is None:
            return None
        return round(right - left, 4)
    report = {
        "schema_version": "gui.m3-ablation-report/v0",
        "status": "complete" if all(result[c]["records"] for c in CONFIGS) else "partial",
        "scope": "reduced pre-registered frozen-slice simulated-policy ablation",
        "pre_registration": "reports/M3/ablations/pre-registration.json",
        "slice": "eval/ablations/m3/frozen-slice8.jsonl",
        "configs_file": "eval/ablations/m3/configs.json",
        "primary_analysis": "first rep per task is primary; all reps are reported separately",
        "not_real_vlm": "These are simulated-policy trials and are NOT autonomous VLM pass@1 evidence.",
        "configs": result,
        "observed_deltas_vs_p1_baseline": {
            "p0_raw_pass_at_1": delta("p0_raw"),
            "p1_no_tips_pass_at_1": delta("p1_no_tips"),
            "p1_history1_pass_at_1": delta("p1_history1"),
        },
        "limits": [
            "Reduced 8-task stratified slice per user test-volume direction; not the full 120 set.",
            "Simulated policy does not read the tips section, so the tips config is a prompt/configuration plumbing check, not a VLM-behavior effect.",
            "Provider usage is not supplied by the simulated policy; no token cost is claimed for these trials.",
            "No test detail was used to tune the frozen configs.",
            "P2 grounding was not delivered and has no comparison row.",
        ],
        "access_log": "reports/M3/ablations/access-log.jsonl",
    }
    out = REPORTS / "ablations" / "report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "configs": {k: result[k]["successes"] for k in CONFIGS}, "records": {k: result[k]["records"] for k in CONFIGS}}))


if __name__ == "__main__":
    main()
