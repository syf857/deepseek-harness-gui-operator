#!/usr/bin/env python3
"""Aggregate the full 120x3 real-VLM M3 configs.

p1_baseline is the M2 real frozen120 P1 run; the three new configs are in
reports/M3/raw/ablations-real-full. This is a real DeepSeek run, not a simulated
policy ceiling. P2 and the optional comprehension variants are not in this batch.
"""
from __future__ import annotations
import json, sqlite3
from collections import Counter
from pathlib import Path
from m3_ablation_report import REPORTS, summarize

CONFIGS = ["p1_baseline", "p0_raw", "p0_scaffolded", "p1_no_som", "p1_resolution", "p1_no_tips", "p1_history1"]
PATHS = {
    "p1_baseline": REPORTS.parent / "M2" / "raw" / "real-frozen120-w2",
    "p0_raw": REPORTS.parent / "M3" / "raw" / "ablations-real-full" / "real-full-p0_raw",
    "p0_scaffolded": REPORTS.parent / "M3" / "raw" / "ablations-real-full" / "real-full-p0_scaffolded",
    "p1_no_som": REPORTS.parent / "M3" / "raw" / "ablations-real-full" / "real-full-p1_no_som",
    "p1_resolution": REPORTS.parent / "M3" / "raw" / "ablations-real-full" / "real-full-p1_resolution",
    "p1_no_tips": REPORTS.parent / "M3" / "raw" / "ablations-real-full" / "real-full-p1_no_tips",
    "p1_history1": REPORTS.parent / "M3" / "raw" / "ablations-real-full" / "real-full-p1_history1",
}


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def budget_summary(chunk_dirs) -> dict:
    if isinstance(chunk_dirs, Path):
        chunk_dirs = [chunk_dirs]
    grants = 0
    drops = Counter()
    statuses = Counter()
    usage = 0
    usage_tokens = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "missing": 0}
    for chunk_dir in chunk_dirs:
      for ledger in sorted(Path(chunk_dir).glob("chunk-*/ledger.sqlite3")):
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
    configs = json.loads((Path(__file__).resolve().parents[1] / "eval" / "ablations" / "m3" / "configs.json").read_text())
    result = {}
    for config_id in CONFIGS:
        base = PATHS[config_id]
        rows = read_jsonl(base / "combined.jsonl" if (base / "combined.jsonl").exists() else base / "trials.jsonl")
        result[config_id] = summarize(rows)
        dirs = [base / "chunks"]
        if config_id == "p1_no_tips":
            dirs.append(PATHS["p0_raw"].parent / "retry-p1_no_tips" / "chunks")
        if config_id == "p1_history1":
            dirs.append(PATHS["p0_raw"].parent / "retry-p1_history1" / "chunks")
        result[config_id]["budget"] = budget_summary(dirs)
        all_configs = list(configs["configs"]) + list(configs.get("supplemental", {}).get("configs", []))
        result[config_id]["config"] = next((item for item in all_configs if item["id"] == config_id), None)
        result[config_id]["source"] = str(base.relative_to(Path(__file__).resolve().parents[2]))
    baseline = result["p1_baseline"]
    def delta(key):
        left = baseline.get("pass_at_1")
        right = result[key].get("pass_at_1")
        return None if left is None or right is None else round(right - left, 4)
    report = {
        "schema_version": "gui.m3-real-full-ablation/v0",
        "status": "complete" if all(result[c]["records"] == 360 for c in CONFIGS) else "partial",
        "scope": "full frozen 120 tasks, 3 reps, 4 real-VLM configs, independent task/route/prompt/budget settings",
        "model_route": "deepseek-official/deepseek-flash",
        "reps": 3,
        "first_run_is_primary": True,
        "p1_baseline_source": "M2 real frozen120 P1 2-worker baseline; same p1 config, no media/M5 tool path",
        "configs": result,
        "observed_deltas_vs_p1_baseline": {
            "p0_raw": delta("p0_raw"),
            "p0_scaffolded": delta("p0_scaffolded"),
            "p1_no_som": delta("p1_no_som"),
            "p1_resolution": delta("p1_resolution"),
            "p1_no_tips": delta("p1_no_tips"),
            "p1_history1": delta("p1_history1"),
        },
        "observed_deltas_vs_p0_raw": {
            "p0_scaffolded": round(result["p0_scaffolded"].get("pass_at_1", 0) - result["p0_raw"].get("pass_at_1", 0), 4) if result["p0_scaffolded"].get("pass_at_1") is not None and result["p0_raw"].get("pass_at_1") is not None else None,
        },
        "quota_retry": (json.loads((REPORTS / "raw" / "ablations-real-full" / "quota-retry.json").read_text())
                        if (REPORTS / "raw" / "ablations-real-full" / "quota-retry.json").exists() else None),
        "limits": [
            "p1_no_tips had 40 provider-QUOTA-affected tasks (117 invalid trials) and p1_history1's first batch was entirely QUOTA; the affected tasks were rerun and QUOTA infrastructure failures are not counted as agent capability.",
            "p1_no_som first batch had 70 provider-QUOTA trials on 24 tasks; the affected tasks were rerun and QUOTA infrastructure failures are not counted as agent capability.",
            "p1_resolution at 2560x1600 with the fixed 6000 bundle allowance scored 0/360; every trial recorded BUDGET_EXCEEDED because the required main image exceeds the current-bundle image cap. This is a budget-infeasibility result, not a resolution-capability comparison; no higher-allowance resolution generalization is pre-registered.",
            "P2 independent grounding not delivered: no independent image-capable route; no P1-vs-P2 comparison.",
            "P0/scaffolded, P1 no-SoM and P1 resolution are the pre-registered supplemental variants; FrameHub reuse is measured separately in reports/M3/framehub-reuse.json (no VLM pass@1 claim); P2 remains outside this batch.",
            "The M3 full batch uses the frozen 120; no test detail was used to tune the four configs.",
            "Provider usage is reported where present; missing usage is not zero-cost; no USD price table is claimed.",
        ],
        "access_log": "reports/M3/ablations/access-log.jsonl",
    }
    out = REPORTS / "ablations" / "full-real-report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    lines = [
        "# M3 full real-VLM 120x3 ablation",
        "",
        f"- Configs: {', '.join(CONFIGS)}; 120 tasks × 3 reps = 1440 trials.",
        f"- Model route: {report['model_route']}.",
        "- p1_baseline is the M2 real frozen120 P1 2-worker baseline; the other three are the new full runs.",
        "",
        "| Config | Records | Success | pass@1 | First-rep pass@1 | Timeouts |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    def fmt(value):
        return "n/a" if value is None else f"{value:.3f}"
    for config_id in CONFIGS:
        v = result[config_id]
        lines.append(f"| {config_id} | {v['records']} | {v['successes']} | {fmt(v['pass_at_1'])} | {fmt(v['first_rep']['pass_at_1'])} | {v['timed_out']} |")
    lines += ["", "## Notes", "", *[f"- {item}" for item in report["limits"]], ""]
    (REPORTS / "ablations" / "full-real-report.md").write_text("\n".join(lines))
    print(json.dumps({"status": report["status"], "records": {c: result[c]["records"] for c in CONFIGS},
                      "successes": {c: result[c]["successes"] for c in CONFIGS}}) )


if __name__ == "__main__":
    main()
