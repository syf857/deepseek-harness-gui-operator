#!/usr/bin/env python3
"""Full 120x3 real-VLM P1/scaffolded paired report for M4.

Graphic side: M2 real frozen120 P1 2-worker baseline.
Command side: M4 command-profile real full run (restricted target-command API,
with the same 14 model-step cap as the graphic profile).
"""
from __future__ import annotations
import hashlib, json
from pathlib import Path
from m4_pair_report import ROOT, REPORTS, bootstrap_cluster, load_profile, paired_diffs, summarize

GRAPHIC = REPORTS.parent / "M2" / "raw" / "real-frozen120-w2" / "trials.jsonl"
COMMAND = REPORTS / "raw" / "final" / "trials.jsonl"
TASK_FILE = ROOT / "eval" / "tasks" / "m2-fixture" / "frozen120.jsonl"


def main():
    graphic = load_profile(GRAPHIC, "graphic")
    command = load_profile(COMMAND, "command")
    if not graphic or not command:
        raise SystemExit("full 120 real paired inputs are missing")
    diffs = paired_diffs(graphic, command)
    gap = bootstrap_cluster(diffs)
    task_hash = "sha256:" + hashlib.sha256(TASK_FILE.read_bytes()).hexdigest()
    report = {
        "schema_version": "gui.m4-real-observed-gap-full-p1/v0",
        "status": "full-120-p1-real-vlm-paired",
        "task_manifest_hash": task_hash,
        "profiles": {
            "graphic": {"profile": "P1/scaffolded+os_hid", "source": "reports/M2/raw/real-frozen120-w2", **summarize(graphic)},
            "command": {"profile": "command/target_api (restricted)", "source": "reports/M4/raw/final", **summarize(command)},
        },
        "observed_gap": {
            "definition": "mean(task-level command success - task-level graphic success)",
            "estimate": gap["estimate"], "cluster_bootstrap_95": gap["ci95"],
            "task_clusters": gap["tasks"],
            "method": "task-level paired diff, 10,000 task-cluster bootstrap draws, seed 20261228",
        },
        "not_pure_visual": "ObservedGap mixes perceptor access/tool syntax/action space/prompt/context; command is a restricted target API, not general shell.",
        "limitations": [
            "Both sides are real VLM runs (deepseek-official/deepseek-flash); not a simulated policy.",
            "Graphic side is the M2 real frozen120 P1 2-worker baseline; command side is the M4 restricted target-command profile.",
            "Graphic has a 14 model-step task budget; command profile now applies the same 14-step cap. The prior 8-task command slice had no cap and recorded three 001 timeouts; those old timeouts are not part of this full result.",
            "Full batches are profile-blocked; the reduced 8-task trial-level interleaved pilot covers order only at reduced scale.",
            "Human reference (3-5), cdp_input and native audio/video remain gaps; handoff ADR-008 remains deferred with no trigger.",
        ],
    }
    (REPORTS / "observed-gap-real-full-p1.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    rows = [{**row, "axis": "P1/scaffolded", "batch": "graphic"} for row in graphic]
    rows += [{**row, "axis": "P1/scaffolded", "batch": "command"} for row in command]
    with (REPORTS / "comparison-real-full-p1.jsonl").open("w") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    lines = [
        "# M4 full 120 P1/scaffolded real-VLM paired report",
        "",
        f"- Task set: `eval/tasks/m2-fixture/frozen120.jsonl` (`{task_hash}`), 120 tasks × 3 reps per profile.",
        "- Profiles: `P1/scaffolded+os_hid` graphic vs `command/target_api` restricted command, both real `deepseek-official/deepseek-flash`.",
        "- **Real-VLM paired run; not simulated policy.**",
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
        "- The command profile is a restricted target API, not a general host shell; ObservedGap is not a pure visual causal effect.",
        "- Both profiles apply a 14 model-step cap; action/tool semantics differ and step counts are not claimed equal.",
        "",
        "## Limitations",
        "",
        *[f"- {item}" for item in report["limitations"]],
        "",
    ]
    (REPORTS / "observed-gap-real-full-p1.md").write_text("\n".join(lines))
    print(json.dumps({"gap": gap, "graphic": report["profiles"]["graphic"]["successes"],
                      "command": report["profiles"]["command"]["successes"],
                      "records": [report["profiles"]["graphic"]["records"], report["profiles"]["command"]["records"]]}))


if __name__ == "__main__":
    main()
