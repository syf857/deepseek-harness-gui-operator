"""M1 RapidOCR adapter: text boxes derived only from immutable RawFrame pixels."""

from __future__ import annotations

import importlib.metadata
import io
import threading
from typing import Any

import numpy as np
from PIL import Image

from ..errors import GuiError, SENSOR_UNAVAILABLE

ENGINE_NAME = "rapidocr_onnxruntime"
_SOURCE_CLASS = "SCREEN_DERIVED"


def package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unavailable"


class OcrAdapter:
    """A lazy, versioned OCR sensor returning deterministic screen_px boxes."""

    sensor_id = "ocr"
    source_class = _SOURCE_CLASS
    version = f"{ENGINE_NAME}/{package_version(ENGINE_NAME)}"

    def __init__(self, config) -> None:
        self.config = config
        self._engine = None
        self._lock = threading.Lock()
        self.model_version = f"{ENGINE_NAME}/{package_version(ENGINE_NAME)}; onnxruntime/{package_version('onnxruntime')}"

    def _engine_instance(self):
        if self._engine is not None:
            return self._engine
        with self._lock:
            if self._engine is not None:
                return self._engine
            try:
                from rapidocr_onnxruntime import RapidOCR
            except Exception as exc:  # pragma: no cover - production has RapidOCR
                raise GuiError(SENSOR_UNAVAILABLE, f"RapidOCR is unavailable: {type(exc).__name__}: {exc}") from exc
            try:
                self._engine = RapidOCR()
            except Exception as exc:
                raise GuiError(SENSOR_UNAVAILABLE, f"RapidOCR initialization failed: {type(exc).__name__}: {exc}") from exc
            return self._engine

    def extract(self, png: bytes, *, raw_frame_id: str) -> dict[str, Any]:
        if not self.config.ocr_enabled:
            return {
                "model": ENGINE_NAME,
                "model_version": self.model_version,
                "items": [],
                "truncated": False,
                "omitted_count": 0,
                "source_class": _SOURCE_CLASS,
                "visual_purity": "P0",
                "dropped": True,
                "drop_reason": "disabled_by_profile",
            }
        try:
            image = Image.open(io.BytesIO(png)).convert("RGB")
            result, _elapsed = self._engine_instance()(np.asarray(image))
        except GuiError:
            raise
        except Exception as exc:
            raise GuiError(SENSOR_UNAVAILABLE, f"RapidOCR failed: {type(exc).__name__}: {exc}") from exc
        raw_items: list[dict[str, Any]] = []
        for entry in result or []:
            try:
                points, text, confidence = entry[0], entry[1], entry[2]
                if not isinstance(text, str) or not text.strip():
                    continue
                xs = [float(point[0]) for point in points]
                ys = [float(point[1]) for point in points]
                x0 = max(0, min(image.width, int(min(xs))))
                y0 = max(0, min(image.height, int(min(ys))))
                x1 = max(0, min(image.width, int(max(xs) + 0.999)))
                y1 = max(0, min(image.height, int(max(ys) + 0.999)))
                score = float(confidence)
            except Exception:
                continue
            if score < self.config.ocr_min_confidence:
                continue
            raw_items.append(
                {
                    "text": text.strip(),
                    "bbox": [x0, y0, x1, y1],
                    "confidence": round(score, 6),
                    "space": "screen_px",
                    "raw_frame_id": raw_frame_id,
                }
            )
        raw_items.sort(key=lambda item: (item["bbox"][1], item["bbox"][0], item["text"]))
        omitted = max(0, len(raw_items) - self.config.ocr_max_items)
        items = raw_items[: self.config.ocr_max_items]
        for index, item in enumerate(items, start=1):
            item["ref"] = f"e{index}"
        return {
            "model": ENGINE_NAME,
            "model_version": self.model_version,
            "items": items,
            "truncated": omitted > 0,
            "omitted_count": omitted,
            "source_class": _SOURCE_CLASS,
            "visual_purity": "P1",
            "dropped": False,
            "drop_reason": None,
        }

    def health(self) -> bool:
        if not self.config.ocr_enabled:
            return True
        try:
            self._engine_instance()
            return True
        except GuiError:
            return False
