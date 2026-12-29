#!/usr/bin/env python3
"""Full 120 P0/raw paired report for the M4 command comparison.

The graphic side is the M2 frozen120 P0/raw simulated-policy baseline; the
command side is the M4 command profile. This is a full 120 paired P0/raw axis,
not the M4 primary P1/scaffolded axis and not real-VLM capability.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from m4_pair_report import ROOT, REPORTS, bootstrap_cluster, load_profile, paired_diffs, read_jsonl, summarize

GRAPHIC = ROOT / "reports" / "M2" / "raw" / "frozen120" / "trials.jsonl"
COMMAND = REPORTS / "raw" / "command-frozen120" / "command-trials.jsonl"
TASK_FILE = ROOT / "eval" / "tasks" / "m2-fixture" / "frozen120.jsonl"


def main():
    graphic = load_profile(GRAPHIC, "graphic")
    command = load_profile(COMMAND, "command")
    if not graphic or not command:
        raise SystemExit("full 120 paired inputs are missing")
    diffs = paired_diffs(graphic, command)
    gap = bootstrap_cluster(diffs)
    task_hash = "sha256:" + hashlib.sha256(TASK_FILE.read_bytes()).hexdigest()
    report = {
        "schema_version": "gui.m4-observed-gap-full-p0/v0",
        "status": "full-120-p0-raw-paired-simulated-policy",
        "task_manifest_hash": task_hash,
        "profiles": {
            "graphic": {"profile": "P0/raw+os_hid", "source": "reports/M2/raw/frozen120", **summarize(graphic)},
            "command": {"profile": "command/target_api", "source": "reports/M4/raw/command-frozen120", **summarize(command)},
        },
        "observed_gap": {
            "definition": "mean(task-level command success - task-level graphic success)",
            "estimate": gap["estimate"], "cluster_bootstrap_95": gap["ci95"],
            "task_clusters": gap["tasks"],
            "method": "task-level paired diff, 10,000 task-cluster bootstrap draws, seed 20261228",
        },
        "by_category_observed_gap": {},
        "scope": "Full 120 frozen task set, 3 reps each side, P0/raw graphic vs command. This is not the P1/scaffolded primary axis and not real-VLM.",
        "not_pure_visual": "ObservedGap mixes target API access, tool syntax, action space and prompt/context; the command profile is a restricted target-command API, not a general shell.",
        "limitations": [
            "Graphic profile is P0/raw, not the M4 primary P1/scaffolded.",
            "Both sides use the simulated policy m2sim/m2-sim-policy; not real-VLM pass@1.",
            "The command profile is a restricted target API, not general bash/fs/web (ADR-012).",
            "The graphic batch and command batch are profile-blocked; the separate 8-task trial-level interleaved pilot covers order interleaving only at reduced scale.",
            "Human reference and cdp_input remain gaps (ADR-014/013).",
        ],
    }
    for category in sorted({row["category"] for row in graphic}):
        g = [row for row in graphic if row["category"] == category]
        c = [row for row in command if row["category"] == category]
        gs = sum(1 for row in g if row["success"]) / len(g) if g else None
        cs = sum(1 for row in c if row["success"]) / len(c) if c else None
        report["by_category_observed_gap"][category] = {
            "graphic_pass_at_1": gs, "command_pass_at_1": cs,
            "observed_gap": (cs - gs) if gs is not None and cs is not None else None,
        }
    (REPORTS / "observed-gap-full-p0.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    rows = []
    for row in graphic:
        rows.append({**row, "axis": "P0/raw", "batch": "graphic"})
    for row in command:
        rows.append({**row, "axis": "P0/raw", "batch": "command"})
    with (REPORTS / "comparison-full-p0.jsonl").open("w") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    lines = [
        "# M4 full 120 P0/raw paired report",
        "",
        f"- Task set: `eval/tasks/m2-fixture/frozen120.jsonl` (`{task_hash}`), 120 tasks × 3 reps per profile = 720 records.",
        "- Profiles: `P0/raw+os_hid` graphic vs `command/target_api`, both `m2sim/m2-sim-policy`; same task oracle/reset.",
        "- **This is the P0/raw axis, not the M4 primary P1/scaffolded axis, and not real-VLM.**",
        "",
        "| Profile | Records | Success | pass@1 | First-rep pass@1 |",
        "|---|---:|---:|---:|---:|",
    ]
    for name in ("graphic", "command"):
        v = report["profiles"][name]
        lines.append(f"| {name} | {v['records']} | {v['successes']} | {v['pass_at_1']:.3f} | {v['first_rep']['pass_at_1']:.3f} |")
    lines += [
        "",
        f"- Paired task-level ObservedGap (command - graphic): **{gap['estimate']:.3f}**; cluster bootstrap 95% CI **[{gap['ci95'][0]:.3f}, {gap['ci95'][1]:.3f}]**; {gap['tasks']} task clusters.",
        "- Category gaps: " + ", ".join(f"{cat} {value['observed_gap']:+.3f}" if value['observed_gap'] is not None else f"{cat} n/a" for cat, value in report["by_category_observed_gap"].items()) + ".",
        "",
        "## Limitations",
        "",
        "- P0/raw graphic, not P1/scaffolded primary.",
        "- Simulated policy, not real-VLM; restricted target-command API, not general shell.",
        "- Full batch is profile-blocked; the 8-task trial-level pilot separately covers order interleaving at reduced scale.",
        "- Human reference and cdp_input are gaps (ADR-014/013).",
    ]
    (REPORTS / "observed-gap-full-p0.md").write_text("\n".join(lines) + "\n")
    print(json.dumps({"gap": gap, "graphic": report["profiles"]["graphic"]["successes"], "command": report["profiles"]["command"]["successes"], "records": len(rows)}))


if __name__ == "__main__":
    main()
