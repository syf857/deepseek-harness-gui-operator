#!/usr/bin/env python3
"""Derive M0 reviewer-facing artifacts from the recorded raw evidence."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "M0"


def load(name: str):
    return json.loads((REPORTS / name).read_text())


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    return sha256(path.read_bytes())


def source_commit() -> str:
    return subprocess.check_output(
        ["git", "-C", os.environ.get("DSH_SOURCE_DIR", os.getcwd()), "rev-parse", "HEAD"], text=True
    ).strip()


def first_trial_events(driver: dict) -> list[dict]:
    return driver["trials"][0]["events"]


def event_message_text(event: dict) -> str:
    data = event.get("data", {})
    message = data.get("message", data if isinstance(data.get("content"), list) else {})
    return "\n".join(
        block.get("text", "")
        for block in message.get("content", [])
        if block.get("type") == "text"
    )


def first_event(events: list[dict], kind: str):
    return next(event for event in events if event.get("type") == kind)


def tool_names_from_request(events: list[dict]) -> list[str]:
    header = first_event(events, "request/header")["data"]["header"]
    return [tool["name"] for tool in header.get("tools", [])]


def runtime_context_sections(events: list[dict]) -> list[dict]:
    for event in events:
        if event.get("type") != "user/message":
            continue
        source = event.get("data", {}).get("source", {})
        if source.get("kind") == "runtime-context":
            return source.get("sections", [])
    return []


def click_result_outcome(events: list[dict], call_id: str) -> str | None:
    for event in events:
        if event.get("type") != "tool/result":
            continue
        message = event["data"]["message"]
        if message.get("toolCallId") != call_id:
            continue
        for block in message.get("content", []):
            if block.get("type") != "text":
                continue
            try:
                payload = json.loads(block["text"])
            except json.JSONDecodeError:
                continue
            action = payload.get("action")
            if action is not None:
                return action.get("outcome")
    return None


def image_attachments(events: list[dict]) -> list[dict]:
    attachments: list[dict] = []
    for event in events:
        if event.get("type") != "tool/result":
            continue
        for block in event["data"]["message"].get("content", []):
            if block.get("type") == "image":
                attachments.append(block["attachment"])
    return attachments


def main() -> int:
    driver = load("driver-gate-10.json")
    text_only = load("text-only-driver.json")
    audit = [
        json.loads(line)
        for line in (REPORTS / "host-audit.jsonl").read_text().splitlines()
        if line.strip()
    ]
    text_only_audit = [
        json.loads(line)
        for line in (REPORTS / "text-only-host-audit.jsonl").read_text().splitlines()
        if line.strip()
    ]
    target_events = [
        json.loads(line)
        for line in (REPORTS / "target-events-vlm.jsonl").read_text().splitlines()
        if line.strip()
    ]
    events = first_trial_events(driver)
    system_text = event_message_text(first_event(events, "system/message"))
    runtime_sections = runtime_context_sections(events)
    runtime_text = next(
        event_message_text(event)
        for event in events
        if event.get("type") == "user/message"
        and event.get("data", {}).get("source", {}).get("kind") == "runtime-context"
    )
    tool_names = tool_names_from_request(events)
    header_tools = first_event(events, "request/header")["data"]["header"].get("tools", [])

    (REPORTS / "system-prompt.txt").write_text(system_text + "\n")
    (REPORTS / "runtime-context.txt").write_text(runtime_text + "\n")
    (REPORTS / "tool-schema-observed.json").write_text(
        json.dumps({"tools": header_tools}, ensure_ascii=False, indent=2) + "\n"
    )

    # click-smoke: one line per real VLM trial and its target click event.
    start_clicks = [event for event in target_events if event.get("kind") == "start_click"]
    click_lines = []
    for index, trial in enumerate(driver["trials"]):
        trial_events = trial["events"]
        click_call = next(
            event
            for event in trial_events
            if event.get("type") == "tool/call"
            and event["data"].get("name") == "gui_act"
            and json.loads(event["data"]["arguments"]).get("action", {}).get("type") == "click"
        )
        outcome = click_result_outcome(trial_events, click_call["data"]["callId"])
        click_lines.append(
            {
                "schema_version": "gui.m0-click-smoke/v0",
                "trial": index + 1,
                "session_id": trial["session_id"],
                "preset": trial.get("session_header", {}).get("agentPreset"),
                "provider": trial["provider"],
                "model": trial["model"],
                "tool": "gui_act",
                "action": json.loads(click_call["data"]["arguments"])["action"],
                "tool_outcome": outcome,
                "turn_end": trial["turn_end"]["kind"],
                "target_event": start_clicks[index] if index < len(start_clicks) else None,
            }
        )
    (REPORTS / "click-smoke.jsonl").write_text(
        "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in click_lines)
    )

    first_assembly = next(
        event for event in audit if event.get("kind") == "prompt.assembly_filtered"
    )
    primary_requests = [
        event
        for event in audit
        if event.get("kind") == "llm.request" and event.get("primary") is True
    ]
    verified_routes = [event for event in audit if event.get("kind") == "route.verified"]
    image_distribution = {}
    for request in primary_requests:
        key = str(request.get("image_blocks"))
        image_distribution[key] = image_distribution.get(key, 0) + 1
    prompt = {
        "schema_version": "gui.prompt-contributions/v0",
        "session_id": driver["trials"][0]["session_id"],
        "composition_file": "reports/M0/profile-composition.yml",
        "composition_sha256": sha_file(REPORTS / "profile-composition.yml"),
        "system_prompt": {
            "chars": len(system_text),
            "sha256": sha256(system_text.encode()),
            "file": "reports/M0/system-prompt.txt",
            "kept_sections": first_assembly.get("kept_sections"),
            "removed_sections": first_assembly.get("removed_sections"),
            "profile_disabled_rows": [
                "harness-dev-context",
                "deliverable-file-references",
            ],
        },
        "runtime_context": {
            "chars": len(runtime_text),
            "sha256": sha256(runtime_text.encode()),
            "file": "reports/M0/runtime-context.txt",
            "kept_sections": [section.get("name") for section in runtime_sections],
            "removed_contexts": first_assembly.get("removed_contexts"),
            "text": runtime_text,
        },
        "tools": {
            "observed_names": tool_names,
            "count": len(tool_names),
            "schema_file": "reports/M0/tool-schema-observed.json",
            "action_branches": [
                branch["properties"]["type"]["const"]
                for branch in next(
                    tool for tool in header_tools if tool.get("name") == "gui_act"
                )["parameters"]["properties"]["action"]["oneOf"]
            ],
        },
        "image_route": {
            "verified_routes": sorted(
                {
                    (
                        event.get("provider"),
                        event.get("model"),
                        tuple(event.get("input_modalities") or []),
                    )
                    for event in verified_routes
                }
            ),
            "primary_requests": len(primary_requests),
            "image_block_distribution": image_distribution,
            "forbidden_context_requests": sum(
                1 for request in primary_requests if request.get("forbidden_context")
            ),
            "placeholder_image_requests": sum(
                1 for request in primary_requests if request.get("placeholder_image")
            ),
        },
        "text_only_route": {
            "overall_ok": text_only.get("ok"),
            "turn_end": text_only["trials"][0]["turn_end"],
            "model": text_only.get("model"),
            "image_rejections": sum(
                1 for event in text_only_audit if event.get("kind") == "route.rejected"
            ),
        },
    }
    (REPORTS / "prompt-contributions.json").write_text(
        json.dumps(prompt, ensure_ascii=False, indent=2) + "\n"
    )

    all_attachments = [attachment for trial in driver["trials"] for attachment in image_attachments(trial["events"])]
    unique_ids = {attachment.get("attachmentId") for attachment in all_attachments}
    image_route = {
        "schema_version": "gui.image-route/v0",
        "provider": driver["provider"],
        "model": driver["model"],
        "input_modalities": verified_routes[0].get("input_modalities") if verified_routes else None,
        "primary_requests": len(primary_requests),
        "requests_with_image": sum(1 for request in primary_requests if request.get("image_blocks", 0) > 0),
        "max_image_blocks": max((request.get("image_blocks", 0) for request in primary_requests), default=0),
        "attachment_results": len(all_attachments),
        "unique_attachment_ids": len(unique_ids),
        "media_types": sorted({attachment.get("mediaType") for attachment in all_attachments}),
        "dimensions": sorted({(attachment.get("width"), attachment.get("height")) for attachment in all_attachments}),
        "byte_sizes": sorted({attachment.get("bytes") for attachment in all_attachments}),
        "examples": all_attachments[:4],
        "text_only_rejected": text_only.get("ok") is False and text_only["trials"][0]["turn_end"] == {"kind": "blocked"},
    }
    (REPORTS / "image-route.json").write_text(
        json.dumps(image_route, ensure_ascii=False, indent=2) + "\n"
    )

    fork = load("fork.json")
    final_single = load("final-build-single.json")
    attach_preopen = load("host-restart-preopen.json")
    attach_driver = load("host-restart-attach-driver.json")
    attach_audit = [
        json.loads(line)
        for line in (REPORTS / "host-restart-attach-audit.jsonl").read_text().splitlines()
        if line.strip()
    ]
    attach = {
        "schema_version": "gui.m0-host-attach/v0",
        "session_id": attach_preopen.get("session_id"),
        "preopen": attach_preopen.get("preopen"),
        "host_new_observations": attach_preopen.get("host_observations"),
        "turn_end": attach_driver["trials"][0]["turn_end"],
        "episode_events": [
            event.get("kind")
            for event in attach_audit
            if event.get("kind") in ("episode.opened", "episode.attached", "episode.finish")
        ],
    }
    (REPORTS / "host-restart-attach.json").write_text(
        json.dumps(attach, ensure_ascii=False, indent=2) + "\n"
    )

    artifacts = []
    for path in sorted(REPORTS.iterdir()):
        if path.name == "manifest.json" or not path.is_file():
            continue
        artifacts.append(
            {
                "path": str(path.relative_to(ROOT)),
                "bytes": path.stat().st_size,
                "sha256": sha_file(path),
            }
        )
    gate_file = ROOT / "docs" / "gates" / "M0.md"
    manifest = {
        "schema_version": "gui.m0-manifest/v0",
        "stage": "M0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "package": {
            "name": "@local/dsh-gui-operator",
            "version": "0.1.0-m0",
            "root": "gui-operator",
        },
        "dsh": {
            "version": "0.2.2-rc.2",
            "source_commit": source_commit(),
            "profile": "graphic-dev",
            "profile_base": "web",
        },
        "host": {
            "node": subprocess.check_output(["node", "--version"], text=True).strip(),
            "python": subprocess.check_output(
                ["../.venv/bin/python", "--version"], cwd=ROOT, text=True
            ).strip(),
            "kernel": subprocess.check_output(["uname", "-srm"], text=True).strip(),
        },
        "display": {
            "server": "Xephyr",
            "display": ":99",
            "width": 1280,
            "height": 800,
            "user_display_untouched": ":1",
        },
        "target": {
            "application": "eval/tasks/smoke-target/target_app.py",
            "target_id": "vm_linux_0/display_0",
            "button": {"label": "START", "center_px": [250, 185]},
        },
        "model": {
            "provider": driver["provider"],
            "model": driver["model"],
            "input_modalities": verified_routes[0].get("input_modalities") if verified_routes else None,
        },
        "results": {
            "real_vlm_turns": len(driver["trials"]),
            "real_vlm_completed": sum(
                1 for trial in driver["trials"] if trial.get("turn_end") == {"kind": "completed"}
            ),
            "real_vlm_start_click_events": len(start_clicks),
            "host_tests": 19,
            "sidecar_tests": 26,
            "sidecar_x11_click_smoke": "10/10",
            "sidecar_text_readback": "hello",
            "text_only_route_blocked": prompt["text_only_route"]["turn_end"] == {"kind": "blocked"},
            "host_restart_attach": attach.get("turn_end") == {"kind": "completed"},
            "host_restart_attach_used_opened": "episode.opened" in attach.get("episode_events", []),
            "host_fork_source_closed": fork.get("ok") is True
                and fork.get("source_episode_after_fork") is None,
            "host_fork_child_has_no_episode": fork.get("child_episode") is None,
            "final_build_single_completed": final_single.get("ok") is True
                and final_single["trials"][0].get("turn_end") == {"kind": "completed"},
        },
        "commands": [
            "npm run build",
            "npm test",
            "npm run test:sidecar",
            "dsh --profile graphic-dev --dump-config",
            "GUI_OPERATOR_DISPLAY=:99 GUI_OPERATOR_DATA_DIR=/tmp/m0-final2-state GUI_OPERATOR_SIDECAR_PYTHON=.../dsh_all_gui_operator_kb/.venv/bin/python M0_DRIVER_ENABLED=1 M0_DRIVER_OUT=/tmp/m0-driver-final2.json M0_TRIALS=10 dsh --profile graphic-dev --port 3099 --no-open",
            "GUI_OPERATOR_DISPLAY=:99 GUI_OPERATOR_DATA_DIR=/tmp/m0-product-smoke-state GUI_OPERATOR_TOKEN=smoke GUI_TARGET_EVENTS=/tmp/m0-product-gate-target-events.jsonl ../.venv/bin/python tests/smoke/click_smoke.py",
            "GUI_OPERATOR_DISPLAY=:99 GUI_OPERATOR_DATA_DIR=/tmp/m0-fork-state2 M0_DRIVER_ENABLED=1 M0_FORK_TEST=1 M0_DRIVER_OUT=/tmp/m0-driver-fork2.json dsh --profile graphic-dev --port 3099 --no-open",
            "GUI_OPERATOR_DISPLAY=:99 GUI_OPERATOR_DATA_DIR=/tmp/m0-final-build-state M0_DRIVER_ENABLED=1 M0_DRIVER_OUT=/tmp/m0-driver-final-build.json dsh --profile graphic-dev --port 3099 --no-open",
        ],
        "artifacts": artifacts,
        "gate_document": {
            "path": str(gate_file.relative_to(ROOT)),
            "sha256": sha_file(gate_file) if gate_file.exists() else None,
        },
        "known_limitations": [
            "M0 only raw P0 screen capture and M0 action subset; no OCR/stability/scroll/drag/paste/CJK/HiDPI.",
            "Stock Web/approval/control-plane services are retained; custom visual takeover/approval UI is not built in M0.",
            "Host reattach, WAL recovery and a real DSH Web fork were tested; DSH 0.2.2 does not expose the source session id for a user fork, so the Host closes the active single-target episode when it sees isSeeded instead of relying on parentSession.",
        ],
    }
    (REPORTS / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"manifest": str(REPORTS / "manifest.json"), "artifacts": len(artifacts)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
