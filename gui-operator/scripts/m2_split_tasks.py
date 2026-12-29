#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-file", required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--prefix", default="chunk")
    args = parser.parse_args()
    tasks = [json.loads(line) for line in Path(args.task_file).read_text(encoding="utf-8").splitlines() if line.strip()]
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    chunks = [[] for _ in range(args.workers)]
    for index, task in enumerate(tasks):
        chunks[index % args.workers].append(task)
    for index, chunk in enumerate(chunks):
        (out / f"{args.prefix}-{index}.jsonl").write_text(
            "".join(json.dumps(task, ensure_ascii=False, sort_keys=True) + "\n" for task in chunk),
            encoding="utf-8",
        )
    print(json.dumps({"tasks": len(tasks), "workers": args.workers, "chunks": [len(chunk) for chunk in chunks]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
