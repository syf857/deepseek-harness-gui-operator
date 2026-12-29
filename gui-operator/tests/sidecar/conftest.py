from __future__ import annotations

import hashlib
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sidecar.conductor.arbiter import Arbiter  # noqa: E402
from sidecar.config import Config  # noqa: E402
from sidecar.control.action_pipeline import ActionPipeline  # noqa: E402
from sidecar.control.episode import EpisodeManager  # noqa: E402
from sidecar.sensors.capture import CapturedFrame  # noqa: E402
from sidecar.store.blobs import BlobStore  # noqa: E402
from sidecar.store.ledger import Ledger  # noqa: E402


class FakeCapture:
    def __init__(self, harness: "Harness") -> None:
        self.harness = harness
        self.fail_after = 0
        self.calls = 0

    def capture(self) -> CapturedFrame:
        self.calls += 1
        if self.fail_after and self.calls > self.fail_after:
            from sidecar.errors import GuiError, SENSOR_UNAVAILABLE

            raise GuiError(SENSOR_UNAVAILABLE, "test capture failure")
        seq = self.harness.ledger.next_capture_seq()
        start = time.monotonic()
        data = f"frame-{seq}".encode()
        blob_ref, raw_hash = self.harness.blobs.put(data)
        return CapturedFrame(
            raw_frame_id=f"f{seq:08d}",
            view_id=f"view_raw_{seq:08d}",
            capture_seq=seq,
            captured_mono=start,
            width=self.harness.config.width,
            height=self.harness.config.height,
            png=data,
            raw_hash=raw_hash,
            blob_ref=blob_ref,
            stable=None,
        )

    def health(self) -> bool:
        return True


class FakeActuator:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_on_execute = False
        self.on_execute = None

    def preflight(self, action: dict) -> None:
        return None

    def execute(self, action: dict, lease, guard=None) -> dict:
        if self.fail_on_execute:
            raise RuntimeError("test actuator failure after dispatch")
        if guard is not None and not guard():
            from sidecar.errors import GuiError, STALE_LEASE

            raise GuiError(STALE_LEASE, "guard rejected test input")
        self.calls.append({"action": action, "lease": lease})
        if self.on_execute is not None:
            self.on_execute(action)
        return {"input": action["type"], "test": True}


@dataclass
class Harness:
    config: Config
    ledger: Ledger
    blobs: BlobStore
    capture: FakeCapture
    arbiter: Arbiter
    episodes: EpisodeManager
    actuator: FakeActuator
    pipeline: ActionPipeline

    @classmethod
    def create(cls, tmp_path: Path, *, recover: bool = False, **overrides: Any) -> "Harness":
        config = Config(
            target_id=overrides.pop("target_id", "vm_linux_0/display_0"),
            display=":99",
            width=overrides.pop("width", 100),
            height=overrides.pop("height", 100),
            data_dir=tmp_path / "state",
            lease_ttl_s=overrides.pop("lease_ttl_s", 30.0),
            observation_ttl_s=overrides.pop("observation_ttl_s", 10.0),
            controller_heartbeat_ttl_s=overrides.pop("controller_heartbeat_ttl_s", 60.0),
            blob_max_bytes=overrides.pop("blob_max_bytes", 1024 * 1024),
            click_pre_ms=0,
            click_post_ms=0,
            perception_profile=overrides.pop("perception_profile", "p0_raw"),
            stable_frames=overrides.pop("stable_frames", 1),
            stable_timeout_ms=overrides.pop("stable_timeout_ms", 3000),
            stable_diff_threshold=overrides.pop("stable_diff_threshold", 0.01),
            require_stable_before_input=overrides.pop("require_stable_before_input", False),
            ocr_min_confidence=overrides.pop("ocr_min_confidence", 0.6),
            ocr_max_items=overrides.pop("ocr_max_items", 80),
            ocr_required_override=overrides.pop("ocr_required_override", None),
            audio_enabled=overrides.pop("audio_enabled", False),
            microphone_enabled=overrides.pop("microphone_enabled", False),
            audio_fixture=overrides.pop("audio_fixture", None),
            asr_fixture=overrides.pop("asr_fixture", None),
            audio_input=overrides.pop("audio_input", "auto"),
            audio_capture_seconds=overrides.pop("audio_capture_seconds", 1.5),
            audio_device=overrides.pop("audio_device", None),
            asr_engine=overrides.pop("asr_engine", "auto"),
            asr_model=overrides.pop("asr_model", "base.en"),
            asr_device=overrides.pop("asr_device", "cpu"),
            asr_compute_type=overrides.pop("asr_compute_type", "int8"),
            asr_low_confidence_threshold=overrides.pop("asr_low_confidence_threshold", 0.6),
            asr_beam_size=overrides.pop("asr_beam_size", 5),
            audio_clock_domain=overrides.pop("audio_clock_domain", "audio_device_0_monotonic"),
            audio_retention_s=overrides.pop("audio_retention_s", 3600),
            video_enabled=overrides.pop("video_enabled", False),
            video_max_frames=overrides.pop("video_max_frames", 6),
            video_interval_ms=overrides.pop("video_interval_ms", 250),
            video_clock_domain=overrides.pop("video_clock_domain", "screen_capture_monotonic"),
            audio_paused=overrides.pop("audio_paused", False),
            framehub_duplicate=overrides.pop("framehub_duplicate", False),
        )
        ledger = Ledger(config.db_path)
        blobs = BlobStore(config.blob_dir, config.blob_max_bytes)
        arbiter = Arbiter(ledger, config.lease_ttl_s)
        actuator = FakeActuator()
        harness = cls(config, ledger, blobs, None, arbiter, None, actuator, None)
        capture = FakeCapture(harness)
        harness.capture = capture
        harness.episodes = EpisodeManager(config, ledger, blobs, capture, arbiter)
        harness.pipeline = ActionPipeline(config, ledger, arbiter, actuator, harness.episodes)
        if recover:
            harness.episodes.recover()
        return harness

    def open(self, session_id: str = "session-a") -> dict[str, Any]:
        return self.episodes.open(
            session_id=session_id,
            target_id=self.config.target_id,
            run_profile_draft={"test": True},
            config_version="gui.config/v0",
        )

    def observe(self, episode_id: str) -> dict[str, Any]:
        return self.episodes.observe(episode_id=episode_id)

    def receive(self, episode: dict, observation: dict, client_id: str, action: dict) -> dict:
        return self.pipeline.receive(
            episode_id=episode["episode_id"],
            observation_id=observation["observation_id"],
            client_action_id=client_id,
            action=action,
        )

    def close(self) -> None:
        self.ledger.close()


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    h = Harness.create(tmp_path)
    try:
        yield h
    finally:
        h.close()
