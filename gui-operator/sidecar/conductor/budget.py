"""M3 current-bundle budget allocation, atomic reservation and usage accounting.

The Host/Agent Loop owns model history, tool schemas and output reservation.
This module only reserves the current ObservationBundle allowance granted by
the Host. It never infers history token usage and never fabricates provider
usage: missing usage is recorded as null.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from ..errors import BUDGET_EXCEEDED, GuiError, SCHEMA_UNSUPPORTED

DEFAULT_CAPS = {"image": 1500, "ocr": 400, "grounding": 500, "total": 2400}


class BudgetManager:
    version = "budget/1"

    def __init__(self, config, ledger) -> None:
        self.config = config
        self.ledger = ledger

    def _validate_episode(self, episode_id: str) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(SCHEMA_UNSUPPORTED, "budget grant requires an active episode")
        return episode

    @staticmethod
    def _as_int(value: Any, field: str, default: int | None = None) -> int:
        if value is None and default is not None:
            return default
        if isinstance(value, bool) or not isinstance(value, int):
            raise GuiError(SCHEMA_UNSUPPORTED, f"{field} must be an integer")
        if value < 0:
            raise GuiError(SCHEMA_UNSUPPORTED, f"{field} must be non-negative")
        return value

    def grant(
        self,
        *,
        episode_id: str,
        model_route: str | None,
        allowance: int,
        image_estimate: int,
        image_estimate_method: str = "host",
        ocr_estimate: int = 350,
        grounding_estimate: int = 0,
        caps: dict[str, Any] | None = None,
        allocation: dict[str, Any] | None = None,
        required_slots: list[str] | None = None,
    ) -> dict[str, Any]:
        self._validate_episode(episode_id)
        allowance = self._as_int(allowance, "allowance")
        image_estimate = self._as_int(image_estimate, "image_estimate")
        ocr_estimate = self._as_int(ocr_estimate, "ocr_estimate", 350)
        grounding_estimate = self._as_int(grounding_estimate, "grounding_estimate", 0)
        if image_estimate <= 0:
            raise GuiError(SCHEMA_UNSUPPORTED, "image_estimate must be positive; the main image is mandatory")
        merged_caps = dict(DEFAULT_CAPS)
        if caps is not None:
            if not isinstance(caps, dict):
                raise GuiError(SCHEMA_UNSUPPORTED, "caps must be an object")
            for key, value in caps.items():
                merged_caps[key] = self._as_int(value, f"caps.{key}")
        allocation_json = dict(allocation or {})
        allocation_json.setdefault("current_bundle_allowance", allowance)
        allocation_json.setdefault("history_output_and_schema_owner", "agent_loop")
        allocation_json.setdefault("occupied_history_tokens", None)
        allocation_json.setdefault("output_reserve_tokens", None)
        allocation_json.setdefault("tool_schema_reserve_tokens", None)
        required = list(required_slots or ["main_image"])
        grant_id = "bdg_" + uuid.uuid4().hex[:12]
        dropped: list[dict[str, Any]] = []
        slots: list[dict[str, Any]] = []
        now = time.time()

        def plan_with(ocr_allowed: bool, grounding_allowed: bool, reserved: int) -> dict[str, Any]:
            slots.clear()
            slots.append({
                "slot": "main_image", "required": True, "estimate": image_estimate, "prio": 0,
                "status": "reserved", "method": image_estimate_method,
            })
            if ocr_allowed:
                slots.append({
                    "slot": "ocr", "required": False, "estimate": ocr_estimate, "prio": 1,
                    "status": "reserved",
                })
            else:
                slots.append({
                    "slot": "ocr", "required": False, "estimate": ocr_estimate, "prio": 1,
                    "status": "dropped", "reason": "budget" if allowance < image_estimate + ocr_estimate else "cap",
                })
            if grounding_estimate > 0:
                slots.append({
                    "slot": "grounding", "required": False, "estimate": grounding_estimate, "prio": 2,
                    "status": "reserved" if grounding_allowed else "dropped",
                    "reason": None if grounding_allowed else "budget_or_unconfigured",
                })
            return {
                "schema_version": "gui.budget/v0",
                "episode_id": episode_id,
                "observation_id": None,
                "model_route": model_route,
                "allocation_from_host": allocation_json,
                "caps": merged_caps,
                "reserved": reserved,
                "slots": slots,
                "dropped": list(dropped),
                "image_estimate_method": image_estimate_method,
                "required_slots": required,
                "created_at": now,
                "policy_version": "m3-budget/1",
            }

        if image_estimate > merged_caps.get("image", image_estimate):
            dropped.append({"slot": "main_image", "reason": "cap", "tokens_before": image_estimate})
            plan = plan_with(False, False, 0)
            plan["observation_id"] = None
            plan["grant_id"] = grant_id
            self.ledger.create_budget_grant(
                grant_id=grant_id, episode_id=episode_id, model_route=model_route,
                allowance=allowance, allocation=allocation_json, caps=merged_caps,
                image_estimate=image_estimate, ocr_estimate=ocr_estimate,
                grounding_estimate=grounding_estimate, reserved=0, status="exceeded", plan=plan,
            )
            raise GuiError(
                BUDGET_EXCEEDED,
                "required main image exceeds the current-bundle image cap",
                details={"grant_id": grant_id, "plan": plan},
            )
        if allowance < image_estimate:
            dropped.append({"slot": "main_image", "reason": "budget", "tokens_before": image_estimate})
            plan = plan_with(False, False, 0)
            plan["grant_id"] = grant_id
            self.ledger.create_budget_grant(
                grant_id=grant_id, episode_id=episode_id, model_route=model_route,
                allowance=allowance, allocation=allocation_json, caps=merged_caps,
                image_estimate=image_estimate, ocr_estimate=ocr_estimate,
                grounding_estimate=grounding_estimate, reserved=0, status="exceeded", plan=plan,
            )
            raise GuiError(
                BUDGET_EXCEEDED,
                "current-bundle allowance cannot hold the mandatory main image",
                details={"grant_id": grant_id, "plan": plan},
            )
        ocr_allowed = (
            ocr_estimate > 0
            and allowance >= image_estimate + ocr_estimate
            and ocr_estimate <= merged_caps.get("ocr", ocr_estimate)
        )
        grounding_allowed = (
            grounding_estimate > 0
            and allowance >= image_estimate + (ocr_estimate if ocr_allowed else 0) + grounding_estimate
            and grounding_estimate <= merged_caps.get("grounding", grounding_estimate)
        )
        reserved = image_estimate + (ocr_estimate if ocr_allowed else 0) + (grounding_estimate if grounding_allowed else 0)
        if reserved > merged_caps.get("total", reserved):
            ocr_allowed = False
            grounding_allowed = False
            reserved = image_estimate
        if not ocr_allowed:
            dropped.append({"slot": "ocr", "reason": "budget" if allowance < image_estimate + ocr_estimate else "cap",
                            "tokens_before": ocr_estimate})
        if grounding_estimate > 0 and not grounding_allowed:
            dropped.append({"slot": "grounding", "reason": "budget_or_unconfigured", "tokens_before": grounding_estimate})
        plan = plan_with(ocr_allowed, grounding_allowed, reserved)
        plan["grant_id"] = grant_id
        self.ledger.create_budget_grant(
            grant_id=grant_id, episode_id=episode_id, model_route=model_route,
            allowance=allowance, allocation=allocation_json, caps=merged_caps,
            image_estimate=image_estimate, ocr_estimate=ocr_estimate,
            grounding_estimate=grounding_estimate, reserved=reserved, status="pending", plan=plan,
        )
        return plan

    def plan_for(self, episode_id: str) -> dict[str, Any] | None:
        row = self.ledger.pending_budget(episode_id)
        if row is None:
            return None
        plan = json.loads(row.get("plan_json") or "{}")
        dropped = {item.get("slot") for item in plan.get("dropped", [])}
        return {
            "grant_id": row["id"],
            "plan": plan,
            "allow_ocr": "ocr" not in dropped,
            "allow_grounding": "grounding" not in dropped,
        }

    def complete(self, episode_id: str, observation_id: str, bundle: dict[str, Any]) -> dict[str, Any] | None:
        row = self.ledger.pending_budget(episode_id)
        if row is None:
            return None
        plan = json.loads(row.get("plan_json") or "{}")
        plan["observation_id"] = observation_id
        plan["grant_id"] = row["id"]
        bundle["budget"] = plan
        bundle["dropped"] = list(plan.get("dropped", []))
        self.ledger.complete_budget(row["id"], observation_id=observation_id, plan=plan)
        self.ledger.append_audit(
            "budget.reserved",
            {
                "grant_id": row["id"],
                "observation_id": observation_id,
                "reserved": plan.get("reserved"),
                "dropped": plan.get("dropped", []),
                "image_estimate": plan.get("slots", [{}])[0].get("estimate") if plan.get("slots") else None,
                "image_estimate_method": plan.get("image_estimate_method"),
            },
            episode_id=episode_id,
        )
        return plan

    def release(self, episode_id: str, reason: str) -> int:
        count = self.ledger.release_budgets(episode_id, reason)
        if count:
            self.ledger.append_audit("budget.released", {"reason": reason, "grants": count}, episode_id=episode_id)
        return count

    def record_usage(self, **payload: Any) -> dict[str, Any]:
        episode_id = payload.get("episode_id")
        if episode_id is not None and self.ledger.get_episode(str(episode_id)) is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "usage record references an unknown episode")
        usage = payload.get("usage")
        if usage is not None and not isinstance(usage, dict):
            raise GuiError(SCHEMA_UNSUPPORTED, "usage must be an object or null")
        return self.ledger.record_usage(
            episode_id=str(episode_id) if episode_id is not None else None,
            session_id=payload.get("session_id"),
            provider=payload.get("provider"),
            model=payload.get("model"),
            usage=usage,
            budget_grant_id=payload.get("budget_grant_id"),
            estimated_current_bundle=payload.get("estimated_current_bundle"),
            estimate_method=payload.get("estimate_method"),
            source=str(payload.get("source", "assistant/message")),
            purpose=payload.get("purpose"),
            payload=payload.get("payload"),
        )

    def status(self, episode_id: str) -> dict[str, Any]:
        return self.ledger.budget_summary(episode_id)
