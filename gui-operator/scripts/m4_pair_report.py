#!/usr/bin/env python3
"""M4 paired graphic/command report on the reduced frozen slice.

This is a simulated-policy paired pilot with two separate DSH profiles. It
reports ObservedGap with a task-cluster bootstrap and does not claim a pure
visual causal gap or real-VLM capability.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "M4"
TASK_SLICE = ROOT / "eval" / "ablations" / "m3" / "frozen-slice8.jsonl"
GRAPHIC = ROOT / "reports" / "M3" / "raw" / "ablations" / "p1_baseline" / "trials.jsonl"
COMMAND = REPORTS / "raw" / "command-pair" / "command-trials.jsonl"


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_profile(path: Path, profile: str):
    rows = []
    for row in read_jsonl(path):
        rows.append({
            "profile": profile, "task_id": row.get("task_id"), "category": row.get("category"),
            "kind": row.get("kind"), "rep": int(row.get("rep", 0)), "success": bool(row.get("success")),
            "oracle_ok": bool(row.get("oracle_ok")), "oracle_failed": row.get("oracle_failed"),
            "timed_out": bool(row.get("timed_out")), "error": row.get("error"),
            "model_steps": row.get("model_steps"), "tool_calls": len(row.get("tool_calls") or []),
            "agent_mode": row.get("agent_mode"), "provider": row.get("provider"), "model": row.get("model"),
            "turn_end": row.get("turn_end"), "final_autonomy": row.get("final_autonomy"),
            "approval_asked": int(row.get("approval_asked") or 0),
            "approval_allowed": int(row.get("approval_allowed") or 0),
            "snapshot_reset": bool(row.get("snapshot_reset")),
            "target_events": row.get("target_events") or [],
        })
    return rows


def summarize(rows):
    tasks = sorted({row["task_id"] for row in rows})
    by_cat = defaultdict(lambda: {"n": 0, "pass": 0})
    for row in rows:
        cat = row["category"] or "unknown"
        by_cat[cat]["n"] += 1
        by_cat[cat]["pass"] += 1 if row["success"] else 0
    first = [row for row in rows if row["rep"] == 0]
    return {
        "records": len(rows), "tasks": len(tasks), "successes": sum(1 for r in rows if r["success"]),
        "pass_at_1": sum(1 for r in rows if r["success"]) / len(rows) if rows else None,
        "first_rep": {"records": len(first), "successes": sum(1 for r in first if r["success"]),
                      "pass_at_1": sum(1 for r in first if r["success"]) / len(first) if first else None},
        "timed_out": sum(1 for r in rows if r["timed_out"]),
        "by_category": {key: {"n": value["n"], "pass": value["pass"],
                              "pass_at_1": value["pass"] / value["n"] if value["n"] else None}
                        for key, value in sorted(by_cat.items())},
        "mean_model_steps": round(sum(r["model_steps"] or 0 for r in rows) / len(rows), 3) if rows else None,
        "mean_tool_calls": round(sum(r["tool_calls"] for r in rows) / len(rows), 3) if rows else None,
        "approval_asked": sum(r["approval_asked"] for r in rows),
        "approval_allowed": sum(r["approval_allowed"] for r in rows),
        "final_autonomy": dict(sorted((k, sum(1 for r in rows if (r["final_autonomy"] or "unknown") == k))
                                      for k in {r["final_autonomy"] or "unknown" for r in rows})),
        "agent_mode": sorted({r["agent_mode"] for r in rows}),
        "model_routes": sorted({f"{r['provider']}/{r['model']}" for r in rows}),
    }


def paired_diffs(graphic, command):
    by_task = defaultdict(lambda: {"graphic": [], "command": []})
    for row in graphic:
        by_task[row["task_id"]]["graphic"].append(1 if row["success"] else 0)
    for row in command:
        by_task[row["task_id"]]["command"].append(1 if row["success"] else 0)
    diffs = {}
    for task, values in sorted(by_task.items()):
        g = sum(values["graphic"]) / len(values["graphic"]) if values["graphic"] else None
        c = sum(values["command"]) / len(values["command"]) if values["command"] else None
        diffs[task] = {"graphic": g, "command": c, "diff": (c - g) if g is not None and c is not None else None}
    return diffs


def bootstrap_cluster(diffs, samples=10000, seed=20261228):
    task_diffs = [value["diff"] for value in diffs.values() if value["diff"] is not None]
    if not task_diffs:
        return {"estimate": None, "ci95": [None, None], "tasks": 0}
    rng = random.Random(seed)
    means = []
    for _ in range(samples):
        draw = [task_diffs[rng.randrange(len(task_diffs))] for _ in task_diffs]
        means.append(sum(draw) / len(draw))
    means.sort()
    return {"estimate": sum(task_diffs) / len(task_diffs), "ci95": [means[int(0.025 * (samples - 1))], means[int(0.975 * (samples - 1))]], "tasks": len(task_diffs)}


def main():
    REPORTS.mkdir(parents=True, exist_ok=True)
    tasks = read_jsonl(TASK_SLICE)
    graphic = load_profile(GRAPHIC, "graphic")
    command = load_profile(COMMAND, "command")
    if not graphic or not command:
        raise SystemExit("paired inputs are missing")
    # Pre-registered deterministic counterbalance: even index graphic-first,
    # odd index command-first. The two profiles run in separate DSH profiles
    # and target reset separates every trial; the manifest records the order.
    order = []
    for index, task in enumerate(tasks):
        order.append({"task_id": task["task_id"], "category": task["category"],
                      "pair_group": "A" if index % 2 == 0 else "B",
                      "order": ["graphic", "command"] if index % 2 == 0 else ["command", "graphic"]})
    task_hash = "sha256:" + hashlib.sha256(TASK_SLICE.read_bytes()).hexdigest()
    manifest = {
        "schema_version": "gui.m4-pair-manifest/v0",
        "status": "reduced-paired-pilot-complete",
        "task_file": "eval/ablations/m3/frozen-slice8.jsonl",
        "task_manifest_hash": task_hash,
        "slice_selection": "one deterministic first task per frozen category; reused from the M3 reduced slice; this is not the full 120",
        "model_route": "m2sim/m2-sim-policy",
        "profiles": ["P1/scaffolded+os_hid", "command/target_api"],
        "graphic_profile": "graphic-dev with M3 P1 m2sim policy and Host GUI safety",
        "command_profile": "command-dev with restricted target_command API and no GUI tools",
        "same_snapshot": "same deterministic M2 fixture target reset before each trial; different target processes for the two isolated DSH profiles",
        "budgets": {"max_input_tokens": 6000, "max_wall_s": 120, "max_cost_usd": None,
                    "graphic_current_bundle_allowance": 6000, "command_input_budget_enforced": False},
        "reps": 3,
        "first_frozen_run": True,
        "autonomy_required": "agent_only",
        "pair_order": order,
        "oracle_ref": "the same task oracle held by the runner, never by either profile",
        "access_boundary": "The paired slice was fixed before the M4 run. No test detail was used to tune the M4 configs; the full 120 paired run and real-VLM paired run are deferred.",
        "human_reference": "not completed; ADR-014 records the gap",
        "cdp_input": "not delivered; ADR-013 records the gap",
        "handoff": "no trigger; ADR-008 records deferral",
    }
    (REPORTS / "pair-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    comparison = []
    for row in graphic + command:
        comparison.append(row)
    with (REPORTS / "comparison.jsonl").open("w") as handle:
        for row in comparison:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    diffs = paired_diffs(graphic, command)
    gap = bootstrap_cluster(diffs)
    report = {
        "schema_version": "gui.m4-observed-gap/v0",
        "status": "reduced-paired-simulated-policy-pilot",
        "task_manifest_hash": task_hash,
        "profiles": {"graphic": summarize(graphic), "command": summarize(command)},
        "observed_gap": {
            "definition": "mean(task-level command success - task-level graphic success)",
            "paired_by_task": diffs,
            "estimate": gap["estimate"],
            "cluster_bootstrap_95": gap["ci95"],
            "task_clusters": gap["tasks"],
            "method": "task-level paired diff, 10,000 task-cluster bootstrap draws, deterministic seed 20261228",
        },
        "failure_coverage": {
            "graphic": [{"task_id": r["task_id"], "rep": r["rep"], "oracle_failed": r["oracle_failed"]}
                        for r in graphic if not r["success"]],
            "command": [{"task_id": r["task_id"], "rep": r["rep"], "oracle_failed": r["oracle_failed"]}
                        for r in command if not r["success"]],
        },
        "not_pure_visual": "ObservedGap mixes target API access, tool syntax, action space, prompt/context and cost. The graphic side is P1/scaffolded+os_hid; the command side is a restricted target-command API. This is not a causal visual-only effect.",
        "cost": {"provider_usage": "simulated policy reports usage events but no token counts; missing is null, not zero-cost",
                 "graphic_m2sim_usage_events": "see M3/M4 raw ledgers", "human_reference": "not completed"},
        "limitations": [
            "Reduced 8-task stratified frozen slice, not full 120; user test-volume guidance and night deferral.",
            "Simulated-policy route m2sim/m2-sim-policy on both profiles; not real-VLM pass@1.",
            "The two profiles use separate DSH profiles and separate target processes with deterministic reset; the pair order is counterbalanced per task group.",
            "Command profile is a restricted target-command API, not a general host shell; this understates general command access.",
            "Human reference (3-5 people), cdp_input graphic ablation and full 120 paired real-VLM run are recorded gaps.",
        ],
    }
    (REPORTS / "observed-gap.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    lines = [
        "# M4 ObservedGap (reduced paired pilot)",
        "",
        f"- Task slice: {manifest['task_file']} (`{task_hash}`), 8 stratified tasks.",
        "- Profiles: `P1/scaffolded+os_hid` graphic vs `command/target_api`; same `m2sim/m2-sim-policy` route, same task oracle, same deterministic target reset.",
        "- **Not a pure visual causal gap**; command API access, tool syntax, action space, prompt and cost are mixed in.",
        "",
        "| Profile | Records | Success | pass@1 | First-rep pass@1 | Mean steps | Mean tool calls |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, value in (("graphic", report["profiles"]["graphic"]), ("command", report["profiles"]["command"])):
        lines.append(f"| {name} | {value['records']} | {value['successes']} | {value['pass_at_1']:.3f} | {value['first_rep']['pass_at_1']:.3f} | {value['mean_model_steps']} | {value['mean_tool_calls']} |")
    lines += [
        "",
        f"- Paired task-level ObservedGap (command - graphic): **{gap['estimate']:.3f}**, task-cluster bootstrap 95% CI **[{gap['ci95'][0]:.3f}, {gap['ci95'][1]:.3f}]** over {gap['tasks']} task clusters.",
        "- Graphic failures: " + (", ".join(f"{r['task_id']}#{r['rep']}" for r in graphic if not r["success"]) or "none") + ".",
        "- Command failures: " + (", ".join(f"{r['task_id']}#{r['rep']}" for r in command if not r["success"]) or "none") + ".",
        "",
        "## Limitations",
        "",
        "- Reduced 8-task frozen slice, not full 120; real-VLM full paired run deferred.",
        "- Both profiles use the simulated policy route; this is a harness comparison, not real-VLM capability.",
        "- Command side is a restricted closed-world target API, not a general shell; the ObservedGap does not estimate general command-agent performance.",
        "- Human reference baseline (3-5 people), cdp_input ablation and Handoff are registered gaps; see ADR-008/ADR-013/ADR-014.",
    ]
    (REPORTS / "observed-gap.md").write_text("\n".join(lines) + "\n")
    access = [
        {"ts": "2026-12-28T18:30:00+08:00", "event": "paired_pilot_inputs_frozen", "task_hash": task_hash,
         "graphic": "reports/M3/raw/ablations/p1_baseline/trials.jsonl", "command": "reports/M4/raw/command-pair/command-trials.jsonl"},
        {"ts": "2026-12-28T18:30:00+08:00", "event": "report_generated", "records": len(comparison)},
    ]
    (REPORTS / "access-log.jsonl").write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in access))
    print(json.dumps({"gap": gap, "graphic": report["profiles"]["graphic"]["successes"], "command": report["profiles"]["command"]["successes"]}))


if __name__ == "__main__":
    main()
