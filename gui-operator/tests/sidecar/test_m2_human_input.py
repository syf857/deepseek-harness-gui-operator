from __future__ import annotations

import json
import struct

from sidecar.human_input import X11HumanInputMonitor, parse_raw_event


def raw_event(*, device_id: int = 2, source_id: int = 15, detail: int = 1, time_ms: int = 1234) -> bytes:
    return struct.pack("<HIIHH", device_id, time_ms, detail, source_id, 0) + b"\x00" * 14


def test_parse_raw_event_layout_and_kind():
    parsed = parse_raw_event(15, raw_event(source_id=11, detail=1))
    assert parsed is not None
    assert parsed.kind == "button_press"
    assert parsed.device_id == 2
    assert parsed.source_id == 11
    assert parsed.detail == 1
    assert parsed.time_ms == 1234


def test_monitor_ignores_xtest_and_stops_on_physical_source(harness):
    episode = harness.open()
    monitor = X11HumanInputMonitor(
        harness,
        display_name="",
        ignore_source_ids={4, 5},
    )

    # XTEST is the sidecar's own gateway and must not look like a human.
    assert monitor.feed_raw_event(15, raw_event(source_id=4)) is False
    assert harness.ledger.get_target(harness.config.target_id)["control_state"] == "AGENT_ACTIVE"

    # A non-XTEST source (the raw source id a physical device exposes) must
    # gate the target and mark the active episode as assisted_takeover.
    assert monitor.feed_raw_event(15, raw_event(source_id=15, detail=1)) is True
    target = harness.ledger.get_target(harness.config.target_id)
    assert target["control_state"] == "HUMAN_ACTIVE"
    assert harness.ledger.final_autonomy(episode["episode_id"]) == "assisted_takeover"

    public = harness.episodes.last_episode(session_id=episode["session_id"])
    assert public is not None
    assert [event["kind"] for event in public["assistance_events"]] == ["HUMAN_ACTION"]
    assistance = public["assistance_events"][0]
    assert assistance["actor"] == "human"
    assert assistance["source"] == "x11_input"
    assert assistance["takeover_ref"] == "x11_human_input"
    assert "physical X11 button_press" in assistance["payload"]["reason"]

    audit = harness.ledger.audit_events(episode["episode_id"])
    detected = [event for event in audit if event["kind"] == "human_input.detected"]
    assert len(detected) == 1
    data = json.loads(detected[0]["payload_json"])
    assert data["source_id"] == 15
    assert data["takeover_ref"] == "x11_human_input"
    assert data["target_state"] == "HUMAN_ACTIVE"

    # Repeated physical input while human control is already active must not
    # append another takeover/assistance record.
    monitor.feed_raw_event(15, raw_event(source_id=15, detail=1))
    public_after = harness.episodes.last_episode(session_id=episode["session_id"])
    assert len(public_after["assistance_events"]) == 1
    assert monitor.status()["detections"] == 1


def test_monitor_does_not_trigger_without_active_episode(harness):
    monitor = X11HumanInputMonitor(
        harness,
        display_name="",
        ignore_source_ids={4, 5},
    )
    monitor.feed_raw_event(15, raw_event(source_id=15))
    assert harness.ledger.get_target(harness.config.target_id) is None
    assert monitor.status()["detections"] == 0
