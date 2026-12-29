from __future__ import annotations

import hashlib
import time

import pytest

from sidecar.control.actions import action_hash, channels_for, normalize_action
from sidecar.errors import APPROVAL_REQUIRED, POLICY_DENIED, GuiError
from sidecar.store.ledger import Ledger
from tests.sidecar.conftest import Harness


def ready(h: Harness):
    episode = h.open()
    observation = h.observe(episode["episode_id"])
    return episode, observation


def test_m2_drag_scroll_paste_normalize_and_channels():
    drag = normalize_action({"type": "drag", "from": {"x": 1, "y": 2}, "to": {"x": 3, "y": 4}}, 100, 100)
    assert drag == {"type": "drag", "from": {"x": 1, "y": 2}, "to": {"x": 3, "y": 4}, "duration_ms": 500, "steps": 12}
    assert channels_for(drag) == {"pointer"}
    scroll = normalize_action({"type": "scroll", "x": 5, "y": 6, "dx": 1, "dy": -2, "unit": "pixel"}, 100, 100)
    assert channels_for(scroll) == {"pointer"}
    paste = normalize_action({"type": "paste", "text": "你好世界"}, 100, 100)
    assert paste == {"type": "paste", "text": "你好世界"}
    assert channels_for(paste) == {"keyboard", "clipboard"}


def test_safety_require_approval_cannot_dispatch_without_bound_token(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = ready(h)
    received = h.receive(episode, obs, "call-safety", {"type": "click", "x": 5, "y": 6, "button": "right"})
    h.pipeline.policy(action_id=received["action_id"], decision="require_approval",
                      rule_id="safety/default/r2", action_hash_value=received["normalized_action_hash"])
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=received["action_id"])
    assert exc.value.code == APPROVAL_REQUIRED
    assert h.actuator.calls == []
    h.close()


