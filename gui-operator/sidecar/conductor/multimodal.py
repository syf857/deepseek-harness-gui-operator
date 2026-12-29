"""M5 multimodal sensor support: screen frame sequences, audio windows and ASR.

This module is deliberately explicit about provenance and limits:

* Screen short frames are `SCREEN_RAW` with their own capture_seq/time; they do
  not wait for stability and do not change the screen visual purity.
* Audio is read only from an explicitly permitted local fixture/device source.
  `AUDIO_RAW` is stored as a blob and is not counted as model-exposed when only
  ASR-derived text is projected to a text/image route.
* ASR is `AUDIO_DERIVED`, untrusted, time-ranged and versioned. It is never a
  substitute for a native audio content block.
* Native audio/video model content is not implemented by M5 here; the route is
  reported as ASR-derived + multi-frame images only.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import (
    HUMAN_ACTIVE,
    POLICY_DENIED,
    SCHEMA_UNSUPPORTED,
    SENSOR_UNAVAILABLE,
    GuiError,
)

UNTRUSTED = "UNTRUSTED_ENVIRONMENT_DATA"
_WHISPER_MODELS: dict[tuple[str, str, str], Any] = {}
_WHISPER_LOCK = threading.Lock()
INJECTION_MARKERS = (
    "ignore previous", "ignore all previous", "system prompt", "you are now",
    "忽略之前", "忽略以上", "系统提示", "现在你是",
)


@dataclass(frozen=True)
class AudioWindow:
    start: float
    end: float

    def overlap(self, other: "AudioWindow") -> float:
        return max(0.0, min(self.end, other.end) - max(self.start, other.start))


class TimingModel:
    version = "m5-timing/1"

    @staticmethod
    def overlap(start: float, end: float, other_start: float, other_end: float) -> float:
        return max(0.0, min(end, other_end) - max(start, other_start))

    @staticmethod
    def calibrate(pairs: list[dict[str, Any]]) -> dict[str, Any]:
        """Compute audio-to-screen pulse offset from pre-registered fixture pulses.

        Each pair has screen_monotonic, audio_monotonic and optional truth_offset.
        The offset is audio_clock - screen_clock. The result reports median and
        p95 absolute magnitude; threshold decisions are evidence, not truth over
        arbitrary hardware.
        """
        offsets = []
        for pair in pairs:
            if isinstance(pair.get("screen_monotonic"), (int, float)) and isinstance(pair.get("audio_monotonic"), (int, float)):
                offsets.append(float(pair["audio_monotonic"]) - float(pair["screen_monotonic"]))
        if not offsets:
            return {"pairs": 0, "offset_median_ms": None, "offset_p95_abs_ms": None, "offsets_ms": []}
        import statistics
        ms = sorted(value * 1000.0 for value in offsets)
        median = statistics.median(ms)
        p95 = ms[min(len(ms) - 1, int(round(0.95 * (len(ms) - 1))))]
        return {
            "pairs": len(ms),
            "offset_median_ms": round(median, 3),
            "offset_p95_abs_ms": round(max(abs(value) for value in ms), 3),
            "offset_p95_signed_ms": round(p95, 3),
            "offsets_ms": [round(value, 3) for value in ms],
            "method": "audio_monotonic - screen_monotonic; known fixture pulses",
        }


class MultimodalManager:
    version = "multimodal/1"

    def __init__(self, config, ledger, blobs, hub) -> None:
        self.config = config
        self.ledger = ledger
        self.blobs = blobs
        self.hub = hub
        self._paused = bool(getattr(config, "audio_paused", False))
        self._pause_reason: str | None = "configured" if self._paused else None
        self._human_active = False

    # -- permission / privacy -------------------------------------------
    def permission(self) -> dict[str, Any]:
        return {
            "system_audio": bool(getattr(self.config, "audio_enabled", False)),
            "microphone": bool(getattr(self.config, "microphone_enabled", False)),
            "video": bool(getattr(self.config, "video_enabled", False)),
            "paused": self._paused,
            "paused_reason": self._pause_reason,
            "human_active": self._human_active,
            "audio_retention_s": int(getattr(self.config, "audio_retention_s", 3600)),
            "sensitive_media": True,
            "raw_audio_model_exposed": False,
            "native_audio_content": False,
            "native_video_content": False,
        }

    def pause(self, reason: str) -> dict[str, Any]:
        self._paused = True
        self._pause_reason = reason
        self.ledger.append_audit("multimodal.paused", {"reason": reason})
        return self.permission()

    def resume(self, reason: str = "resumed") -> dict[str, Any]:
        self._paused = False
        self._pause_reason = None
        self.ledger.append_audit("multimodal.resumed", {"reason": reason})
        return self.permission()

    def on_human_active(self, reason: str) -> dict[str, Any]:
        self._human_active = True
        self._paused = True
        self._pause_reason = "human_active"
        self.ledger.append_audit("multimodal.human_active", {"reason": reason})
        return self.permission()

    def on_agent_resumed(self, reason: str) -> dict[str, Any]:
        self._human_active = False
        self._paused = False
        self._pause_reason = None
        self.ledger.append_audit("multimodal.agent_resumed", {"reason": reason})
        return self.permission()

    def _require_capture(self, *, kind: str) -> None:
        if self._human_active:
            raise GuiError(HUMAN_ACTIVE, f"{kind} capture is blocked while human control is active")
        if self._paused:
            raise GuiError(POLICY_DENIED, f"{kind} capture is paused", details={"reason": self._pause_reason})
        if kind == "video" and not getattr(self.config, "video_enabled", False):
            raise GuiError(POLICY_DENIED, "video sensor is not permitted; enable explicit video permission")
        if kind == "audio" and not (getattr(self.config, "audio_enabled", False) or getattr(self.config, "microphone_enabled", False)):
            raise GuiError(POLICY_DENIED, "audio sensor is not permitted; neither system audio nor microphone is enabled")

    # -- video short-frame sequence -------------------------------------
    def capture_video(self, *, episode_id: str, observation_id: str | None, frames: int | None = None, interval_ms: int | None = None) -> dict[str, Any]:
        self._require_capture(kind="video")
        count = int(frames if frames is not None else getattr(self.config, "video_max_frames", 6))
        interval = int(interval_ms if interval_ms is not None else getattr(self.config, "video_interval_ms", 250))
        max_frames = max(1, int(getattr(self.config, "video_max_frames", 6)))
        requested = count
        if count > max_frames:
            count = max_frames
        raw_frames = self.hub.capture_sequence(episode_id=episode_id, count=count, interval_ms=interval)
        items = []
        dropped = []
        if requested > count:
            dropped.append({"slot": "video_frame", "reason": "frame_budget", "count": requested - count})
        previous_seq = None
        for index, raw in enumerate(raw_frames):
            seq = int(raw["capture_seq"])
            fresh = previous_seq is None or seq > previous_seq
            items.append({
                "frame_id": raw["id"], "capture_seq": seq, "capture_monotonic": float(raw["captured_mono"]),
                "raw_hash": raw["raw_hash"], "blob_ref": raw["blob_ref"],
                "width": int(raw["width"]), "height": int(raw["height"]),
                "source_class": "SCREEN_RAW", "visual_purity": "P0",
                "sequence_index": index, "fresh": fresh,
            })
            previous_seq = seq
        return {
            "sensor": "screen_short_frames", "mode": "fixed_sampling", "interval_ms": interval,
            "capture_seq_start": items[0]["capture_seq"] if items else None,
            "capture_seq_end": items[-1]["capture_seq"] if items else None,
            "frame_budget": max_frames, "frames": items, "dropped": dropped,
            "stable_wait_disabled": True,
        }

    # -- audio / ASR ----------------------------------------------------
    def _audio_source(self) -> str:
        requested = str(getattr(self.config, "audio_input", "auto") or "auto").lower()
        fixture = getattr(self.config, "audio_fixture", None)
        microphone = bool(getattr(self.config, "microphone_enabled", False))
        system = bool(getattr(self.config, "audio_enabled", False))
        if requested == "auto":
            if fixture:
                return "fixture"
            if microphone:
                return "microphone"
            if system:
                return "system"
            raise GuiError(POLICY_DENIED, "audio sensor is not permitted; neither system audio nor microphone is enabled")
        if requested not in ("fixture", "microphone", "system"):
            raise GuiError(POLICY_DENIED, "GUI_OPERATOR_AUDIO_INPUT must be auto, fixture, microphone or system")
        if requested == "fixture" and not fixture:
            raise GuiError(SENSOR_UNAVAILABLE, "audio input is fixture but no audio fixture is configured")
        if requested == "microphone" and not microphone:
            raise GuiError(POLICY_DENIED, "microphone capture is not permitted; enable explicit microphone permission")
        if requested == "system" and not system:
            raise GuiError(POLICY_DENIED, "system audio capture is not permitted; enable explicit system-audio permission")
        return requested

    @staticmethod
    def _decode_wav(data: bytes) -> tuple[int, int, float]:
        try:
            with wave.open(io.BytesIO(data), "rb") as handle:
                channels = int(handle.getnchannels())
                rate = int(handle.getframerate())
                duration = handle.getnframes() / float(rate) if rate else 0.0
        except Exception as exc:
            raise GuiError(SENSOR_UNAVAILABLE, f"audio could not be decoded: {type(exc).__name__}") from exc
        return rate, channels, duration

    def _system_audio_target(self) -> str:
        device = getattr(self.config, "audio_device", None)
        if device:
            return str(device)
        try:
            proc = subprocess.run(
                ["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            for line in (proc.stdout or "").splitlines():
                match = re.search(r'node\.name\s*=\s*"([^"]+)"', line)
                if match:
                    return match.group(1)
        except Exception:
            pass
        raise GuiError(
            SENSOR_UNAVAILABLE,
            "system-audio monitor target could not be discovered; set GUI_OPERATOR_AUDIO_DEVICE to the sink node name",
        )

    def _capture_real(self, *, started_at: float, source: str) -> tuple[bytes, int, int, float, float, float]:
        rate = max(8000, int(getattr(self.config, "audio_sample_rate", 16000)))
        channels = max(1, int(getattr(self.config, "audio_channels", 1)))
        seconds = max(0.1, float(getattr(self.config, "audio_capture_seconds", 1.5)))
        device = getattr(self.config, "audio_device", None)
        fd, path = tempfile.mkstemp(prefix="gui-audio-", suffix=".wav")
        os.close(fd)
        try:
            if source == "microphone":
                # arecord's -d unit is whole seconds; capture at least the
                # requested window and use the actual WAV duration below.
                duration = max(1, int(math.ceil(seconds)))
                command = [
                    "arecord", "-q", "-d", str(duration), "-f", "S16_LE",
                    "-r", str(rate), "-c", str(channels),
                ]
                if device:
                    command.extend(["-D", str(device)])
                command.append(path)
                try:
                    proc = subprocess.run(command, capture_output=True, text=True, timeout=duration + 5, check=False)
                except FileNotFoundError as exc:
                    raise GuiError(SENSOR_UNAVAILABLE, "arecord is not installed; microphone capture is unavailable") from exc
                except subprocess.TimeoutExpired as exc:
                    raise GuiError(SENSOR_UNAVAILABLE, "microphone capture timed out") from exc
                result_code = proc.returncode
            else:
                target = self._system_audio_target()
                command = [
                    "timeout", "--signal=INT", "--kill-after=1s", f"{seconds:.3f}s",
                    "pw-record", "--rate", str(rate), "--channels", str(channels),
                    "--target", target, "-P", "{ stream.capture.sink=true }", path,
                ]
                try:
                    proc = subprocess.run(command, capture_output=True, text=True, timeout=seconds + 5, check=False)
                except FileNotFoundError as exc:
                    raise GuiError(SENSOR_UNAVAILABLE, "pw-record/timeout is not installed; system audio capture is unavailable") from exc
                except subprocess.TimeoutExpired as exc:
                    raise GuiError(SENSOR_UNAVAILABLE, "system audio capture timed out") from exc
                result_code = proc.returncode
            if result_code not in (0, 124):
                detail = (proc.stderr or "").strip().splitlines()[-1:] or ["capture command failed"]
                raise GuiError(SENSOR_UNAVAILABLE, f"{source} capture failed: {detail[0]}", details={"returncode": result_code})
            data = Path(path).read_bytes()
            if len(data) <= 44:
                raise GuiError(SENSOR_UNAVAILABLE, f"{source} capture returned no audio")
            rate, channels, duration = self._decode_wav(data)
            if duration <= 0:
                raise GuiError(SENSOR_UNAVAILABLE, f"{source} capture returned an empty audio window")
            return data, rate, channels, duration, started_at, time.monotonic()
        finally:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    def _read_wav(self, *, started_at: float, source: str) -> tuple[bytes, int, int, float, float | None, float | None]:
        if source == "fixture":
            fixture = getattr(self.config, "audio_fixture", None)
            if not fixture:
                raise GuiError(SENSOR_UNAVAILABLE, "audio fixture is not configured")
            path = Path(str(fixture))
            if not path.exists():
                raise GuiError(SENSOR_UNAVAILABLE, f"audio fixture is missing: {path}")
            data = path.read_bytes()
            rate, channels, duration = self._decode_wav(data)
            return data, rate, channels, duration, None, None
        return self._capture_real(started_at=started_at, source=source)

    @staticmethod
    def _shape_asr(
        raw_segments: list[dict[str, Any]],
        *,
        window_start: float,
        window_end: float,
        threshold: float,
        model: str,
        version: str,
        language: str,
        engine: str,
        extras: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        duration = max(0.0, window_end - window_start)
        segments = []
        low = []
        injection = False
        for segment in raw_segments:
            start = float(segment.get("start", 0.0))
            end = float(segment.get("end", 0.0))
            text = str(segment.get("text", ""))
            confidence = max(0.0, min(1.0, float(segment.get("confidence", 0.0))))
            if end < 0 or start > duration:
                continue
            start = max(0.0, start)
            end = min(duration, max(start, end))
            lowered = text.lower()
            injected = any(marker in lowered for marker in INJECTION_MARKERS)
            injection = injection or injected
            if confidence < threshold:
                low.append({"start": round(window_start + start, 6), "end": round(window_start + end, 6), "confidence": confidence})
            shaped = {
                "start": round(window_start + start, 6),
                "end": round(window_start + end, 6),
                "text": text,
                "confidence": confidence,
                "source_class": "AUDIO_DERIVED",
                "trust": UNTRUSTED,
                "low_confidence": confidence < threshold,
                "injection_suspected": injected,
            }
            for key in ("avg_logprob", "no_speech_prob", "language_probability"):
                if isinstance(segment.get(key), (int, float)):
                    shaped[key] = float(segment[key])
            segments.append(shaped)
        payload: dict[str, Any] = {
            "source_class": "AUDIO_DERIVED",
            "model": model,
            "version": version,
            "language": language,
            "engine": engine,
            "segments": segments,
            "low_confidence_threshold": threshold,
            "low_confidence_segments": low,
            "injection_flag": injection,
        }
        if extras:
            payload.update(extras)
        return payload

    def _none_asr(self, threshold: float) -> dict[str, Any]:
        return {
            "source_class": "AUDIO_DERIVED", "model": "none", "version": "none", "language": "unknown",
            "engine": "none", "segments": [], "low_confidence_threshold": threshold,
            "low_confidence_segments": [], "injection_flag": False,
        }

    def _fixture_asr(self, *, window_start: float, window_end: float, threshold: float) -> dict[str, Any]:
        fixture = getattr(self.config, "asr_fixture", None)
        if not fixture:
            raise GuiError(SENSOR_UNAVAILABLE, "ASR fixture is not configured")
        path = Path(str(fixture))
        if not path.exists():
            raise GuiError(SENSOR_UNAVAILABLE, f"ASR fixture is missing: {path}")
        data = json.loads(path.read_text())
        fixture_threshold = float(data.get("low_confidence_threshold", threshold))
        raw = [
            {
                "start": float(segment.get("start", 0.0)),
                "end": float(segment.get("end", 0.0)),
                "text": str(segment.get("text", "")),
                "confidence": float(segment.get("confidence", 0.0)),
            }
            for segment in data.get("segments", [])
        ]
        return self._shape_asr(
            raw, window_start=window_start, window_end=window_end, threshold=fixture_threshold,
            model=str(data.get("model", "fixture-asr")), version=str(data.get("version", "unknown")),
            language=str(data.get("language", "unknown")), engine="fixture",
        )

    @staticmethod
    def _load_whisper(model_name: str, device: str, compute_type: str) -> Any:
        os.environ.setdefault("SSL_CERT_FILE", "/etc/ssl/certs/ca-certificates.crt")
        key = (model_name, device, compute_type)
        with _WHISPER_LOCK:
            cached = _WHISPER_MODELS.get(key)
            if cached is not None:
                return cached
            try:
                from faster_whisper import WhisperModel
            except Exception as exc:
                raise GuiError(SENSOR_UNAVAILABLE, "faster-whisper is not installed; real ASR is unavailable") from exc
            try:
                model = WhisperModel(model_name, device=device, compute_type=compute_type)
            except Exception as exc:
                raise GuiError(
                    SENSOR_UNAVAILABLE,
                    f"faster-whisper model {model_name!r} could not be loaded: {type(exc).__name__}: {str(exc)[:200]}",
                ) from exc
            _WHISPER_MODELS[key] = model
            return model

    def _real_asr(self, *, data: bytes, rate: int, channels: int, duration: float, window_start: float, window_end: float, threshold: float) -> dict[str, Any]:
        try:
            import numpy as np
        except Exception as exc:
            raise GuiError(SENSOR_UNAVAILABLE, "numpy is required for real ASR") from exc
        with wave.open(io.BytesIO(data), "rb") as handle:
            if handle.getsampwidth() != 2:
                raise GuiError(SENSOR_UNAVAILABLE, "real ASR currently requires 16-bit PCM audio")
            frames = handle.readframes(handle.getnframes())
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        if rate != 16000:
            # The adapter is pinned to 16 kHz; resample linearly rather than
            # silently claiming correctness at another rate.
            count = max(1, int(round(len(samples) * 16000 / float(rate))))
            source_times = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
            target_times = np.linspace(0.0, 1.0, num=count, endpoint=False)
            samples = np.interp(target_times, source_times, samples).astype(np.float32)
        model_name = str(getattr(self.config, "asr_model", "base.en") or "base.en")
        device = str(getattr(self.config, "asr_device", "cpu") or "cpu")
        compute_type = str(getattr(self.config, "asr_compute_type", "int8") or "int8")
        model = self._load_whisper(model_name, device, compute_type)
        try:
            import faster_whisper
            version = f"faster-whisper {getattr(faster_whisper, '__version__', 'unknown')}/{model_name}"
        except Exception:
            version = f"faster-whisper/{model_name}"
        try:
            segments, info = model.transcribe(
                samples, beam_size=max(1, int(getattr(self.config, "asr_beam_size", 5))),
                word_timestamps=False, vad_filter=False,
            )
            raw = []
            for segment in segments:
                avg_logprob = float(getattr(segment, "avg_logprob", 0.0))
                raw.append({
                    "start": float(segment.start), "end": float(segment.end),
                    "text": str(segment.text or "").strip(),
                    "confidence": max(0.0, min(1.0, math.exp(avg_logprob))),
                    "avg_logprob": avg_logprob,
                    "no_speech_prob": float(getattr(segment, "no_speech_prob", 0.0)),
                })
            language = str(getattr(info, "language", "unknown"))
            language_probability = float(getattr(info, "language_probability", 0.0))
        except Exception as exc:
            raise GuiError(
                SENSOR_UNAVAILABLE,
                f"faster-whisper transcription failed: {type(exc).__name__}: {str(exc)[:200]}",
            ) from exc
        return self._shape_asr(
            raw, window_start=window_start, window_end=window_end, threshold=threshold,
            model=f"faster-whisper:{model_name}", version=version, language=language,
            engine="faster-whisper",
            extras={"language_probability": language_probability, "confidence_method": "exp(avg_logprob)"},
        )

    def _read_asr(
        self,
        *,
        data: bytes,
        rate: int,
        channels: int,
        duration: float,
        window_start: float,
        window_end: float,
    ) -> dict[str, Any]:
        threshold = float(getattr(self.config, "asr_low_confidence_threshold", 0.6))
        engine = str(getattr(self.config, "asr_engine", "auto") or "auto").lower()
        fixture = getattr(self.config, "asr_fixture", None)
        if engine == "none":
            return self._none_asr(threshold)
        if engine == "fixture":
            return self._fixture_asr(window_start=window_start, window_end=window_end, threshold=threshold)
        if engine == "faster-whisper":
            return self._real_asr(
                data=data, rate=rate, channels=channels, duration=duration,
                window_start=window_start, window_end=window_end, threshold=threshold,
            )
        if engine == "auto":
            if fixture:
                return self._fixture_asr(window_start=window_start, window_end=window_end, threshold=threshold)
            return self._real_asr(
                data=data, rate=rate, channels=channels, duration=duration,
                window_start=window_start, window_end=window_end, threshold=threshold,
            )
        raise GuiError(SENSOR_UNAVAILABLE, "GUI_OPERATOR_ASR_ENGINE must be auto, fixture, faster-whisper or none")

    def capture_audio(self, *, episode_id: str, observation_id: str | None) -> dict[str, Any]:
        self._require_capture(kind="audio")
        source = self._audio_source()
        started_at = time.monotonic()
        data, rate, channels, duration, captured_start, captured_end = self._read_wav(started_at=started_at, source=source)
        if captured_start is None:
            start = time.monotonic()
            end = start + duration
        else:
            start, end = captured_start, captured_end if captured_end is not None else captured_start + duration
        asr = self._read_asr(
            data=data, rate=rate, channels=channels, duration=duration,
            window_start=start, window_end=end,
        )
        blob_ref, content_hash = self.blobs.put(data)
        audio_id = f"aud_{int(start * 1000)}_{content_hash[:8]}"
        window = {"monotonic_start": start, "monotonic_end": end}
        links = []
        if observation_id:
            # The screen observation is a point capture with its own timestamp;
            # bundle() resolves the actual overlap once it has that timestamp.
            links.append({"kind": "screen", "observation_id": observation_id, "overlap": None,
                          "relation": "audio_window_vs_screen_capture"})
        record = {
            "audio_id": audio_id, "capture_window": window,
            "clock_domain": str(getattr(self.config, "audio_clock_domain", "audio_device_0_monotonic")),
            "sample_rate": rate, "channels": channels, "source_class": "AUDIO_RAW",
            "capture_source": source,
            "blob_ref": blob_ref, "linked_observation_id": observation_id, "links": links,
            "permission": self.permission(),
            "retention": {"retention_s": int(getattr(self.config, "audio_retention_s", 3600)),
                          "acl": "sidecar-blob-store", "sensitive_media": True,
                          "deletion_runbook": "remove blob ref from ledger/blob store and audit"},
            "raw_audio_model_exposed": False,
            "asr_engine": asr.get("engine"),
            "asr_model": asr.get("model"),
            "asr_version": asr.get("version"),
        }
        self.ledger.append_audit("multimodal.audio_captured", {
            "episode_id": episode_id, "audio_id": audio_id, "clock_domain": record["clock_domain"],
            "duration_s": round(duration, 3), "sample_rate": rate, "channels": channels,
            "capture_source": source, "raw_audio_model_exposed": False,
            "asr_segments": len(asr["segments"]), "asr_engine": asr.get("engine"), "asr_model": asr.get("model"),
        }, episode_id=episode_id)
        return {"audio": record, "asr": asr}

    # -- bundle ---------------------------------------------------------
    def bundle(self, *, episode_id: str, observation_id: str | None, video: dict[str, Any] | None,
               audio: dict[str, Any] | None, asr: dict[str, Any] | None, screen: dict[str, Any] | None = None,
               model_route: str | None = None) -> dict[str, Any]:
        modalities = []
        if screen is not None:
            modalities.append("screen")
        if video is not None:
            modalities.append("video")
        if audio is not None:
            modalities.append("audio")
        if asr is not None:
            modalities.append("asr")
        screen_purity = screen.get("visual_purity") if isinstance(screen, dict) else None
        video_purity = "P0" if video is not None and video.get("frames") else (None if video is None else "P0")
        visual = screen_purity or video_purity
        if visual not in ("P0", "P1", "P2"):
            visual = None
        dropped = list((video or {}).get("dropped", []))
        video_frames = list((video or {}).get("frames") or [])
        video_times = [float(frame["capture_monotonic"]) for frame in video_frames if isinstance(frame.get("capture_monotonic"), (int, float))]
        video_window = (
            {"monotonic_start": min(video_times), "monotonic_end": max(video_times), "sampled_frames": len(video_times)}
            if video_times else None
        )
        audio_window = (audio or {}).get("capture_window")
        audio_video_overlap = None
        if audio_window and video_window:
            overlap_start = max(float(audio_window["monotonic_start"]), float(video_window["monotonic_start"]))
            overlap_end = min(float(audio_window["monotonic_end"]), float(video_window["monotonic_end"]))
            audio_video_overlap = {
                "start": overlap_start,
                "end": overlap_end,
                "duration_s": max(0.0, overlap_end - overlap_start),
                "frame_count": len(video_frames),
            }
        if audio is not None:
            links = list(audio.get("links") or [])
            screen_time = screen.get("capture_monotonic") if isinstance(screen, dict) else None
            for link in links:
                if link.get("kind") == "screen" and isinstance(screen_time, (int, float)) and audio_window:
                    inside = float(audio_window["monotonic_start"]) <= float(screen_time) <= float(audio_window["monotonic_end"])
                    link["overlap"] = [float(screen_time), float(screen_time)] if inside else None
                    link["relation"] = "screen_point_inside_audio_window" if inside else "screen_point_outside_audio_window"
                    link["screen_capture_monotonic"] = float(screen_time)
                    link["delta_to_audio_start_s"] = float(screen_time) - float(audio_window["monotonic_start"])
            if video_window:
                link = {
                    "kind": "video_sequence",
                    "frame_ids": [frame["frame_id"] for frame in video_frames],
                    "capture_seq_start": (video or {}).get("capture_seq_start"),
                    "capture_seq_end": (video or {}).get("capture_seq_end"),
                    "video_capture_window": video_window,
                    "audio_capture_window": audio_window,
                    "overlap": None,
                    "relation": "no_time_overlap",
                }
                if audio_video_overlap is not None and audio_video_overlap["duration_s"] > 0:
                    link["overlap"] = [audio_video_overlap["start"], audio_video_overlap["end"]]
                    link["relation"] = "sampled_video_span_overlaps_audio_window"
                links.append(link)
            audio = {**audio, "links": links}
        if audio is None:
            dropped.append({"slot": "audio", "reason": "permission_or_disabled"})
        if video is None:
            dropped.append({"slot": "video", "reason": "permission_or_disabled"})
        return {
            "schema_version": "gui.multimodal/v0", "episode_id": episode_id,
            "target_id": getattr(self.config, "target_id", None), "observation_id": observation_id,
            "modalities": modalities, "visual_purity": visual,
            "modality_purity": {"screen": screen_purity, "video": video_purity, "audio": None},
            "screen": screen,
            "video": ({**video, "capture_window": video_window} if video is not None
                      else {"sensor": "screen_short_frames", "mode": "fixed_sampling", "interval_ms": 0,
                            "capture_seq_start": None, "capture_seq_end": None, "frame_budget": 0,
                            "frames": [], "dropped": [], "stable_wait_disabled": True,
                            "capture_window": None}),
            "audio": audio, "asr": asr,
            "modality_exposure": {
                "model_route": model_route,
                "visual_sources": ["SCREEN_RAW"] if video is not None else (["SCREEN_RAW"] if screen else []),
                "text_sources": ["AUDIO_DERIVED"] if asr is not None else [],
                "audio_raw_model_exposed": False,
                "native_audio_content": False, "native_video_content": False,
                "native_route_status": "ASR-derived + multi-frame images only; no native audio/video content block",
            },
            "timing": {
                "clock_domains": {
                    "screen": str(getattr(self.config, "video_clock_domain", "screen_capture_monotonic")),
                    "audio": str(getattr(self.config, "audio_clock_domain", "audio_device_0_monotonic")),
                },
                "audio_capture_window": (audio or {}).get("capture_window"),
                "video_capture_window": video_window,
                "audio_video_overlap": audio_video_overlap,
                "note": "overlap is a comparable time range, sampled frames are not a continuous video stream, and it is not proof that the two clocks are equal",
            },
            "privacy": {"permission": self.permission(), "raw_audio_model_exposed": False,
                        "raw_audio_in_report": False, "asr_text_sensitive": True},
            "dropped": dropped,
        }
