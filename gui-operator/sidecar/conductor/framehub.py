"""M1 Frame Hub: immutable RawFrame capture, stability, OCR and view derivation."""

from __future__ import annotations

import hashlib
import io
import time
from typing import Any

import numpy as np
from PIL import Image

from ..errors import (
    GuiError,
    SCHEMA_UNSUPPORTED,
    SENSOR_UNAVAILABLE,
    STALE_FRAME,
    TRANSFORM_MISMATCH,
)
from ..sensors.ocr import OcrAdapter
from ..sensors.scaffold import ScaffoldRenderer, image_to_png
from ..sensors.transforms import Rect, ViewTransform, round_half_up


class FrameHub:
    version = "framehub/1"

    def __init__(
        self,
        config,
        ledger,
        blobs,
        capture,
        *,
        ocr: Any | None = None,
        scaffold: Any | None = None,
        registry: Any | None = None,
        purity: Any | None = None,
    ) -> None:
        self.config = config
        self.ledger = ledger
        self.blobs = blobs
        self.capture = capture
        self.ocr = ocr if ocr is not None else OcrAdapter(config)
        self.scaffold = scaffold if scaffold is not None else ScaffoldRenderer(config)
        self.registry = registry
        self.purity = purity

    # -- raw capture ------------------------------------------------------
    def _decode(self, png: bytes) -> Image.Image:
        try:
            return Image.open(io.BytesIO(png)).convert("RGB")
        except Exception as exc:
            raise GuiError(SENSOR_UNAVAILABLE, f"raw frame could not be decoded: {type(exc).__name__}: {exc}") from exc

    def _insert_capture(self, frame, episode_id: str | None) -> dict[str, Any]:
        if (frame.width, frame.height) != (self.config.width, self.config.height):
            raise GuiError(
                TRANSFORM_MISMATCH,
                "raw frame geometry does not match the configured screen_px display",
                details={"expected": [self.config.width, self.config.height], "actual": [frame.width, frame.height]},
            )
        raw = self.ledger.insert_raw_frame(
            raw_frame_id=frame.raw_frame_id,
            target_id=self.config.target_id,
            display_id=frame.display_id or self.config.resolved_display_id,
            capture_seq=frame.capture_seq,
            time_start=frame.time_start or frame.captured_mono,
            time_end=frame.time_end or frame.captured_mono,
            captured_mono=frame.captured_mono,
            width=frame.width,
            height=frame.height,
            scale_factor=frame.scale_factor,
            topology_revision=frame.topology_revision,
            blob_ref=frame.blob_ref,
            raw_hash=frame.raw_hash,
            sensor="capture",
            sensor_version=getattr(self.capture, "version", "unknown"),
        )
        if self.ledger.get_view(frame.view_id) is None:
            self.ledger.insert_view(
                view_id=frame.view_id,
                raw_frame_id=frame.raw_frame_id,
                target_id=self.config.target_id,
                episode_id=episode_id,
                rendering="raw",
                blob_ref=frame.blob_ref,
                view_hash=frame.raw_hash,
                width=frame.width,
                height=frame.height,
                transform=ViewTransform.identity(frame.width, frame.height).to_json(),
                overlay_manifest={},
                provenance={"source_class": "SCREEN_RAW", "visual_purity": "P0", "chain": ["capture"]},
                algorithm_version=getattr(self.capture, "version", "capture/unknown"),
            )
        return raw

    def _capture_fresh(self, previous_seq: int, episode_id: str | None) -> dict[str, Any]:
        frame = self.capture.capture()
        if frame.capture_seq <= previous_seq:
            raise GuiError(
                STALE_FRAME,
                "capture_seq did not advance for a new raw frame",
                details={"previous_capture_seq": previous_seq, "capture_seq": frame.capture_seq},
            )
        return self._insert_capture(frame, episode_id)

    def _diff_ratio(self, previous_png: bytes, current_png: bytes) -> float:
        previous = np.asarray(self._decode(previous_png), dtype=np.int16)
        current = np.asarray(self._decode(current_png), dtype=np.int16)
        if previous.shape != current.shape:
            raise GuiError(TRANSFORM_MISMATCH, "raw frames have different geometries")
        changed = np.any(previous != current, axis=2)
        return float(changed.mean())

    def capture_stable(self, *, episode_id: str | None = None) -> dict[str, Any]:
        started = time.monotonic()
        required = max(1, self.config.stable_frames)
        last_seq = self.ledger.max_capture_seq()
        frames: list[dict[str, Any]] = []
        diffs: list[float] = []
        stable = required == 1
        timed_out = False
        latest = self._capture_fresh(last_seq, episode_id)
        frames.append(latest)
        last_seq = latest["capture_seq"]
        run = 1
        while not stable:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if elapsed_ms >= self.config.stable_timeout_ms:
                timed_out = True
                break
            current = self._capture_fresh(last_seq, episode_id)
            frames.append(current)
            last_seq = current["capture_seq"]
            previous = self.ledger.get_raw_frame(frames[-2]["id"])
            assert previous is not None
            previous_png = self.blobs.read(previous["blob_ref"])
            current_png = self.blobs.read(current["blob_ref"])
            diff = self._diff_ratio(previous_png, current_png)
            diffs.append(round(diff, 9))
            run = run + 1 if diff <= self.config.stable_diff_threshold else 1
            if run >= required:
                stable = True
            latest = current
        elapsed_ms = (time.monotonic() - started) * 1000.0
        stability = {
            "stable": stable,
            "required_frames": required,
            "observed_frames": len(frames),
            "capture_seqs": [frame["capture_seq"] for frame in frames],
            "diff_ratios": diffs,
            "last_diff_ratio": diffs[-1] if diffs else None,
            "threshold": self.config.stable_diff_threshold,
            "timeout_ms": self.config.stable_timeout_ms,
            "elapsed_ms": round(elapsed_ms, 3),
            "algorithm": self.config.stable_algorithm,
            "timed_out": timed_out,
        }
        return {
            "raw_frame": latest,
            "stability": stability,
            "captured_frames": [
                {"raw_frame_id": frame["id"], "capture_seq": frame["capture_seq"]} for frame in frames
            ],
        }

    # -- short frame sequence (M5) ---------------------------------------
    def capture_sequence(self, *, episode_id: str, count: int, interval_ms: int) -> list[dict[str, Any]]:
        """Capture fresh frames at a fixed interval without waiting for stability."""
        count = int(count)
        interval_ms = int(interval_ms)
        if count < 1:
            raise GuiError(SCHEMA_UNSUPPORTED, "video sequence requires at least one frame")
        if count > max(1, int(getattr(self.config, "video_max_frames", 6))):
            count = max(1, int(getattr(self.config, "video_max_frames", 6)))
        if interval_ms < 1:
            interval_ms = 1
        previous = self.ledger.max_capture_seq()
        frames: list[dict[str, Any]] = []
        for index in range(count):
            frame = self.capture.capture()
            if frame.capture_seq <= previous:
                raise GuiError(
                    STALE_FRAME,
                    "video capture_seq did not advance",
                    details={"previous_capture_seq": previous, "capture_seq": frame.capture_seq},
                )
            raw = self._insert_capture(frame, episode_id)
            previous = frame.capture_seq
            frames.append(raw)
            if index + 1 < count:
                time.sleep(interval_ms / 1000.0)
        return frames

    # -- OCR --------------------------------------------------------------
    def _ocr_for(self, raw_frame: dict[str, Any]) -> dict[str, Any] | None:
        if not self.config.ocr_enabled:
            return None
        existing = self.ledger.get_raw_frame_ocr(raw_frame["id"])
        if existing is not None:
            return existing
        png = self.blobs.read(raw_frame["blob_ref"])
        try:
            result = self.ocr.extract(png, raw_frame_id=raw_frame["id"])
        except GuiError as exc:
            if self.config.ocr_required:
                raise
            result = {
                "model": "ocr",
                "model_version": "unavailable",
                "items": [],
                "truncated": False,
                "omitted_count": 0,
                "source_class": "SCREEN_DERIVED",
                "visual_purity": "P0",
                "dropped": True,
                "drop_reason": f"{exc.code}: {exc.reason}",
            }
        params = {
            "enabled": self.config.ocr_enabled,
            "required": self.config.ocr_required,
            "min_confidence": self.config.ocr_min_confidence,
            "max_items": self.config.ocr_max_items,
            "raw_frame_id": raw_frame["id"],
        }
        self.ledger.insert_raw_frame_ocr(
            raw_frame_id=raw_frame["id"],
            model=result.get("model", "ocr"),
            model_version=result.get("model_version", "unknown"),
            params=params,
            items=result.get("items", []),
            truncated=bool(result.get("truncated", False)),
            omitted_count=int(result.get("omitted_count", 0)),
            provenance={
                "source_class": "SCREEN_DERIVED",
                "visual_purity": result.get("visual_purity", "P1"),
                "chain": ["capture", "ocr"],
                "dropped": bool(result.get("dropped", False)),
                "drop_reason": result.get("drop_reason"),
            },
        )
        return result

    def _previous_action(self, episode_id: str, override: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if override is not None:
            return override
        row = self.ledger.latest_recorded_action(episode_id)
        if row is None:
            return None
        try:
            action = __import__("json").loads(row["action_json"])
        except Exception:
            return None
        return {"action_id": row["id"], "action": action}

    # -- views and bundle -------------------------------------------------
    def _view_record(self, view_id: str) -> dict[str, Any]:
        row = self.ledger.get_view(view_id)
        if row is None:
            raise GuiError(SENSOR_UNAVAILABLE, f"view {view_id!r} is not stored")
        return row

    def build_scene(
        self,
        *,
        episode_id: str,
        raw_frame: dict[str, Any],
        stability: dict[str, Any],
        previous_action: dict[str, Any] | None,
        ocr: dict[str, Any] | None = None,
        allow_ocr: bool = True,
        ocr_raw_frame: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if allow_ocr:
            ocr = ocr if ocr is not None else self._ocr_for(raw_frame)
        else:
            ocr = {
                "model": "ocr", "model_version": "budget", "items": [], "truncated": False,
                "omitted_count": 0, "source_class": "SCREEN_DERIVED", "visual_purity": "P0",
                "dropped": True, "drop_reason": "current_bundle_budget",
            }
        dropped_ocr = bool(ocr is not None and ocr.get("dropped", False))
        if self.config.rendering == "raw" or not self.config.scaffold:
            primary_view = self._view_record(f"view_raw_{raw_frame['capture_seq']:08d}")
            visual_purity = "P0"
            provenance = primary_view["provenance"]
        else:
            raw_png = self.blobs.read(raw_frame["blob_ref"])
            raw_image = self._decode(raw_png)
            ocr_items = ocr.get("items", []) if (ocr is not None and not dropped_ocr) else []
            transform = ViewTransform.identity(self.config.width, self.config.height)
            rendered, overlay = self.scaffold.render(
                raw_image,
                transform=transform,
                ocr_items=ocr_items if self.config.scaffold_som else None,
                prev_action=previous_action if self.config.scaffold_prev_action else None,
            )
            png = image_to_png(rendered)
            blob_ref, view_hash = self.blobs.put(png)
            view_id = f"view_scaffolded_{self.ledger.next_view_seq():08d}"
            if self.config.perception_profile == "p1_scaffolded" and not dropped_ocr:
                visual_purity = "P1"
                provenance = {
                    "source_class": "SCREEN_DERIVED",
                    "visual_purity": "P1",
                    "chain": ["capture", "ocr", "scaffold"] if ocr_items else ["capture", "scaffold"],
                }
            else:
                visual_purity = "P0"
                provenance = {
                    "source_class": "SCREEN_DERIVED",
                    "visual_purity": "P0",
                    "chain": ["capture", "scaffold"],
                }
            self.ledger.insert_view(
                view_id=view_id,
                raw_frame_id=raw_frame["id"],
                target_id=self.config.target_id,
                episode_id=episode_id,
                rendering="scaffolded",
                blob_ref=blob_ref,
                view_hash=view_hash,
                width=rendered.width,
                height=rendered.height,
                transform=transform.to_json(),
                overlay_manifest=overlay,
                provenance=provenance,
                algorithm_version=f"{self.scaffold.version}+{transform.algorithm_version}",
            )
            primary_view = self._view_record(view_id)
            # For the P1 image slot, the SoM/grid overlay chain is what the model sees.
            if visual_purity == "P1":
                provenance = {
                    "source_class": "SCREEN_DERIVED",
                    "visual_purity": "P1",
                    "chain": ["capture", "ocr", "scaffold"],
                }
            else:
                provenance = primary_view["provenance"]
        provenance = dict(provenance)
        provenance["raw_frame_hash"] = raw_frame["raw_hash"]
        control_hints: list[str] = []
        if stability.get("stable") is not True:
            control_hints.append("UNSTABLE_FRAME")
        if dropped_ocr:
            control_hints.append("SENSOR_UNAVAILABLE")
        sources = ["SCREEN_RAW", "SCREEN_DERIVED"] if self.config.rendering != "raw" else ["SCREEN_RAW"]
        if previous_action is not None and self.config.scaffold and self.config.scaffold_prev_action:
            sources.append("CONTROL")
        slots: list[dict[str, Any]] = [
            {
                "sensor": "capture",
                "kind": "image",
                "ref": primary_view["blob_ref"],
                "raw_frame_id": raw_frame["id"],
                "view_id": primary_view["id"],
                "rendering": self.config.rendering,
                "provenance": provenance,
                "geometry": {
                    "space": "screen_px",
                    "x": 0,
                    "y": 0,
                    "width": self.config.width,
                    "height": self.config.height,
                },
                "view": {
                    "transform": primary_view.get("transform", {}),
                    "overlay_manifest": primary_view.get("overlay_manifest", {}),
                },
                "tokens_estimate": 0,
                "prio": 0,
            }
        ]
        ocr_source = ocr_raw_frame or raw_frame
        if ocr is not None and not dropped_ocr:
            slots.append(
                {
                    "sensor": "ocr",
                    "kind": "text_boxes",
                    "raw_frame_id": ocr_source["id"],
                    "items": ocr.get("items", []),
                    "model": ocr.get("model"),
                    "model_version": ocr.get("model_version"),
                    "min_confidence": self.config.ocr_min_confidence,
                    "max_items": self.config.ocr_max_items,
                    "truncated": bool(ocr.get("truncated", False)),
                    "omitted_count": int(ocr.get("omitted_count", 0)),
                    "space": "screen_px",
                    "provenance": {
                        "source_class": "SCREEN_DERIVED",
                        "visual_purity": "P1",
                        "chain": ["capture", "ocr"],
                        "raw_frame_hash": ocr_source["raw_hash"],
                    },
                    "prio": 1,
                }
            )
        bundle = {
            "schema_version": "gui.observation/v0",
            "observation_id": "placeholder",
            "episode_id": episode_id,
            "target_id": self.config.target_id,
            "visual_purity": visual_purity,
            "modalities": ["screen"],
            "sources": sources,
            "slots": slots,
            "events": [],
            "control_hints": control_hints,
            "perception": {
                "profile": self.config.perception_profile,
                "rendering": self.config.rendering,
                "ocr_dropped": dropped_ocr,
                "ocr_required": self.config.ocr_required,
                "framehub": {
                    "duplicate_sensor": ocr_raw_frame is not None,
                    "primary_raw_frame_id": raw_frame["id"],
                    "ocr_raw_frame_id": ocr_source["id"],
                    "frame_mismatch": ocr_raw_frame is not None and ocr_raw_frame["id"] != raw_frame["id"],
                },
            },
            "stability": stability,
            "control": {"previous_action": previous_action, "source": "AGENT_GENERATED"},
        }
        if self.purity is not None:
            self.purity.validate_bundle(bundle)
        return bundle

    # -- observation assembly --------------------------------------------
    def scene_for_observation(
        self,
        *,
        episode_id: str,
        previous_action: dict[str, Any] | None = None,
        allow_ocr: bool = True,
    ) -> dict[str, Any]:
        result = self.capture_stable(episode_id=episode_id)
        raw = result["raw_frame"]
        stability = result["stability"]
        duplicate = None
        if self.config.framehub_duplicate and allow_ocr:
            # Duplicate-sensor comparison: OCR gets its own fresh frame, while
            # the model-visible primary view stays the first stable frame.
            duplicate = self._capture_fresh(raw["capture_seq"], episode_id)
            ocr = self._ocr_for(duplicate)
        else:
            ocr = self._ocr_for(raw) if allow_ocr else None
        build = self.build_scene(
            episode_id=episode_id,
            raw_frame=raw,
            stability=stability,
            previous_action=self._previous_action(episode_id, previous_action),
            ocr=ocr,
            allow_ocr=allow_ocr,
            ocr_raw_frame=duplicate,
        )
        capture_frames = list(result["captured_frames"])
        if duplicate is not None:
            capture_frames.append({"raw_frame_id": duplicate["id"], "capture_seq": duplicate["capture_seq"]})
        return {
            "raw_frame": raw,
            "bundle": build,
            "stability": stability,
            "capture_frames": capture_frames,
            "duplicate_raw_frame": duplicate,
        }

    # -- zoom -------------------------------------------------------------
    def zoom(
        self,
        *,
        episode_id: str,
        raw_frame: dict[str, Any],
        parent_view: dict[str, Any],
        observation: dict[str, Any],
        x: int,
        y: int,
        width: int,
        height: int,
        scale: float,
        raw: bool,
        previous_action: dict[str, Any] | None,
        allow_ocr: bool = True,
    ) -> dict[str, Any]:
        if width <= 0 or height <= 0 or scale <= 0:
            raise GuiError(SCHEMA_UNSUPPORTED, "zoom requires positive width, height and scale")
        if x < 0 or y < 0 or x + width > self.config.width or y + height > self.config.height:
            raise GuiError(TRANSFORM_MISMATCH, "zoom source rectangle is outside screen_px")
        source = Rect(x, y, width, height)
        parent_transform = ViewTransform(
            Rect(**parent_view["transform"]["source_rect"]),
            float(parent_view["transform"]["scale"]),
            int(parent_view["transform"]["output"]["width"]),
            int(parent_view["transform"]["output"]["height"]),
            rotation_degrees=int(parent_view["transform"].get("rotation_degrees", 0)),
            pad_x=int(parent_view["transform"].get("letterbox", {}).get("pad_x", 0)),
            pad_y=int(parent_view["transform"].get("letterbox", {}).get("pad_y", 0)),
            resampling=str(parent_view["transform"].get("resampling", "lanczos")),
            algorithm_version=str(parent_view["transform"].get("algorithm_version", "view-transform/1")),
        )
        if not raw:
            parent_source = Rect(
                parent_transform.source_rect.x,
                parent_transform.source_rect.y,
                parent_transform.source_rect.width,
                parent_transform.source_rect.height,
            )
            if not (
                source.x >= parent_source.x
                and source.y >= parent_source.y
                and source.x + source.width <= parent_source.x + parent_source.width
                and source.y + source.height <= parent_source.y + parent_source.height
            ):
                raise GuiError(TRANSFORM_MISMATCH, "zoom source rectangle is outside the current view")
            if parent_transform.rotation_degrees != 0 or parent_transform.pad_x != 0 or parent_transform.pad_y != 0:
                raise GuiError(TRANSFORM_MISMATCH, "zoom of a rotated/letterboxed view is not supported in M1")
        effective_scale = scale if raw else parent_transform.scale * scale
        transform = ViewTransform.crop_scale(source, effective_scale)
        if raw:
            source_png = self.blobs.read(raw_frame["blob_ref"])
            image = self._decode(source_png)
            rendered = transform.render(image)
        else:
            parent_png = self.blobs.read(parent_view["blob_ref"])
            parent_image = self._decode(parent_png)
            # Parent view has identity rotation/letterbox by the guard above.
            left = round_half_up((source.x - parent_transform.source_rect.x) * parent_transform.scale)
            top = round_half_up((source.y - parent_transform.source_rect.y) * parent_transform.scale)
            right = round_half_up((source.x + source.width - parent_transform.source_rect.x) * parent_transform.scale)
            bottom = round_half_up((source.y + source.height - parent_transform.source_rect.y) * parent_transform.scale)
            crop = parent_image.crop((left, top, max(left + 1, right), max(top + 1, bottom)))
            rendered = crop.resize(transform.content_size, resample=Image.Resampling.LANCZOS)
        png = image_to_png(rendered)
        blob_ref, view_hash = self.blobs.put(png)
        view_id = f"view_zoom_{self.ledger.next_view_seq():08d}"
        if raw:
            provenance = {
                "source_class": "SCREEN_DERIVED",
                "visual_purity": "P0",
                "chain": ["capture", "crop", "resize"],
            }
        else:
            parent_provenance = parent_view.get("provenance", {})
            provenance = {
                "source_class": "SCREEN_DERIVED",
                "visual_purity": parent_provenance.get("visual_purity", "P0"),
                "chain": list(parent_provenance.get("chain", ["capture"])) + ["crop", "resize"],
            }
        parent_ocr = self.ledger.get_raw_frame_ocr(raw_frame["id"])
        items: list[dict[str, Any]] = []
        if parent_ocr is not None and self.config.scaffold_som:
            items = [
                item
                for item in parent_ocr.get("items", [])
                if isinstance(item.get("bbox"), list) and Rect(*item["bbox"][:2], item["bbox"][2] - item["bbox"][0], item["bbox"][3] - item["bbox"][1]).intersects(source)
            ]
        overlay_manifest = {
            "algorithm_version": self.scaffold.version,
            "derived_from_view_id": parent_view["id"],
            "grid": None,
            "prev_action": previous_action.get("action") if (not raw and previous_action) else None,
            "som_boxes": [
                {"ref": item.get("ref"), "bbox": item.get("bbox"), "text": item.get("text")}
                for item in items
            ] if not raw else [],
            "raw": raw,
        }
        self.ledger.insert_view(
            view_id=view_id,
            raw_frame_id=raw_frame["id"],
            target_id=self.config.target_id,
            episode_id=episode_id,
            rendering="crop",
            blob_ref=blob_ref,
            view_hash=view_hash,
            width=rendered.width,
            height=rendered.height,
            transform=transform.to_json(),
            overlay_manifest=overlay_manifest,
            provenance=provenance,
            algorithm_version=f"{self.scaffold.version}+{transform.algorithm_version}",
        )
        view = self._view_record(view_id)
        bundle = self._zoom_bundle(
            episode_id=episode_id,
            raw_frame=raw_frame,
            view=view,
            ocr_items=items,
            observation=observation,
            previous_action=previous_action,
            raw=raw,
            allow_ocr=allow_ocr,
        )
        return {"view": view, "bundle": bundle}

    def _zoom_bundle(
        self,
        *,
        episode_id: str,
        raw_frame: dict[str, Any],
        view: dict[str, Any],
        ocr_items: list[dict[str, Any]],
        observation: dict[str, Any],
        previous_action: dict[str, Any] | None,
        raw: bool,
        allow_ocr: bool = True,
    ) -> dict[str, Any]:
        dropped_ocr = self.config.ocr_enabled and self.ledger.get_raw_frame_ocr(raw_frame["id"]) is None
        if not allow_ocr:
            dropped_ocr = True
        visual_purity = observation.get("visual_purity", self.config.observation_visual_purity)
        if self.config.perception_profile != "p1_scaffolded" or dropped_ocr:
            visual_purity = "P0"
        elif raw:
            visual_purity = "P1"
        sources = ["SCREEN_RAW", "SCREEN_DERIVED"]
        if previous_action is not None and not raw and self.config.scaffold and self.config.scaffold_prev_action:
            sources.append("CONTROL")
        image_provenance = dict(view["provenance"])
        image_provenance["raw_frame_hash"] = raw_frame["raw_hash"]
        slots: list[dict[str, Any]] = [
            {
                "sensor": "capture",
                "kind": "image",
                "ref": view["blob_ref"],
                "raw_frame_id": raw_frame["id"],
                "view_id": view["id"],
                "rendering": "crop",
                "provenance": image_provenance,
                "geometry": {
                    "space": "screen_px",
                    "x": 0,
                    "y": 0,
                    "width": self.config.width,
                    "height": self.config.height,
                },
                "view": {
                    "transform": view.get("transform", {}),
                    "overlay_manifest": view.get("overlay_manifest", {}),
                },
                "tokens_estimate": 0,
                "prio": 0,
            }
        ]
        if self.config.ocr_enabled and not dropped_ocr and allow_ocr:
            raw_ocr = self.ledger.get_raw_frame_ocr(raw_frame["id"])
            slots.append(
                {
                    "sensor": "ocr",
                    "kind": "text_boxes",
                    "raw_frame_id": raw_frame["id"],
                    "items": ocr_items,
                    "model": raw_ocr.get("model") if raw_ocr else "ocr",
                    "model_version": raw_ocr.get("model_version") if raw_ocr else "unknown",
                    "min_confidence": self.config.ocr_min_confidence,
                    "max_items": self.config.ocr_max_items,
                    "truncated": bool(raw_ocr.get("truncated", False)) if raw_ocr else False,
                    "omitted_count": int(raw_ocr.get("omitted_count", 0)) if raw_ocr else 0,
                    "space": "screen_px",
                    "provenance": {
                        "source_class": "SCREEN_DERIVED",
                        "visual_purity": "P1",
                        "chain": ["capture", "ocr"],
                        "raw_frame_hash": raw_frame["raw_hash"],
                    },
                    "prio": 1,
                }
            )
        stability = observation.get("stability")
        if stability is None:
            stability = observation.get("stability")
        control_hints: list[str] = []
        if observation.get("stable") is not True and (observation.get("stable") is not None):
            control_hints.append("UNSTABLE_FRAME")
        if dropped_ocr:
            control_hints.append("SENSOR_UNAVAILABLE")
        bundle = {
            "schema_version": "gui.observation/v0",
            "observation_id": "placeholder",
            "episode_id": episode_id,
            "target_id": self.config.target_id,
            "visual_purity": visual_purity,
            "modalities": ["screen"],
            "sources": sources,
            "slots": slots,
            "events": [],
            "control_hints": control_hints,
            "perception": {
                "profile": self.config.perception_profile,
                "rendering": "crop",
                "ocr_dropped": dropped_ocr,
                "ocr_required": self.config.ocr_required,
                "framehub": {
                    "duplicate_sensor": False,
                    "primary_raw_frame_id": raw_frame["id"],
                    "ocr_raw_frame_id": raw_frame["id"],
                    "frame_mismatch": False,
                },
            },
            "stability": stability,
            "control": {"previous_action": previous_action, "source": "AGENT_GENERATED", "zoom_raw": raw},
        }
        if self.purity is not None:
            self.purity.validate_bundle(bundle)
        return bundle
