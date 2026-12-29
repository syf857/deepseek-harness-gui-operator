#!/usr/bin/env python3
"""M3 FrameHub reuse-vs-duplicate measurement.

This is an architectural overhead/mismatch/latency measurement, not a VLM
pass@1 comparison. It uses the production FrameHub and a deterministic frame
producer/OCR stub so the capture-count and frame-mismatch deltas are isolated.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from PIL import Image, ImageDraw

from sidecar.conductor.framehub import FrameHub
from sidecar.config import Config
from sidecar.sensors.capture import CapturedFrame
from sidecar.store.blobs import BlobStore
from sidecar.store.ledger import Ledger


def png(i: int) -> bytes:
    image = Image.new("RGB", (400, 200), "white")
    draw = ImageDraw.Draw(image)
    x = (i * 17) % 300
    draw.rectangle((x, 40, x + 60, 120), fill="black")
    out = __import__("io").BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class FakeCapture:
    version = "benchmark-capture/1"

    def __init__(self, blobs: StubBlobs) -> None:
        self.calls = 0
        self.blobs = blobs

    def capture(self) -> CapturedFrame:
        self.calls += 1
        seq = self.calls
        data = png(seq)
        blob_ref, raw_hash = self.blobs.put(data)
        return CapturedFrame(
            raw_frame_id=f"bench-raw-{seq:08d}",
            view_id=f"bench-view-{seq:08d}",
            capture_seq=seq,
            captured_mono=time.monotonic(),
            width=400,
            height=200,
            png=data,
            raw_hash=raw_hash,
            blob_ref=blob_ref,
            display_id="X11::99",
            scale_factor=1.0,
            topology_revision=1,
        )

    def health(self) -> bool:
        return True


class FakeOcr:
    def __init__(self) -> None:
        self.calls = 0

    def extract(self, png: bytes, raw_frame_id: str) -> dict:
        self.calls += 1
        return {
            "model": "benchmark-ocr",
            "model_version": "benchmark-ocr/1",
            "items": [
                {"ref": "e1", "bbox": [10, 10, 80, 30], "text": "BENCH", "confidence": 0.99,
                 "space": "screen_px", "raw_frame_id": raw_frame_id}
            ],
            "truncated": False,
            "omitted_count": 0,
            "source_class": "SCREEN_DERIVED",
            "visual_purity": "P1",
            "dropped": False,
            "drop_reason": None,
        }

    def health(self) -> bool:
        return True


class StubBlobs:
    """In-memory blob store so this measurement uses the real FrameHub only."""
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.seq = 0

    def put(self, data: bytes) -> tuple[str, str]:
        self.seq += 1
        ref = f"stub-blob-{self.seq}"
        self.data[ref] = data
        return ref, f"stub-hash-{self.seq}"

    def read(self, ref: str) -> bytes:
        return self.data[ref]


class StubLedger:
    """Ledger subset needed by FrameHub.scene_for_observation/build_scene."""
    def __init__(self) -> None:
        self.raw: dict[str, dict] = {}
        self.ocr: dict[str, dict] = {}
        self.views: dict[str, dict] = {}
        self.capture_seq = 0
        self.view_seq = 0

    def max_capture_seq(self) -> int:
        return self.capture_seq

    def insert_raw_frame(self, **kw) -> dict:
        self._last_capture = max(self.capture_seq, kw["capture_seq"])
        row = {"id": kw["raw_frame_id"], "capture_seq": kw["capture_seq"],
               "raw_hash": kw["raw_hash"], "blob_ref": kw["blob_ref"],
               "captured_mono": kw["captured_mono"]}
        self.raw[row["id"]] = row
        return row

    def get_view(self, view_id: str) -> dict | None:
        return self.views.get(view_id)

    def insert_view(self, **kw) -> None:
        self.view_seq += 1
        kw["id"] = kw["view_id"]
        self.views[kw["view_id"]] = kw

    def next_view_seq(self) -> int:
        self.view_seq += 1
        return self.view_seq

    def get_raw_frame(self, raw_frame_id: str) -> dict | None:
        return self.raw.get(raw_frame_id)

    def get_raw_frame_ocr(self, raw_frame_id: str) -> dict | None:
        return self.ocr.get(raw_frame_id)

    def insert_raw_frame_ocr(self, **kw) -> None:
        self.ocr[kw["raw_frame_id"]] = kw

    def latest_recorded_action(self, episode_id: str) -> dict | None:
        return None


def run(duplicate: bool, n: int = 20) -> dict:
    image = png(0)
    config = Config(
        target_id="benchmark", display=":99", width=400, height=200,
        data_dir=Path("/tmp/m3-framehub-benchmark"), lease_ttl_s=30.0,
        observation_ttl_s=10.0, controller_heartbeat_ttl_s=15.0,
        blob_max_bytes=8 * 1024 * 1024, click_pre_ms=0, click_post_ms=0,
        perception_profile="p1_scaffolded", stable_frames=1,
        framehub_duplicate=duplicate,
    )
    blobs = StubBlobs()
    capture = FakeCapture(blobs)
    ocr = FakeOcr()
    hub = FrameHub(config, StubLedger(), blobs, capture, ocr=ocr)
    started = time.perf_counter()
    mismatch = []
    first = None
    for i in range(n):
        scene = hub.scene_for_observation(episode_id="benchmark")
        if i == 0:
            first = scene
        dup = scene.get("duplicate_raw_frame")
        if dup is not None:
            primary = scene["raw_frame"]
            pimg = Image.open(__import__("io").BytesIO(hub.blobs.read(primary["blob_ref"]))).convert("RGB")
            dimg = Image.open(__import__("io").BytesIO(hub.blobs.read(dup["blob_ref"]))).convert("RGB")
            mismatch.append(sum(1 for a, b in zip(pimg.getdata(), dimg.getdata()) if a != b) / (400 * 200 * 3))
    elapsed = (time.perf_counter() - started) * 1000.0
    return {
        "mode": "duplicate" if duplicate else "reuse",
        "observations": n,
        "capture_calls": capture.calls,
        "ocr_calls": ocr.calls,
        "captures_per_observation": round(capture.calls / n, 3),
        "elapsed_ms_total": round(elapsed, 2),
        "elapsed_ms_per_observation": round(elapsed / n, 3),
        "frame_mismatch_ratio_mean": round(sum(mismatch) / len(mismatch), 6) if mismatch else 0.0,
        "frame_mismatch_observations": len(mismatch),
        "first_observation_duplicate_sensor": bool(
            (first.get("bundle", {}).get("perception", {}).get("framehub", {}) or {}).get("duplicate_sensor")
        ),
    }


def main() -> int:
    reuse = run(False)
    duplicate = run(True)
    result = {
        "schema_version": "gui.m3-framehub-reuse/v0",
        "status": "measured_architecture_overhead",
        "date": "2026-12-29",
        "method": "Serial fixed 20 observations each; production FrameHub with deterministic frame producer and OCR stub; no VLM call. Frame mismatch is the pixel-difference ratio between the primary stable raw frame and the duplicate OCR frame.",
        "reuse": reuse,
        "duplicate": duplicate,
        "delta": {
            "captures_per_observation": round(duplicate["captures_per_observation"] - reuse["captures_per_observation"], 3),
            "elapsed_ms_per_observation": round(duplicate["elapsed_ms_per_observation"] - reuse["elapsed_ms_per_observation"], 3),
        },
        "caveats": [
            "This measures capture count, latency and frame mismatch, not VLM pass@1 or total provider cost.",
            "The duplicate mode adds one fresh raw capture per observation and OCRs that later frame; the model-visible primary view remains the first stable frame.",
            "The OCR stub and in-memory stores isolate the FrameHub path; real X11/OCR latency varies.",
        ],
    }
    out = Path(__file__).resolve().parents[1] / "reports" / "M3" / "framehub-reuse.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
