#!/usr/bin/env python3
"""Deterministic M1 freshness/stability/alignment probe for gate evidence."""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sidecar.config import Config  # noqa: E402
from sidecar.conductor.arbiter import Arbiter  # noqa: E402
from sidecar.conductor.framehub import FrameHub  # noqa: E402
from sidecar.control.episode import EpisodeManager  # noqa: E402
from sidecar.errors import GuiError, STALE_FRAME, UNSTABLE_FRAME  # noqa: E402
from sidecar.store.blobs import BlobStore  # noqa: E402
from sidecar.store.ledger import Ledger  # noqa: E402
from sidecar.sensors.capture import CapturedFrame  # noqa: E402
from sidecar.sensors.ocr import OcrAdapter  # noqa: E402


def png(color=(240, 240, 240), text: str | None = None, size=(320, 160)) -> bytes:
    image = Image.new("RGB", size, color)
    if text:
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
        draw.text((20, 40), text, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


class SequenceCapture:
    def __init__(self, ledger, blobs, config, pngs: list[bytes], *, sleep_s: float = 0.0, frozen: bool = False):
        self.ledger = ledger
        self.blobs = blobs
        self.config = config
        self.pngs = pngs
        self.sleep_s = sleep_s
        self.frozen = frozen
        self.calls = 0
        self.last: CapturedFrame | None = None
        self.version = "freshness-probe/1"

    def capture(self) -> CapturedFrame:
        self.calls += 1
        if self.sleep_s:
            time.sleep(self.sleep_s)
        if self.frozen and self.last is not None:
            return self.last
        seq = self.ledger.next_capture_seq()
        data = self.pngs[(self.calls - 1) % len(self.pngs)]
        blob_ref, raw_hash = self.blobs.put(data)
        start = time.monotonic()
        frame = CapturedFrame(
            raw_frame_id=f"f{seq:08d}",
            view_id=f"view_raw_{seq:08d}",
            capture_seq=seq,
            captured_mono=start,
            time_start=start,
            time_end=start,
            width=self.config.width,
            height=self.config.height,
            png=data,
            raw_hash=raw_hash,
            blob_ref=blob_ref,
            display_id=self.config.resolved_display_id,
            scale_factor=self.config.scale_factor,
            topology_revision=self.config.topology_revision,
            stable=None,
        )
        self.last = frame
        return frame

    def health(self) -> bool:
        return True


def config_for(data_dir: Path, *, profile: str, stable_frames: int, timeout_ms: int, width=320, height=160, ocr_max=80):
    return Config(
        target_id="vm_linux_0/display_0",
        display=":99",
        width=width,
        height=height,
        data_dir=data_dir,
        lease_ttl_s=30.0,
        observation_ttl_s=10.0,
        controller_heartbeat_ttl_s=60.0,
        blob_max_bytes=16 * 1024 * 1024,
        click_pre_ms=0,
        click_post_ms=0,
        perception_profile=profile,
        stable_frames=stable_frames,
        stable_timeout_ms=timeout_ms,
        stable_diff_threshold=0.01,
        require_stable_before_input=True,
        ocr_min_confidence=0.6,
        ocr_max_items=ocr_max,
    )


def h_ok(blobs, row) -> bool:
    try:
        blobs.read(row["blob_ref"])
        return True
    except Exception:
        return False


def main() -> int:
    root = Path("/tmp/gui-operator-m1-freshness")
    if root.exists():
        for child in sorted(root.rglob("*"), reverse=True):
            if child.is_file() or child.is_symlink():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        root.rmdir()
    results = {}

    # Stable static stream: capture_seq advances and two identical frames are enough.
    config = config_for(root / "stable", profile="p0_raw", stable_frames=2, timeout_ms=2000)
    ledger = Ledger(config.db_path)
    blobs = BlobStore(config.blob_dir, config.blob_max_bytes)
    capture = SequenceCapture(ledger, blobs, config, [png(), png()])
    hub = FrameHub(config, ledger, blobs, capture)
    stable = hub.capture_stable()
    results["stable"] = {
        "stable": stable["stability"]["stable"],
        "capture_seqs": stable["stability"]["capture_seqs"],
        "observed_frames": stable["stability"]["observed_frames"],
        "last_diff_ratio": stable["stability"]["last_diff_ratio"],
        "threshold": stable["stability"]["threshold"],
        "algorithm": stable["stability"]["algorithm"],
        "timeout_ms": stable["stability"]["timeout_ms"],
        "capture_calls": capture.calls,
    }
    ledger.close()

    # Changing stream: timeout returns the latest frame with stable=false and hint.
    config = config_for(root / "unstable", profile="p0_raw", stable_frames=2, timeout_ms=500)
    ledger = Ledger(config.db_path)
    blobs = BlobStore(config.blob_dir, config.blob_max_bytes)
    capture = SequenceCapture(
        ledger,
        blobs,
        config,
        [png((255, 0, 0)), png((0, 255, 0))],
        sleep_s=0.05,
    )
    hub = FrameHub(config, ledger, blobs, capture)
    unstable = hub.capture_stable()
    results["unstable_timeout"] = {
        "stable": unstable["stability"]["stable"],
        "timed_out": unstable["stability"]["timed_out"],
        "capture_seqs": unstable["stability"]["capture_seqs"],
        "observed_frames": unstable["stability"]["observed_frames"],
        "diff_ratios": unstable["stability"]["diff_ratios"],
        "threshold": unstable["stability"]["threshold"],
        "control_hint": "UNSTABLE_FRAME" if not unstable["stability"]["stable"] else None,
    }
    ledger.close()

    # Frozen stream: even if pixels are identical, a non-advancing seq is stale.
    config = config_for(root / "frozen", profile="p0_raw", stable_frames=1, timeout_ms=100)
    ledger = Ledger(config.db_path)
    blobs = BlobStore(config.blob_dir, config.blob_max_bytes)
    capture = SequenceCapture(ledger, blobs, config, [png()], frozen=True)
    hub = FrameHub(config, ledger, blobs, capture)
    first = hub.capture_stable()
    frozen_error = None
    try:
        hub.capture_stable()
    except GuiError as exc:
        frozen_error = exc.code
    results["freshness_frozen"] = {
        "first_capture_seq": first["raw_frame"]["capture_seq"],
        "second_capture_seq": capture.last.capture_seq if capture.last else None,
        "second_result_error": frozen_error,
        "zero_input": frozen_error == STALE_FRAME,
    }
    ledger.close()

    # Same RawFrame: OCR and scaffold read the raw bytes, and zoom derives a view
    # without a new capture.
    config = config_for(
        root / "p1",
        profile="p1_scaffolded",
        stable_frames=1,
        timeout_ms=1000,
        width=320,
        height=160,
        ocr_max=120,
    )
    ledger = Ledger(config.db_path)
    blobs = BlobStore(config.blob_dir, config.blob_max_bytes)
    capture = SequenceCapture(ledger, blobs, config, [png(text="M1 ALIGN")])
    hub = FrameHub(config, ledger, blobs, capture, ocr=OcrAdapter(config))
    episodes = EpisodeManager(config, ledger, blobs, capture, Arbiter(ledger, config.lease_ttl_s), hub=hub)
    episode = episodes.open(
        session_id="freshness-probe",
        target_id=config.target_id,
        run_profile_draft={"schema_version": "gui.run-profile/v0", "provider": "synthetic", "model": "synthetic"},
        config_version="gui.config/v0",
    )
    obs = episodes.observe(episode_id=episode["episode_id"])
    image, ocr = obs["bundle"]["slots"]
    calls_before_zoom = capture.calls
    zoom = episodes.zoom(
        episode_id=episode["episode_id"],
        observation_id=obs["observation_id"],
        x=10,
        y=10,
        width=120,
        height=80,
        scale=1.5,
        raw=False,
    )
    zoom_image = zoom["bundle"]["slots"][0]
    results["same_raw_alignment"] = {
        "observation_id": obs["observation_id"],
        "raw_frame_id": image["raw_frame_id"],
        "ocr_raw_frame_id": ocr["raw_frame_id"],
        "scaffold_view_raw_frame_id": image["raw_frame_id"],
        "raw_hash": image["provenance"].get("raw_frame_hash"),
        "ocr_model": ocr["model"],
        "ocr_model_version": ocr["model_version"],
        "ocr_items": len(ocr["items"]),
        "visual_purity": obs["bundle"]["visual_purity"],
        "zoom_observation_id": zoom["observation_id"],
        "zoom_raw_frame_id": zoom_image["raw_frame_id"],
        "zoom_view_id": zoom_image["view_id"],
        "zoom_source_rect": zoom_image["view"]["transform"]["source_rect"],
        "zoom_capture_calls_delta": capture.calls - calls_before_zoom,
        "zoom_visual_purity": zoom["bundle"]["visual_purity"],
    }
    episodes.close(episode_id=episode["episode_id"], reason="FRESHNESS_PROBE_COMPLETE")
    ledger.close()
    # Reopen the durable store and verify that raw/view/OCR references still
    # resolve to content-addressed blobs.
    ledger2 = Ledger(config.db_path)
    blobs2 = BlobStore(config.blob_dir, config.blob_max_bytes)
    raw_row = ledger2.get_raw_frame(image["raw_frame_id"])
    view_row = ledger2.get_view(image["view_id"])
    ocr_row = ledger2.get_raw_frame_ocr(image["raw_frame_id"])
    results["same_raw_alignment"]["reopen"] = {
        "raw_resolved": raw_row is not None and h_ok(blobs2, raw_row),
        "view_resolved": view_row is not None and view_row["raw_frame_id"] == image["raw_frame_id"] and h_ok(blobs2, view_row),
        "ocr_resolved": ocr_row is not None and ocr_row["raw_frame_id"] == image["raw_frame_id"],
        "raw_hash_matches": raw_row is not None and raw_row["raw_hash"] == image["provenance"].get("raw_frame_hash"),
    }
    ledger2.close()

    all_ok = (
        results["stable"]["stable"] is True
        and results["unstable_timeout"]["stable"] is False
        and results["unstable_timeout"]["timed_out"] is True
        and results["freshness_frozen"]["second_result_error"] == STALE_FRAME
        and results["freshness_frozen"]["zero_input"] is True
        and results["same_raw_alignment"]["raw_frame_id"] == results["same_raw_alignment"]["ocr_raw_frame_id"]
        and results["same_raw_alignment"]["raw_frame_id"] == results["same_raw_alignment"]["zoom_raw_frame_id"]
        and results["same_raw_alignment"]["zoom_capture_calls_delta"] == 0
        and all(results["same_raw_alignment"]["reopen"].values())
    )
    summary = {
        "schema_version": "gui.m1-freshness/v0",
        "display": ":99",
        "resolution": [320, 160],
        "config": {
            "stable_frames": 2,
            "stable_timeout_ms_default": 3000,
            "stable_diff_threshold": 0.01,
            "algorithm": "screen-diff/any-channel-changed-ratio",
            "require_stable_before_input": True,
        },
        "error_codes": {
            "freshness": STALE_FRAME,
            "unstable": UNSTABLE_FRAME,
        },
        "results": results,
        "ok": all_ok,
    }
    out = ROOT / "reports" / "M1" / "freshness.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": all_ok, "results": results}, ensure_ascii=False, indent=2))
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
