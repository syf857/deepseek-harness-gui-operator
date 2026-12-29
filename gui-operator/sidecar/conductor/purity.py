"""Observation source-class / visual-purity validation for the M1 profile."""

from __future__ import annotations

from typing import Any

from ..errors import POLICY_DENIED, GuiError
from .registry import SensorRegistry

_PURITY_RANK = {"P0": 0, "P1": 1, "P2": 2}


class PurityGate:
    def __init__(self, *, profile_ceiling: str, allowed_sources: set[str], registry: SensorRegistry) -> None:
        self.profile_ceiling = profile_ceiling
        self.allowed_sources = allowed_sources
        self.registry = registry

    def validate_bundle(self, bundle: dict[str, Any]) -> None:
        visual = str(bundle.get("visual_purity") or "P0")
        if _PURITY_RANK.get(visual, 99) > _PURITY_RANK.get(self.profile_ceiling, -1):
            raise GuiError(
                POLICY_DENIED,
                "observation visual purity exceeds the strict profile ceiling",
                details={"visual_purity": visual, "ceiling": self.profile_ceiling},
            )
        for source in bundle.get("sources", []):
            if source not in self.allowed_sources:
                raise GuiError(POLICY_DENIED, f"source {source!r} is not allowed in the strict profile")
        for slot in bundle.get("slots", []):
            provenance = slot.get("provenance", {})
            source_class = provenance.get("source_class")
            if source_class is not None and source_class not in self.allowed_sources:
                raise GuiError(
                    POLICY_DENIED,
                    f"slot source class {source_class!r} is not allowed",
                    details={"slot": slot.get("sensor")},
                )
            purity = provenance.get("visual_purity")
            if purity is not None and _PURITY_RANK.get(purity, 99) > _PURITY_RANK.get(self.profile_ceiling, -1):
                raise GuiError(
                    POLICY_DENIED,
                    "slot visual purity exceeds the strict profile ceiling",
                    details={"slot": slot.get("sensor"), "purity": purity},
                )

    def observed_purity(self, bundle: dict[str, Any]) -> str:
        highest = "P0"
        for slot in bundle.get("slots", []):
            purity = slot.get("provenance", {}).get("visual_purity", "P0")
            if _PURITY_RANK.get(purity, 99) > _PURITY_RANK.get(highest, -1):
                highest = purity
        return highest
