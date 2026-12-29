#!/usr/bin/env python3
"""Aggregate parallel command-profile trial chunks."""
from __future__ import annotations
import argparse, json
from pathlib import Path


def read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chunk-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    chunk_dir = Path(args.chunk_dir)
    rows = []
    chunks = []
    for chunk in sorted(chunk_dir.glob("chunk-*")):
        if not chunk.is_dir():
            continue
        trials = read_jsonl(chunk / "command-trials.jsonl")
        summary_path = chunk / "command-summary.json"
        if summary_path.exists():
            chunks.append(json.loads(summary_path.read_text()))
        rows.extend(trials)
    rows.sort(key=lambda item: (item.get("task_id", ""), int(item.get("rep", 0))))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    summary = {
        "schema_version": "gui.m4-command-parallel-summary/v0",
        "chunks": chunks,
        "records": len(rows),
        "successes": sum(1 for row in rows if row.get("success")),
        "timed_out": sum(1 for row in rows if row.get("timed_out")),
        "errors": [row.get("error") for row in rows if row.get("error")],
    }
    Path(args.summary).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"records": len(rows), "successes": summary["successes"], "timed_out": summary["timed_out"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
