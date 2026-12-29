#!/usr/bin/env python3
"""Read-only M2 evidence reconstruction.

Opens the sidecar SQLite ledger read-only, reads content-addressed raw/view
blobs, and reconstructs episode -> observations -> views -> actions/leases/
approvals/results plus durable assistance events. It never calls an actuator.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any


def load_trials(path: str | None) -> dict[str, Any]:
    if not path:
        return {}
    result: dict[str, Any] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item.get("episode_id"):
            result[item["episode_id"]] = item
    return result


def blob_check(state: Path, ref: str | None) -> dict[str, Any]:
    if not ref:
        return {"ref": None, "verified": False}
    expected = ref.rsplit("/", 1)[-1]
    path = state / "blobs" / expected
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {"ref": ref, "verified": False, "exists": False}
    actual = hashlib.sha256(data).hexdigest()
    return {"ref": ref, "verified": actual == expected, "exists": True, "bytes": len(data), "sha256": actual}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--episode-id", default=None)
    parser.add_argument("--trials", default=None)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    state = Path(args.state_dir)
    db = state / "ledger.sqlite3"
    uri = f"file:{db}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    trials = load_trials(args.trials)
    episodes = conn.execute(
        "SELECT * FROM episodes ORDER BY created_at ASC"
    ).fetchall()
    if args.episode_id:
        episodes = [row for row in episodes if row["id"] == args.episode_id]
    if args.limit and args.limit > 0:
        episodes = episodes[-args.limit:]
    output_episodes = []
    for episode in episodes:
        episode_id = episode["id"]
        assistance = []
        for row in conn.execute("SELECT * FROM assistance_events WHERE episode_id=? ORDER BY id", (episode_id,)):
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
            assistance.append(item)
        approvals = []
        for row in conn.execute("SELECT * FROM approvals WHERE episode_id=? ORDER BY rowid", (episode_id,)):
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
            approvals.append(item)
        actions = []
        for row in conn.execute("SELECT * FROM action_intents WHERE episode_id=? ORDER BY id", (episode_id,)):
            item = dict(row)
            item["action"] = json.loads(item.pop("action_json") or "{}")
            item["result"] = json.loads(item.pop("result_json")) if item.get("result_json") else None
            item["error"] = json.loads(item.pop("error_json")) if item.get("error_json") else None
            actions.append(item)
        observations = []
        for row in conn.execute("SELECT * FROM observations WHERE episode_id=? ORDER BY captured_mono", (episode_id,)):
            item = dict(row)
            view = conn.execute("SELECT * FROM views WHERE id=?", (row["view_id"],)).fetchone()
            raw = conn.execute("SELECT * FROM raw_frames WHERE id=?", (row["raw_frame_id"],)).fetchone()
            ocr = conn.execute("SELECT * FROM raw_frame_ocr WHERE raw_frame_id=?", (row["raw_frame_id"],)).fetchone()
            item["view_verified"] = blob_check(state, view["blob_ref"] if view else None)
            item["raw_verified"] = blob_check(state, raw["blob_ref"] if raw else None)
            item["view"] = dict(view) if view else None
            item["raw_frame"] = dict(raw) if raw else None
            item["ocr"] = {
                "model": ocr["model"] if ocr else None,
                "items": len(json.loads(ocr["items_json"])) if ocr and ocr["items_json"] else 0,
                "provenance": json.loads(ocr["provenance_json"]) if ocr and ocr["provenance_json"] else None,
            } if ocr else None
            observations.append(item)
        audit = conn.execute("SELECT * FROM audit_events WHERE episode_id=? ORDER BY id", (episode_id,)).fetchall()
        trial = trials.get(episode_id)
        output_episodes.append({
            "episode_id": episode_id,
            "session_id": episode["session_id"],
            "target_id": episode["target_id"],
            "state": episode["state"],
            "closed_reason": episode["closed_reason"],
            "final_autonomy": episode["final_autonomy"],
            "derived_from": episode["derived_from"],
            "run_profile_hash": (
                "sha256:" + hashlib.sha256((episode["run_profile_json"] or "").encode()).hexdigest()
                if episode["run_profile_json"] else None
            ),
            "assistance_events": assistance,
            "approvals": approvals,
            "actions": actions,
            "observations": observations,
            "audit_event_count": len(audit),
            "audit_kinds": sorted({row["kind"] for row in audit}),
            "oracle_trial": {
                "task_id": trial.get("task_id"),
                "success": trial.get("success"),
                "oracle_ok": trial.get("oracle_ok"),
                "oracle_failed": trial.get("oracle_failed"),
                "agent_mode": trial.get("agent_mode"),
                "rep": trial.get("rep"),
            } if trial else None,
        })
    manifest = {
        "schema_version": "gui.m2-replay/v0",
        "read_only": True,
        "sqlite_read_only_uri": True,
        "created_at": time.time(),
        "state_dir": str(state),
        "episode_count": len(output_episodes),
        "episodes": output_episodes,
        "note": "Replay is evidence reconstruction only; it does not assert third-party web/VLM/OS queue determinism.",
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
    Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(json.dumps({"episodes": len(output_episodes), "out": args.out, "bytes": len(text)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
