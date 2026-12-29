#!/usr/bin/env python3
"""Merge the M3 provider-QUOTA retry into clean 360-trial config files.

The first p1_no_tips batch has 40 tasks with QUOTA errors (117 invalid trials).
All 3 reps of those 40 tasks are replaced from the retry; p1_history1's entire
first batch was QUOTA and is replaced in full. Raw first-batch files are kept.
"""
from __future__ import annotations
import json
from pathlib import Path

BASE = Path(__file__).resolve().parents[1] / "reports" / "M3" / "raw" / "ablations-real-full"


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def quota(row):
    return ((row.get("turn_end") or {}).get("error") or {}).get("code") == "QUOTA"


def main():
    first = read_jsonl(BASE / "real-full-p1_no_tips" / "trials.jsonl")
    quota_tasks = sorted({row["task_id"] for row in first if quota(row)})
    retry = read_jsonl(BASE / "retry-p1_no_tips" / "trials.jsonl")
    retry_tasks = sorted({row["task_id"] for row in retry})
    assert set(quota_tasks) == set(retry_tasks), (len(quota_tasks), len(retry_tasks))
    no_tips = [row for row in first if row["task_id"] not in set(quota_tasks)] + retry
    no_tips.sort(key=lambda row: (row["task_id"], int(row.get("rep", 0))))
    assert len(no_tips) == 360, len(no_tips)
    (BASE / "real-full-p1_no_tips" / "combined.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in no_tips)
    )
    history_first = read_jsonl(BASE / "real-full-p1_history1" / "trials.jsonl")
    history_retry = read_jsonl(BASE / "retry-p1_history1" / "trials.jsonl")
    history = list(history_retry)
    history.sort(key=lambda row: (row["task_id"], int(row.get("rep", 0))))
    assert len(history) == 360, len(history)
    (BASE / "real-full-p1_history1" / "combined.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in history)
    )
    # P1 no-SoM supplemental quota retry
    nosom_first = read_jsonl(BASE / "real-full-p1_no_som" / "trials.jsonl")
    nosom_quota_tasks = sorted({row["task_id"] for row in nosom_first if quota(row)})
    nosom_retry = read_jsonl(BASE / "retry-p1_no_som" / "trials.jsonl")
    nosom_retry_tasks = sorted({row["task_id"] for row in nosom_retry})
    assert set(nosom_quota_tasks) == set(nosom_retry_tasks), (len(nosom_quota_tasks), len(nosom_retry_tasks))
    nosom = [row for row in nosom_first if row["task_id"] not in set(nosom_quota_tasks)] + nosom_retry
    nosom.sort(key=lambda row: (row["task_id"], int(row.get("rep", 0))))
    assert len(nosom) == 360, len(nosom)
    (BASE / "real-full-p1_no_som" / "combined.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in nosom)
    )
    info = {
        "schema_version": "gui.m3-quota-retry/v0",
        "p1_no_som_first_batch_records": len(nosom_first),
        "p1_no_som_first_batch_quota_records": sum(1 for row in nosom_first if quota(row)),
        "p1_no_som_quota_tasks": len(nosom_quota_tasks),
        "p1_no_som_retry_records": len(nosom_retry),
        "p1_no_som_combined_records": len(nosom),
        "p1_no_tips_first_batch_records": len(first),
        "p1_no_tips_first_batch_quota_records": sum(1 for row in first if quota(row)),
        "p1_no_tips_quota_tasks": len(quota_tasks),
        "p1_no_tips_retry_records": len(retry),
        "p1_no_tips_combined_records": len(no_tips),
        "p1_history1_first_batch_quota_records": sum(1 for row in history_first if quota(row)),
        "p1_history1_retry_records": len(history_retry),
        "p1_history1_combined_records": len(history),
        "reason": "Provider returned QUOTA/Insufficient Balance (HTTP 402) for the affected trials; the invalid infrastructure-failed trials were rerun, not counted as agent capability.",
    }
    (BASE / "quota-retry.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    main()
