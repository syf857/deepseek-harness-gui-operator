from __future__ import annotations

import io
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from jsonschema import Draft202012Validator

from conftest import Harness
from sidecar.conductor.purity import PurityGate
from sidecar.conductor.registry import SensorDeclaration, SensorRegistry
from sidecar.config import STRICT_SOURCE_ALLOWLIST
from sidecar.control.actions import normalize_action
from sidecar.errors import GuiError, SENSOR_UNAVAILABLE, STALE_FRAME, TRANSFORM_MISMATCH, UNSTABLE_FRAME
from sidecar.sensors.capture import CapturedFrame
from sidecar.sensors.transforms import Rect, ViewTransform, round_half_up

import json

OBSERVATION_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas" / "gui.observation.v0.json").read_text()
)


def _png(color="white", width=200, height=100, text=None) -> bytes:
    image = Image.new("RGB", (width, height), color)
    if text:
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 32)
        draw.text((10, 20), text, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class PngCapture:
    def __init__(self, harness: Harness, pngs: list[bytes], *, sleep_s: float = 0.0, frozen: bool = False) -> None:
        self.harness = harness
        self.pngs = pngs
        self.sleep_s = sleep_s
        self.frozen = frozen
        self.calls = 0
        self.last: CapturedFrame | None = None

    def capture(self) -> CapturedFrame:
        self.calls += 1
        if self.sleep_s:
            time.sleep(self.sleep_s)
        if self.frozen and self.last is not None:
            return self.last
        seq = self.harness.ledger.next_capture_seq()
        data = self.pngs[min(self.calls - 1, len(self.pngs) - 1)]
        blob_ref, raw_hash = self.harness.blobs.put(data)
        start = time.monotonic()
        frame = CapturedFrame(
            raw_frame_id=f"f{seq:08d}",
            view_id=f"view_raw_{seq:08d}",
            capture_seq=seq,
            captured_mono=start,
            time_start=start,
            time_end=start,
            width=self.harness.config.width,
            height=self.harness.config.height,
            png=data,
            raw_hash=raw_hash,
            blob_ref=blob_ref,
            display_id=self.harness.config.resolved_display_id,
            scale_factor=self.harness.config.scale_factor,
            topology_revision=self.harness.config.topology_revision,
            stable=None,
        )
        self.last = frame
        return frame

    def health(self) -> bool:
        return True


class FakeOcr:
    version = "fake-ocr/1"

    def __init__(self, items=None, *, fail: bool = False) -> None:
        self.items = items or []
        self.fail = fail

    def health(self) -> bool:
        return not self.fail

    def extract(self, png: bytes, raw_frame_id: str) -> dict:
        if self.fail:
            raise GuiError(SENSOR_UNAVAILABLE, "forced OCR failure")
        return {
            "model": "fake",
            "model_version": "fake-ocr/1",
            "items": [
                {
                    "ref": f"e{i + 1}",
                    "bbox": item["bbox"],
                    "text": item["text"],
                    "confidence": item.get("confidence", 0.99),
                    "space": "screen_px",
                    "raw_frame_id": raw_frame_id,
                }
                for i, item in enumerate(self.items)
            ],
            "truncated": False,
            "omitted_count": 0,
            "source_class": "SCREEN_DERIVED",
            "visual_purity": "P1",
            "dropped": False,
            "drop_reason": None,
        }


def _install_capture(h: Harness, capture: PngCapture) -> None:
    h.capture = capture
    h.episodes.capture = capture
    h.episodes.hub.capture = capture


def _harness(tmp_path: Path, *, width=200, height=100, **overrides):
    return Harness.create(tmp_path, width=width, height=height, **overrides)


def test_view_transform_known_vectors_are_invertible():
    identity = ViewTransform.identity(200, 100)
    assert identity.screen_to_view(0, 0) == (0.0, 0.0)
    assert identity.view_to_screen(199, 99) == (199, 99)
    crop = ViewTransform.crop_scale(Rect(10, 20, 50, 40), 1.5)
    assert crop.content_size == (75, 60)
    assert crop.screen_to_view(10, 20) == (0.0, 0.0)
    assert crop.screen_to_view(60, 60) == (75.0, 60.0)
    assert crop.view_to_screen(75, 60) == (60, 60)
    boxed = ViewTransform.crop_scale(Rect(0, 0, 100, 100), 1.0, pad_x=10, pad_y=10)
    assert boxed.content_size == (100, 100)
    assert boxed.screen_to_view(0, 0) == (10.0, 10.0)
    assert boxed.view_to_screen(10, 10) == (0, 0)
    rotated = ViewTransform.crop_scale(Rect(0, 0, 100, 50), 1.0, rotation_degrees=90)
    assert rotated.content_size == (50, 100)
    assert rotated.screen_to_view(0, 0) == (50.0, 0.0)
    assert rotated.view_to_screen(50, 0) == (0, 0)
    assert round_half_up(2.5) == 3
    assert round_half_up(3.5) == 4


def test_p0_scaffolded_is_derived_without_ocr_or_som(tmp_path):
    h = _harness(tmp_path, perception_profile="p0_scaffolded", stable_frames=1)
    _install_capture(h, PngCapture(h, [_png(color=(240, 240, 240))]))
    try:
        episode = h.open()
        obs = h.observe(episode["episode_id"])
        bundle = obs["bundle"]
        assert bundle["visual_purity"] == "P0"
        assert bundle["sources"] == ["SCREEN_RAW", "SCREEN_DERIVED"]
        assert len(bundle["slots"]) == 1
        slot = bundle["slots"][0]
        assert slot["rendering"] == "scaffolded"
        assert slot["provenance"]["visual_purity"] == "P0"
        assert "som_boxes" in slot["view"]["overlay_manifest"]
        assert slot["view"]["overlay_manifest"].get("som_boxes") == []
        raw = h.ledger.get_raw_frame(obs["bundle"]["slots"][0]["raw_frame_id"])
        assert raw is not None
        assert h.blobs.read(raw["blob_ref"]) == _png(color=(240, 240, 240))
        # The scaffold view is a different content-addressed blob, with the
        # raw frame still resolvable.
        assert slot["provenance"]["source_class"] == "SCREEN_DERIVED"
    finally:
        h.close()


def test_framehub_duplicate_uses_second_raw_for_ocr(tmp_path):
    h = _harness(
        tmp_path,
        width=400,
        height=200,
        perception_profile="p1_scaffolded",
        stable_frames=1,
        framehub_duplicate=True,
    )
    png = _png(color="white", width=400, height=200, text="START")
    capture = PngCapture(h, [png, png])
    _install_capture(h, capture)
    try:
        episode = h.open()
        obs = h.observe(episode["episode_id"])
        bundle = obs["bundle"]
        framehub = bundle["perception"]["framehub"]
        assert framehub["duplicate_sensor"] is True
        assert framehub["frame_mismatch"] is True
        assert framehub["primary_raw_frame_id"] != framehub["ocr_raw_frame_id"]
        ocr_slot = next(slot for slot in bundle["slots"] if slot["kind"] == "text_boxes")
        assert ocr_slot["raw_frame_id"] == framehub["ocr_raw_frame_id"]
        assert capture.calls >= 2
    finally:
        h.close()


def test_p1_real_ocr_boxes_keep_raw_frame_and_som_mapping(tmp_path):
    h = _harness(
        tmp_path,
        width=400,
        height=200,
        perception_profile="p1_scaffolded",
        stable_frames=1,
    )
    png = _png(color="white", width=400, height=200, text="START")
    _install_capture(h, PngCapture(h, [png]))
    try:
        episode = h.open()
        obs = h.observe(episode["episode_id"])
        bundle = obs["bundle"]
        assert bundle["visual_purity"] == "P1"
        assert len(bundle["slots"]) == 2
        image, ocr = bundle["slots"]
        assert image["raw_frame_id"] == ocr["raw_frame_id"]
        assert ocr["sensor"] == "ocr" and ocr["kind"] == "text_boxes"
        assert len(ocr["items"]) >= 1
        for index, item in enumerate(ocr["items"], start=1):
            assert item["ref"] == f"e{index}"
            assert item["raw_frame_id"] == image["raw_frame_id"]
            assert item["space"] == "screen_px"
            assert len(item["bbox"]) == 4
            assert 0.0 <= item["confidence"] <= 1.0
        boxes = image["view"]["overlay_manifest"]["som_boxes"]
        assert [box["ref"] for box in boxes] == [item["ref"] for item in ocr["items"]]
        raw = h.ledger.get_raw_frame(image["raw_frame_id"])
        assert raw is not None
        assert h.blobs.read(raw["blob_ref"]) == png
        assert "START" in [item["text"].upper() for item in ocr["items"]]
    finally:
        h.close()


def test_stability_differs_from_freshness_and_blocks_unstable_input(tmp_path):
    stable = _harness(tmp_path / "stable", perception_profile="p0_raw", stable_frames=2)
    _install_capture(stable, PngCapture(stable, [_png(), _png()]))
    try:
        episode = stable.open()
        obs = stable.observe(episode["episode_id"])
        assert obs["bundle"]["stability"]["stable"] is True
        assert obs["bundle"]["stability"]["observed_frames"] == 2
        assert stable.capture.calls == 2
    finally:
        stable.close()

    moving = _harness(
        tmp_path / "moving",
        perception_profile="p0_raw",
        stable_frames=2,
        stable_timeout_ms=8,
        require_stable_before_input=True,
    )
    _install_capture(
        moving,
        PngCapture(moving, [_png(color=(255, 0, 0)), _png(color=(0, 255, 0))], sleep_s=0.002),
    )
    try:
        episode = moving.open()
        obs = moving.observe(episode["episode_id"])
        assert obs["bundle"]["stability"]["stable"] is False
        assert "UNSTABLE_FRAME" in obs["bundle"]["control_hints"]
        with pytest.raises(GuiError) as exc:
            moving.receive(episode, obs, "unstable-input", {"type": "click", "x": 50, "y": 50})
        assert exc.value.code == UNSTABLE_FRAME
        assert moving.ledger.conn.execute("SELECT COUNT(*) FROM action_intents").fetchone()[0] == 0
    finally:
        moving.close()


def test_frozen_capture_is_stale(tmp_path):
    h = _harness(tmp_path, perception_profile="p0_raw", stable_frames=1)
    _install_capture(h, PngCapture(h, [_png()], frozen=True))
    try:
        episode = h.open()
        first = h.observe(episode["episode_id"])
        with pytest.raises(GuiError) as exc:
            h.observe(episode["episode_id"])
        assert exc.value.code == STALE_FRAME
        assert h.ledger.get_observation(first["observation_id"]) is not None
    finally:
        h.close()


def test_zoom_consumes_observation_without_capture_and_keeps_raw(tmp_path):
    h = _harness(
        tmp_path,
        perception_profile="p1_scaffolded",
        stable_frames=1,
        require_stable_before_input=True,
    )
    _install_capture(h, PngCapture(h, [_png()]))
    h.episodes.hub.ocr = FakeOcr(
        [
            {"bbox": [15, 15, 40, 30], "text": "inside"},
            {"bbox": [70, 15, 95, 30], "text": "outside"},
        ]
    )
    try:
        episode = h.open()
        obs = h.observe(episode["episode_id"])
        calls = h.capture.calls
        zoomed = h.episodes.zoom(
            episode_id=episode["episode_id"],
            observation_id=obs["observation_id"],
            x=10,
            y=10,
            width=50,
            height=40,
            scale=2.0,
            raw=False,
        )
        assert h.capture.calls == calls
        assert zoomed["observation_id"] != obs["observation_id"]
        assert zoomed["bundle"]["visual_purity"] == "P1"
        image, ocr = zoomed["bundle"]["slots"]
        assert image["raw_frame_id"] == obs["bundle"]["slots"][0]["raw_frame_id"]
        assert image["rendering"] == "crop"
        assert image["view"]["transform"]["source_rect"] == {"x": 10, "y": 10, "width": 50, "height": 40}
        assert image["view"]["transform"]["output"] == {"width": 100, "height": 80}
        assert [item["text"] for item in ocr["items"]] == ["inside"]
        assert h.ledger.get_observation(obs["observation_id"])["consumed"] == 1
        assert h.ledger.conn.execute("SELECT COUNT(*) FROM action_intents").fetchone()[0] == 0
        # A cropped view still reports native screen_px: a coordinate outside
        # the current source rectangle is rejected before any OS call.
        with pytest.raises(GuiError) as exc:
            h.receive(episode, zoomed, "outside-view", {"type": "click", "x": 5, "y": 5})
        assert exc.value.code == TRANSFORM_MISMATCH
        # A raw zoom of the same immutable raw frame is P0 pixels plus the
        # current observation's OCR slot; it still uses the same raw_frame_id.
        raw_zoom = h.episodes.zoom(
            episode_id=episode["episode_id"],
            observation_id=zoomed["observation_id"],
            x=10,
            y=10,
            width=50,
            height=40,
            scale=1.0,
            raw=True,
        )
        raw_image = raw_zoom["bundle"]["slots"][0]
        assert raw_image["raw_frame_id"] == image["raw_frame_id"]
        assert raw_image["provenance"]["visual_purity"] == "P0"
        assert raw_image["rendering"] == "crop"
        assert h.capture.calls == calls
        # A ref action resolves through the Host and is carried as provenance
        # on the canonical sidecar action.
        resolved = normalize_action(
            {"type": "click", "x": 20, "y": 20, "ref": "e1", "ref_view_id": image["view_id"], "ref_bbox": [15, 15, 40, 30]},
            200,
            100,
        )
        assert resolved["ref"] == "e1"
        assert resolved["ref_bbox"] == [15, 15, 40, 30]
    finally:
        h.close()


def test_observation_bundles_match_the_m1_contract_schema(tmp_path):
    validator = Draft202012Validator(OBSERVATION_SCHEMA)
    p1 = _harness(tmp_path / "p1", perception_profile="p1_scaffolded", stable_frames=1)
    _install_capture(p1, PngCapture(p1, [_png()]))
    p1.episodes.hub.ocr = FakeOcr([{"bbox": [15, 15, 40, 30], "text": "inside"}])
    try:
        episode = p1.open()
        obs = p1.observe(episode["episode_id"])
        validator.validate(obs["bundle"])
        zoomed = p1.episodes.zoom(
            episode_id=episode["episode_id"],
            observation_id=obs["observation_id"],
            x=10,
            y=10,
            width=50,
            height=40,
            scale=2.0,
            raw=False,
        )
        validator.validate(zoomed["bundle"])
    finally:
        p1.close()
    p0 = _harness(tmp_path / "p0", perception_profile="p0_scaffolded", stable_frames=1)
    _install_capture(p0, PngCapture(p0, [_png()]))
    try:
        episode = p0.open()
        validator.validate(p0.observe(episode["episode_id"])["bundle"])
    finally:
        p0.close()


def test_registry_rejects_p3_and_optional_ocr_drop_is_p0(tmp_path):
    registry = SensorRegistry(max_visual_purity="P1", allowed_sources=STRICT_SOURCE_ALLOWLIST)
    with pytest.raises(GuiError):
        registry.register(
            SensorDeclaration(
                sensor_id="a11y",
                modality="screen",
                declared_sources=("SCREEN_DERIVED",),
                max_visual_purity="P3",
                version="a11y/1",
                channels=("screen_px", "accessibility_tree"),
                cost={"unit": "ms_per_frame", "p50_ms": 1},
            )
        )
    gate = PurityGate(
        profile_ceiling="P1",
        allowed_sources=set(STRICT_SOURCE_ALLOWLIST),
        registry=registry,
    )
    with pytest.raises(GuiError):
        gate.validate_bundle({"visual_purity": "P3", "sources": ["SCREEN_RAW"], "slots": []})

    h = _harness(
        tmp_path,
        perception_profile="p1_scaffolded",
        stable_frames=1,
        ocr_required_override=False,
    )
    _install_capture(h, PngCapture(h, [_png()]))
    h.episodes.hub.ocr = FakeOcr(fail=True)
    try:
        episode = h.open()
        obs = h.observe(episode["episode_id"])
        assert obs["bundle"]["visual_purity"] == "P0"
        assert obs["bundle"]["perception"]["ocr_dropped"] is True
        assert "SENSOR_UNAVAILABLE" in obs["bundle"]["control_hints"]
        assert len(obs["bundle"]["slots"]) == 1
        assert h.ledger.get_raw_frame_ocr(obs["bundle"]["slots"][0]["raw_frame_id"])["provenance"]["dropped"] is True
    finally:
        h.close()

    required = _harness(
        tmp_path / "required",
        perception_profile="p1_scaffolded",
        stable_frames=1,
        ocr_required_override=True,
    )
    _install_capture(required, PngCapture(required, [_png()]))
    required.episodes.hub.ocr = FakeOcr(fail=True)
    try:
        episode = required.open()
        with pytest.raises(GuiError) as exc:
            required.observe(episode["episode_id"])
        assert exc.value.code == SENSOR_UNAVAILABLE
        assert required.ledger.latest_observation(episode["episode_id"]) is None
    finally:
        required.close()
