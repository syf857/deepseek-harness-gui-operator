from __future__ import annotations

import io
import json
import time

import pytest
from PIL import Image

from sidecar.conductor.registry import ActuatorDeclaration, SensorDeclaration, SensorRegistry
from sidecar.control.action_pipeline import measure_scroll_displacement, redact_action_for_audit
from sidecar.errors import BUDGET_EXCEEDED, POLICY_DENIED, GuiError
from sidecar.sensors.capture import CapturedFrame
from tests.sidecar.conftest import Harness


class _PngCapture:
    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.calls = 0

    def capture(self) -> CapturedFrame:
        self.calls += 1
        seq = self.harness.ledger.next_capture_seq()
        out = io.BytesIO()
        Image.new("RGB", (self.harness.config.width, self.harness.config.height), "white").save(out, format="PNG")
        data = out.getvalue()
        blob_ref, raw_hash = self.harness.blobs.put(data)
        now = time.monotonic()
        return CapturedFrame(
            raw_frame_id=f"f{seq:08d}", view_id=f"view_raw_{seq:08d}", capture_seq=seq,
            captured_mono=now, time_start=now, time_end=now,
            width=self.harness.config.width, height=self.harness.config.height,
            png=data, raw_hash=raw_hash, blob_ref=blob_ref, stable=None,
        )

    def health(self) -> bool:
        return True


def _install_capture(h: Harness) -> None:
    capture = _PngCapture(h)
    h.capture = capture
    h.episodes.capture = capture
    h.episodes.hub.capture = capture


def test_budget_grants_main_image_and_reserves_atomically(tmp_path):
    h = Harness.create(tmp_path)
    episode = h.open()
    plan = h.episodes.budget.grant(
        episode_id=episode["episode_id"], model_route="provider/model", allowance=1000,
        image_estimate=400, image_estimate_method="test-route-calibration",
        ocr_estimate=0, caps={"image": 2000, "ocr": 400, "grounding": 500, "total": 3000},
        allocation={"current_bundle_allowance": 1000},
    )
    assert plan["schema_version"] == "gui.budget/v0"
    assert plan["reserved"] == 400
    assert plan["slots"][0]["slot"] == "main_image" and plan["slots"][0]["status"] == "reserved"
    observation = h.observe(episode["episode_id"])
    assert observation["bundle"]["budget"]["reserved"] == 400
    assert observation["bundle"]["budget"]["observation_id"] == observation["observation_id"]
    h.episodes.budget.record_usage(
        episode_id=episode["episode_id"], session_id=episode["session_id"], provider="provider", model="model",
        usage={"inputTokens": 1200, "outputTokens": 30, "totalTokens": 1230},
        estimated_current_bundle=400, estimate_method="test-route-calibration",
    )
    status = h.episodes.budget.status(episode["episode_id"])
    assert status["usage_records"] == 1
    assert status["usage"]["input_tokens"] == 1200
    assert status["grant"]["reserved"] == 400
    h.close()


def test_budget_exceeded_is_zero_observation_and_zero_action(tmp_path):
    h = Harness.create(tmp_path)
    episode = h.open()
    with pytest.raises(GuiError) as exc:
        h.episodes.budget.grant(
            episode_id=episode["episode_id"], model_route="provider/model", allowance=100,
            image_estimate=400, image_estimate_method="test", ocr_estimate=0,
        )
    assert exc.value.code == BUDGET_EXCEEDED
    assert exc.value.details["plan"]["reserved"] == 0
    # An exceeded grant is not a pending reservation; the Host must not call
    # observe. The sidecar has no reserved bundle or action to dispatch.
    assert h.ledger.pending_budget(episode["episode_id"]) is None
    assert h.actuator.calls == []
    h.close()


