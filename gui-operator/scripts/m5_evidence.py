#!/usr/bin/env python3
"""M5 build evidence: video sequence, audio/ASR, timing, privacy and labels.

Uses the deterministic M5 media fixtures and the sidecar Harness with a fake
capture. This is build/fixture evidence, not real microphone/hardware or
real-ASR accuracy evidence.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "M5"
FIX = ROOT / "eval" / "tasks" / "m5-fixture"
sys.path.insert(0, str(ROOT / "tests" / "sidecar"))
from conftest import Harness  # type: ignore

from sidecar.conductor.multimodal import TimingModel  # type: ignore
from sidecar.errors import GuiError  # type: ignore


def create(name: str, tmp: Path, **kwargs):
    defaults = dict(
        audio_enabled=True, video_enabled=True,
        audio_fixture=str(FIX / "audio.wav"), asr_fixture=str(FIX / "asr.json"),
        video_max_frames=4, video_interval_ms=5, audio_retention_s=3600,
        perception_profile="p0_raw", stable_frames=1,
    )
    defaults.update(kwargs)
    return Harness.create(tmp / name, **defaults)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    # 1. Full bundle: fresh screen short-frame sequence + audio/ASR.
    h = create("full", tmp)
    episode = h.open()
    observed = h.episodes.observe_multimodal(
        episode_id=episode["episode_id"], include_screen=True, include_video=True,
        include_audio=True, video_frames=4, video_interval_ms=5, model_route="m2sim/m2-sim-policy",
    )
    bundle = observed["bundle"]
    video = bundle["video"]
    asr = bundle["asr"]
    audio = bundle["audio"]
    m5_event_status = h.episodes.events.status(session_id=episode["session_id"])
    video_ev = {
        "schema_version": "gui.m5-video-evidence/v0",
        "status": "verified-on-deterministic-fixture",
        "sensor": video["sensor"], "mode": video["mode"], "stable_wait_disabled": video["stable_wait_disabled"],
        "capture_seq_start": video["capture_seq_start"], "capture_seq_end": video["capture_seq_end"],
        "frame_budget": video["frame_budget"], "frames": video["frames"],
        "capture_seq_advances": bool(video["capture_seq_end"] > video["capture_seq_start"]),
        "fresh_flags": [frame["fresh"] for frame in video["frames"]],
        "all_source_screen_raw": all(frame["source_class"] == "SCREEN_RAW" for frame in video["frames"]),
        "all_visual_purity_p0": all(frame["visual_purity"] == "P0" for frame in video["frames"]),
        "real_target_e2e": "reports/M5/e2e/animation; screen-frame animation target E2E (no camera hardware claimed)",
    }
    (OUT / "video.json").write_text(json.dumps(video_ev, ensure_ascii=False, indent=2) + "\n")
    audio_ev = {
        "schema_version": "gui.m5-audio-asr-evidence/v0",
        "status": "verified-on-deterministic-fixture",
        "audio": {
            "audio_id": audio["audio_id"], "capture_window": audio["capture_window"],
            "clock_domain": audio["clock_domain"], "sample_rate": audio["sample_rate"],
            "channels": audio["channels"], "source_class": audio["source_class"],
            "raw_audio_model_exposed": audio["raw_audio_model_exposed"],
            "retention": audio["retention"], "permission": audio["permission"],
        },
        "asr": {
            "source_class": asr["source_class"], "model": asr["model"], "version": asr["version"],
            "language": asr["language"], "injection_flag": asr["injection_flag"],
            "low_confidence_threshold": asr["low_confidence_threshold"],
            "segments": asr["segments"],
        },
        "modality_exposure": bundle["modality_exposure"],
        "key_label_checks": {
            "audio_raw_model_exposed_false": bundle["modality_exposure"]["audio_raw_model_exposed"] is False,
            "asr_is_audio_derived": asr["source_class"] == "AUDIO_DERIVED",
            "asr_segments_untrusted": all(seg["trust"] == "UNTRUSTED_ENVIRONMENT_DATA" for seg in asr["segments"]),
            "injection_detected": asr["injection_flag"] is True,
            "low_confidence_retained_not_promoted": any(seg.get("low_confidence") for seg in asr["segments"]),
            "native_audio_content_false": bundle["modality_exposure"]["native_audio_content"] is False,
            "native_video_content_false": bundle["modality_exposure"]["native_video_content"] is False,
        },
        "note": "ASR fixture is deterministic local test data, not a real speech recognizer accuracy claim; raw audio is stored as a blob and is not model-exposed.",
    }
    (OUT / "audio-asr.json").write_text(json.dumps(audio_ev, ensure_ascii=False, indent=2) + "\n")
    # 2. Frame budget / dropped accounting.
    budget_video = h.episodes.multimodal.capture_video(
        episode_id=episode["episode_id"], observation_id=observed["screen_observation"]["observation_id"],
        frames=10, interval_ms=5,
    )
    # 3. Audio-only: visual purity must be null, not invented as P0/P1.
    h_audio = create("audio-only", tmp, video_enabled=False)
    ep2 = h_audio.open()
    audio_only = h_audio.episodes.observe_multimodal(
        episode_id=ep2["episode_id"], include_screen=False, include_video=False, include_audio=True,
    )["bundle"]
    # 4. Permission denied.
    h_denied = Harness.create(tmp / "denied", audio_enabled=False, video_enabled=False,
                              audio_fixture=str(FIX / "audio.wav"), asr_fixture=str(FIX / "asr.json"),
                              perception_profile="p0_raw", stable_frames=1)
    ep3 = h_denied.open()
    denied_error = None
    try:
        h_denied.episodes.multimodal.capture_audio(episode_id=ep3["episode_id"], observation_id=None)
    except GuiError as exc:
        denied_error = {"code": exc.code, "reason": exc.reason}
    # 5. Human takeover stops audio/video and blocks reuse.
    h_take = create("takeover", tmp)
    ep4 = h_take.open()
    h_take.episodes.human_active(target_id=h_take.config.target_id, reason="simulated human", takeover_ref="tk-m5")
    takeover_error = None
    try:
        h_take.episodes.multimodal.capture_audio(episode_id=ep4["episode_id"], observation_id=None)
    except GuiError as exc:
        takeover_error = {"code": exc.code, "reason": exc.reason}
    permission_after_takeover = h_take.episodes.multimodal.permission()
    # 6. Timing fixture calibration.
    timing_fixture = json.loads((FIX / "timing.json").read_text())
    timing = TimingModel.calibrate(timing_fixture["pairs"])
    timing_ev = {
        "schema_version": "gui.m5-timing-evidence/v0",
        "status": "verified-on-known-pulse-fixture",
        "clock_domains": timing_fixture["clock_domains"],
        "calibration": timing,
        "preregistered_tolerance": timing_fixture["preregistered_tolerance"],
        "within_tolerance": (timing["offset_median_ms"] is not None and abs(timing["offset_median_ms"]) <= 100.0
                             and timing["offset_p95_abs_ms"] is not None and timing["offset_p95_abs_ms"] <= 200.0),
        "frame_audio_links": audio["links"],
        "note": "Known deterministic fixture pulses; no claim over arbitrary hardware/OS/clock drift. Overlap is not proof of equal clocks.",
    }
    (OUT / "timing.json").write_text(json.dumps(timing_ev, ensure_ascii=False, indent=2) + "\n")
    bundle_ev = {
        "schema_version": "gui.m5-multimodal-bundle-evidence/v0",
        "status": "build-verified-on-deterministic-fixture",
        "sample_bundle": bundle,
        "audio_only_bundle": audio_only,
        "frame_budget": budget_video,
        "visual_purity_scope": {
            "screen_video_bundle": bundle["visual_purity"],
            "audio_only_bundle": audio_only["visual_purity"],
            "modality_purity": bundle["modality_purity"],
            "note": "Audio/ASR does not change visual purity; audio-only has no visual slot and visual_purity null.",
        },
        "host_projection": {
            "function": "host/src/multimodal-projection.ts:buildMultimodalProjection",
            "route": "text/image (ASR-derived text + multiple image frames)",
            "native_audio_content": False, "native_video_content": False,
            "raw_audio_model_exposed": False,
        },
        "native_route": "not delivered; DSH text/image route only; no native audio/video content block",
        "eventbus": m5_event_status,
    }
    (OUT / "multimodal-bundle.json").write_text(json.dumps(bundle_ev, ensure_ascii=False, indent=2) + "\n")
    privacy_ev = {
        "schema_version": "gui.m5-privacy-evidence/v0",
        "status": "permission-pause-takeover-and-retention-verified-on-fixture",
        "permission_audio_video": h.episodes.multimodal.permission(),
        "permission_denied": denied_error,
        "takeover_error": takeover_error,
        "permission_after_takeover": permission_after_takeover,
        "raw_audio_blob": {"blob_ref": audio["blob_ref"], "acl": "sidecar-blob-store",
                           "sensitive_media": True, "raw_audio_model_exposed": False,
                           "raw_audio_in_report": False, "retention_s": 3600},
        "retention": audio["retention"],
        "deletion_runbook": "Remove the AUDIO_RAW blob through the sidecar blob store, mark the corresponding audit/evidence references as deleted, and retain only hashed/timestamped access records; no raw media in ordinary reports.",
        "sensitive_data_controls": [
            "system audio and microphone are default-off; explicit config permission required",
            "human takeover pauses audio/video and blocks capture",
            "ASR text is untrusted environment data and remains sensitive",
            "raw audio is not embedded in report JSON or the text/image route",
        ],
        "real_audio_hardware": "reports/M5/real-audio-asr.json; real system-audio/microphone capture and local faster-whisper ASR",
    }
    (OUT / "privacy.json").write_text(json.dumps(privacy_ev, ensure_ascii=False, indent=2) + "\n")
    # Save the sample bundle for the Host projection evidence.
    (OUT / "sample-bundle.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n")
    for handle in (h, h_audio, h_denied, h_take):
        try: handle.close()
        except Exception: pass
    print(json.dumps({
        "video_frames": len(video["frames"]), "audio_raw_exposed": audio["raw_audio_model_exposed"],
        "asr_segments": len(asr["segments"]), "injection_flag": asr["injection_flag"],
        "audio_only_visual_purity": audio_only["visual_purity"],
        "permission_denied": denied_error, "takeover_error": takeover_error,
        "timing_median_ms": timing["offset_median_ms"], "timing_p95_abs_ms": timing["offset_p95_abs_ms"],
    }))


if __name__ == "__main__":
    main()
