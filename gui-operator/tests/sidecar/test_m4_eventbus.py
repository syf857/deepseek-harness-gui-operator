from __future__ import annotations

import pytest

from sidecar.errors import POLICY_DENIED, GuiError
from sidecar.store.ledger import Ledger
from tests.sidecar.conftest import Harness


def test_m4_eventbus_target_acl_and_priority_order(tmp_path):
    h = Harness.create(tmp_path)
    bus = h.episodes.events
    event = bus.publish(
        session_id="s1", kind="ui.tick", source_class="CONTROL", priority="ui", target_id=h.config.target_id,
        episode_id="ep1", payload_ref="ref:payload", payload={"x": 1},
    )
    assert event["accepted"] and event["sequence"] == 1
    assert bus.consume(session_id="s1", consumer_id="c1", limit=10)["events"][0]["target_id"] == h.config.target_id
    for priority in ("io", "telemetry", "safety", "human"):
        assert bus.publish(session_id="s1", kind="k", source_class="CONTROL", priority=priority)["accepted"]
    with pytest.raises(GuiError) as exc:
        bus.publish(session_id="s1", kind="wrong", source_class="CONTROL", target_id="other/target")
    assert exc.value.code == POLICY_DENIED
    for source in ("OS_METADATA", "A11Y", "DOM_API"):
        with pytest.raises(GuiError) as exc2:
            bus.publish(session_id="s1", kind="forbidden", source_class=source)
        assert exc2.value.code == POLICY_DENIED
    h.close()


def test_m4_eventbus_invalidate_cancels_pending_and_advances_generation(tmp_path):
    h = Harness.create(tmp_path)
    bus = h.episodes.events
    bus.publish(session_id="s1", kind="a", source_class="CONTROL", payload={"n": 1})
    bus.publish(session_id="s1", kind="b", source_class="CONTROL", payload={"n": 2})
    before = bus.status(session_id="s1")
    result = bus.invalidate(session_id="s1", reason="target_takeover")
    assert result["cancelled"] == 2
    after = bus.status(session_id="s1")
    assert after["generation"] == before["generation"] + 1
    assert after["pending"] == 0
    assert bus.consume(session_id="s1", consumer_id="c1", limit=10)["events"] == []
    fresh = bus.publish(session_id="s1", kind="fresh", source_class="CONTROL")
    assert fresh["accepted"] and fresh["sequence"] == 3
    consumed = bus.consume(session_id="s1", consumer_id="c1", limit=10)["events"]
    assert [event["kind"] for event in consumed] == ["fresh"]
    h.close()


def test_m4_eventbus_pressure_never_drops_safety_and_pauses(tmp_path):
    h = Harness.create(tmp_path)
    bus = h.episodes.events
    bus.queue_limit = 16
    for index in range(40):
        bus.publish(session_id="s1", kind="telemetry.tick", source_class="AGENT_GENERATED", priority="telemetry")
    status = bus.status(session_id="s1")
    assert status["drops"][0]["count"] >= 24
    safety = bus.publish(session_id="s1", kind="safety.escape", source_class="SAFETY", priority="safety")
    assert safety["accepted"] is False and safety["paused"] is True and safety["dropped"] is False
    assert bus.status(session_id="s1")["paused"] is True
    # The paused bus blocks new observations through the sidecar gate.
    h.open()
    with pytest.raises(GuiError) as exc:
        h.observe("ep-not-used")
    assert exc.value.code == "STALE_OBSERVATION" or exc.value.code == POLICY_DENIED
    h.close()


def test_m4_eventbus_cursor_is_persistent_and_replay_is_idempotent(tmp_path):
    h = Harness.create(tmp_path)
    sid = "persist-session"
    bus = h.episodes.events
    bus.publish(session_id=sid, kind="one", source_class="CONTROL", event_id="persist-1")
    bus.publish(session_id=sid, kind="two", source_class="CONTROL", event_id="persist-2")
    first = bus.consume(session_id=sid, consumer_id="c", limit=1)["events"]
    assert len(first) == 1
    bus.ack(session_id=sid, consumer_id="c", sequence=first[0]["seq"])
    # Duplicate delivery/ack is idempotent and the cursor survives a Ledger reopen.
    h.close()
    ledger = Ledger(h.config.db_path)
    try:
        events = ledger.event_consume(sid, "c", 10)["events"]
        assert [event["kind"] for event in events] == ["two"]
        assert ledger.event_ack(sid, "c", 1)["cursor"] == 1
        assert ledger.event_ack(sid, "c", 2)["cursor"] == 2
        assert ledger.event_consume(sid, "c", 10)["events"] == []
    finally:
        ledger.close()


def test_m4_takeover_invalidates_pending_events(tmp_path):
    h = Harness.create(tmp_path)
    episode = h.open()
    bus = h.episodes.events
    bus.publish(session_id=episode["session_id"], kind="pending", source_class="CONTROL", episode_id=episode["episode_id"])
    h.episodes.request_takeover(target_id=h.config.target_id, reason="operator", session_id=episode["session_id"])
    status = bus.status(session_id=episode["session_id"])
    assert status["cancelled"] >= 1
    assert status["generation"] >= 2
    h.close()
