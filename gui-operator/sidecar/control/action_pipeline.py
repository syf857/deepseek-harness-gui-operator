"""M0 receipt, safety hand-off, write-ahead and post-observation pipeline."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any

from ..conductor.arbiter import Arbiter
from ..errors import (
    ACTION_UNAVAILABLE,
    APPROVAL_REQUIRED,
    HUMAN_ACTIVE,
    OUTCOME_UNKNOWN,
    POLICY_DENIED,
    SCHEMA_UNSUPPORTED,
    STALE_LEASE,
    STALE_OBSERVATION,
    TRANSFORM_MISMATCH,
    UNSTABLE_FRAME,
    GuiError,
)
from ..store.ledger import Ledger
from .actions import action_hash, channels_for, normalize_action


def redact_action_for_audit(action: dict[str, Any]) -> dict[str, Any]:
    """Redact user-visible text from ordinary audit logs; execution WAL keeps truth."""
    redacted = dict(action)
    if action.get("type") in ("paste", "type") and isinstance(action.get("text"), str):
        text = action["text"]
        redacted["text"] = "<redacted sha256:%s len=%d>" % (
            hashlib.sha256(text.encode("utf-8")).hexdigest(), len(text)
        )
        redacted["text_redacted"] = True
    return redacted


def _ocr_items_from_bundle(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for slot in bundle.get("slots", []) if isinstance(bundle, dict) else []:
        if slot.get("kind") == "text_boxes":
            items.extend(item for item in slot.get("items", []) if isinstance(item, dict))
    return items


def measure_scroll_displacement(
    pre_observation: dict[str, Any], post_bundle: dict[str, Any], action: dict[str, Any]
) -> dict[str, Any]:
    """Best-effort OCR-anchor displacement, never a fixed pixel claim."""
    pre_bundle: dict[str, Any] = {}
    try:
        pre_bundle = json.loads(pre_observation.get("bundle_json") or "{}")
    except Exception:
        pre_bundle = {}
    before = _ocr_items_from_bundle(pre_bundle)
    after = _ocr_items_from_bundle(post_bundle)
    ax, ay = action.get("x", 0), action.get("y", 0)
    radius = max(180, int(0.22 * max(1, min(
        pre_bundle.get("geometry", {}).get("width", 1280) if isinstance(pre_bundle.get("geometry"), dict) else 1280,
        800,
    ))))
    candidates: list[tuple[int, int]] = []
    for post_item in after:
        text = post_item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        pb = post_item.get("bbox")
        if not isinstance(pb, list) or len(pb) != 4:
            continue
        pcx, pcy = (pb[0] + pb[2] + 1) // 2, (pb[1] + pb[3] + 1) // 2
        best: tuple[float, dict[str, Any]] | None = None
        for pre_item in before:
            if pre_item.get("text") != text:
                continue
            bb = pre_item.get("bbox")
            if not isinstance(bb, list) or len(bb) != 4:
                continue
            cx, cy = (bb[0] + bb[2] + 1) // 2, (bb[1] + bb[3] + 1) // 2
            dist = abs(cx - ax) + abs(cy - ay)
            if dist > radius:
                continue
            segment = abs((pb[0] - bb[0]) - (pb[2] - bb[2]))
            score = dist + segment
            if best is None or score < best[0]:
                best = (score, pre_item)
        if best is None:
            continue
        bb = best[1]["bbox"]
        bcx, bcy = (bb[0] + bb[2] + 1) // 2, (bb[1] + bb[3] + 1) // 2
        candidates.append((pcx - bcx, pcy - bcy))
    if not candidates:
        return {
            "method": "ocr-anchor-v0", "measured_screen_px": None, "matched_items": 0,
            "reason": "no stable OCR anchor near the scroll point",
        }
    dx = sorted(v[0] for v in candidates)[len(candidates) // 2]
    dy = sorted(v[1] for v in candidates)[len(candidates) // 2]
    return {
        "method": "ocr-anchor-v0",
        "measured_screen_px": {"dx": dx, "dy": dy},
        "matched_items": len(candidates),
        "requested": {"dx": action.get("dx"), "dy": action.get("dy"), "unit": action.get("unit")},
        "note": "OCR anchor measurement is an estimate; UI motion may include inertia or fixed chrome.",
    }


@dataclass
class ActionContext:
    episode_id: str
    target_id: str


class ActionPipeline:
    def __init__(self, config, ledger: Ledger, arbiter: Arbiter, actuator, episodes) -> None:
        self.config = config
        self.ledger = ledger
        self.arbiter = arbiter
        self.actuator = actuator
        self.episodes = episodes

    # -- helpers ----------------------------------------------------------
    def _episode_active(self, episode_id: str) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        if episode["state"] == "STATE_UNKNOWN":
            raise GuiError(OUTCOME_UNKNOWN, "episode state is unknown; no further gesture is allowed")
        target = self.ledger.get_target(episode["target_id"])
        if target is not None and target["control_state"] != "AGENT_ACTIVE":
            raise GuiError(HUMAN_ACTIVE, "target is under human control")
        return episode

    def _validate_observation(
        self, episode_id: str, observation_id: str, *, now: float | None = None
    ) -> dict[str, Any]:
        observation = self.ledger.get_observation(observation_id)
        if observation is None or observation["episode_id"] != episode_id:
            raise GuiError(STALE_OBSERVATION, "observation is not part of this episode")
        latest = self.ledger.latest_observation(episode_id)
        if latest is None or latest["id"] != observation_id:
            raise GuiError(STALE_OBSERVATION, "observation is not the latest active observation")
        if observation["consumed"] or observation["state"] != "ACTIVE":
            raise GuiError(STALE_OBSERVATION, "observation was consumed or invalidated")
        at = time.monotonic() if now is None else now
        if at - observation["captured_mono"] > self.config.observation_ttl_s:
            raise GuiError(STALE_OBSERVATION, "observation TTL expired")
        if self.config.require_stable_before_input and not bool(observation["stable"]):
            raise GuiError(
                UNSTABLE_FRAME,
                "observation is fresh but not stable; input is disabled by this profile",
                retryable=True,
                zero_input_required=True,
            )
        return observation

    def _validate_action_view(self, observation: dict[str, Any], normalized: dict[str, Any]) -> None:
        if normalized.get("type") not in ("move", "click", "drag", "scroll"):
            return
        view = self.ledger.get_view(observation["view_id"])
        if view is None:
            return
        transform = view.get("transform", {})
        source = transform.get("source_rect", {})
        try:
            x = int(source["x"])
            y = int(source["y"])
            width = int(source["width"])
            height = int(source["height"])
        except Exception:
            return
        points = []
        if normalized.get("type") == "drag":
            points = [("from", normalized["from"]), ("to", normalized["to"])]
        else:
            points = [("point", {"x": normalized["x"], "y": normalized["y"]})]
        for name, point in points:
            if not (x <= point["x"] < x + width and y <= point["y"] < y + height):
                raise GuiError(
                    TRANSFORM_MISMATCH,
                    "action coordinate is outside the current visible view",
                    details={
                        "field": name,
                        "point": point,
                        "source_rect": source,
                        "view_id": observation["view_id"],
                    },
                )

    def _fail_before_dispatch(self, action_id: str, error: GuiError) -> None:
        self.ledger.update_intent(
            action_id,
            state="FAILED_BEFORE_DISPATCH",
            error_json=self._error_json(error),
        )
        action = self.ledger.get_intent(action_id)
        if action is not None:
            self.ledger.append_audit(
                "action.failed_before_dispatch",
                {"error": error.to_dict()},
                episode_id=action["episode_id"],
                action_id=action_id,
            )

    def _error_json(self, error: GuiError) -> str:
        return json.dumps(error.to_dict(), sort_keys=True)

    def _current_result(self, action: dict[str, Any], duplicate: bool) -> dict[str, Any]:
        state = action["state"]
        if state == "RESULT_RECORDED":
            stored = json.loads(action["result_json"]) if action.get("result_json") else {}
            stored["action_id"] = action["id"]
            stored["duplicate"] = duplicate
            return stored
        if state == "OUTCOME_UNKNOWN":
            error = json.loads(action["error_json"]) if action.get("error_json") else {
                "code": OUTCOME_UNKNOWN,
                "reason": "action outcome is unknown",
            }
            raise GuiError(
                OUTCOME_UNKNOWN,
                error.get("reason", "action outcome is unknown"),
                retryable=False,
                zero_input_required=False,
            )
        if state in ("DENIED", "FAILED_BEFORE_DISPATCH"):
            error = json.loads(action["error_json"]) if action.get("error_json") else {
                "code": POLICY_DENIED,
                "reason": "action was denied",
            }
            raise GuiError(
                error.get("code", POLICY_DENIED),
                error.get("reason", "action was denied"),
                retryable=bool(error.get("retryable", False)),
                zero_input_required=bool(error.get("zero_input_required", True)),
            )
        raise GuiError(
            POLICY_DENIED,
            "action is already in a non-repeatable state",
            details={"state": state},
        )

    # -- RPC-facing operations -------------------------------------------
    def receive(
        self,
        *,
        episode_id: str,
        observation_id: str,
        client_action_id: str,
        action: Any,
    ) -> dict[str, Any]:
        if not isinstance(client_action_id, str) or not client_action_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "client_action_id is required")
        if len(client_action_id) > 256:
            raise GuiError(SCHEMA_UNSUPPORTED, "client_action_id is too long")
        episode = self._episode_active(episode_id)
        self.episodes.ensure_events_open(episode["session_id"])

        existing = self.ledger.get_intent_by_client(episode_id, client_action_id)
        if existing is not None:
            # A duplicate transport delivery is returned without acquiring a
            # lease or re-validating a now-old observation.  The same identity
            # with different action bytes is an idempotency conflict.
            normalized = normalize_action(action, self.config.width, self.config.height)
            digest = action_hash(normalized)
            if digest != existing["action_hash"]:
                raise GuiError(
                    POLICY_DENIED,
                    "client_action_id was reused with different action content",
                    details={"client_action_id": client_action_id},
                )
            if existing["state"] in (
                "RECEIVED",
                "VALIDATED",
                "POLICY_CHECKED",
                "LEASE_ACQUIRED",
                "PREPARED",
            ):
                # The intent may already be waiting for (or undergoing) its
                # one execute.  Returning the same identity lets the host
                # resume that hand-off without creating a second action.
                return {
                    "action_id": existing["id"],
                    "state": existing["state"],
                    "normalized_action_hash": existing["action_hash"],
                    "normalized_action": json.loads(existing["action_json"]),
                    "duplicate": True,
                }
            result = self._current_result(existing, True)
            result.setdefault("state", existing["state"])
            return result

        observation = self._validate_observation(episode_id, observation_id)
        normalized = normalize_action(action, self.config.width, self.config.height)
        self._validate_action_view(observation, normalized)
        # Resolve key codes and display capability before Safety and before
        # committing an action record.  Unsupported input is zero input.
        self.actuator.preflight(normalized)
        digest = action_hash(normalized)
        action_id = self.ledger.next_action_id()
        intent = self.ledger.insert_intent(
            action_id=action_id,
            client_action_id=client_action_id,
            episode_id=episode_id,
            target_id=episode["target_id"],
            observation_id=observation["id"],
            action=normalized,
            action_hash=digest,
        )
        self.ledger.append_audit(
            "action.received",
            {
                "client_action_id": client_action_id,
                "action_hash": digest,
                "action": redact_action_for_audit(normalized),
                "observation_id": observation["id"],
                "source_action": "ENV",
            },
            episode_id=episode_id,
            action_id=action_id,
        )
        return {
            "action_id": action_id,
            "state": intent["state"],
            "normalized_action_hash": digest,
            "normalized_action": normalized,
            "duplicate": False,
        }

    def policy(
        self, *, action_id: str, decision: str, rule_id: str, action_hash_value: str
    ) -> dict[str, Any]:
        action = self.ledger.get_intent(action_id)
        if action is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown action")
        if action["action_hash"] != action_hash_value:
            raise GuiError(POLICY_DENIED, "safety decision action hash mismatch")
        if decision not in ("allow", "require_approval", "deny"):
            raise GuiError(SCHEMA_UNSUPPORTED, "invalid safety decision")
        if action["state"] not in ("RECEIVED", "VALIDATED"):
            return {"action_id": action_id, "state": action["state"], "safety_decision": action.get("safety_decision")}
        self.ledger.update_intent(action_id, safety_decision=decision, safety_rule=rule_id)
        self.ledger.append_audit(
            "action.safety", {"decision": decision, "rule_id": rule_id},
            episode_id=action["episode_id"], action_id=action_id,
        )
        return {"action_id": action_id, "state": action["state"], "safety_decision": decision}

    def deny(
        self,
        *,
        action_id: str,
        code: str,
        reason: str,
        decision_ref: str | None = None,
    ) -> dict[str, Any]:
        action = self.ledger.get_intent(action_id)
        if action is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown action")
        if action["state"] in ("DENIED", "FAILED_BEFORE_DISPATCH", "OUTCOME_UNKNOWN", "RESULT_RECORDED"):
            return {"action_id": action_id, "state": action["state"], "duplicate": True}
        if action["state"] not in ("RECEIVED", "VALIDATED", "POLICY_CHECKED"):
            raise GuiError(
                STALE_LEASE,
                "action has already crossed a non-deniable boundary",
                details={"state": action["state"]},
            )
        error = GuiError(code=code, reason=reason, zero_input_required=True)
        self.ledger.update_intent(
            action_id,
            state="DENIED",
            error_json=self._error_json(error),
            decision_ref=decision_ref,
        )
        self.ledger.append_audit(
            "action.denied",
            {"error": error.to_dict(), "decision_ref": decision_ref},
            episode_id=action["episode_id"],
            action_id=action_id,
        )
        return {"action_id": action_id, "state": "DENIED", "error": error.to_dict()}

    def execute(self, *, action_id: str, approval_token: str | None = None) -> dict[str, Any]:
        action = self.ledger.get_intent(action_id)
        if action is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown action")
        if action["state"] in ("RESULT_RECORDED", "OUTCOME_UNKNOWN", "DENIED", "FAILED_BEFORE_DISPATCH"):
            return self._current_result(action, True)
        if action["state"] == "DISPATCHED":
            raise GuiError(
                OUTCOME_UNKNOWN,
                "action was already dispatched and its outcome is not recorded",
                zero_input_required=False,
            )

        lease = None
        dispatched = False
        try:
            episode = self._episode_active(action["episode_id"])
            self.episodes.ensure_events_open(episode["session_id"])
            observation = self._validate_observation(
                action["episode_id"], action["observation_id"]
            )
            normalized = normalize_action(
                json.loads(action["action_json"]),
                self.config.width,
                self.config.height,
            )
            if action_hash(normalized) != action["action_hash"]:
                raise GuiError(SCHEMA_UNSUPPORTED, "stored action hash mismatch")
            self._validate_action_view(observation, normalized)
            self.actuator.preflight(normalized)
            approval = self.ledger.get_approval(action_id=action_id)
            if action.get("safety_decision") == "require_approval" and approval is None:
                error = GuiError(
                    APPROVAL_REQUIRED, "safety requires a one-time approval but none is bound",
                    retryable=False, zero_input_required=True,
                )
                self.ledger.update_intent(
                    action_id, state="DENIED", error_json=self._error_json(error),
                    decision_ref=str(action.get("safety_rule") or "safety"),
                )
                self.ledger.append_audit(
                    "action.approval_missing", {"rule_id": action.get("safety_rule")},
                    episode_id=action["episode_id"], action_id=action_id,
                )
                raise error
            if approval is not None:
                token_hash = (
                    "sha256:" + hashlib.sha256(approval_token.encode("utf-8")).hexdigest()
                    if isinstance(approval_token, str) and approval_token
                    else None
                )
                allowed, why = self.ledger.consume_approval(
                    action_id, action["action_hash"], token_hash
                )
                if not allowed:
                    error = GuiError(
                        APPROVAL_REQUIRED,
                        f"one-time approval is not valid: {why}",
                        retryable=False,
                        zero_input_required=True,
                        details={"approval_ref": approval["approval_ref"], "reason": why},
                    )
                    self.ledger.update_intent(
                        action_id, state="DENIED", error_json=self._error_json(error),
                        decision_ref=approval["approval_ref"],
                    )
                    self.ledger.append_audit(
                        "action.approval_rejected",
                        {"approval_ref": approval["approval_ref"], "reason": why},
                        episode_id=action["episode_id"], action_id=action_id,
                    )
                    raise error
            self.ledger.update_intent(action_id, state="VALIDATED")
            self.ledger.update_intent(action_id, state="POLICY_CHECKED")

            channels = channels_for(normalized)
            lease = self.arbiter.acquire(
                episode_id=action["episode_id"],
                target_id=episode["target_id"],
                holder="agent",
                channels=channels,
                ttl_s=self.config.lease_ttl_s,
            )
            self.ledger.update_intent(
                action_id,
                state="LEASE_ACQUIRED",
                lease_id=lease.lease_id,
                lease_epoch=lease.epoch,
                fencing_token=lease.fencing_token,
                not_after_mono=lease.expires_at_mono,
            )
            if not self.arbiter.holds(lease):
                raise GuiError(STALE_LEASE, "lease was revoked before preparation")
            self.ledger.update_intent(action_id, state="PREPARED")

            if not self.arbiter.holds(lease):
                raise GuiError(STALE_LEASE, "lease expired before dispatch")
            # Commit DISPATCHED and observation consumption together, before
            # calling into OS input.  From here on an exception is unknown.
            self.ledger.mark_dispatched(action_id, action["observation_id"])
            dispatched = True
            self.ledger.append_audit(
                "action.dispatched",
                {
                    "lease_id": lease.lease_id,
                    "epoch": lease.epoch,
                    "fencing_token": lease.fencing_token,
                    "not_after_mono": lease.expires_at_mono,
                },
                episode_id=action["episode_id"],
                action_id=action_id,
            )
            self.episodes.events.publish(
                session_id=episode["session_id"], kind="action.dispatched", source_class="CONTROL",
                priority="normal", payload={"action_id": action_id, "action_hash": action["action_hash"],
                                           "action_type": normalized.get("type")},
                episode_id=action["episode_id"],
            )
            try:
                input_result = self.actuator.execute(
                    normalized,
                    lease,
                    guard=lambda: self.arbiter.holds(lease),
                )
            except Exception as exc:
                error = GuiError(
                    OUTCOME_UNKNOWN,
                    f"input execution outcome could not be trusted: {type(exc).__name__}: {exc}",
                    zero_input_required=False,
                )
                self.ledger.update_intent(
                    action_id,
                    state="OUTCOME_UNKNOWN",
                    error_json=self._error_json(error),
                    final_outcome="OUTCOME_UNKNOWN",
                )
                self.ledger.update_episode(
                    action["episode_id"], state="STATE_UNKNOWN", health="STATE_UNKNOWN"
                )
                self.ledger.append_audit(
                    "action.outcome_unknown",
                    {"error": error.to_dict()},
                    episode_id=action["episode_id"],
                    action_id=action_id,
                )
                self.episodes.events.publish(
                    session_id=episode["session_id"], kind="action.outcome_unknown", source_class="SAFETY",
                    priority="safety", payload={"action_id": action_id, "error_code": error.code},
                    episode_id=action["episode_id"],
                )
                raise error from exc

            try:
                post = self.episodes.observe(
                    episode_id=action["episode_id"],
                    previous_action={"action_id": action_id, "action": normalized},
                )
            except Exception as exc:
                error = GuiError(
                    OUTCOME_UNKNOWN,
                    f"post-action observation failed: {type(exc).__name__}: {exc}",
                    zero_input_required=False,
                )
                self.ledger.update_intent(
                    action_id,
                    state="OUTCOME_UNKNOWN",
                    error_json=self._error_json(error),
                    final_outcome="OUTCOME_UNKNOWN",
                )
                self.ledger.update_episode(
                    action["episode_id"], state="STATE_UNKNOWN", health="STATE_UNKNOWN"
                )
                self.ledger.append_audit(
                    "action.outcome_unknown",
                    {"error": error.to_dict()},
                    episode_id=action["episode_id"],
                    action_id=action_id,
                )
                self.episodes.events.publish(
                    session_id=episode["session_id"], kind="action.outcome_unknown", source_class="SAFETY",
                    priority="safety", payload={"action_id": action_id, "error_code": error.code},
                    episode_id=action["episode_id"],
                )
                raise error from exc

            if normalized.get("type") == "scroll":
                input_result = dict(input_result)
                input_result["measurement"] = measure_scroll_displacement(
                    observation, post.get("bundle", {}), normalized
                )
            result = {
                "observation": post,
                "observation_id": post["observation_id"],
                "action_id": action_id,
                "outcome": "EFFECT_OBSERVED",
                "input": input_result,
                "changed": observation["raw_hash"] != self.ledger.get_observation(
                    post["observation_id"]
                )["raw_hash"],
                "duplicate": False,
            }
            self.ledger.update_intent(
                action_id,
                state="RESULT_RECORDED",
                final_outcome="EFFECT_OBSERVED",
                result_json=json.dumps(result, sort_keys=True),
            )
            self.ledger.append_audit(
                "action.result",
                {
                    "outcome": "EFFECT_OBSERVED",
                    "observation_id": post["observation_id"],
                    "changed": result["changed"],
                },
                episode_id=action["episode_id"],
                action_id=action_id,
            )
            self.episodes.events.publish(
                session_id=episode["session_id"], kind="action.result", source_class="CONTROL",
                priority="normal", payload={"action_id": action_id, "outcome": "EFFECT_OBSERVED",
                                           "observation_id": post["observation_id"],
                                           "changed": result["changed"]},
                episode_id=action["episode_id"],
            )
            return result
        except GuiError as exc:
            if not dispatched and action["state"] in (
                "RECEIVED",
                "VALIDATED",
                "POLICY_CHECKED",
                "LEASE_ACQUIRED",
                "PREPARED",
            ):
                try:
                    self._fail_before_dispatch(action_id, exc)
                except Exception:
                    pass
            raise
        finally:
            if lease is not None:
                self.arbiter.release(lease)
