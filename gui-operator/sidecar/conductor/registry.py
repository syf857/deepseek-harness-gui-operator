"""M3 sensor/actuator registry: health, capabilities, versions and costs.

The registry only declares, validates and reports. It never produces
environment semantics or decides task value.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..config import STRICT_SOURCE_ALLOWLIST
from ..errors import POLICY_DENIED, SCHEMA_UNSUPPORTED, GuiError

_ALLOWED_PURITIES = {"P0", "P1", "P2"}
_ALLOWED_MODALITIES = {"screen"}


@dataclass(frozen=True)
class SensorDeclaration:
    sensor_id: str
    modality: str
    declared_sources: tuple[str, ...]
    max_visual_purity: str
    version: str
    required: bool = False
    channels: tuple[str, ...] = ()
    cost: dict[str, Any] | None = None
    modalities: tuple[str, ...] = ()
    optional: bool | None = None
    timeout_ms: int = 5000
    max_visual_purity_declared: str | None = None
    health: dict[str, Any] | None = None
    capabilities: dict[str, Any] | None = None

    @property
    def is_required(self) -> bool:
        if self.required:
            return True
        if self.optional is not None:
            return not self.optional
        return False

    def to_json(self) -> dict[str, Any]:
        return {
            "sensor_id": self.sensor_id,
            "modality": self.modality,
            "modalities": list(self.modalities or (self.modality,)),
            "declared_sources": list(self.declared_sources),
            "source_classes": list(self.declared_sources),
            "max_visual_purity": self.max_visual_purity,
            "version": self.version,
            "required": self.is_required,
            "optional": not self.is_required,
            "channels": list(self.channels),
            "cost": dict(self.cost or {}),
            "timeout_ms": self.timeout_ms,
            "health": dict(self.health or {"healthy": True, "reason": None}),
            "capabilities": dict(self.capabilities or {}),
        }


@dataclass(frozen=True)
class ActuatorDeclaration:
    actuator_id: str
    version: str
    channels: tuple[str, ...]
    modalities: tuple[str, ...] = ("screen",)
    cost: dict[str, Any] | None = None
    timeout_ms: int = 5000
    health: dict[str, Any] | None = None
    capabilities: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "actuator_id": self.actuator_id,
            "version": self.version,
            "channels": list(self.channels),
            "modalities": list(self.modalities),
            "cost": dict(self.cost or {}),
            "timeout_ms": self.timeout_ms,
            "health": dict(self.health or {"healthy": True, "reason": None}),
            "capabilities": dict(self.capabilities or {}),
        }


class SensorRegistry:
    """Registers declarations, validates strict-profile limits and reports health."""

    def __init__(self, *, max_visual_purity: str = "P1", allowed_sources: tuple[str, ...] = STRICT_SOURCE_ALLOWLIST) -> None:
        self.max_visual_purity = max_visual_purity
        self.allowed_sources = set(allowed_sources)
        self._sensors: dict[str, SensorDeclaration] = {}
        self._actuators: dict[str, ActuatorDeclaration] = {}
        self._health: dict[str, dict[str, Any]] = {}

    def register(self, declaration: SensorDeclaration) -> None:
        if declaration.modality not in _ALLOWED_MODALITIES:
            raise GuiError(
                POLICY_DENIED,
                "M3 strict profile only accepts the screen modality",
                details={"sensor": declaration.sensor_id, "modality": declaration.modality},
            )
        if declaration.max_visual_purity not in _ALLOWED_PURITIES:
            raise GuiError(
                POLICY_DENIED,
                "P3/P4 sensors are rejected at registration in the strict graphic profile",
                details={
                    "sensor": declaration.sensor_id,
                    "declared_purity": declaration.max_visual_purity,
                    "profile_ceiling": self.max_visual_purity,
                },
            )
        if self._purity(declaration.max_visual_purity) > self._purity(self.max_visual_purity):
            raise GuiError(
                POLICY_DENIED,
                "sensor purity exceeds the profile ceiling",
                details={
                    "sensor": declaration.sensor_id,
                    "declared_purity": declaration.max_visual_purity,
                    "profile_ceiling": self.max_visual_purity,
                },
            )
        missing = sorted(set(declaration.declared_sources) - self.allowed_sources)
        if missing:
            raise GuiError(
                POLICY_DENIED,
                "sensor declares a source outside the strict source allowlist",
                details={"sensor": declaration.sensor_id, "sources": missing},
            )
        if not declaration.channels:
            raise GuiError(
                POLICY_DENIED,
                "sensor declaration must name its data channels",
                details={"sensor": declaration.sensor_id},
            )
        if not isinstance(declaration.cost, dict) or not declaration.cost:
            raise GuiError(
                POLICY_DENIED,
                "sensor declaration must include a cost/calibration object",
                details={"sensor": declaration.sensor_id},
            )
        if declaration.sensor_id in self._sensors:
            raise GuiError(SCHEMA_UNSUPPORTED, "sensor id is already registered")
        self._sensors[declaration.sensor_id] = declaration
        self._health[declaration.sensor_id] = dict(declaration.health or {"healthy": True, "reason": None})

    def register_actuator(self, declaration: ActuatorDeclaration) -> None:
        if not declaration.channels:
            raise GuiError(POLICY_DENIED, "actuator declaration must name its channels",
                           details={"actuator": declaration.actuator_id})
        if declaration.actuator_id in self._actuators:
            raise GuiError(SCHEMA_UNSUPPORTED, "actuator id is already registered")
        self._actuators[declaration.actuator_id] = declaration
        self._health[declaration.actuator_id] = dict(declaration.health or {"healthy": True, "reason": None})

    @staticmethod
    def _purity(value: str) -> int:
        return {"P0": 0, "P1": 1, "P2": 2}.get(value, 99)

    def declarations(self) -> list[dict[str, Any]]:
        return [sensor.to_json() for sensor in self._sensors.values()]

    def actuator_declarations(self) -> list[dict[str, Any]]:
        return [actuator.to_json() for actuator in self._actuators.values()]

    def get(self, sensor_id: str) -> SensorDeclaration | None:
        return self._sensors.get(sensor_id)

    def set_health(self, identifier: str, *, healthy: bool, reason: str | None = None) -> None:
        if identifier not in self._health:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown registry identifier")
        self._health[identifier] = {"healthy": bool(healthy), "reason": reason}

    def health(self, identifier: str) -> dict[str, Any]:
        return dict(self._health.get(identifier, {"healthy": False, "reason": "unknown"}))

    def negotiate(self, *, requested_purity: str | None = None) -> dict[str, Any]:
        ceiling = requested_purity or self.max_visual_purity
        if ceiling not in ("P0", "P1", "P2"):
            return {
                "accepted": False,
                "reason": "strict profile rejects P3/P4",
                "effective_max_visual_purity": self.max_visual_purity,
                "sensors": self.declarations(),
                "actuators": self.actuator_declarations(),
                "unavailable": [],
            }
        required = [s for s in self._sensors.values() if s.is_required]
        unavailable = [
            {"id": s.sensor_id, "version": s.version, "reason": self._health.get(s.sensor_id, {}).get("reason", "unhealthy")}
            for s in required if not self._health.get(s.sensor_id, {}).get("healthy", False)
        ]
        optional_unavailable = [
            {"id": s.sensor_id, "version": s.version, "reason": self._health.get(s.sensor_id, {}).get("reason", "unhealthy")}
            for s in self._sensors.values() if not s.is_required and not self._health.get(s.sensor_id, {}).get("healthy", False)
        ]
        effective = self.max_visual_purity
        if optional_unavailable and any(s.sensor_id == "ocr" for s in self._sensors.values() if not s.is_required):
            effective = "P0"
        return {
            "accepted": len(unavailable) == 0 and self._purity(ceiling) >= self._purity(self.max_visual_purity),
            "reason": None if not unavailable else "REQUIRED_SENSOR_UNAVAILABLE",
            "requested_purity": ceiling,
            "effective_max_visual_purity": effective,
            "sensors": self.declarations(),
            "actuators": self.actuator_declarations(),
            "unavailable": unavailable,
            "optional_unavailable": optional_unavailable,
            "p2_grounding": {
                "delivered": False,
                "reason": "no independent grounding route configured; conditional M3 item",
            },
        }
