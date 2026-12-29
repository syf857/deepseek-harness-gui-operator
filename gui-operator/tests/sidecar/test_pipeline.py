from __future__ import annotations

import time
from pathlib import Path

import pytest

from sidecar.errors import (
    OUTCOME_UNKNOWN,
    POLICY_DENIED,
    STALE_OBSERVATION,
    GuiError,
)
from sidecar.control.actions import action_hash
from tests.sidecar.conftest import Harness


def _click_ready(h: Harness):
    episode = h.open()
    observation = h.observe(episode["episode_id"])
    return episode, observation


def test_old_observation_and_second_action_have_zero_input(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    first = h.receive(episode, obs, "call-1", {"type": "move", "x": 10, "y": 10})
    assert first["state"] == "RECEIVED"
    assert h.actuator.calls == []
    result = h.pipeline.execute(action_id=first["action_id"])
    assert result["outcome"] == "EFFECT_OBSERVED"
    assert len(h.actuator.calls) == 1
    assert result["observation_id"] != obs["observation_id"]
    with pytest.raises(GuiError) as exc:
        h.receive(episode, obs, "call-old", {"type": "move", "x": 11, "y": 10})
    assert exc.value.code == STALE_OBSERVATION
    assert len(h.actuator.calls) == 1
    h.close()


def test_single_target_and_closed_episode_invalidate_old_observation(tmp_path):
    h = Harness.create(tmp_path)
    episode = h.open("session-a")
    obs = h.observe(episode["episode_id"])
    with pytest.raises(GuiError) as exc:
        h.open("session-b")
    assert exc.value.code == POLICY_DENIED
    assert exc.value.details.get("reason") == "target_busy"
    h.episodes.close(episode_id=episode["episode_id"])
    with pytest.raises(GuiError) as exc:
        h.receive(episode, obs, "call-after-close", {"type": "move", "x": 1, "y": 1})
    assert exc.value.code in (STALE_OBSERVATION, POLICY_DENIED)
    second = h.open("session-b")
    assert second["target_id"] == h.config.target_id
    h.close()


def test_receive_is_persisted_before_safety_and_deny_blocks_execution(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    received = h.receive(
        episode,
        obs,
        "call-risk",
        {"type": "click", "x": 5, "y": 6, "button": "right", "clicks": 1},
    )
    stored = h.ledger.get_intent(received["action_id"])
    assert stored["state"] == "RECEIVED"
    assert stored["observation_id"] == obs["observation_id"]
    denied = h.pipeline.deny(
        action_id=received["action_id"],
        code="APPROVAL_REQUIRED",
        reason="M0 approval UI is not implemented",
        decision_ref="test",
    )
    assert denied["state"] == "DENIED"
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=received["action_id"])
    assert exc.value.code == "APPROVAL_REQUIRED"
    assert h.actuator.calls == []
    h.close()


def test_duplicate_client_id_returns_same_action_and_changed_payload_is_denied(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    first = h.receive(episode, obs, "call-dup", {"type": "move", "x": 5, "y": 6})
    again = h.receive(episode, obs, "call-dup", {"type": "move", "x": 5, "y": 6})
    assert again["action_id"] == first["action_id"]
    assert again["duplicate"] is True
    with pytest.raises(GuiError) as exc:
        h.receive(episode, obs, "call-dup", {"type": "move", "x": 7, "y": 6})
    assert exc.value.code == POLICY_DENIED
    result = h.pipeline.execute(action_id=first["action_id"])
    assert result["outcome"] == "EFFECT_OBSERVED"
    replay = h.pipeline.execute(action_id=first["action_id"])
    assert replay["duplicate"] is True
    assert len(h.actuator.calls) == 1
    h.close()


def test_two_received_actions_on_one_observation_only_one_is_dispatched(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    a = h.receive(episode, obs, "call-a", {"type": "move", "x": 5, "y": 6})
    b = h.receive(episode, obs, "call-b", {"type": "move", "x": 6, "y": 6})
    h.pipeline.execute(action_id=a["action_id"])
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=b["action_id"])
    assert exc.value.code == STALE_OBSERVATION
    assert len(h.actuator.calls) == 1
    assert h.ledger.get_intent(b["action_id"])["state"] == "FAILED_BEFORE_DISPATCH"
    h.close()


def test_ttl_expiry_is_zero_input(tmp_path):
    h = Harness.create(tmp_path, observation_ttl_s=0.01)
    episode, obs = _click_ready(h)
    time.sleep(0.03)
    with pytest.raises(GuiError) as exc:
        h.receive(episode, obs, "call-expired", {"type": "move", "x": 5, "y": 6})
    assert exc.value.code == STALE_OBSERVATION
    assert h.actuator.calls == []
    h.close()


def test_human_control_blocks_reads_and_writes_until_new_observation(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    h.episodes.set_human_control(target_id=h.config.target_id, active=True, reason="test")
    with pytest.raises(GuiError) as exc:
        h.episodes.observe(episode_id=episode["episode_id"])
    assert exc.value.code == "HUMAN_ACTIVE"
    with pytest.raises(GuiError) as exc:
        h.receive(episode, obs, "call-human", {"type": "move", "x": 5, "y": 6})
    assert exc.value.code == "HUMAN_ACTIVE"
    h.episodes.set_human_control(target_id=h.config.target_id, active=False, reason="test")
    with pytest.raises(GuiError) as exc:
        h.receive(episode, obs, "call-human", {"type": "move", "x": 5, "y": 6})
    assert exc.value.code == STALE_OBSERVATION
    fresh = h.observe(episode["episode_id"])
    assert fresh["observation_id"] != obs["observation_id"]
    h.close()


def test_executor_exception_marks_outcome_unknown_and_never_retries(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    h.actuator.fail_on_execute = True
    action = h.receive(episode, obs, "call-fail", {"type": "click", "x": 5, "y": 6})
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=action["action_id"])
    assert exc.value.code == OUTCOME_UNKNOWN
    assert h.actuator.calls == []
    assert h.ledger.get_observation(obs["observation_id"])["consumed"] == 1
    assert h.ledger.get_episode(episode["episode_id"])["state"] == "STATE_UNKNOWN"
    with pytest.raises(GuiError) as retry:
        h.pipeline.execute(action_id=action["action_id"])
    assert retry.value.code == OUTCOME_UNKNOWN
    assert h.actuator.calls == []
    h.close()


def test_post_capture_failure_is_unknown_and_does_not_replay(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    # One future capture is allowed for pre-observation; fail on post capture.
    h.capture.fail_after = h.capture.calls
    action = h.receive(episode, obs, "call-postfail", {"type": "move", "x": 5, "y": 6})
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=action["action_id"])
    assert exc.value.code == OUTCOME_UNKNOWN
    assert len(h.actuator.calls) == 1
    assert h.ledger.get_intent(action["action_id"])["state"] == "OUTCOME_UNKNOWN"
    with pytest.raises(GuiError):
        h.pipeline.execute(action_id=action["action_id"])
    assert len(h.actuator.calls) == 1
    h.close()


@pytest.mark.parametrize("crash_state", ["PREPARED", "DISPATCHED"])
def test_restart_recovers_crash_window_as_outcome_unknown_without_replay(tmp_path, crash_state):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    action = h.receive(episode, obs, "call-crash", {"type": "move", "x": 5, "y": 6})
    h.ledger.update_intent(action["action_id"], state=crash_state)
    h.close()

    restarted = Harness.create(tmp_path, recover=True)
    recovered = restarted.ledger.get_intent(action["action_id"])
    assert recovered["state"] == OUTCOME_UNKNOWN
    assert restarted.ledger.get_episode(episode["episode_id"])["state"] == "STATE_UNKNOWN"
    with pytest.raises(GuiError) as exc:
        restarted.pipeline.execute(action_id=action["action_id"])
    assert exc.value.code == OUTCOME_UNKNOWN
    assert restarted.actuator.calls == []
    restarted.close()


def test_restart_lease_acquired_is_failed_before_dispatch(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    action = h.receive(episode, obs, "call-lease", {"type": "move", "x": 5, "y": 6})
    h.ledger.update_intent(action["action_id"], state="LEASE_ACQUIRED")
    h.close()
    restarted = Harness.create(tmp_path, recover=True)
    assert restarted.ledger.get_intent(action["action_id"])["state"] == "FAILED_BEFORE_DISPATCH"
    assert restarted.actuator.calls == []
    restarted.close()


def test_resolve_and_attach_invalidate_old_observation(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    h.close()
    restarted = Harness.create(tmp_path, recover=True)
    resolved = restarted.episodes.resolve(session_id="session-a")
    assert resolved is not None
    assert resolved["episode_id"] == episode["episode_id"]
    attached = restarted.episodes.attach(
        session_id="session-a",
        episode_id=episode["episode_id"],
        controller_nonce="ctl_reconnected",
    )
    assert restarted.ledger.get_episode(episode["episode_id"])["controller_nonce"] == "ctl_reconnected"
    assert restarted.ledger.get_observation(obs["observation_id"])["state"] == "INVALID"
    with pytest.raises(GuiError) as exc:
        restarted.receive(episode, obs, "call-after-attach", {"type": "move", "x": 5, "y": 6})
    assert exc.value.code == STALE_OBSERVATION
    fresh = restarted.observe(episode["episode_id"])
    assert fresh["observation_id"] != obs["observation_id"]
    restarted.close()


def test_failed_post_observation_does_not_return_unknown_action_success(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    h.capture.fail_after = h.capture.calls
    action = h.receive(episode, obs, "call-postfail2", {"type": "move", "x": 5, "y": 6})
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=action["action_id"])
    assert exc.value.code == OUTCOME_UNKNOWN
    h.close()


def test_m0_observation_is_raw_screen_only(tmp_path):
    h = Harness.create(tmp_path)
    episode, observation = _click_ready(h)
    bundle = observation["bundle"]
    assert bundle["visual_purity"] == "P0"
    assert bundle["sources"] == ["SCREEN_RAW"]
    assert bundle["control_hints"] == []
    assert bundle["events"] == []
    slot = bundle["slots"][0]
    assert slot["rendering"] == "raw"
    assert slot["provenance"]["source_class"] == "SCREEN_RAW"
    assert slot["provenance"]["chain"] == ["capture"]
    assert "stable" not in observation
    h.close()


def test_expired_controller_releases_target_and_old_session_cannot_reuse(tmp_path):
    h = Harness.create(tmp_path, controller_heartbeat_ttl_s=0.05)
    episode = h.open("session-expire")
    time.sleep(0.08)
    # The first request after the TTL lazily closes the orphan and frees the target.
    assert h.episodes.resolve(session_id="session-expire") is None
    assert h.ledger.active_episode(h.config.target_id) is None
    second = h.open("session-new")
    assert second["episode_id"] != episode["episode_id"]
    h.close()


def test_close_is_idempotent_and_removes_active_target(tmp_path):
    h = Harness.create(tmp_path)
    episode = h.open()
    first = h.episodes.close(episode_id=episode["episode_id"])
    second = h.episodes.close(episode_id=episode["episode_id"])
    assert first["state"] == "CLOSED"
    assert second["state"] == "CLOSED"
    assert h.ledger.active_episode(h.config.target_id) is None
    h.close()


def test_recovery_audit_preserves_prior_state(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = _click_ready(h)
    action = h.receive(episode, obs, "call-audit", {"type": "move", "x": 5, "y": 6})
    h.ledger.update_intent(action["action_id"], state="PREPARED")
    h.close()
    restarted = Harness.create(tmp_path, recover=True)
    recovered = [
        event for event in restarted.ledger.audit_events(episode["episode_id"])
        if event["kind"] == "action.recovered"
    ]
    assert recovered
    payload = __import__("json").loads(recovered[-1]["payload_json"])
    assert payload["prior_state"] == "PREPARED"
    assert payload["new_state"] == "OUTCOME_UNKNOWN"
    restarted.close()


def test_wait_observation_must_be_latest_fresh_and_is_consumed_by_new_frame(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs1 = _click_ready(h)
    obs2 = h.episodes.observe(episode_id=episode["episode_id"], previous_observation_id=obs1["observation_id"])
    assert obs2["observation_id"] != obs1["observation_id"]
    with pytest.raises(GuiError) as exc:
        h.episodes.observe(episode_id=episode["episode_id"], previous_observation_id=obs1["observation_id"])
    assert exc.value.code == STALE_OBSERVATION
    obs3 = h.episodes.observe(episode_id=episode["episode_id"], previous_observation_id=obs2["observation_id"])
    assert obs3["observation_id"] != obs2["observation_id"]
    h.close()
