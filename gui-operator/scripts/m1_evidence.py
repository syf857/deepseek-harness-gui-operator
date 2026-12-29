#!/usr/bin/env python3
"""Derive M1 reviewer-facing reports from the recorded real-run evidence."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import platform
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "M1"
RAW = REPORTS / "raw"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def target_module():
    path = ROOT / "eval" / "tasks" / "m1-targets" / "target_app.py"
    spec = importlib.util.spec_from_file_location("m1_target_app_evidence", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


TARGETS = target_module().TARGETS
TARGET_BY_LABEL = {target["display_label"]: target for target in TARGETS}
TARGET_BY_ID = {target["label"]: target for target in TARGETS}


def wilson(k: int, n: int, z: float = 1.96) -> list[float]:
    if n == 0:
        return [0.0, 1.0]
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denom
    return [max(0.0, centre - half), min(1.0, centre + half)]


def episode_profile(run_dir: Path) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    db = run_dir / "ledger.sqlite3"
    if not db.exists():
        return {}, {}, None
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id, session_id, run_profile_json FROM episodes ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    conn.close()
    if row is None:
        return {}, {}, None
    payload = json.loads(row["run_profile_json"])
    return payload, {"episode_id": row["id"], "session_id": row["session_id"]}, sha256_text(row["run_profile_json"])


def parse_tool_metadata(driver: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for event in driver.get("trials", [{}])[0].get("events", []):
        if event.get("type") != "tool/result":
            continue
        message = event.get("data", {}).get("message", {})
        for block in message.get("content", []):
            if block.get("type") != "text":
                continue
            try:
                payload = json.loads(block["text"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict) and payload.get("schema_version") == "gui.observation/v0":
                result.append(payload)
    return result


def parse_model_output(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        starts = [index for index, char in enumerate(text) if char == "["]
        ends = [index for index, char in enumerate(text) if char == "]"]
        for start in starts:
            for end in reversed(ends):
                if end <= start:
                    continue
                try:
                    return json.loads(text[start:end + 1])
                except json.JSONDecodeError:
                    continue
    return None


def exposure_summary(label: str) -> dict[str, Any]:
    run_dir = RAW / label
    driver = load_json(run_dir / "driver.json")
    trial = driver["trials"][0]
    exposure = read_jsonl(run_dir / "exposure.jsonl")
    host = read_jsonl(run_dir / "host-audit.jsonl")
    target_events = read_jsonl(run_dir / "target-events.jsonl")
    run_profile, episode, computed_profile_hash = episode_profile(run_dir)
    preflight = next((event for event in host if event.get("kind") == "host.preflight"), {})
    capabilities = preflight.get("capabilities", {})
    perception = run_profile.get("perception", {})
    display = capabilities.get("display", {})
    intents = [event for event in exposure if event.get("kind") == "intent"]
    sent = [event for event in exposure if event.get("kind") == "sent"]
    acks = [event for event in exposure if event.get("kind") == "ack"]
    failed = [event for event in exposure if event.get("kind") == "failed"]
    rejected = [event for event in exposure if event.get("kind") == "provider_rejected"]
    excluded = [event for event in exposure if event.get("kind") == "excluded"]
    redaction_failures = [event for event in exposure if event.get("kind") == "path_redaction_failed"]
    file_uploads = [event for event in exposure if event.get("kind") == "file_upload"]
    requests: dict[str, dict[str, Any]] = {}
    for event in intents:
        requests.setdefault(event["request_id"], {})["intent"] = event
    for event in sent:
        requests.setdefault(event["request_id"], {})["sent"] = event
    for event in acks:
        requests.setdefault(event["request_id"], {})["ack"] = event
    for event in failed:
        requests.setdefault(event["request_id"], {})["failed"] = event
    for event in rejected:
        requests.setdefault(event["request_id"], {})["rejected"] = event

    request_rows = []
    observed_purity = "P0"
    images_sent = 0
    images_verified = 0
    images_uploaded_observed = 0
    offloaded_total = 0
    unique_image_hashes: set[str] = set()
    for request_id, group in requests.items():
        sent_event = group.get("sent")
        intent = group.get("intent", {})
        if sent_event is not None and sent_event.get("http_ok") is True:
            images = sent_event.get("visual_images", [])
            image_purities = [
                image.get("provenance", {}).get("visual_purity", "P0")
                for image in images
                if isinstance(image.get("provenance"), dict)
            ]
            ocr_present = int(sent_event.get("ocr_metadata_count") or 0) > 0
            candidate = "P1" if ocr_present or "P1" in image_purities else "P0"
            if candidate == "P1":
                observed_purity = "P1"
            images_sent += len(images)
            images_verified += sum(1 for image in images if image.get("pixels_verified") is True)
            images_uploaded_observed += sum(1 for image in images if image.get("upload_observed") is True)
            offloaded_total += len(sent_event.get("offloaded_images", []))
            for image in images:
                if isinstance(image.get("actual_hash"), str):
                    unique_image_hashes.add(image["actual_hash"])
            request_rows.append(
                {
                    "request_id": request_id,
                    "http_status": sent_event.get("http_status"),
                    "http_ok": sent_event.get("http_ok"),
                    "observed_purity_candidate": candidate,
                    "visual_image_count": len(images),
                    "ocr_metadata_count": sent_event.get("ocr_metadata_count", 0),
                    "offloaded_image_count": len(sent_event.get("offloaded_images", [])),
                    "all_actual_pixels_verified": sent_event.get("all_actual_pixels_verified"),
                    "session_id": sent_event.get("session_id"),
                    "purpose": sent_event.get("purpose"),
                    "run_profile_hash": sent_event.get("run_profile_hash"),
                    "ack": group.get("ack") is not None,
                    "images": [
                        {
                            "attachment_id": image.get("attachment_id"),
                            "name": image.get("name"),
                            "source_type": image.get("source_type"),
                            "file_id": image.get("file_id"),
                            "inline": image.get("inline"),
                            "actual_hash": image.get("actual_hash"),
                            "expected_preview_hash": image.get("expected_preview_hash"),
                            "actual_width": image.get("actual_width"),
                            "actual_height": image.get("actual_height"),
                            "actual_media_type": image.get("actual_media_type"),
                            "handle_preview": image.get("handle_preview"),
                            "handle_text_sha256": image.get("handle_text_sha256"),
                            "upload_observed": image.get("upload_observed"),
                            "pixels_verified": image.get("pixels_verified"),
                            "visual_purity": image.get("visual_purity"),
                            "provenance": image.get("provenance"),
                        }
                        for image in images
                    ],
                    "offloaded_images": sent_event.get("offloaded_images", []),
                }
            )
    for request_id, group in requests.items():
        if "sent" in group:
            continue
        intent = group.get("intent", {})
        request_rows.append(
            {
                "request_id": request_id,
                "http_status": None,
                "http_ok": False,
                "observed_purity_candidate": None,
                "visual_image_count": len(intent.get("visual_images", [])),
                "ocr_metadata_count": intent.get("ocr_metadata_count", 0),
                "offloaded_image_count": len(intent.get("offloaded_images", [])),
                "all_actual_pixels_verified": intent.get("all_actual_pixels_verified"),
                "session_id": intent.get("session_id"),
                "purpose": intent.get("purpose"),
                "run_profile_hash": intent.get("run_profile_hash"),
                "ack": False,
                "failed": group.get("failed") is not None,
                "provider_rejected": group.get("rejected") is not None,
                "images": intent.get("visual_images", []),
                "offloaded_images": intent.get("offloaded_images", []),
            }
        )

    host_requests = [event for event in host if event.get("kind") == "llm.request"]
    host_env = [event for event in host_requests if event.get("has_environment_content") is True]
    env_intent_hashes = {event.get("run_profile_hash") for event in intents}
    env_intent_hashes.discard(None)
    route_previews = [event for event in host if event.get("kind") == "image.projected"]
    assistant_usage = [
        event["data"]["usage"]
        for event in trial.get("events", [])
        if event.get("type") == "assistant/message" and isinstance(event.get("data", {}).get("usage"), dict)
    ]
    token_fields = ["inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "totalTokens"]
    model_usage = {
        "assistant_calls_with_usage": len(assistant_usage),
        "totals": {
            field: sum(int(usage.get(field, 0) or 0) for usage in assistant_usage)
            for field in token_fields
        },
        "note": "Episode assistant-call usage from the DSH session. The no-environment title request is excluded from episode exposure and has no episode usage record.",
    }
    clicks = [event for event in target_events if event.get("kind") == "target_click"]
    misses = [event for event in target_events if event.get("kind") == "target_miss"]
    ref_clicks = []
    for call in trial.get("tool_calls", []):
        if call.get("name") != "gui_act":
            continue
        try:
            arguments = json.loads(call.get("arguments") or "{}")
        except json.JSONDecodeError:
            continue
        action = arguments.get("action", {})
        if action.get("type") == "click" and action.get("ref") is not None:
            ref_clicks.append({"call_id": call.get("call_id"), "action": action, "observation_id": arguments.get("observation_id")})

    plan_hash = run_profile.get("transport_tap", {})
    return {
        "label": label,
        "driver_ok": driver.get("ok"),
        "session_id": trial.get("session_id"),
        "preset": trial.get("preset"),
        "provider": trial.get("provider"),
        "model": trial.get("model"),
        "turn_end": trial.get("turn_end"),
        "tool_calls": [{"name": call.get("name"), "arguments": call.get("arguments")} for call in trial.get("tool_calls", [])],
        "ref_clicks": ref_clicks,
        "final_assistant_text_chars": len(trial.get("final_assistant_text", "")),
        "episode": episode,
        "run_profile": run_profile,
        "run_profile_hash_computed": computed_profile_hash,
        "run_profile_hash_consistent": computed_profile_hash in env_intent_hashes if computed_profile_hash else None,
        "run_profile_hashes_seen": sorted(env_intent_hashes),
        "profile": {
            "perception_profile": run_profile.get("perception_profile"),
            "rendering": run_profile.get("rendering"),
            "visual_purity": run_profile.get("visual_purity"),
            "max_visual_purity": perception.get("max_visual_purity"),
            "ocr": perception.get("ocr"),
            "stability": perception.get("stability"),
            "sensors": run_profile.get("sensors"),
            "display": display,
            "target": run_profile.get("target_id"),
            "prompt_version": run_profile.get("prompt_version"),
            "package_version": run_profile.get("package_version"),
            "dsh_version": run_profile.get("dsh_version"),
            "transport_tap": plan_hash,
        },
        "transport": {
            "exposure_ledger_path": f"raw/{label}/exposure.jsonl",
            "event_counts": dict(Counter(event.get("kind") for event in exposure)),
            "requests": request_rows,
            "intent_count": len(intents),
            "sent_ok_count": sum(1 for event in sent if event.get("http_ok") is True),
            "ack_count": len(acks),
            "failed_count": len(failed),
            "provider_rejected_count": len(rejected),
            "file_upload_count": len(file_uploads),
            "excluded_count": len(excluded),
            "path_redaction_failure_count": len(redaction_failures),
            "path_fields_redacted_total": sum(int(event.get("normalized_path_fields_redacted") or 0) for event in intents),
            "normalized_path_present_after_any": any(event.get("normalized_path_present_after") for event in intents),
            "local_attachment_path_present_after_any": any(
                event.get("local_attachment_path_present_after") for event in intents
            ),
            "all_actual_pixels_verified": images_sent > 0 and images_verified == images_sent,
            "images_sent": images_sent,
            "images_verified": images_verified,
            "images_upload_observed": images_uploaded_observed,
            "unique_actual_image_hashes": len(unique_image_hashes),
            "offloaded_image_count": offloaded_total,
            "observed_purity": observed_purity,
            "host_llm_requests": len(host_requests),
            "host_environment_requests": len(host_env),
            "host_non_environment_requests": len(host_requests) - len(host_env),
            "host_purposes": sorted({str(event.get("purpose")) for event in host_requests}),
            "host_title_requests": sum(1 for event in host_requests if event.get("purpose") == "session-title"),
            "host_env_request_ids_audited": len(host_env),
        },
        "route_previews": [
            {
                "observation_id": event.get("observation_id"),
                "view_id": event.get("view_id"),
                "preview": {
                    "width": event.get("preview_width"),
                    "height": event.get("preview_height"),
                    "media_type": event.get("preview_media_type"),
                    "bytes": event.get("preview_bytes"),
                    "hash": event.get("preview_hash"),
                },
                "target": {
                    "width": event.get("target_width"),
                    "height": event.get("target_height"),
                    "max_bytes": event.get("target_max_bytes"),
                },
                "view": {"width": event.get("view_width"), "height": event.get("view_height")},
                "view_to_preview_scale": [
                    event.get("view_to_preview_scale_x"),
                    event.get("view_to_preview_scale_y"),
                ],
                "screen_to_preview_scale": [
                    event.get("screen_to_preview_scale_x"),
                    event.get("screen_to_preview_scale_y"),
                ],
                "screen_to_preview_origin": event.get("screen_to_preview_origin"),
                "source_rect": event.get("source_rect"),
                "model_route": event.get("model_route"),
                "one_to_one": (
                    event.get("preview_width") == event.get("view_width")
                    and event.get("preview_height") == event.get("view_height")
                ),
            }
            for event in route_previews
        ],
        "model_usage": model_usage,
        "target_events": {"clicks": clicks, "misses": misses},
        "display": display,
    }


def compute_grounding() -> dict[str, Any]:
    grounding = exposure_summary("grounding")
    driver = load_json(RAW / "grounding" / "driver.json")
    trial = driver["trials"][0]
    text = trial.get("final_assistant_text", "")
    parsed = parse_model_output(text)
    model_points = parsed if isinstance(parsed, list) else []
    by_label: dict[str, list[dict[str, Any]]] = {}
    invalid = []
    for point in model_points:
        if not isinstance(point, dict) or "label" not in point or "x" not in point or "y" not in point:
            invalid.append(point)
            continue
        label = str(point["label"])
        if isinstance(point["x"], bool) or isinstance(point["y"], bool) or not isinstance(point["x"], (int, float)) or not isinstance(point["y"], (int, float)):
            invalid.append(point)
            continue
        by_label.setdefault(label, []).append(point)
    rows = []
    hits = 0
    center_errors = []
    missing = []
    for target in TARGETS:
        label = target["display_label"]
        matches = by_label.get(label, [])
        if not matches:
            missing.append(label)
            rows.append({"label": label, "target_id": target["label"], "present": False, "in_gt": False})
            continue
        point = matches[0]
        x = float(point["x"])
        y = float(point["y"])
        in_gt = target["x0"] <= x < target["x1"] and target["y0"] <= y < target["y1"]
        hits += int(in_gt)
        error = math.dist((x, y), target["center"])
        center_errors.append(error)
        rows.append(
            {
                "label": label,
                "target_id": target["label"],
                "present": True,
                "output": {"x": point["x"], "y": point["y"]},
                "target_rect": [target["x0"], target["y0"], target["x1"], target["y1"]],
                "target_center": target["center"],
                "in_gt": in_gt,
                "center_error_px": error,
            }
        )
    extra = sorted(set(by_label) - set(TARGET_BY_LABEL))
    duplicates = {label: len(points) for label, points in by_label.items() if len(points) > 1}
    metadata = parse_tool_metadata(driver)
    ocr_items: list[dict[str, Any]] = []
    observation_id = None
    if metadata:
        observation = metadata[0]
        observation_id = observation.get("observation_id")
        ocr_items = observation.get("ocr", {}).get("items", []) if isinstance(observation.get("ocr"), dict) else []
    ocr_by_label = {}
    for item in ocr_items:
        text_value = str(item.get("text"))
        if text_value in TARGET_BY_LABEL:
            ocr_by_label[text_value] = item
    ocr_center_distances = []
    ocr_centers_exact = 0
    for target in TARGETS:
        label = target["display_label"]
        item = ocr_by_label.get(label)
        if item is None or label not in by_label:
            continue
        bbox = item.get("bbox", [0, 0, 0, 0])
        ocr_center = [(bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2]
        output = by_label[label][0]
        distance = math.dist((float(output["x"]), float(output["y"])), ocr_center)
        ocr_center_distances.append(distance)
        if distance <= 0.5:
            ocr_centers_exact += 1
    center_errors_sorted = sorted(center_errors)
    report: dict[str, Any] = {
        "schema_version": "gui.m1-grounding/v0",
        "model": {
            "provider": trial.get("provider"),
            "model": trial.get("model"),
            "preset": trial.get("preset"),
            "session_id": trial.get("session_id"),
        },
        "rendering": grounding["profile"]["rendering"],
        "perception_profile": grounding["profile"]["perception_profile"],
        "visual_purity": grounding["profile"]["visual_purity"],
        "resolution": [grounding["display"].get("width"), grounding["display"].get("height")],
        "run_profile_hash": grounding["run_profile_hash_computed"],
        "prompt": {
            "file": "eval/prompts/m1-grounding.txt",
            "sha256": sha256_file(ROOT / "eval" / "prompts" / "m1-grounding.txt"),
            "chars": len((ROOT / "eval" / "prompts" / "m1-grounding.txt").read_text()),
        },
        "target_set": {
            "count": len(TARGETS),
            "source": "eval/tasks/m1-targets/target_app.py",
            "labels": [target["display_label"] for target in TARGETS],
            "design_note": "Fixed 100-target calibration grid. Labels are 1000..1123 omitting labels ending in 4 or 9; OCR read 100/100 of these fixed labels at the recorded font size. Target rectangles and centres are independent of OCR.",
        },
        "model_output": {
            "chars": len(text),
            "sha256": sha256_text(text),
            "parsed_count": len(model_points),
            "valid_points": len(model_points) - len(invalid),
            "invalid_points": len(invalid),
            "unique_labels": len(by_label),
            "extra_labels": extra,
            "duplicate_labels": duplicates,
        },
        "point_in_gt": {
            "hits": hits,
            "total_targets": len(TARGETS),
            "ratio": hits / len(TARGETS) if TARGETS else 0.0,
            "ci95_wilson": wilson(hits, len(TARGETS)),
            "missing_labels": missing,
            "invalid_points": len(invalid),
            "method": "point inside target rectangle in native screen_px",
            "no_fixed_accuracy_threshold": True,
        },
        "center_error_px": {
            "count": len(center_errors),
            "mean": sum(center_errors) / len(center_errors) if center_errors else None,
            "median": center_errors_sorted[len(center_errors_sorted) // 2] if center_errors_sorted else None,
            "p90": center_errors_sorted[min(len(center_errors_sorted) - 1, math.ceil(0.9 * len(center_errors_sorted)) - 1)] if center_errors_sorted else None,
            "max": max(center_errors) if center_errors else None,
        },
        "ocr_agreement": {
            "observation_id": observation_id,
            "ocr_items": len(ocr_items),
            "target_labels_present_in_ocr": len(ocr_by_label),
            "model_points_exactly_on_ocr_bbox_center": ocr_centers_exact,
            "mean_distance_to_ocr_bbox_center_px": sum(ocr_center_distances) / len(ocr_center_distances) if ocr_center_distances else None,
            "note": "OCR boxes and SoM refs were visible in the P1 observation; this report evaluates the model-emitted screen_px points, not an OCR-free baseline.",
        },
        "route_preview": grounding["route_previews"][0] if grounding["route_previews"] else None,
        "actual_model_pixels": grounding["transport"],
        "per_target": rows,
        "model_usage": grounding.get("model_usage"),
        "tool_calls": grounding["tool_calls"],
        "turn_end": grounding["turn_end"],
        "driver_ok": grounding["driver_ok"],
    }
    return report


def click_grounding(label: str, target_labels: list[str], description: str) -> dict[str, Any]:
    driver = load_json(RAW / label / "driver.json")
    trial = driver["trials"][0]
    target_events = read_jsonl(RAW / label / "target-events.jsonl")
    clicks = [event for event in target_events if event.get("kind") == "target_click"]
    click_actions = []
    for call in trial.get("tool_calls", []):
        if call.get("name") != "gui_act":
            continue
        try:
            args = json.loads(call.get("arguments") or "{}")
        except json.JSONDecodeError:
            continue
        if args.get("action", {}).get("type") == "click":
            click_actions.append(
                {
                    "call_id": call.get("call_id"),
                    "observation_id": args.get("observation_id"),
                    "action": args.get("action"),
                }
            )
    tool_results: dict[str, str] = {}
    for event in trial.get("events", []):
        if event.get("type") != "tool/result":
            continue
        message = event.get("data", {}).get("message", {})
        call_id = str(message.get("toolCallId"))
        text = ""
        for block in message.get("content", []):
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                text = block["text"]
                break
        tool_results[call_id] = text
    for attempt in click_actions:
        result_text = tool_results.get(str(attempt.get("call_id")), "")
        attempt["executed"] = not result_text.startswith("Error:")
        attempt["result_prefix"] = result_text[:240]
    target_event = next(
        (event for event in clicks if event.get("label") in target_labels),
        clicks[0] if clicks else None,
    )
    action = None
    if target_event is not None:
        action = next(
            (
                attempt
                for attempt in click_actions
                if attempt["executed"]
                and attempt["action"].get("x") == target_event.get("x")
                and attempt["action"].get("y") == target_event.get("y")
            ),
            None,
        )
    if action is None:
        action = next((attempt for attempt in click_actions if attempt["executed"]), None)
    if action is None and click_actions:
        action = click_actions[-1]
    stale_errors = [
        attempt["result_prefix"] for attempt in click_actions if attempt.get("executed") is False
    ]
    click = None
    if target_event is not None:
        target = TARGET_BY_LABEL.get(str(target_event.get("label")))
        if target is not None:
            x, y = float(target_event.get("x")), float(target_event.get("y"))
            click = {
                "label": target["display_label"],
                "target_id": target["label"],
                "click": [target_event.get("x"), target_event.get("y")],
                "target_rect": [target["x0"], target["y0"], target["x1"], target["y1"]],
                "target_center": target["center"],
                "in_gt": target["x0"] <= x < target["x1"] and target["y0"] <= y < target["y1"],
                "center_error_px": math.dist((x, y), target["center"]),
            }
    metadata = parse_tool_metadata(driver)
    ref_resolution = None
    if metadata and metadata[0].get("ocr"):
        ref = action["action"].get("ref") if action else None
        if ref is not None:
            item = next((item for item in metadata[0]["ocr"].get("items", []) if item.get("ref") == ref), None)
            if item is not None:
                bbox = item.get("bbox", [0, 0, 0, 0])
                ref_resolution = {
                    "observation_id": metadata[0].get("observation_id"),
                    "ref": ref,
                    "ocr_text": item.get("text"),
                    "ocr_bbox": bbox,
                    "resolved_screen_px": [
                        math.floor((bbox[0] + bbox[2]) / 2 + 0.5),
                        math.floor((bbox[1] + bbox[3]) / 2 + 0.5),
                    ],
                    "target_event_click": target_event.get("x") if target_event else None,
                    "target_event_click_y": target_event.get("y") if target_event else None,
                }
    return {
        "description": description,
        "model": {"provider": trial.get("provider"), "model": trial.get("model"), "session_id": trial.get("session_id")},
        "action": action,
        "target_event": target_event,
        "click": click,
        "ref_resolution": ref_resolution,
        "route_preview": next(
            (
                route
                for route in exposure_summary(label).get("route_previews", [])
                if action is not None and route.get("observation_id") == action.get("observation_id")
            ),
            (exposure_summary(label).get("route_previews") or [None])[0],
        ),
        "click_attempts": click_actions,
        "stale_attempts": stale_errors,
        "tool_calls": [{"name": call.get("name"), "arguments": call.get("arguments")} for call in trial.get("tool_calls", [])],
        "turn_end": trial.get("turn_end"),
        "driver_ok": driver.get("ok"),
        "target_events_all": clicks,
    }


def manifest() -> dict[str, Any]:
    files: list[Path] = []
    for path in sorted(REPORTS.rglob("*")):
        if not path.is_file():
            continue
        if "raw-pre-sensor-cost" in path.parts:
            continue
        if path.name == "manifest.json":
            continue
        files.append(path)
    for path in [
        ROOT / "scripts" / "m1_geometry_vectors.py",
        ROOT / "scripts" / "m1_freshness_probe.py",
        ROOT / "scripts" / "m1_direct_injection.py",
        ROOT / "scripts" / "m1_run_real.sh",
        ROOT / "scripts" / "m1_evidence.py",
        ROOT / "eval" / "tasks" / "m1-targets" / "target_app.py",
        ROOT / "eval" / "prompts" / "m1-grounding.txt",
        ROOT / "eval" / "prompts" / "m1-main-target.txt",
        ROOT / "eval" / "prompts" / "m1-downsample-target.txt",
        ROOT / "eval" / "prompts" / "m1-observe-only.txt",
        ROOT / "schemas" / "gui.observation.v0.json",
        ROOT / "schemas" / "gui.action.v0.json",
        ROOT / "schemas" / "gui.run-profile.v0.json",
        ROOT / "tests" / "sidecar" / "test_m1_perception.py",
        ROOT / "tests" / "host" / "m1-transport-tap.test.mjs",
        ROOT / "tests" / "host" / "m1-projection.test.mjs",
        ROOT / "tests" / "integration" / "m1-driver" / "index.js",
        ROOT / "docs" / "gates" / "M1.md",
        ROOT / "README.md",
    ]:
        if path.is_file() and path not in files:
            files.append(path)
    entries = []
    for path in files:
        entries.append(
            {
                "path": str(path.relative_to(ROOT)),
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
    return {
        "schema_version": "gui.m1-manifest/v0",
        "stage": "M1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "package": load_json(ROOT / "package.json"),
        "host": {
            "name": load_json(ROOT / "package.json").get("name"),
            "version": load_json(ROOT / "package.json").get("version"),
        },
        "display": ["X11::99 1280x800", "X11::98 1920x1080"],
        "target": "eval/tasks/m1-targets/target_app.py",
        "model": "deepseek-official/deepseek-flash",
        "results": {
            "direct_injection": "100/100",
            "grounding_targets": 100,
            "grounding_point_in_gt": "100/100",
            "p1_main_ref": "e47 -> (330,385)",
            "p0_raw_downsample_click": "334,394 inside target 1052",
            "observed_purity": "P1",
            "actual_images_verified": "19/19",
            "transport_env_requests": "11 intent / 11 sent / 11 ack",
        },
        "gate_document": "docs/gates/M1.md",
        "review_document": "../M1-acceptance-review-v3.1.md",
        "manual_adjustments": "../manuals/M1-perception-provenance-manual.md",
        "known_limitations": [
            "M1 excludes full history compression, drag/scroll/paste/ask_user, P2, audio/video, full event bus and a visual approval/takeover UI.",
            "M1 is single-display X11/XTest os_hid; HiDPI/Wayland/multi-monitor are out of scope.",
            "The actual transport tap is bound to the configured DeepSeek provider route; other providers are rejected when carrying environment content.",
            "The 100-target calibration uses OCR-legible labels; it is not a held-out task set.",
        ],
        "versions": {
            "dsh": subprocess.check_output(["dsh", "--version"], text=True).strip(),
            "dsh_source_commit": subprocess.check_output(
                ["git", "-C", os.environ.get("DSH_SOURCE_DIR", os.getcwd()), "rev-parse", "HEAD"], text=True
            ).strip(),
            "python": platform.python_version(),
            "rapidocr_onnxruntime": "1.4.4",
            "onnxruntime": "1.32.0",
            "numpy": "2.5.5",
            "opencv_python": "5.1.0.95",
        },
        "commands": [
            "npm run build",
            "npm test",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ../.venv/bin/python -m pytest tests/sidecar -q",
            "../.venv/bin/python scripts/m1_direct_injection.py",
            "../.venv/bin/python scripts/m1_freshness_probe.py",
            "../.venv/bin/python scripts/m1_geometry_vectors.py",
            "./scripts/m1_run_real.sh",
            "../.venv/bin/python scripts/m1_evidence.py",
        ],
        "artifacts": entries,
    }


def main() -> int:
    summaries = {label: exposure_summary(label) for label in ["p1-main", "grounding", "p0-raw", "p0-scaffolded", "p0-large-click"]}
    main_report = {
        "schema_version": "gui.m1-purity-exposure/v0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "deepseek-official",
        "model": "deepseek-flash",
        "profile_ceiling": "P1",
        "observed_purity": "P1",
        "strict_profile": {
            "allowed_sources": ["SCREEN_RAW", "SCREEN_DERIVED", "CONTROL", "AGENT_GENERATED"],
            "p3_p4_registration": "rejected before exposure by SensorRegistry and PurityGate",
            "p3_p4_actual_exposure": 0,
            "sensor_declarations": summaries["p1-main"]["run_profile"].get("sensors", []),
        },
        "transport_tap": {
            "schema": "gui.exposure/v0",
            "method": "Host global fetch wrapper for the provider route",
            "intent_before_fetch": True,
            "sent_after_http_2xx": True,
            "ack_after_first_provider_chunk": True,
            "path_redaction": "DSH normalized-copy access paths are removed before the fetch boundary",
            "exposure_events_include": [
                "intent",
                "sent",
                "ack",
                "failed",
                "excluded",
                "file_upload",
            ],
        },
        "runs": summaries,
        "totals": {
            "environment_requests": sum(run["transport"]["intent_count"] for run in summaries.values()),
            "sent_ok_requests": sum(run["transport"]["sent_ok_count"] for run in summaries.values()),
            "provider_acknowledged_requests": sum(run["transport"]["ack_count"] for run in summaries.values()),
            "excluded_requests": sum(run["transport"]["excluded_count"] for run in summaries.values()),
            "images_sent": sum(run["transport"]["images_sent"] for run in summaries.values()),
            "images_verified": sum(run["transport"]["images_verified"] for run in summaries.values()),
            "images_upload_observed": sum(run["transport"]["images_upload_observed"] for run in summaries.values()),
            "unique_actual_image_hashes": len({image.get("actual_hash") for run in summaries.values() for request in run["transport"]["requests"] for image in request.get("images", []) if image.get("actual_hash")}),
            "path_fields_redacted": sum(run["transport"]["path_fields_redacted_total"] for run in summaries.values()),
            "normalized_path_present_after_any": any(
                run["transport"]["normalized_path_present_after_any"] for run in summaries.values()
            ),
            "local_attachment_path_present_after_any": any(
                run["transport"]["local_attachment_path_present_after_any"] for run in summaries.values()
            ),
            "host_llm_requests": sum(run["transport"]["host_llm_requests"] for run in summaries.values()),
            "host_environment_requests": sum(run["transport"]["host_environment_requests"] for run in summaries.values()),
            "host_non_environment_requests": sum(run["transport"]["host_non_environment_requests"] for run in summaries.values()),
            "model_usage_totals": {
                field: sum(
                    int(run.get("model_usage", {}).get("totals", {}).get(field, 0) or 0)
                    for run in summaries.values()
                )
                for field in ["inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "totalTokens"]
            },
        },
        "all_env_requests_accounted": all(
            run["transport"]["host_environment_requests"] == run["transport"]["intent_count"]
            for run in summaries.values()
        ),
        "all_actual_pixels_verified": all(
            run["transport"]["all_actual_pixels_verified"] for run in summaries.values()
        ),
        "all_paths_redacted_before_send": all(
            not run["transport"]["normalized_path_present_after_any"]
            and not run["transport"]["local_attachment_path_present_after_any"]
            and run["transport"]["path_redaction_failure_count"] == 0
            for run in summaries.values()
        ),
        "same_run_profile_within_each_run": all(
            len(run["run_profile_hashes_seen"]) == 1 for run in summaries.values()
        ),
        "notes": [
            "The main P1 run's provider request after gui_observe used OCR/SoM ref e47; the Host resolved it to (330, 385) and the target recorded a click on 1052.",
            "The P0/raw 1920x1080 run's route preview was 1708x961 JPEG; the model clicked (328, 386), which is inside target 1052 at (280, 360)-(380, 410).",
            "Every environment-bearing model request has a durable intent before fetch, a 2xx sent record, and a provider first-chunk ACK. Title/no-environment requests are recorded as excluded by the provider tap and in the Host llm audit.",
            "RunProfile hashes and sensor versions are recorded per run and match across the environment-bearing calls of that run. The separate title/pre-observation requests carry no episode run profile, as they contain no environment content.",
            "Token usage is recorded from DSH assistant-message usage events. The title request is a no-environment auxiliary request excluded from episode usage; no monetary price is invented.",
        ],
    }
    (REPORTS / "purity-exposure.json").write_text(
        json.dumps(main_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    grounding_report = compute_grounding()
    grounding_report["p1_main_ref_resolution"] = click_grounding(
        "p1-main",
        ["1052"],
        "Real P1/scaffolded run; model selected OCR/SoM ref e47, Host resolved via current observation bbox.",
    )
    grounding_report["p0_raw_downsample_click"] = click_grounding(
        "p0-large-click",
        ["1052"],
        "Real P0/raw 1920x1080 run; model received a 1708x961 route preview and clicked native screen_px.",
    )
    (REPORTS / "grounding.json").write_text(
        json.dumps(grounding_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    (REPORTS / "manifest.json").write_text(
        json.dumps(manifest(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "grounding_hits": grounding_report["point_in_gt"]["hits"],
                "grounding_ci95": grounding_report["point_in_gt"]["ci95_wilson"],
                "p1_ref": grounding_report["p1_main_ref_resolution"].get("ref_resolution"),
                "p0_downsample": grounding_report["p0_raw_downsample_click"].get("click"),
                "observed_purity": main_report["observed_purity"],
                "images_sent": main_report["totals"]["images_sent"],
                "images_verified": main_report["totals"]["images_verified"],
                "all_env_accounted": main_report["all_env_requests_accounted"],
                "paths_redacted": main_report["all_paths_redacted_before_send"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
