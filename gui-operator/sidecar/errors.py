"""Structured errors shared by the M0 sidecar.

These codes are the M0 subset of ``schemas/gui.errors.v0.json``.  A sidecar
failure is never represented by a loose string: the RPC layer maps this class
to a JSON-RPC error carrying ``data.code``, ``data.reason`` and retryability.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class GuiError(Exception):
    code: str
    reason: str
    severity: str = "error"
    retryable: bool = False
    zero_input_required: bool = True
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code}: {self.reason}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "reason": self.reason,
            "severity": self.severity,
            "retryable": self.retryable,
            "zero_input_required": self.zero_input_required,
            "details": self.details,
        }


# M0 error registry subset.  The full stage registry lives in the framework.
STALE_OBSERVATION = "STALE_OBSERVATION"
STALE_LEASE = "STALE_LEASE"
HUMAN_ACTIVE = "HUMAN_ACTIVE"
BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
POLICY_DENIED = "POLICY_DENIED"
APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
TRANSFORM_MISMATCH = "TRANSFORM_MISMATCH"
UNSTABLE_FRAME = "UNSTABLE_FRAME"
STALE_FRAME = "STALE_FRAME"
ACTION_UNAVAILABLE = "ACTION_UNAVAILABLE"
SCHEMA_UNSUPPORTED = "SCHEMA_UNSUPPORTED"
OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
SENSOR_UNAVAILABLE = "SENSOR_UNAVAILABLE"
INPUT_METHOD_UNSUPPORTED = "INPUT_METHOD_UNSUPPORTED"