def test_budget_drops_optional_ocr_and_reports_actual_p0(tmp_path):
    h = Harness.create(tmp_path, perception_profile="p1_scaffolded", ocr_required_override=False)
    _install_capture(h)
    episode = h.open()
    # Image fits, but the optional OCR slot does not fit.
    h.episodes.budget.grant(
        episode_id=episode["episode_id"], model_route="provider/model", allowance=450,
        image_estimate=400, image_estimate_method="test", ocr_estimate=350,
        caps={"image": 2000, "ocr": 400, "grounding": 500, "total": 3000},
    )
    observation = h.observe(episode["episode_id"])
    bundle = observation["bundle"]
    assert bundle["visual_purity"] == "P0"
    assert bundle["budget"]["dropped"][0]["slot"] == "ocr"
    assert "SENSOR_UNAVAILABLE" in bundle["control_hints"]
    assert not any(slot["kind"] == "text_boxes" for slot in bundle["slots"])
    assert h.episodes.budget.status(episode["episode_id"])["grant"]["reserved"] == 400
    h.close()


def test_eventbus_sequence_duplicate_coalesce_cursor_and_drops(tmp_path):
    h = Harness.create(tmp_path)
    bus = h.episodes.events
    sid = "evt-session"
    first = bus.publish(session_id=sid, kind="tick", source_class="CONTROL", payload={"n": 1}, event_id="evt-1")
    assert first["sequence"] == 1 and first["accepted"]
    dup = bus.publish(session_id=sid, kind="tick", source_class="CONTROL", payload={"n": 2}, event_id="evt-1")
    assert dup["duplicate"] is True and dup["sequence"] == 1
    one = bus.publish(session_id=sid, kind="tick", source_class="CONTROL", coalesce_key="ticks", payload={"n": 2})
    two = bus.publish(session_id=sid, kind="tick", source_class="CONTROL", coalesce_key="ticks", payload={"n": 3})
    assert one["sequence"] == 2 and two["coalesced"] is True and two["sequence"] == 2
    consumed = bus.consume(session_id=sid, consumer_id="c1", limit=10)
    assert [event["seq"] for event in consumed["events"]] == [1, 2]
    ack1 = bus.ack(session_id=sid, consumer_id="c1", sequence=2)
    ack2 = bus.ack(session_id=sid, consumer_id="c1", sequence=2)
    assert ack1["cursor"] == 2 and ack2["cursor"] == 2
    assert bus.consume(session_id=sid, consumer_id="c1", limit=10)["events"] == []
    status = bus.status(session_id=sid)
    assert status["max_seq"] == 2 and status["cursors"][0]["cursor"] == 2
    # Low-priority events drop when the bounded queue is full; protected safety
    # events win and pause the session instead of being dropped.
    bus.queue_limit = 2
    bus.publish(session_id=sid, kind="low1", source_class="AGENT_GENERATED", priority="low")
    bus.publish(session_id=sid, kind="low2", source_class="AGENT_GENERATED", priority="low")
    dropped = bus.publish(session_id=sid, kind="low3", source_class="AGENT_GENERATED", priority="low")
    assert dropped["dropped"] is True
    safety = bus.publish(session_id=sid, kind="escape", source_class="SAFETY", priority="safety")
    assert safety["accepted"] is False and safety["paused"] is True and safety["dropped"] is False
    assert bus.status(session_id=sid)["paused"] is True
    # The Host-side event path and observation/action paths fail closed.
    episode = h.open(sid)
    with pytest.raises(GuiError) as exc:
        h.observe(episode["episode_id"])
    assert exc.value.code == POLICY_DENIED
    resumed = bus.resume(session_id=sid)
    assert resumed["paused"] is False
    h.close()


def test_eventbus_rejects_os_metadata_and_unknown_sources(tmp_path):
    h = Harness.create(tmp_path)
    with pytest.raises(GuiError) as exc:
        h.episodes.events.publish(session_id="s", kind="o", source_class="OS_METADATA")
    assert exc.value.code == POLICY_DENIED
    with pytest.raises(GuiError) as exc2:
        h.episodes.events.publish(session_id="s", kind="x", source_class="CONTROL", priority="urgent")
    assert exc2.value.code == "SCHEMA_UNSUPPORTED"
    h.close()


