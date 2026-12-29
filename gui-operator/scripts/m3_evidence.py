#!/usr/bin/env python3
"""Assemble M3 budget, input-strategy, EventBus, compaction and ablation evidence.

Reads only completed local ledgers/exposure logs and test results; never calls a
provider. Missing provider usage is reported as null, never invented.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "M3"


def read_json(path: Path):
    return json.loads(path.read_text())


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def ledger_summary(label: str) -> dict:
    path = REPORTS / "raw" / label / "ledger.sqlite3"
    if not path.exists():
        return {"label": label, "present": False}
    conn = sqlite3.connect(path)
    def rows(sql: str):
        try:
            return [list(row) for row in conn.execute(sql).fetchall()]
        except sqlite3.Error:
            return []
    budgets = rows("SELECT allowance,image_estimate,ocr_estimate,reserved,status,allocation_json,plan_json FROM budget_grants")
    usage = rows("SELECT input_tokens,output_tokens,total_tokens FROM usage_events")
    events = rows("SELECT kind,count(*) FROM event_bus_events GROUP BY kind")
    drops = rows("SELECT source_class,count FROM event_bus_drops")
    pauses = rows("SELECT count(*) FROM event_bus_state WHERE paused=1")
    methods = Counter((json.loads(row[5]).get("token_meter_baseline") or "none") for row in budgets)
    estimates = Counter()
    for row in budgets:
        plan = json.loads(row[6] or "{}")
        estimates[plan.get("image_estimate_method") or "unknown"] += 1
    return {
        "label": label,
        "present": True,
        "budget_grants": len(budgets),
        "budget_statuses": dict(Counter(row[4] for row in budgets)),
        "allowance_values": sorted(set(row[0] for row in budgets)),
        "image_estimates": [row[1] for row in budgets],
        "image_estimate_methods": dict(estimates),
        "token_meter_baselines": dict(methods),
        "occupied_history_tokens": {
            "min": min((json.loads(row[5]).get("occupied_history_tokens") for row in budgets
                        if isinstance(json.loads(row[5]).get("occupied_history_tokens"), int)), default=None),
            "max": max((json.loads(row[5]).get("occupied_history_tokens") for row in budgets
                        if isinstance(json.loads(row[5]).get("occupied_history_tokens"), int)), default=None),
        },
        "context_windows": sorted(set(json.loads(row[5]).get("context_window") for row in budgets)),
        "output_reserve_tokens": sorted(set(json.loads(row[5]).get("output_reserve_tokens") for row in budgets)),
        "reserved_total": sum(row[3] for row in budgets),
        "usage_records": len(usage),
        "usage_totals": {
            "input_tokens": sum(row[0] or 0 for row in usage),
            "output_tokens": sum(row[1] or 0 for row in usage),
            "total_tokens": sum(row[2] or 0 for row in usage),
        },
        "usage_missing": sum(1 for row in usage if row[0] is None or row[1] is None),
        "event_kinds": dict(events),
        "event_drops": drops,
        "paused_sessions": pauses[0][0] if pauses else 0,
        "cursors": rows("SELECT count(*) FROM event_bus_cursors")[0][0],
        "event_pending": rows("SELECT COALESCE(SUM(1),0) FROM event_bus_events")[0][0],
    }


def exposure_stats(label: str, base: Path | None = None) -> dict:
    path = (base if base is not None else REPORTS / "raw") / label / "exposure.jsonl"
    events = read_jsonl(path)
    sent = [event for event in events if event.get("kind") == "sent"]
    return {
        "label": label,
        "events": len(events),
        "sent_requests": len(sent),
        "max_visual_image_count": max((event.get("visual_image_count") or 0 for event in sent), default=0),
        "image_omissions": sum(event.get("project_omitted_image_count") or 0 for event in sent),
        "tool_result_prunes": sum(event.get("project_tool_result_pruned_count") or 0 for event in sent),
        "checkpoint_steps": sorted({event.get("context_checkpoint", {}).get("checkpoint_step")
                                    for event in sent if event.get("context_checkpoint")}),
        "policy_versions": sorted({(event.get("context_policy") or {}).get("policy_version") for event in sent
                                   if event.get("context_policy")}),
        "compact_requests": sum(1 for event in sent if event.get("compact")),
    }


def driver_usage(path: Path) -> dict:
    if not path.exists():
        return {"present": False}
    data = read_json(path)
    usages = []
    for trial in data.get("trials", []):
        for event in trial.get("events", []):
            if event.get("type") == "assistant/message" and event.get("data", {}).get("usage"):
                usages.append(event["data"]["usage"])
    return {
        "present": True,
        "provider": data.get("provider"),
        "model": data.get("model"),
        "assistant_usage_events": len(usages),
        "input_tokens": sum(int(u.get("inputTokens") or 0) for u in usages),
        "output_tokens": sum(int(u.get("outputTokens") or 0) for u in usages),
        "total_tokens": sum(int(u.get("totalTokens") or 0) for u in usages),
    }


def main() -> None:
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "ablations").mkdir(parents=True, exist_ok=True)
    context = ledger_summary("real-m3-context2")
    single = ledger_summary("real-m3-single2")
    ctx_exposure = exposure_stats("real-m3-context2")
    m2_context = exposure_stats("real-context", base=ROOT / "reports" / "M2" / "raw")

    budget = {
        "schema_version": "gui.m3-budget-evidence/v0",
        "status": "implemented-and-real-provider-measured",
        "implementation": "sidecar/conductor/budget.py + Host budget.grant/usage.record + TokenMeter allocation",
        "schema": "schemas/gui.budget.v0.json",
        "host_allocation": {
            "current_bundle_allowance": 6000,
            "output_reserve_tokens": 2000,
            "history_output_and_schema_owner": "agent_loop",
            "token_meter_service": "DSH tokenMeter.measure/contextPressure",
            "current_allowance_cap": "min(configured allowance, contextWindow - occupied_history_tokens - output_reserve)",
            "image_token_estimate": "DSH imageRequestPricing with the previous actual route attachment; fallback area estimate for the first observation",
        },
        "real_runs": [context, single],
        "budget_exceeded_rule": "current-bundle allowance below the mandatory main image is BUDGET_EXCEEDED before observe.get; zero model observation and zero input",
        "tests": [
            "tests/sidecar/test_m3_runtime.py#budget_grants_main_image_and_reserves_atomically",
            "tests/sidecar/test_m3_runtime.py#budget_exceeded_is_zero_observation_and_zero_action",
            "tests/sidecar/test_m3_runtime.py#budget_drops_optional_ocr_and_reports_actual_p0",
            "tests/host/m3-runtime.test.mjs#M3 Host grants current-bundle budget before observe and records usage",
            "tests/host/m3-runtime.test.mjs#M3 BUDGET_EXCEEDED stops before observe",
        ],
        "estimates_vs_provider_usage": {
            "note": "Provider usage is whole-call usage (history + tool schema + current bundle + output). It is not directly comparable to the sidecar current-bundle estimate; occupied_history_tokens is measured separately by the Host TokenMeter. Provider usage was not missing in these runs; no fake precise per-image charge is claimed.",
            "context_occupied_range": context,
        },
        "caveats": [
            "The first observation has no previous route attachment; its image estimate uses an explicit area fallback and is recorded as fallback-area/1.",
            "Subsequent images use the previous actual route attachment (dsh-imageRequestPricing/history-ref).",
            "TokenMeter measurement is a Host-owned full request pressure; sidecar only reserves the current bundle.",
            "A provider usage event may have a null episode_id when it precedes episode open.",
            "This report is not a claim that the simulated-policy 60/60 is real-VLM pass@1.",
        ],
    }
    (REPORTS / "budget.json").write_text(json.dumps(budget, ensure_ascii=False, indent=2) + "\n")

    m2_real = read_jsonl(ROOT / "reports" / "M2" / "raw" / "real-dev20-w2" / "trials.jsonl")
    by_cat = {}
    for row in m2_real:
        cat = row.get("category", "unknown")
        item = by_cat.setdefault(cat, {"n": 0, "pass": 0, "timed_out": 0})
        item["n"] += 1
        item["pass"] += 1 if row.get("success") else 0
        item["timed_out"] += 1 if row.get("timed_out") else 0
    input_strategies = {
        "schema_version": "gui.m3-input-strategy-evidence/v0",
        "status": "implemented-and-tested",
        "scroll": {
            "unit": "line or pixel; request, wheel_events and approximation are recorded",
            "measurement": "OCR-anchor displacement where stable anchors exist; otherwise null with reason; no fixed 480px promise",
            "evidence": ["M3 scroll measurement unit test", "M2 real 20 scroll category pass"],
        },
        "paste": {
            "behavior": "keyboard+clipboard channels, text backup/restore best effort, restore error recorded, audit text redacted with hash/length",
            "cjk": "paste is the only default CJK path; type rejects non-ASCII with INPUT_METHOD_UNSUPPORTED",
            "evidence": ["M3 redaction test", "M2 paste/CJK unit tests", "M2 real 20 file/form categories"],
        },
        "drag": {
            "behavior": "from/to/duration/steps plus linear trajectory/interpolation version and button_held_after=false",
            "evidence": ["M2 real 20 drag category pass", "M2 drag normalization/channels test"],
        },
        "type": {
            "behavior": "ASCII only; CJK/complex Unicode requires explicit paste; zero input on unsupported method",
        },
        "zoom": {
            "behavior": "derived view retains screen_px action coordinates; raw/crop/overlay tests; current-bundle budget applies to zoom bundle",
            "evidence": ["M1 view/zoom inverse and overlay tests", "M2 zoom Host test", "M3 budget tests"],
        },
        "tips": {
            "version": "v1 (switchable off); static control suggestions only, no environment facts",
            "evidence": ["Host prompt section test", "M3 pre-registered p1_no_tips pilot"],
        },
        "p2_grounding": {
            "delivered": False,
            "reason": "no independent grounding route/model version/cost validation; registry negotiation reports delivered=false and the P1-vs-P2 gap is registered",
            "evidence": ["tests/sidecar/test_m3_runtime.py#registry_negotiates_required_health_optional_drop_and_rejects_p3"],
        },
        "real_vlm_dev20_2worker": {
            "label": "reports/M2/raw/real-dev20-w2",
            "records": len(m2_real),
            "pass": sum(1 for row in m2_real if row.get("success")),
            "by_category": by_cat,
            "date_baseline_note": "This is the validated low-concurrency M2 real-VLM development result; 8-worker 5/60 is a concurrency-contaminated negative control.",
        },
        "caveats": [
            "The M2 real 20 remains the real-VLM development baseline; the 8-worker 5/60 was P1 OCR/concurrency-contaminated.",
            "The M3 ablation is on the simulated policy and is not real-VLM capability evidence.",
        ],
    }
    (REPORTS / "input-strategies.json").write_text(json.dumps(input_strategies, ensure_ascii=False, indent=2) + "\n")
    eventbus = {
        "schema_version": "gui.m3-eventbus-evidence/v0",
        "status": "implemented-and-tested",
        "schema": "schemas/gui.event.v0.json",
        "implementation": "sidecar/conductor/eventbus.py + ledger queue/cursor tables + Host event-tap",
        "properties": {
            "sequence": "per-session monotonic",
            "source_filter": "CONTROL/AGENT_GENERATED/SCREEN_RAW/SCREEN_DERIVED/SAFETY/HUMAN; OS_METADATA rejected",
            "protected": "priority safety/human or source SAFETY/HUMAN; never coalesced or dropped",
            "backpressure": "bounded queue; low-priority dropped with count; protected full queue pauses the session",
            "delivery": "at-least-once consume/ack cursor; duplicate event_id idempotent; no exactly-once claim",
            "coalesce": "explicit coalesce_key only for non-protected events",
        },
        "real_runs": [context, single],
        "tests": [
            "tests/sidecar/test_m3_runtime.py#eventbus_sequence_duplicate_coalesce_cursor_and_drops",
            "tests/sidecar/test_m3_runtime.py#eventbus_rejects_os_metadata_and_unknown_sources",
            "tests/host/m3-runtime.test.mjs#M3 event tap forwards only graphic-session typed usage facts",
        ],
        "caveats": [
            "Production runs are producer-side evidence; no UI consumer is claimed.",
            "Host event-tap forwards typed usage/control events only; it does not synthesize environment conclusions.",
            "The real runs show no drops or pauses; the unit tests exercise those paths.",
        ],
    }
    (REPORTS / "eventbus.json").write_text(json.dumps(eventbus, ensure_ascii=False, indent=2) + "\n")
    compaction = {
        "schema_version": "gui.m3-compaction-evidence/v0",
        "status": "measured-on-real-provider",
        "implementation": "M2 ADR-009 project provider-boundary projection; stock DSH compaction/offload retained",
        "policy_version": "m2-outbound/1",
        "target_parameters": {"history_images": 2, "tool_result_window": 8, "compress_every": 8},
        "real_runs": {
            "m3_context": {**ctx_exposure, "usage": context.get("usage_totals"), "usage_records": context.get("usage_records"),
                           "budget_grants": context.get("budget_grants")},
            "m2_context_reference": m2_context,
        },
        "required_evidence_retention": "The context checkpoint contains AGENT_GENERATED source, task/action constraints, recent actions, last observations and evidence references; approval/task constraints/latest observation are not dropped by the projection.",
        "stock_vs_project": "DSH stock pressure-based compaction and permanent image/offload remain; history_images=2/compress_every=8 is a project provider-boundary extension, not a DSH native field.",
        "m3_changes": "M3 adds Host TokenMeter/usage accounting and current-bundle budget around the same outbound policy; it does not replace the DSH Agent Loop.",
        "caveats": [
            "No compact request occurred in the M3 context run; the checkpoint at model step 8 did occur.",
            "Provider usage is whole-call usage, not a per-image isolated charge.",
            "The M2 context reference is retained with its original run; M3 does not claim DSH-native history_images.",
        ],
    }
    (REPORTS / "compaction.json").write_text(json.dumps(compaction, ensure_ascii=False, indent=2) + "\n")

    m2_usage = driver_usage(ROOT / "reports" / "M2" / "raw" / "real-context" / "driver.json")
    m3_usage = driver_usage(REPORTS / "raw" / "real-m3-context2" / "driver.json")
    def delta(a: int, b: int) -> float | None:
        return round((b - a) / a, 4) if a else None
    cost = {
        "schema_version": "gui.m3-cost-evidence/v0",
        "status": "observed-token-cost-not-causal",
        "runs": {
            "m2_context_reference": {**m2_usage, "sent_requests": m2_context.get("sent_requests"),
                                     "image_omissions": m2_context.get("image_omissions"),
                                     "tool_result_prunes": m2_context.get("tool_result_prunes")},
            "m3_context": {**m3_usage, "sent_requests": ctx_exposure.get("sent_requests"),
                           "image_omissions": ctx_exposure.get("image_omissions"),
                           "tool_result_prunes": ctx_exposure.get("tool_result_prunes")},
        },
        "observed_change": {
            "input_tokens": delta(m2_usage.get("input_tokens", 0), m3_usage.get("input_tokens", 0)),
            "output_tokens": delta(m2_usage.get("output_tokens", 0), m3_usage.get("output_tokens", 0)),
            "total_tokens": delta(m2_usage.get("total_tokens", 0), m3_usage.get("total_tokens", 0)),
            "sent_requests_delta": (ctx_exposure.get("sent_requests", 0) - m2_context.get("sent_requests", 0)),
        },
        "limits": [
            "The two runs use the same 10-click prompt/target shape but are separate model runs; the difference is observed, not a controlled causal effect.",
            "The M3 run also has the versioned tips section and budget/usage instrumentation, so the comparison is not an isolated compaction-policy ablation.",
            "No provider USD price table was configured in this environment; only provider token counts are reported. No dollar cost is invented.",
            "M3 context usage uses Host event-tap usage records; M2 reference uses the driver assistant/message usage events.",
        ],
        "conclusion": "No claim that M3 improves cost by a fixed percentage. The observed token difference is archived with its non-causal caveats; the pre-registered frozen-slice ablation is the controlled comparison for the reduced M3 batch.",
    }
    (REPORTS / "cost.json").write_text(json.dumps(cost, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"budget": budget["status"], "eventbus": eventbus["status"], "compaction": compaction["status"], "cost": cost["status"]}))


if __name__ == "__main__":
    main()