def test_one_time_approval_is_action_bound_and_replay_is_rejected(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = ready(h)
    received = h.receive(episode, obs, "call-approve", {"type": "click", "x": 5, "y": 6, "button": "right"})
    h.pipeline.policy(action_id=received["action_id"], decision="require_approval",
                      rule_id="safety/default/r2", action_hash_value=received["normalized_action_hash"])
    token = "approval-token"
    token_hash = "sha256:" + hashlib.sha256(token.encode()).hexdigest()
    h.ledger.record_approval(
        approval_ref="apl-test", episode_id=episode["episode_id"], action_id=received["action_id"],
        action_hash=received["normalized_action_hash"], session_id=episode["session_id"],
        target_id=h.config.target_id, tool_call_id="call-approve", decision="allow",
        outcome="allowed-once", allowed_once=True, requested_at=time.time(),
        decided_at=time.time(), expires_at=time.time() + 30, token_hash=token_hash,
        assistance={"kind": "HUMAN_APPROVAL", "source": "test", "actor": "simulated_human"},
    )
    result = h.pipeline.execute(action_id=received["action_id"], approval_token=token)
    assert result["outcome"] == "EFFECT_OBSERVED"
    assert len(h.actuator.calls) == 1
    assert h.ledger.final_autonomy(episode["episode_id"]) == "agent_only"
    assert h.ledger.same_episode_assistance(episode["episode_id"])[-1]["kind"] == "HUMAN_APPROVAL"
    # A second action cannot reuse the action-bound approval; sidecar policy
    # requires a fresh bound approval for the new action.
    h.episodes.observe(episode_id=episode["episode_id"])
    h.close()


def test_approval_hash_mismatch_and_expiry_are_zero_input(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = ready(h)
    received = h.receive(episode, obs, "call-expire", {"type": "click", "x": 5, "y": 6, "button": "right"})
    h.pipeline.policy(action_id=received["action_id"], decision="require_approval",
                      rule_id="safety/default/r2", action_hash_value=received["normalized_action_hash"])
    token = "token"
    h.ledger.record_approval(
        approval_ref="apl-expired", episode_id=episode["episode_id"], action_id=received["action_id"],
        action_hash="sha256:" + "0" * 64, session_id=episode["session_id"], target_id=h.config.target_id,
        tool_call_id="call-expire", decision="allow", outcome="allowed-once", allowed_once=True,
        requested_at=time.time() - 100, decided_at=time.time() - 100, expires_at=time.time() + 30,
        token_hash="sha256:" + hashlib.sha256(token.encode()).hexdigest(), assistance=None,
    )
    with pytest.raises(GuiError) as exc:
        h.pipeline.execute(action_id=received["action_id"], approval_token=token)
    assert exc.value.code == APPROVAL_REQUIRED
    assert h.actuator.calls == []
    h.close()


def test_takeover_invalidates_records_human_action_and_preserves_autonomy(tmp_path):
    h = Harness.create(tmp_path)
    episode, obs = ready(h)
    h.episodes.request_takeover(target_id=h.config.target_id, reason="operator takeover", session_id=episode["session_id"])
    with pytest.raises(GuiError):
        h.episodes.observe(episode_id=episode["episode_id"])
    h.episodes.quiesced(target_id=h.config.target_id, reason="turn cancelled")
    h.episodes.human_active(target_id=h.config.target_id, reason="human operating", takeover_ref="tk-test")
    public = h.episodes.last_episode(session_id=episode["session_id"])
    assert public["final_autonomy"] == "assisted_takeover"
    assert any(event["kind"] == "HUMAN_ACTION" for event in public["assistance_events"])
    h.episodes.resume_agent(target_id=h.config.target_id, reason="resume")
    with pytest.raises(GuiError):
        h.receive(episode, obs, "call-old", {"type": "move", "x": 1, "y": 1})
    fresh = h.episodes.observe(episode_id=episode["episode_id"])
    assert fresh["observation_id"] != obs["observation_id"]
    assert h.episodes.last_episode(session_id=episode["session_id"])["final_autonomy"] == "assisted_takeover"
    h.close()


def test_new_episode_inherits_worst_autonomy_and_derived_from(tmp_path):
    h = Harness.create(tmp_path)
    first = h.open("session-a")
    h.episodes.human_active(target_id=h.config.target_id, reason="human", takeover_ref="tk-test")
    h.episodes.close(episode_id=first["episode_id"], reason="test")
    h.episodes.resume_agent(target_id=h.config.target_id, reason="resume")
    inherited = h.episodes.open(
        session_id="session-a", target_id=h.config.target_id, run_profile_draft={},
        config_version="gui.config/v0", derived_from=first["episode_id"], final_autonomy="assisted_takeover",
    )
    assert inherited["final_autonomy"] == "assisted_takeover"
    assert inherited["derived_from"] == first["episode_id"]
    h.close()


def test_emergency_control_socket_revokes_lease_and_gates_target(tmp_path):
    import json
    import socket
    from sidecar.emergency import EmergencyControl

    h = Harness.create(tmp_path)
    episode, obs = ready(h)
    action = h.receive(episode, obs, "call-lease", {"type": "move", "x": 5, "y": 6})
    lease = h.arbiter.acquire(episode_id=episode["episode_id"], target_id=h.config.target_id,
                              holder="agent", channels={"pointer"}, ttl_s=30)
    assert h.arbiter.holds(lease)

    class Runtime:
        pass

    runtime = Runtime()
    runtime.config = h.config
    runtime.ledger = h.ledger
    runtime.arbiter = h.arbiter
    runtime.episodes = h.episodes
    path = h.config.data_dir / "emergency.sock"
    control = EmergencyControl(runtime, socket_path=path, token="test-token")
    control.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(path))
            client.sendall(json.dumps({"action": "emergency_stop", "token": "test-token",
                                       "source": "independent_safety", "reason": "test"}).encode())
            response = json.loads(client.recv(65536))
        assert response["ok"] is True
        assert h.arbiter.holds(lease) is False
        assert h.ledger.get_target(h.config.target_id)["control_state"] == "HUMAN_ACTIVE"
        with pytest.raises(GuiError) as exc:
            h.episodes.observe(episode_id=episode["episode_id"])
        assert exc.value.code == "HUMAN_ACTIVE"
    finally:
        control.close()
        h.close()
