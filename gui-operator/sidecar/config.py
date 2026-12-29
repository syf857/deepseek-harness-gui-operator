"""Sidecar configuration, perception profiles and capability constants."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "gui.rpc/v0"
TARGET_DEFAULT = "vm_linux_0/display_0"

ENVIRONMENT_ACTIONS = ("move", "click", "drag", "scroll", "type", "paste", "key")
M2_MODEL_ACTIONS = ["move", "click", "drag", "scroll", "type", "paste", "key", "zoom", "wait", "note", "ask_user", "finish"]
M2_SIDECAR_ACTIONS = ["move", "click", "drag", "scroll", "type", "paste", "key"]
M2_DISABLED_ACTIONS: list[str] = []
ACTION_SCHEMA_NAMES = [
    "move", "click", "drag", "scroll", "type", "paste", "key", "zoom", "wait", "note", "ask_user", "finish",
]

PERCEPTION_PROFILES = {
    "p0_raw": {
        "rendering": "raw",
        "ocr_enabled": False,
        "ocr_required": False,
        "scaffold": False,
        "scaffold_som": False,
        "visual_purity": "P0",
        "max_visual_purity": "P0",
    },
    "p0_scaffolded": {
        "rendering": "scaffolded",
        "ocr_enabled": False,
        "ocr_required": False,
        "scaffold": True,
        "scaffold_som": False,
        "visual_purity": "P0",
        "max_visual_purity": "P0",
    },
    "p1_scaffolded": {
        "rendering": "scaffolded",
        "ocr_enabled": True,
        "ocr_required": True,
        "scaffold": True,
        "scaffold_som": True,
        "visual_purity": "P1",
        "max_visual_purity": "P1",
    },
}
DEFAULT_PERCEPTION_PROFILE = "p1_scaffolded"
STRICT_SOURCE_ALLOWLIST = ("SCREEN_RAW", "SCREEN_DERIVED", "CONTROL", "AGENT_GENERATED")


def _env_str(name: str, default: str | None) -> str | None:
    value = os.environ.get(name)
    return default if value in (None, "") else value


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value not in ("0", "false", "False", "no", "off")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be a boolean")


@dataclass(frozen=True)
class Config:
    target_id: str
    display: str
    width: int
    height: int
    data_dir: Path
    lease_ttl_s: float
    observation_ttl_s: float
    controller_heartbeat_ttl_s: float
    blob_max_bytes: int
    click_pre_ms: int
    click_post_ms: int
    perception_profile: str = DEFAULT_PERCEPTION_PROFILE
    stable_frames: int = 2
    stable_timeout_ms: int = 3000
    stable_diff_threshold: float = 0.01
    stable_algorithm: str = "pixel-diff-rgb/1"
    require_stable_before_input: bool = True
    ocr_min_confidence: float = 0.6
    ocr_max_items: int = 80
    ocr_required_override: bool | None = None
    scaffold_grid_step: int = 100
    scaffold_grid_alpha: int = 30
    scaffold_labels: bool = True
    scaffold_prev_action: bool = True
    scaffold_som_boxes: bool = True
    display_id: str | None = None
    scale_factor: float = 1.0
    topology_revision: int = 1
    scroll_px_per_line: int = 40
    event_queue_limit: int = 256
    audio_enabled: bool = False
    microphone_enabled: bool = False
    audio_fixture: str | None = None
    asr_fixture: str | None = None
    audio_input: str = "auto"
    audio_capture_seconds: float = 1.5
    audio_device: str | None = None
    asr_engine: str = "auto"
    asr_model: str = "base.en"
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"
    asr_low_confidence_threshold: float = 0.6
    asr_beam_size: int = 5
    audio_clock_domain: str = "audio_device_0_monotonic"
    audio_sample_rate: int = 16000
    audio_channels: int = 1
    audio_retention_s: int = 3600
    video_enabled: bool = False
    video_max_frames: int = 6
    video_interval_ms: int = 250
    video_clock_domain: str = "screen_capture_monotonic"
    audio_paused: bool = False
    human_input_monitor: bool = True
    framehub_duplicate: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ledger.sqlite3"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def emergency_socket_path(self) -> Path:
        candidate = self.data_dir / "emergency.sock"
        if len(str(candidate).encode("utf-8")) <= 100:
            return candidate
        # AF_UNIX paths are limited (~108 bytes on Linux). Long evidence paths
        # (for example many worker chunks) use a short /tmp name derived from
        # the data dir; the real path is recorded beside the token.
        digest = hashlib.sha256(str(self.data_dir.resolve()).encode("utf-8")).hexdigest()[:16]
        return Path("/tmp") / f"gui-emergency-{digest}.sock"

    @property
    def profile(self) -> dict[str, Any]:
        try:
            return PERCEPTION_PROFILES[self.perception_profile]
        except KeyError as exc:
            raise ValueError(f"unknown perception profile {self.perception_profile!r}") from exc

    @property
    def rendering(self) -> str:
        return str(self.profile["rendering"])

    @property
    def ocr_enabled(self) -> bool:
        return bool(self.profile["ocr_enabled"])

    @property
    def ocr_required(self) -> bool:
        if self.ocr_required_override is not None:
            return self.ocr_required_override
        return bool(self.profile["ocr_required"])

    @property
    def scaffold(self) -> bool:
        return bool(self.profile["scaffold"])

    @property
    def scaffold_som(self) -> bool:
        return bool(self.profile["scaffold_som"]) and bool(self.scaffold_som_boxes)

    @property
    def observation_visual_purity(self) -> str:
        return str(self.profile["visual_purity"])

    @property
    def max_visual_purity(self) -> str:
        return str(self.profile["max_visual_purity"])

    @property
    def resolved_display_id(self) -> str:
        return self.display_id or f"X11:{self.display}"

    @classmethod
    def from_env(cls, *, require_token: bool = True) -> "Config":
        if require_token and not os.environ.get("GUI_OPERATOR_TOKEN"):
            raise ValueError("GUI_OPERATOR_TOKEN is required for the RPC server")
        target_id = os.environ.get("GUI_OPERATOR_TARGET_ID", TARGET_DEFAULT)
        display = os.environ.get("GUI_OPERATOR_DISPLAY", os.environ.get("DISPLAY", ""))
        if not display:
            raise ValueError("GUI_OPERATOR_DISPLAY or DISPLAY is required")
        width = _env_int("GUI_OPERATOR_WIDTH", 1280)
        height = _env_int("GUI_OPERATOR_HEIGHT", 800)
        if width <= 0 or height <= 0:
            raise ValueError("display dimensions must be positive")
        profile = os.environ.get("GUI_OPERATOR_PERCEPTION_PROFILE", DEFAULT_PERCEPTION_PROFILE)
        if profile not in PERCEPTION_PROFILES:
            raise ValueError(f"GUI_OPERATOR_PERCEPTION_PROFILE must be one of {sorted(PERCEPTION_PROFILES)}")
        data_dir = Path(
            os.environ.get(
                "GUI_OPERATOR_DATA_DIR",
                str(Path.cwd() / ".gui-operator-state"),
            )
        ).expanduser()
        stable_frames = _env_int("GUI_OPERATOR_STABLE_FRAMES", 2)
        if stable_frames < 1:
            raise ValueError("GUI_OPERATOR_STABLE_FRAMES must be at least 1")
        threshold = _env_float("GUI_OPERATOR_STABLE_DIFF_THRESHOLD", 0.01)
        if threshold < 0 or threshold > 1:
            raise ValueError("GUI_OPERATOR_STABLE_DIFF_THRESHOLD must be between 0 and 1")
        return cls(
            target_id=target_id,
            display=display,
            width=width,
            height=height,
            data_dir=data_dir,
            lease_ttl_s=_env_float("GUI_OPERATOR_LEASE_TTL_S", 30.0),
            observation_ttl_s=_env_float("GUI_OPERATOR_OBSERVATION_TTL_S", 10.0),
            controller_heartbeat_ttl_s=_env_float("GUI_OPERATOR_CONTROLLER_HEARTBEAT_TTL_S", 15.0),
            blob_max_bytes=_env_int("GUI_OPERATOR_BLOB_MAX_BYTES", 8 * 1024 * 1024),
            click_pre_ms=_env_int("GUI_OPERATOR_CLICK_PRE_MS", 80),
            click_post_ms=_env_int("GUI_OPERATOR_CLICK_POST_MS", 80),
            perception_profile=profile,
            stable_frames=stable_frames,
            stable_timeout_ms=_env_int("GUI_OPERATOR_STABLE_TIMEOUT_MS", 3000),
            stable_diff_threshold=threshold,
            stable_algorithm="pixel-diff-rgb/1",
            require_stable_before_input=_env_bool("GUI_OPERATOR_REQUIRE_STABLE_BEFORE_INPUT", True),
            ocr_min_confidence=_env_float("GUI_OPERATOR_OCR_MIN_CONFIDENCE", 0.6),
            ocr_max_items=_env_int("GUI_OPERATOR_OCR_MAX_ITEMS", 80),
            ocr_required_override=(
                _env_bool("GUI_OPERATOR_OCR_REQUIRED", None)
                if os.environ.get("GUI_OPERATOR_OCR_REQUIRED") not in (None, "")
                else None
            ),
            scaffold_grid_step=_env_int("GUI_OPERATOR_SCAFFOLD_GRID_STEP", 100),
            scaffold_grid_alpha=_env_int("GUI_OPERATOR_SCAFFOLD_GRID_ALPHA", 30),
            scaffold_labels=_env_bool("GUI_OPERATOR_SCAFFOLD_LABELS", True),
            scaffold_prev_action=_env_bool("GUI_OPERATOR_SCAFFOLD_PREV_ACTION", True),
            scaffold_som_boxes=_env_bool("GUI_OPERATOR_SCAFFOLD_SOM_BOXES", True),
            display_id=os.environ.get("GUI_OPERATOR_DISPLAY_ID") or None,
            scale_factor=_env_float("GUI_OPERATOR_SCALE_FACTOR", 1.0),
            topology_revision=_env_int("GUI_OPERATOR_TOPOLOGY_REVISION", 1),
            scroll_px_per_line=_env_int("GUI_OPERATOR_SCROLL_PX_PER_LINE", 40),
            event_queue_limit=_env_int("GUI_OPERATOR_EVENT_QUEUE_LIMIT", 256),
            audio_enabled=_env_flag("GUI_OPERATOR_AUDIO_ENABLED", False),
            microphone_enabled=_env_flag("GUI_OPERATOR_MICROPHONE_ENABLED", False),
            audio_fixture=_env_str("GUI_OPERATOR_AUDIO_FIXTURE", None),
            asr_fixture=_env_str("GUI_OPERATOR_ASR_FIXTURE", None),
            audio_input=_env_str("GUI_OPERATOR_AUDIO_INPUT", "auto") or "auto",
            audio_capture_seconds=_env_float("GUI_OPERATOR_AUDIO_CAPTURE_SECONDS", 1.5),
            audio_device=_env_str("GUI_OPERATOR_AUDIO_DEVICE", None),
            asr_engine=_env_str("GUI_OPERATOR_ASR_ENGINE", "auto") or "auto",
            asr_model=_env_str("GUI_OPERATOR_ASR_MODEL", "base.en") or "base.en",
            asr_device=_env_str("GUI_OPERATOR_ASR_DEVICE", "cpu") or "cpu",
            asr_compute_type=_env_str("GUI_OPERATOR_ASR_COMPUTE_TYPE", "int8") or "int8",
            asr_low_confidence_threshold=_env_float("GUI_OPERATOR_ASR_LOW_CONFIDENCE", 0.6),
            asr_beam_size=_env_int("GUI_OPERATOR_ASR_BEAM_SIZE", 5),
            audio_clock_domain=_env_str("GUI_OPERATOR_AUDIO_CLOCK_DOMAIN", "audio_device_0_monotonic") or "audio_device_0_monotonic",
            audio_sample_rate=_env_int("GUI_OPERATOR_AUDIO_SAMPLE_RATE", 16000),
            audio_channels=_env_int("GUI_OPERATOR_AUDIO_CHANNELS", 1),
            audio_retention_s=_env_int("GUI_OPERATOR_AUDIO_RETENTION_S", 3600),
            video_enabled=_env_flag("GUI_OPERATOR_VIDEO_ENABLED", False),
            video_max_frames=_env_int("GUI_OPERATOR_VIDEO_MAX_FRAMES", 6),
            video_interval_ms=_env_int("GUI_OPERATOR_VIDEO_INTERVAL_MS", 250),
            video_clock_domain=_env_str("GUI_OPERATOR_VIDEO_CLOCK_DOMAIN", "screen_capture_monotonic") or "screen_capture_monotonic",
            audio_paused=_env_flag("GUI_OPERATOR_AUDIO_PAUSED", False),
            human_input_monitor=_env_bool("GUI_OPERATOR_HUMAN_INPUT_MONITOR", True),
        )

    def perception_capabilities(self) -> dict[str, Any]:
        return {
            "profile": self.perception_profile,
            "rendering": self.rendering,
            "visual_purity": self.observation_visual_purity,
            "max_visual_purity": self.max_visual_purity,
            "ocr": {
                "enabled": self.ocr_enabled,
                "required": self.ocr_required,
                "engine": "rapidocr_onnxruntime",
                "min_confidence": self.ocr_min_confidence,
                "max_items": self.ocr_max_items,
            },
            "multimodal": {
                "audio_enabled": self.audio_enabled,
                "microphone_enabled": self.microphone_enabled,
                "audio_fixture": self.audio_fixture,
                "asr_fixture": self.asr_fixture,
                "audio_input": self.audio_input,
                "audio_capture_seconds": self.audio_capture_seconds,
                "audio_device": self.audio_device,
                "asr_engine": self.asr_engine,
                "asr_model": self.asr_model,
                "asr_device": self.asr_device,
                "asr_compute_type": self.asr_compute_type,
                "asr_low_confidence_threshold": self.asr_low_confidence_threshold,
                "audio_clock_domain": self.audio_clock_domain,
                "audio_sample_rate": self.audio_sample_rate,
                "audio_channels": self.audio_channels,
                "audio_retention_s": self.audio_retention_s,
                "video_enabled": self.video_enabled,
                "video_max_frames": self.video_max_frames,
                "video_interval_ms": self.video_interval_ms,
                "video_clock_domain": self.video_clock_domain,
                "audio_paused": self.audio_paused,
                "native_audio_content": False,
                "native_video_content": False,
                "native_route_status": "ASR-derived + multi-frame image path only; DSH text/image route",
            },
            "stability": {
                "frames": self.stable_frames,
                "timeout_ms": self.stable_timeout_ms,
                "diff_threshold": self.stable_diff_threshold,
                "algorithm": self.stable_algorithm,
                "require_before_input": self.require_stable_before_input,
            },
            "scaffold": {
                "enabled": self.scaffold,
                "grid_step": self.scaffold_grid_step,
                "grid_alpha": self.scaffold_grid_alpha,
                "labels": self.scaffold_labels,
                "prev_action": self.scaffold_prev_action,
                "som_boxes": self.scaffold_som and self.ocr_enabled,
            },
            "view": {
                "coordinate_space": "screen_px",
                "source_classes": ["SCREEN_RAW", "SCREEN_DERIVED", "CONTROL"],
            },
        }

    def capabilities(self) -> dict[str, Any]:
        return {
            "model_actions": list(M2_MODEL_ACTIONS),
            "sidecar_actions": list(M2_SIDECAR_ACTIONS),
            "host_actions": ["wait", "note", "zoom", "ask_user", "finish"],
            "disabled_actions": list(M2_DISABLED_ACTIONS),
            "observation": self.rendering,
            "purity": self.observation_visual_purity,
            "stable_detection": True,
            "executor": "x11_xtest",
            "display": {
                "width": self.width,
                "height": self.height,
                "scale": self.scale_factor,
                "display_id": self.resolved_display_id,
                "topology_revision": self.topology_revision,
            },
            "perception": self.perception_capabilities(),
            "human_input": {
                "monitor": self.human_input_monitor,
                "backend": "xinput2_raw",
                "scope": "non-XTEST physical/OS X11 keyboard, pointer and motion",
            },
            "protocols": {"rpc": PROTOCOL_VERSION},
        }
