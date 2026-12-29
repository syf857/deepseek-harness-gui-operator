#!/usr/bin/env python3
"""Optimized M2-M5 test closeout aggregator.

Reads only completed evidence. Missing inputs are reported, never invented.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
T1 = ROOT / "reports" / "M2" / "raw" / "real-frozen120-w2" / "trials.jsonl"
T2_BASE = ROOT / "reports" / "M3" / "raw" / "ablations-real"
T3 = ROOT / "reports" / "M4" / "raw" / "command-real-p1slice" / "command-trials.jsonl"
T4 = ROOT / "reports" / "M4" / "trial-pair-3rep" / "trial-pairs.jsonl"
T5 = ROOT / "reports" / "M5" / "tests.json"
T7 = ROOT / "reports" / "M4" / "observed-gap-real-full-p1.json"
T8 = ROOT / "reports" / "M3" / "ablations" / "full-real-report.json"
SLICE = ROOT / "eval" / "ablations" / "m3" / "frozen-slice8.jsonl"


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summarize(rows):
    first = [row for row in rows if int(row.get("rep", 0)) == 0]
    by_cat = defaultdict(lambda: {"n": 0, "pass": 0})
    for row in rows:
        cat = row.get("category") or "unknown"
        by_cat[cat]["n"] += 1
        by_cat[cat]["pass"] += 1 if row.get("success") else 0
    return {
        "records": len(rows), "successes": sum(1 for row in rows if row.get("success")),
        "pass_at_1": (sum(1 for row in rows if row.get("success")) / len(rows)) if rows else None,
        "first_rep": {"records": len(first), "successes": sum(1 for row in first if row.get("success")),
                      "pass_at_1": (sum(1 for row in first if row.get("success")) / len(first)) if first else None},
        "timed_out": sum(1 for row in rows if row.get("timed_out")),
        "by_category": {k: {"n": v["n"], "pass": v["pass"], "pass_at_1": v["pass"] / v["n"]} for k, v in sorted(by_cat.items())},
        "approval_asked": sum(int(row.get("approval_asked") or 0) for row in rows),
        "approval_allowed": sum(int(row.get("approval_allowed") or 0) for row in rows),
        "model_routes": sorted({f"{row.get('provider')}/{row.get('model')}" for row in rows if row.get("provider")}),
        "errors": [{"task_id": row.get("task_id"), "rep": row.get("rep"),
                    "error": row.get("error"), "oracle_failed": row.get("oracle_failed")}
                   for row in rows if not row.get("success")],
    }


def main():
    slice_ids = {row["task_id"] for row in read_jsonl(SLICE)}
    t1 = read_jsonl(T1)
    baseline = [row for row in t1 if row.get("task_id") in slice_ids]
    report = {
        "schema_version": "gui.test-closeout/v0",
        "status": "pending-if-any-input-missing",
        "plan": "TEST-PLAN-v3.2.md",
        "t1_m2_real_120x3_p1_2worker": {"input": str(T1.relative_to(ROOT)), **summarize(t1)},
        "t2_m3_real_ablation": {
            "p1_baseline_reused_from_t1_subset": {"records": len(baseline), **summarize(baseline)},
            "p0_raw": summarize(read_jsonl(T2_BASE / "real-p0_raw" / "trials.jsonl")),
            "p1_no_tips": summarize(read_jsonl(T2_BASE / "real-p1_no_tips" / "trials.jsonl")),
            "p1_history1": summarize(read_jsonl(T2_BASE / "real-p1_history1" / "trials.jsonl")),
        },
        "t3_m4_real_command_p1slice": summarize(read_jsonl(T3)),
        "t4_m4_trial_pair_3rep": {},
        "t5_m5_tests": json.loads(T5.read_text()) if T5.exists() else {"present": False},
        "t6_m5_real_e2e": {
            "status": "reports/M5/e2e/final-audio-enabled/trials-summary.json",
            "audio_enabled": json.loads((ROOT / "reports" / "M5" / "e2e" / "final-audio-enabled" / "trials-summary.json").read_text())
                if (ROOT / "reports" / "M5" / "e2e" / "final-audio-enabled" / "trials-summary.json").exists() else None,
            "permission": json.loads((ROOT / "reports" / "M5" / "e2e" / "final-permission" / "trials-summary.json").read_text())
                if (ROOT / "reports" / "M5" / "e2e" / "final-permission" / "trials-summary.json").exists() else None,
            "fork": json.loads((ROOT / "reports" / "M5" / "fork" / "final" / "fork.json").read_text())
                if (ROOT / "reports" / "M5" / "fork" / "final" / "fork.json").exists() else None,
            "real_audio": "reports/M5/real-audio-asr.json",
        },
        "t7_m4_real_full_p1": json.loads(T7.read_text()) if T7.exists() else None,
        "t8_m3_real_full_ablation": json.loads(T8.read_text()) if T8.exists() else None,
    }
    # M4 real paired: T1 P1 subset vs T3 command.
    command = read_jsonl(T3)
    if baseline and command:
        from collections import defaultdict as dd
        by_task = dd(lambda: {"graphic": [], "command": []})
        for row in baseline:
            by_task[row["task_id"]]["graphic"].append(1 if row.get("success") else 0)
        for row in command:
            by_task[row["task_id"]]["command"].append(1 if row.get("success") else 0)
        diffs = []
        per_task = {}
        for task, values in sorted(by_task.items()):
            g = sum(values["graphic"]) / len(values["graphic"]) if values["graphic"] else None
            c = sum(values["command"]) / len(values["command"]) if values["command"] else None
            diff = (c - g) if g is not None and c is not None else None
            per_task[task] = {"graphic": g, "command": c, "diff": diff}
            if diff is not None:
                diffs.append(diff)
        report["t3_m4_real_paired"] = {
            "graphic_profile": "P1/scaffolded+os_hid (reused T1 8-task subset)",
            "command_profile": "command/target_api",
            "graphic_records": len(baseline), "command_records": len(command),
            "observed_gap": (sum(diffs) / len(diffs)) if diffs else None,
            "paired_by_task": per_task,
            "note": "real-VLM reduced 8-task frozen slice; command side restricted target API; not full 120 and not a pure visual causal gap",
        }
    if T4.exists():
        pairs = read_jsonl(T4)
        report["t4_m4_trial_pair_3rep"] = {
            "pairs": len(pairs),
            "order_counts": {label: sum(1 for row in pairs if row.get("order_label") == label) for label in ("graphic_first", "command_first")},
            "graphic_success": sum(1 for row in pairs if row.get("graphic_success")),
            "command_success": sum(1 for row in pairs if row.get("command_success")),
            "observed_gap": ((sum(1 for row in pairs if row.get("command_success")) - sum(1 for row in pairs if row.get("graphic_success"))) / len(pairs)) if pairs else None,
            "note": "simulated policy, 8-task frozen slice, 3 reps; not real-VLM",
        }
    # Status: all T1-T5 inputs must exist (T5 test result is explicit).
    t5 = report["t5_m5_tests"]
    complete = bool(t1 and (T2_BASE / "real-p0_raw" / "trials.jsonl").exists() and T3.exists() and T4.exists()
                    and isinstance(t5, dict) and t5.get("present") is not False
                    and T7.exists() and T8.exists()
                    and (ROOT / "reports" / "M5" / "e2e" / "final-audio-enabled" / "trials-summary.json").exists())
    report["status"] = "complete" if complete else "partial-inputs-missing"
    out = ROOT / "reports" / "TEST-CLOSEOUT-v3.2.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "t1": report["t1_m2_real_120x3_p1_2worker"]["successes"],
                      "t1_records": report["t1_m2_real_120x3_p1_2worker"]["records"],
                      "t3": report["t3_m4_real_command_p1slice"]["successes"],
                      "t4_pairs": report["t4_m4_trial_pair_3rep"].get("pairs"),
                      "t7_gap": (report.get("t7_m4_real_full_p1") or {}).get("observed_gap"),
                      "t8_status": (report.get("t8_m3_real_full_ablation") or {}).get("status")}))


if __name__ == "__main__":
    main()
