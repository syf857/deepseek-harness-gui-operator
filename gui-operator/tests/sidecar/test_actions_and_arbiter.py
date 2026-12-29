from __future__ import annotations

import time

import pytest

from sidecar.conductor.arbiter import Arbiter
from sidecar.control.actions import action_hash, channels_for, normalize_action
from sidecar.errors import (
    ACTION_UNAVAILABLE,
    SCHEMA_UNSUPPORTED,
    STALE_LEASE,
    TRANSFORM_MISMATCH,
    GuiError,
)
from sidecar.store.ledger import Ledger


def test_normalize_defaults_are_stable_and_hashable():
    action = normalize_action({"type": "click", "x": 10, "y": 20}, 100, 100)
    explicit = normalize_action(
        {"type": "click", "x": 10, "y": 20, "button": "left", "clicks": 1}, 100, 100
    )
    assert action == explicit
    assert action_hash(action) == action_hash(explicit)
    assert channels_for(action) == {"pointer"}


def test_bounds_and_disabled_actions_are_rejected_before_any_call():
    with pytest.raises(GuiError) as exc:
        normalize_action({"type": "click", "x": 100, "y": 0}, 100, 100)
    assert exc.value.code == TRANSFORM_MISMATCH
    scroll = normalize_action({"type": "scroll", "x": 1, "y": 2, "dy": 1}, 100, 100)
    assert scroll == {"type": "scroll", "x": 1, "y": 2, "dx": 0, "dy": 1, "unit": "line"}
    with pytest.raises(GuiError) as exc:
        normalize_action({"type": "ask_user", "intent": "request_takeover"}, 100, 100)
    assert exc.value.code == ACTION_UNAVAILABLE
    with pytest.raises(GuiError) as exc:
        normalize_action({"type": "type", "text": "你好"}, 100, 100)
    assert exc.value.code == ACTION_UNAVAILABLE
    with pytest.raises(GuiError) as exc:
        normalize_action({"type": "click", "x": True, "y": 1}, 100, 100)
    assert exc.value.code == SCHEMA_UNSUPPORTED
    with pytest.raises(GuiError) as exc:
        normalize_action({"type": "click", "x": 1, "y": 1, "extra": 2}, 100, 100)
    assert exc.value.code == SCHEMA_UNSUPPORTED


def test_arbiter_is_atomic_and_fencing_is_persistent(tmp_path):
    ledger = Ledger(tmp_path / "db.sqlite3")
    arbiter = Arbiter(ledger, ttl_s=0.05)
    first = arbiter.acquire(episode_id="ep-a", target_id="t", holder="agent", channels={"pointer"})
    assert arbiter.holds(first)
    with pytest.raises(GuiError) as exc:
        arbiter.acquire(episode_id="ep-b", target_id="t", holder="agent", channels={"pointer", "keyboard"})
    assert exc.value.code == STALE_LEASE
    # The failed multi-channel acquire left no partial keyboard lease.
    second = arbiter.acquire(episode_id="ep-b", target_id="t", holder="agent", channels={"keyboard"})
    assert second.epoch > first.epoch
    arbiter.release(first)
    assert not arbiter.holds(first)
    # A different holder's acquisition still works after release.
    arbiter.release(second)
    third = arbiter.acquire(episode_id="ep-c", target_id="t", holder="agent", channels={"pointer"})
    assert third.epoch > second.epoch
    time.sleep(0.06)
    assert not arbiter.holds(third)
    arbiter.release(third)
    ledger.close()

    reopened = Ledger(tmp_path / "db.sqlite3")
    assert reopened.next_epoch() > third.epoch
    reopened.close()


def test_arbiter_revoke_invalidates_old_token(tmp_path):
    ledger = Ledger(tmp_path / "db.sqlite3")
    arbiter = Arbiter(ledger, ttl_s=10)
    lease = arbiter.acquire(
        episode_id="ep-a", target_id="t", holder="agent", channels={"pointer", "keyboard"}
    )
    assert arbiter.revoke_episode("ep-a") == 2
    assert not arbiter.holds(lease)
    assert arbiter.snapshot() == []
    ledger.close()
