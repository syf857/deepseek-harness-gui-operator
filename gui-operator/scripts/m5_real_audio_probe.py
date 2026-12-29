#!/usr/bin/env python3
"""M5 real audio/ASR hardware probe.

Runs the real sidecar audio path with the local faster-whisper engine:

1. real speech WAV (JFK public-domain sample) through the fixture capture path,
2. live PipeWire system-audio monitor capture while playing the sample,
3. live physical microphone capture while playing the sample through the
   default speakers (optional; temporarily changes and restores sink/source
   volume, gated by --allow-speaker-output).

The report contains transcripts and provenance, never raw audio bytes. Raw
audio stays in a temporary sidecar blob store and is deleted with the probe.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.sidecar.conftest import Harness  # type: ignore

JFK = ROOT / "eval" / "audio" / "jfk.wav"
REFERENCE = (
    "And so my fellow Americans, ask not what your country can do for you, "
    "ask what you can do for your country."
)
OUT = ROOT / "reports" / "M5" / "real-audio-asr.json"
SINK = "@DEFAULT_AUDIO_SINK@"
SOURCE = "@DEFAULT_AUDIO_SOURCE@"


def normalize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def wer(reference: str, hypothesis: str) -> float:
    ref = normalize(reference)
    hyp = normalize(hypothesis)
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, start=1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, start=1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if r == h else 1))
        prev = cur
    return round(prev[-1] / max(1, len(ref)), 4)


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["wpctl", *args], capture_output=True, text=True, check=False)


def volume_state() -> dict:
    sink = run("get-volume", SINK).stdout.strip()
    source = run("get-volume", SOURCE).stdout.strip()
    def parse(text: str) -> dict:
        match = re.search(r"Volume:\s*([0-9.]+)", text)
        return {"raw": text, "volume": float(match.group(1)) if match else None, "muted": "MUTED" in text}
    return {"sink": parse(sink), "source": parse(source)}


def restore_audio_state(before: dict) -> list[dict]:
    operations = []
    source_volume = before["source"]["volume"]
    if source_volume is not None:
        result = run("set-volume", SOURCE, f"{source_volume:.2f}")
        operations.append({"op": "set source volume", "returncode": result.returncode})
    sink_volume = before["sink"]["volume"]
    if sink_volume is not None:
        result = run("set-volume", SINK, f"{sink_volume:.2f}")
        operations.append({"op": "set sink volume", "returncode": result.returncode})
    result = run("set-mute", SINK, "1" if before["sink"]["muted"] else "0")
    operations.append({"op": "set sink mute", "returncode": result.returncode})
    return operations


def default_sink_node() -> str:
    proc = run("inspect", SINK)
    for line in (proc.stdout or "").splitlines():
        match = re.search(r'node\.name\s*=\s*"([^"]+)"', line)
        if match:
            return match.group(1)
    raise RuntimeError("default audio sink node name was not found")


def capture_case(
    *,
    name: str,
    audio_input: str,
    audio_enabled: bool,
    microphone_enabled: bool,
    audio_capture_seconds: float,
    play: bool,
    allow_speaker_output: bool,
) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"m5-real-{name}-"))
    harness = Harness.create(
        tmp,
        audio_enabled=audio_enabled,
        microphone_enabled=microphone_enabled,
        audio_fixture=str(JFK) if audio_input == "fixture" else None,
        asr_fixture=None,
        audio_input=audio_input,
        audio_capture_seconds=audio_capture_seconds,
        asr_engine="faster-whisper",
        asr_model="base.en",
        perception_profile="p0_raw",
        stable_frames=1,
    )
    episode = harness.open()
    player = None
    before = None
    restored = None
    evidence = None
    try:
        if play:
            target = default_sink_node()
            if audio_input == "microphone" and allow_speaker_output:
                before = volume_state()
                run("set-volume", SINK, "0.35")
                run("set-mute", SINK, "0")
                run("set-volume", SOURCE, "0.3")
            player = subprocess.Popen(
                ["timeout", "18s", "pw-play", "--target", target, str(JFK)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.35)
        pair = harness.episodes.multimodal.capture_audio(
            episode_id=episode["episode_id"], observation_id=None,
        )
        audio = pair["audio"]
        asr = pair["asr"]
        hypothesis = " ".join(str(segment.get("text", "")) for segment in asr.get("segments", [])).strip()
        evidence = {
            "name": name,
            "audio_input": audio_input,
            "capture_source": audio.get("capture_source"),
            "audio_engine": asr.get("engine"),
            "asr_model": asr.get("model"),
            "asr_version": asr.get("version"),
            "language": asr.get("language"),
            "language_probability": asr.get("language_probability"),
            "confidence_method": asr.get("confidence_method"),
            "capture_window": audio.get("capture_window"),
            "duration_s": round(
                float(audio["capture_window"]["monotonic_end"]) - float(audio["capture_window"]["monotonic_start"]), 3,
            ),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
            "raw_audio_model_exposed": audio.get("raw_audio_model_exposed"),
            "audio_id": audio.get("audio_id"),
            "hypothesis": hypothesis,
            "reference": REFERENCE if audio_input == "fixture" else None,
            "wer": wer(REFERENCE, hypothesis) if audio_input == "fixture" else None,
            "segments": asr.get("segments", []),
            "injection_flag": asr.get("injection_flag"),
            "low_confidence_threshold": asr.get("low_confidence_threshold"),
            "speaker_output_allowed": bool(allow_speaker_output and audio_input == "microphone"),
            "audio_state_before": before,
            "restored": None,
        }
    finally:
        if player is not None:
            try:
                player.terminate()
            except Exception:
                pass
        if before is not None:
            restored = restore_audio_state(before)
        if evidence is not None:
            evidence["restored"] = restored
        harness.close()
        shutil.rmtree(tmp, ignore_errors=True)
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--allow-speaker-output", action="store_true",
        help="Allow the microphone probe to temporarily play the sample through the default speakers and restore volume/mute.",
    )
    parser.add_argument("--skip-mic", action="store_true")
    args = parser.parse_args()
    if not JFK.exists():
        raise SystemExit(f"missing real speech sample: {JFK}")
    result = {
        "schema_version": "gui.m5-real-audio-asr/v0",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sample": {"path": str(JFK.relative_to(ROOT)), "reference": REFERENCE, "license": "public-domain JFK speech sample from whisper.cpp"},
        "asr": {"engine": "faster-whisper", "model": "base.en", "device": "cpu", "compute_type": "int8"},
        "raw_audio_in_report": False,
        "raw_audio_model_exposed": False,
        "native_audio_content": False,
        "cases": {},
        "notes": [],
    }
    try:
        result["cases"]["file_speech"] = capture_case(
            name="file-speech", audio_input="fixture", audio_enabled=True, microphone_enabled=False,
            audio_capture_seconds=1.5, play=False, allow_speaker_output=False,
        )
        result["cases"]["system_audio"] = capture_case(
            name="system-audio", audio_input="system", audio_enabled=True, microphone_enabled=False,
            audio_capture_seconds=3.0, play=True, allow_speaker_output=False,
        )
        if args.skip_mic:
            result["notes"].append("microphone case skipped by --skip-mic")
        else:
            if not args.allow_speaker_output:
                result["notes"].append("microphone case skipped: pass --allow-speaker-output to run the physical speaker-to-microphone check")
            else:
                result["cases"]["microphone"] = capture_case(
                    name="microphone", audio_input="microphone", audio_enabled=False, microphone_enabled=True,
                    audio_capture_seconds=8.0, play=True, allow_speaker_output=True,
                )
        file_case = result["cases"]["file_speech"]
        result["summary"] = {
            "file_speech_wer": file_case.get("wer"),
            "file_speech_hypothesis": file_case.get("hypothesis"),
            "system_audio_hypothesis": result["cases"]["system_audio"].get("hypothesis"),
            "microphone_hypothesis": (result["cases"].get("microphone") or {}).get("hypothesis"),
            "microphone_audio_state_restored": (
                result["cases"].get("microphone") or {}
            ).get("restored"),
        }
    finally:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
