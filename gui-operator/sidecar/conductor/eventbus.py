"""M3 EventBus v0: bounded, sequenced, source-filtered, at-least-once events.

Events are structural envelopes, not semantic environment summaries. Safety and
human events are protected: they are never coalesced or dropped. If the bounded
queue cannot accept a protected event, the session is paused instead.
"""

from __future__ import annotations

import json
from typing import Any

from ..errors import POLICY_DENIED, SCHEMA_UNSUPPORTED, GuiError

SOURCE_CLASSES = {"SCREEN_RAW", "SCREEN_DERIVED", "CONTROL", "AGENT_GENERATED", "SAFETY", "HUMAN", "AUDIO_RAW", "AUDIO_DERIVED"}
PRIORITIES = {"safety", "human", "ui", "io", "telemetry", "high", "normal", "low"}


class EventBus:
    version = "eventbus/0"

    def __init__(self, config, ledger) -> None:
        self.config = config
        self.ledger = ledger
        self.queue_limit = int(getattr(config, "event_queue_limit", 256) or 256)

    def _validate(self, *, kind: str, source_class: str, priority: str, payload: Any) -> None:
        if not isinstance(kind, str) or not kind:
            raise GuiError(SCHEMA_UNSUPPORTED, "event kind must be a non-empty string")
        if source_class not in SOURCE_CLASSES:
            raise GuiError(
                POLICY_DENIED,
                f"event source class {source_class!r} is not allowed in the strict profile",
                details={"source_class": source_class},
            )
        if priority not in PRIORITIES:
            raise GuiError(SCHEMA_UNSUPPORTED, f"event priority {priority!r} is unsupported")
        if payload is not None and not isinstance(payload, dict):
            raise GuiError(SCHEMA_UNSUPPORTED, "event payload must be an object")

    def publish(
        self, *, session_id: str, kind: str, source_class: str, priority: str = "normal",
        payload: dict[str, Any] | None = None, event_id: str | None = None,
        causation_id: str | None = None, correlation_id: str | None = None,
        coalesce_key: str | None = None, protected: bool | None = None,
        episode_id: str | None = None, target_id: str | None = None,
        payload_ref: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "event session_id is required")
        self._validate(kind=kind, source_class=source_class, priority=priority, payload=payload)
        is_protected = bool(protected) or priority in ("safety", "human") or source_class in ("SAFETY", "HUMAN")
        target = target_id if target_id is not None else getattr(self.config, "target_id", None)
        if target is not None and getattr(self.config, "target_id", None) is not None and target != self.config.target_id:
            raise GuiError(
                POLICY_DENIED,
                "event target is outside this sidecar's target ACL",
                details={"target_id": target, "allowed_target": self.config.target_id},
            )
        result = self.ledger.append_event(
            session_id=session_id, kind=kind, source_class=source_class, priority=priority,
            payload=payload or {}, event_id=event_id, causation_id=causation_id,
            correlation_id=correlation_id, coalesce_key=coalesce_key,
            protected=is_protected, queue_limit=self.queue_limit,
            target_id=target, episode_id=episode_id, payload_ref=payload_ref,
        )
        self.ledger.append_audit(
            "event.publish",
            {
                "session_id": session_id, "kind": kind, "source_class": source_class,
                "priority": priority, "protected": is_protected, "target_id": target,
                "episode_id": episode_id, "payload_ref": payload_ref, "accepted": result.get("accepted"),
                "dropped": result.get("dropped", False), "paused": result.get("paused", False),
                "sequence": result.get("sequence"), "coalesced": result.get("coalesced", False),
                "duplicate": result.get("duplicate", False), "episode_id": episode_id,
            },
            episode_id=episode_id,
        )
        return result

    def consume(self, *, session_id: str, consumer_id: str, limit: int = 50) -> dict[str, Any]:
        if not isinstance(consumer_id, str) or not consumer_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "event consumer_id is required")
        return self.ledger.event_consume(session_id, consumer_id, limit)

    def ack(self, *, session_id: str, consumer_id: str, sequence: int) -> dict[str, Any]:
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
            raise GuiError(SCHEMA_UNSUPPORTED, "event ack sequence must be a non-negative integer")
        return self.ledger.event_ack(session_id, consumer_id, sequence)

    def status(self, *, session_id: str) -> dict[str, Any]:
        return self.ledger.event_status(session_id)

    def resume(self, *, session_id: str) -> dict[str, Any]:
        return self.ledger.event_resume(session_id)

    def invalidate(self, *, session_id: str, reason: str) -> dict[str, Any]:
        """Target-state transition: cancel pending events and advance generation."""
        result = self.ledger.event_invalidate(session_id, reason)
        self.ledger.append_audit("event.invalidate", {"session_id": session_id, **result})
        return result
