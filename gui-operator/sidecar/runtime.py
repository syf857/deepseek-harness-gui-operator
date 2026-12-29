"""Wiring for the M0 sidecar and JSON-RPC dispatch."""

from __future__ import annotations

from typing import Any

from .actuators.x11 import X11Actuator
from .conductor.arbiter import Arbiter
from .conductor.framehub import FrameHub
from .conductor.purity import PurityGate
from .conductor.registry import ActuatorDeclaration, SensorDeclaration, SensorRegistry
from .emergency import EmergencyControl, default_socket
from .human_input import X11HumanInputMonitor
from .config import Config, PROTOCOL_VERSION, STRICT_SOURCE_ALLOWLIST
from .control.action_pipeline import ActionPipeline
from .control.episode import EpisodeManager
from .errors import GuiError, SCHEMA_UNSUPPORTED
from .sensors.capture import CaptureSensor
from .store.blobs import BlobStore
from .sensors.ocr import OcrAdapter
from .store.ledger import Ledger


def _ocr_adapter_version(config) -> str:
    if not config.ocr_enabled:
        return "disabled"
    return OcrAdapter(config).version


class SidecarRuntime:
    def __init__(self, config: Config) -> None:
        self.config = config
        config.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger = Ledger(config.db_path)
        self.blobs = BlobStore(config.blob_dir, config.blob_max_bytes)
        self.capture = CaptureSensor(config, self.blobs, self.ledger)
        self.arbiter = Arbiter(self.ledger, config.lease_ttl_s)
        self.actuator = X11Actuator(config)
        self.registry = SensorRegistry(
            max_visual_purity=config.max_visual_purity,
            allowed_sources=STRICT_SOURCE_ALLOWLIST,
        )
        self.registry.register(
            SensorDeclaration(
                sensor_id="capture",
                modality="screen",
                declared_sources=("SCREEN_RAW",),
                max_visual_purity="P0",
                version=getattr(self.capture, "version", "capture/unknown"),
                required=True,
                optional=False,
                timeout_ms=5000,
                channels=("screen_px", "blob"),
                cost={
                    "unit": "ms_per_frame",
                    "p50_ms": 53,
                    "samples": 6,
                    "calibration": "Xephyr 1280x800 static calibration screen",
                },
            )
        )
        if config.ocr_enabled:
            self.registry.register(
                SensorDeclaration(
                    sensor_id="ocr",
                    modality="screen",
                    declared_sources=("SCREEN_DERIVED",),
                    max_visual_purity="P1",
                    version=_ocr_adapter_version(config),
                    required=config.ocr_required,
                    optional=not config.ocr_required,
                    timeout_ms=15000,
                    capabilities={"cjk": True, "engines": ["rapidocr_onnxruntime"]},
                    channels=("screen_px", "text_boxes"),
                    cost={
                        "unit": "ms_per_frame",
                        "p50_ms": 3400,
                        "samples": 6,
                        "calibration": "Xephyr 1280x800 100-target screen, max_items=150, CPU",
                        "engine": "rapidocr_onnxruntime",
                        "device": "cpu",
                    },
                )
            )
        self.registry.register_actuator(
            ActuatorDeclaration(
                actuator_id="x11_xtest",
                version=getattr(self.actuator, "version", "xtest/unknown"),
                channels=tuple(sorted(getattr(self.actuator, "channels", {"pointer", "keyboard", "clipboard"}))),
                modalities=("screen",),
                timeout_ms=10000,
                cost={"unit": "ms_per_action", "p50_ms": 30, "calibration": "XTEST local synthetic input"},
                capabilities={"actions": ["move", "click", "drag", "scroll", "type", "paste", "key"]},
            )
        )
        self.purity = PurityGate(
            profile_ceiling=config.max_visual_purity,
            allowed_sources=set(STRICT_SOURCE_ALLOWLIST),
            registry=self.registry,
        )
        self.hub = FrameHub(
            config,
            self.ledger,
            self.blobs,
            self.capture,
            registry=self.registry,
            purity=self.purity,
        )
        self.episodes = EpisodeManager(
            config, self.ledger, self.blobs, self.capture, self.arbiter, hub=self.hub
        )
        self.pipeline = ActionPipeline(
            config, self.ledger, self.arbiter, self.actuator, self.episodes
        )
        self.recovery = self.episodes.recover()
        socket_path, token = default_socket(config)
        self.emergency = EmergencyControl(self, socket_path=socket_path, token=token)
        self.emergency.start()
        self.human_input = X11HumanInputMonitor(self)
        self.human_input.start()

    def close(self) -> None:
        self.human_input.close()
        self.emergency.close()
        self.arbiter.revoke_all()
        self.actuator.close()
        self.ledger.close()

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "health.check":
            requested_protocol = params.get("protocol_version")
            if requested_protocol is not None and requested_protocol != PROTOCOL_VERSION:
                raise GuiError(
                    SCHEMA_UNSUPPORTED,
                    "protocol version mismatch",
                    details={"expected": PROTOCOL_VERSION, "actual": requested_protocol},
                )
            payload = self.episodes.health(probe_capture=bool(params.get("probe_capture", True)))
            payload["human_input_monitor"] = self.human_input.status()
            return payload
        if method == "episode.open":
            return self.episodes.open(
                session_id=params.get("session_id"),
                target_id=params.get("target_id"),
                run_profile_draft=(
                    params.get("run_profile_draft")
                    if "run_profile_draft" in params
                    else params.get("run_profile")
                ),
                config_version=params.get("config_version"),
                derived_from=params.get("derived_from"),
                final_autonomy=params.get("final_autonomy", "agent_only"),
            )
        if method == "episode.last":
            return self.episodes.last_episode(session_id=params.get("session_id"))
        if method == "episode.last_fork_source":
            return self.episodes.last_fork_source(target_id=params.get("target_id"))
        if method == "episode.assistance":
            return self.episodes.record_assistance(
                episode_id=params.get("episode_id"), kind=params.get("kind"),
                source=params.get("source", "host"), actor=params.get("actor", "agent"),
                payload=params.get("payload"), action_id=params.get("action_id"),
                approval_ref=params.get("approval_ref"), takeover_ref=params.get("takeover_ref"),
            )
        if method == "approval.record":
            return self.episodes.record_approval(**params)
        if method == "budget.grant":
            return self.episodes.budget.grant(
                episode_id=params.get("episode_id"),
                model_route=params.get("model_route"),
                allowance=params.get("allowance"),
                image_estimate=params.get("image_estimate"),
                image_estimate_method=params.get("image_estimate_method", "host"),
                ocr_estimate=params.get("ocr_estimate", 350),
                grounding_estimate=params.get("grounding_estimate", 0),
                caps=params.get("caps"),
                allocation=params.get("allocation"),
                required_slots=params.get("required_slots"),
            )
        if method == "budget.status":
            return self.episodes.budget.status(params.get("episode_id"))
        if method == "usage.record":
            return self.episodes.budget.record_usage(**params)
        if method == "budget.release":
            return {"released": self.episodes.budget.release(
                params.get("episode_id"), params.get("reason", "HOST_RELEASE")
            )}
        if method == "multimodal.observe":
            return self.episodes.observe_multimodal(
                episode_id=params.get("episode_id"),
                include_screen=bool(params.get("include_screen", True)),
                include_video=bool(params.get("include_video", True)),
                include_audio=bool(params.get("include_audio", True)),
                video_frames=params.get("video_frames"),
                video_interval_ms=params.get("video_interval_ms"),
                previous_observation_id=params.get("previous_observation_id"),
                model_route=params.get("model_route"),
            )
        if method == "multimodal.permission":
            return self.episodes.multimodal.permission()
        if method == "multimodal.pause":
            return self.episodes.multimodal.pause(params.get("reason", "host_pause"))
        if method == "multimodal.resume":
            return self.episodes.multimodal.resume(params.get("reason", "host_resume"))
        if method == "video.capture":
            return self.episodes.multimodal.capture_video(
                episode_id=params.get("episode_id"),
                observation_id=params.get("observation_id"),
                frames=params.get("frames"), interval_ms=params.get("interval_ms"),
            )
        if method == "video.frame.get":
            return self.episodes.get_video_frame(
                episode_id=params.get("episode_id"),
                frame_id=params.get("frame_id"),
            )
        if method == "audio.capture":
            return self.episodes.multimodal.capture_audio(
                episode_id=params.get("episode_id"),
                observation_id=params.get("observation_id"),
            )
        if method == "event.publish":
            return self.episodes.events.publish(
                session_id=params.get("session_id"),
                kind=params.get("kind"),
                source_class=params.get("source_class"),
                priority=params.get("priority", "normal"),
                payload=params.get("payload"),
                event_id=params.get("event_id"),
                causation_id=params.get("causation_id"),
                correlation_id=params.get("correlation_id"),
                coalesce_key=params.get("coalesce_key"),
                protected=params.get("protected"),
                episode_id=params.get("episode_id"),
            )
        if method == "event.consume":
            return self.episodes.events.consume(
                session_id=params.get("session_id"),
                consumer_id=params.get("consumer_id"),
                limit=params.get("limit", 50),
            )
        if method == "event.ack":
            return self.episodes.events.ack(
                session_id=params.get("session_id"),
                consumer_id=params.get("consumer_id"),
                sequence=params.get("sequence"),
            )
        if method == "event.status":
            return self.episodes.events.status(session_id=params.get("session_id"))
        if method == "event.resume":
            return self.episodes.events.resume(session_id=params.get("session_id"))
        if method == "episode.resolve":
            return self.episodes.resolve(session_id=params.get("session_id"))
        if method == "episode.attach":
            return self.episodes.attach(
                session_id=params.get("session_id"),
                episode_id=params.get("episode_id"),
                controller_nonce=params.get("controller_nonce"),
            )
        if method == "episode.heartbeat":
            return self.episodes.heartbeat(episode_id=params.get("episode_id"))
        if method == "episode.close":
            return self.episodes.close(
                episode_id=params.get("episode_id"),
                reason=params.get("reason", "FINISHED_BY_AGENT"),
            )
        if method == "episode.cancel":
            return self.episodes.cancel(
                episode_id=params.get("episode_id"),
                request_id=params.get("request_id"),
            )
        if method == "control.set_human":
            return self.episodes.set_human_control(
                target_id=params.get("target_id"),
                active=bool(params.get("active")),
                reason=params.get("reason", "human control"),
            )
        if method == "control.request_takeover":
            return self.episodes.request_takeover(
                target_id=params.get("target_id"), reason=params.get("reason", "takeover requested"),
                session_id=params.get("session_id"),
            )
        if method == "control.quiesced":
            return self.episodes.quiesced(
                target_id=params.get("target_id"), reason=params.get("reason", "agent quiesced"),
            )
        if method == "control.human_active":
            return self.episodes.human_active(
                target_id=params.get("target_id"), reason=params.get("reason", "human active"),
                takeover_ref=str(params.get("takeover_ref", "takeover")),
            )
        if method == "control.resume_agent":
            return self.episodes.resume_agent(
                target_id=params.get("target_id"), reason=params.get("reason", "agent resumed"),
            )
        if method == "observe.get":
            return self.episodes.observe(
                episode_id=params.get("episode_id"),
                previous_observation_id=params.get("previous_observation_id"),
            )
        if method == "view.zoom":
            return self.episodes.zoom(
                episode_id=params.get("episode_id"),
                observation_id=params.get("observation_id"),
                x=params.get("x"),
                y=params.get("y"),
                width=params.get("width"),
                height=params.get("height"),
                scale=params.get("scale", 1.0),
                raw=bool(params.get("raw", False)),
            )
        if method == "blob.get":
            return self.episodes.get_blob(
                episode_id=params.get("episode_id"),
                observation_id=params.get("observation_id"),
                view_id=params.get("view_id"),
                max_bytes=params.get("max_bytes"),
            )
        if method == "act.policy":
            return self.pipeline.policy(
                action_id=params.get("action_id"), decision=params.get("decision"),
                rule_id=params.get("rule_id", ""), action_hash_value=params.get("action_hash", ""),
            )
        if method == "act.receive":
            return self.pipeline.receive(
                episode_id=params.get("episode_id"),
                observation_id=params.get("observation_id"),
                client_action_id=params.get("client_action_id"),
                action=params.get("action"),
            )
        if method == "act.deny":
            return self.pipeline.deny(
                action_id=params.get("action_id"),
                code=params.get("code"),
                reason=params.get("reason"),
                decision_ref=params.get("decision_ref"),
            )
        if method == "act.execute":
            return self.pipeline.execute(
                action_id=params.get("action_id"),
                approval_token=params.get("approval_token"),
            )
        raise GuiError(SCHEMA_UNSUPPORTED, f"unknown method {method!r}")
