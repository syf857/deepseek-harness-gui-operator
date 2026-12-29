#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chunk-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    records = []
    summaries = []
    for path in sorted(Path(args.chunk_dir).glob("chunk-*/trials.jsonl")):
        records.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        summary_path = path.parent / "trials-summary.json"
        if summary_path.exists():
            summaries.append(json.loads(summary_path.read_text(encoding="utf-8")))
    records.sort(key=lambda item: (item.get("task_id", ""), item.get("rep", 0)))
    Path(args.out).write_text("".join(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records), encoding="utf-8")
    Path(args.summary).write_text(json.dumps({"records": len(records), "chunks": summaries}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"records": len(records), "chunks": len(summaries)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