def test_registry_negotiates_required_health_optional_drop_and_rejects_p3(tmp_path):
    registry = SensorRegistry(max_visual_purity="P1")
    registry.register(SensorDeclaration(
        sensor_id="capture", modality="screen", declared_sources=("SCREEN_RAW",),
        max_visual_purity="P0", version="capture/1", required=True, channels=("screen_px",),
        cost={"unit": "ms", "p50_ms": 50},
    ))
    registry.register(SensorDeclaration(
        sensor_id="ocr", modality="screen", declared_sources=("SCREEN_DERIVED",),
        max_visual_purity="P1", version="ocr/1", required=False, optional=True, channels=("text_boxes",),
        cost={"unit": "ms", "p50_ms": 3000},
    ))
    registry.register_actuator(ActuatorDeclaration(
        actuator_id="x11", version="xtest/1", channels=("pointer", "keyboard", "clipboard"),
        cost={"unit": "ms", "p50_ms": 30},
    ))
    healthy = registry.negotiate()
    assert healthy["accepted"] is True
    assert healthy["p2_grounding"]["delivered"] is False
    registry.set_health("ocr", healthy=False, reason="OCr process missing")
    degraded = registry.negotiate()
    assert degraded["accepted"] is True
    assert degraded["effective_max_visual_purity"] == "P0"
    assert degraded["optional_unavailable"][0]["id"] == "ocr"
    registry.set_health("capture", healthy=False, reason="display offline")
    blocked = registry.negotiate()
    assert blocked["accepted"] is False and blocked["unavailable"][0]["id"] == "capture"
    with pytest.raises(GuiError) as exc:
        registry.register(SensorDeclaration(
            sensor_id="high", modality="screen", declared_sources=("SCREEN_RAW",),
            max_visual_purity="P3", version="x", required=False, channels=("screen_px",),
            cost={"unit": "ms", "p50_ms": 1},
        ))
    assert exc.value.code == POLICY_DENIED


def test_scroll_measurement_uses_ocr_anchors_not_a_fixed_pixel_claim():
    pre = {"bundle_json": json.dumps({"slots": [{"kind": "text_boxes", "items": [
        {"text": "ROW-1", "bbox": [900, 200, 1100, 230]},
        {"text": "ROW-2", "bbox": [900, 250, 1100, 280]},
        {"text": "FIXED", "bbox": [100, 200, 250, 230]},
    ]}]})}
    post = {"slots": [{"kind": "text_boxes", "items": [
        {"text": "ROW-1", "bbox": [900, 260, 1100, 290]},
        {"text": "ROW-2", "bbox": [900, 310, 1100, 340]},
        {"text": "FIXED", "bbox": [100, 200, 250, 230]},
    ]}]}
    measured = measure_scroll_displacement(pre, post, {"x": 1000, "y": 230, "dx": 0, "dy": -3, "unit": "line"})
    assert measured["method"] == "ocr-anchor-v0"
    assert measured["measured_screen_px"]["dy"] == 60
    assert measured["matched_items"] == 2
    assert measured["requested"]["unit"] == "line"


def test_sensitive_audit_text_is_redacted_but_wal_keeps_execution_truth(tmp_path):
    h = Harness.create(tmp_path)
    episode = h.open()
    obs = h.observe(episode["episode_id"])
    received = h.receive(episode, obs, "paste-1", {"type": "paste", "text": "秘密-秘密"})
    audit = h.ledger.audit_events(episode["episode_id"])
    received_event = next(event for event in audit if event["kind"] == "action.received")
    blob = received_event["payload_json"]
    assert "秘密-秘密" not in blob
    assert "redacted" in blob
    intent = h.ledger.get_intent(received["action_id"])
    assert json.loads(intent["action_json"])["text"] == "秘密-秘密"
    h.close()
