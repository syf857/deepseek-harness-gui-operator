"""Episode lifecycle, the sole active target, and observation publication."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..config import Config, PROTOCOL_VERSION
from ..errors import (
    ACTION_UNAVAILABLE,
    HUMAN_ACTIVE,
    OUTCOME_UNKNOWN,
    POLICY_DENIED,
    SCHEMA_UNSUPPORTED,
    STALE_OBSERVATION,
    SENSOR_UNAVAILABLE,
    GuiError,
)
from ..conductor.budget import BudgetManager
from ..conductor.eventbus import EventBus
from ..conductor.framehub import FrameHub
from ..conductor.multimodal import MultimodalManager
from ..sensors.capture import CaptureSensor
from ..store.blobs import BlobStore
from ..store.ledger import Ledger


class EpisodeManager:
    def __init__(
        self,
        config: Config,
        ledger: Ledger,
        blobs: BlobStore,
        capture: CaptureSensor,
        arbiter,
        hub: FrameHub | None = None,
    ) -> None:
        self.config = config
        self.ledger = ledger
        self.blobs = blobs
        self.capture = capture
        self.arbiter = arbiter
        self.hub = hub if hub is not None else FrameHub(config, ledger, blobs, capture)
        self.budget = BudgetManager(config, ledger)
        self.events = EventBus(config, ledger)
        self.multimodal = MultimodalManager(config, ledger, blobs, self.hub)

    def recover(self) -> dict[str, Any]:
        """Recover crash-window state before serving the first RPC."""
        changed_intents = self.ledger.recover_incomplete_intents()
        rebuilt_autonomy = self.ledger.rebuild_final_autonomy()
        closed = self.ledger.close_expired_controllers(self.config.controller_heartbeat_ttl_s)
        self.arbiter.revoke_all()
        self.ledger.release_all_budgets("RECOVERY")
        for actor in changed_intents:
            self.ledger.append_audit(
                "action.recovered",
                {
                    "prior_state": actor.get("prior_state", actor["state"]),
                    "new_state": actor["state"],
                },
                episode_id=actor["episode_id"],
                action_id=actor["id"],
            )
        if rebuilt_autonomy:
            self.ledger.append_audit("assistance.rebuilt", {"episodes_changed": rebuilt_autonomy})
        return {"intents": len(changed_intents), "closed_expired_episodes": closed}

    def _run_profile_hash(self, episode: dict[str, Any]) -> str | None:
        raw = episode.get("run_profile_json")
        if not raw:
            return None
        return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _public_episode(self, episode: dict[str, Any], *, include_nonce: bool = False) -> dict[str, Any]:
        public = {
            "episode_id": episode["id"],
            "session_id": episode["session_id"],
            "target_id": episode["target_id"],
            "state": episode["state"],
            "health": episode["health"],
            "config_version": episode["config_version"],
            "final_autonomy": episode["final_autonomy"],
            "derived_from": episode.get("derived_from"),
            "assistance_events": self.ledger.same_episode_assistance(episode["id"]),
            "created_at": episode["created_at"],
            "closed_at": episode["closed_at"],
            "closed_reason": episode["closed_reason"],
            "run_profile_hash": self._run_profile_hash(episode),
        }
        if include_nonce:
            public["controller_nonce"] = episode["controller_nonce"]
        return public

    def _target_control(self, target_id: str) -> dict[str, Any]:
        target = self.ledger.get_target(target_id)
        return target or {"target_id": target_id, "control_state": "AGENT_ACTIVE"}

    def _require_agent_control(self, target_id: str) -> None:
        control = self._target_control(target_id)
        if control["control_state"] != "AGENT_ACTIVE":
            raise GuiError(
                HUMAN_ACTIVE,
                "target is under human control",
                details={"reason": control.get("reason")},
            )

    def open(
        self,
        *,
        session_id: str,
        target_id: str,
        run_profile_draft: dict[str, Any] | None,
        config_version: str | None,
        derived_from: str | None = None,
        final_autonomy: str = "agent_only",
    ) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "session_id is required")
        if target_id != self.config.target_id:
            raise GuiError(
                POLICY_DENIED,
                "target_id is not managed by this sidecar",
                details={"target_id": target_id},
            )
        if config_version not in (None, "gui.config/v0"):
            raise GuiError(
                POLICY_DENIED,
                "unsupported config schema version",
                details={"config_version": config_version},
            )
        self.ledger.close_expired_controllers(self.config.controller_heartbeat_ttl_s)
        self._require_agent_control(target_id)
        existing = self.ledger.active_episode(target_id)
        if existing is not None:
            raise GuiError(
                POLICY_DENIED,
                "target already has an active execution episode",
                details={"reason": "target_busy", "episode_id": existing["id"]},
            )
        nonce = "ctl_" + uuid.uuid4().hex
        episode = self.ledger.create_episode(
            episode_id="ep_" + uuid.uuid4().hex[:12],
            target_id=target_id,
            session_id=session_id,
            controller_nonce=nonce,
            config_version=config_version,
            run_profile=run_profile_draft,
            derived_from=derived_from,
            final_autonomy=final_autonomy,
        )
        self.ledger.append_audit(
            "episode.opened",
            {
                "session_id": session_id,
                "target_id": target_id,
                "config_version": config_version,
                "run_profile_hash": self._run_profile_hash(episode),
            },
            episode_id=episode["id"],
        )
        result = self._public_episode(episode, include_nonce=True)
        result["capabilities"] = self.config.capabilities()
        return result

    def resolve(self, *, session_id: str) -> dict[str, Any] | None:
        if not isinstance(session_id, str) or not session_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "session_id is required")
        self.ledger.close_expired_controllers(self.config.controller_heartbeat_ttl_s)
        episode = self.ledger.active_episode_for_session(session_id)
        if episode is None:
            return None
        return self._public_episode(episode)

    def attach(
        self,
        *,
        session_id: str,
        episode_id: str,
        controller_nonce: str,
    ) -> dict[str, Any]:
        if not isinstance(controller_nonce, str) or not controller_nonce.startswith("ctl_"):
            raise GuiError(SCHEMA_UNSUPPORTED, "a new controller_nonce is required")
        self.ledger.close_expired_controllers(self.config.controller_heartbeat_ttl_s)
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["session_id"] != session_id:
            raise GuiError(STALE_OBSERVATION, "episode is not bound to this session")
        if episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is closed")
        self._require_agent_control(self.config.target_id)
        self.arbiter.revoke_episode(episode_id)
        self.budget.release(episode_id, "ATTACHED_TO_NEW_CONTROLLER")
        self.ledger.invalidate_observations(episode_id)
        self.ledger.update_episode(episode_id, controller_nonce=controller_nonce)
        episode = self.ledger.get_episode(episode_id)
        assert episode is not None
        self.ledger.append_audit(
            "episode.attached",
            {"session_id": session_id, "invalidated_observations": True},
            episode_id=episode_id,
        )
        return self._public_episode(episode)

    def heartbeat(self, *, episode_id: str) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        self.ledger.heartbeat(episode_id)
        return {"episode_id": episode_id, "heartbeat": True}

    def close(self, *, episode_id: str, reason: str = "FINISHED_BY_AGENT") -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown episode")
        self.arbiter.revoke_episode(episode_id)
        self.budget.release(episode_id, reason)
        closed = self.ledger.close_episode(episode_id, reason)
        assert closed is not None
        self.ledger.append_audit(
            "episode.closed", {"reason": reason, "final_autonomy": closed["final_autonomy"]},
            episode_id=episode_id,
        )
        return self._public_episode(closed)

    def cancel(self, *, episode_id: str, request_id: str | None = None) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown episode")
        self.arbiter.revoke_episode(episode_id)
        # M0 executes synchronously, so there is no queued work to drain.
        self.ledger.append_audit(
            "episode.cancelled",
            {"request_id": request_id, "in_flight": False},
            episode_id=episode_id,
        )
        return {"episode_id": episode_id, "cancelled": True, "in_flight": False}

    def last_fork_source(self, *, target_id: str) -> dict[str, Any] | None:
        if target_id != self.config.target_id:
            raise GuiError(POLICY_DENIED, "target_id is not managed by this sidecar")
        episode = self.ledger.latest_fork_source_episode(target_id)
        return self._public_episode(episode) if episode is not None else None

    def last_episode(self, *, session_id: str) -> dict[str, Any] | None:
        if not isinstance(session_id, str) or not session_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "session_id is required")
        episode = self.ledger.latest_episode_for_session(session_id)
        return self._public_episode(episode) if episode is not None else None

    def _takeover_invalidate(self, target_id: str) -> None:
        existing = self.ledger.active_episode(target_id)
        if existing is not None:
            self.arbiter.revoke_episode(existing["id"])
            self.budget.release(existing["id"], "TAKEOVER_OR_HUMAN")
            self.events.invalidate(session_id=existing["session_id"], reason="TAKEOVER_OR_HUMAN")
            self.multimodal.pause("TAKEOVER_OR_HUMAN")
            self.ledger.invalidate_observations(existing["id"])

    def ensure_events_open(self, session_id: str) -> None:
        status = self.events.status(session_id=session_id)
        if status.get("paused"):
            raise GuiError(
                POLICY_DENIED,
                "EventBus is paused for protected-event backpressure; action/observation is blocked",
                retryable=False,
                zero_input_required=True,
                details={"session_id": session_id, "reason": status.get("paused_reason")},
            )

    def record_assistance(
        self, *, episode_id: str, kind: str, source: str, actor: str,
        payload: dict[str, Any] | None = None, action_id: str | None = None,
        approval_ref: str | None = None, takeover_ref: str | None = None,
    ) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown episode")
        return self.ledger.append_assistance_event(
            episode_id=episode_id, kind=kind, source=source, actor=actor,
            payload=payload, session_ref=episode["session_id"], action_id=action_id,
            approval_ref=approval_ref, takeover_ref=takeover_ref,
        )

    def request_takeover(self, *, target_id: str, reason: str, session_id: str | None = None) -> dict[str, Any]:
        if target_id != self.config.target_id:
            raise GuiError(POLICY_DENIED, "target_id is not managed by this sidecar")
        self._takeover_invalidate(target_id)
        self.ledger.set_target_control(target_id, "TAKEOVER_REQUESTED", reason)
        self.ledger.append_audit("target.takeover_requested", {"reason": reason, "session_id": session_id})
        episode = self.ledger.active_episode(target_id)
        sid = session_id or (episode["session_id"] if episode is not None else None)
        if sid:
            self.events.publish(
                session_id=sid, kind="takeover.requested", source_class="HUMAN", priority="human",
                payload={"target_id": target_id, "reason": reason},
                episode_id=episode["id"] if episode is not None else None,
            )
        return {"target_id": target_id, "control_state": "TAKEOVER_REQUESTED", "reason": reason}

    def record_approval(self, **payload: Any) -> dict[str, Any]:
        episode = self.ledger.get_episode(str(payload.get("episode_id")))
        if episode is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "unknown episode")
        record = self.ledger.record_approval(**payload)
        self.events.publish(
            session_id=episode["session_id"], kind="approval.recorded", source_class="SAFETY",
            priority="safety", payload={"approval_ref": record.get("approval_ref"),
                                        "decision": record.get("decision")},
            episode_id=episode["id"],
        )
        return record

    def quiesced(self, *, target_id: str, reason: str) -> dict[str, Any]:
        if target_id != self.config.target_id:
            raise GuiError(POLICY_DENIED, "target_id is not managed by this sidecar")
        self._takeover_invalidate(target_id)
        self.ledger.set_target_control(target_id, "AGENT_QUIESCED", reason)
        self.ledger.append_audit("target.agent_quiesced", {"reason": reason})
        return {"target_id": target_id, "control_state": "AGENT_QUIESCED", "reason": reason}

    def human_active(
        self,
        *,
        target_id: str,
        reason: str,
        takeover_ref: str,
        source: str = "control_plane",
        actor: str = "simulated_human",
    ) -> dict[str, Any]:
        if target_id != self.config.target_id:
            raise GuiError(POLICY_DENIED, "target_id is not managed by this sidecar")
        self._takeover_invalidate(target_id)
        self.ledger.set_target_control(target_id, "HUMAN_ACTIVE", reason)
        episode = self.ledger.active_episode(target_id)
        if episode is not None:
            self.ledger.append_assistance_event(
                episode_id=episode["id"], kind="HUMAN_ACTION", source=source,
                actor=actor, payload={"reason": reason}, session_ref=episode["session_id"],
                takeover_ref=takeover_ref,
            )
            self.multimodal.on_human_active(reason)
            self.events.publish(
                session_id=episode["session_id"], kind="human.active", source_class="HUMAN", priority="human",
                payload={"target_id": target_id, "reason": reason, "takeover_ref": takeover_ref,
                         "source": source, "actor": actor},
                episode_id=episode["id"],
            )
        self.ledger.append_audit("target.human_active", {"reason": reason, "takeover_ref": takeover_ref})
        return {"target_id": target_id, "control_state": "HUMAN_ACTIVE", "reason": reason, "takeover_ref": takeover_ref}

    def resume_agent(self, *, target_id: str, reason: str) -> dict[str, Any]:
        if target_id != self.config.target_id:
            raise GuiError(POLICY_DENIED, "target_id is not managed by this sidecar")
        self.ledger.set_target_control(target_id, "AGENT_ACTIVE", reason)
        episode = self.ledger.active_episode(target_id)
        if episode is not None:
            self.events.invalidate(session_id=episode["session_id"], reason="AGENT_RESUMED")
            self.multimodal.on_agent_resumed(reason)
            self.events.publish(
                session_id=episode["session_id"], kind="agent.resumed", source_class="CONTROL",
                priority="normal", payload={"target_id": target_id, "reason": reason}, episode_id=episode["id"],
            )
        self.ledger.append_audit("target.agent_resumed", {"reason": reason})
        return {"target_id": target_id, "control_state": "AGENT_ACTIVE", "reason": reason}

    def set_human_control(self, *, target_id: str, active: bool, reason: str) -> dict[str, Any]:
        if target_id != self.config.target_id:
            raise GuiError(POLICY_DENIED, "target_id is not managed by this sidecar")
        if active:
            return self.human_active(target_id=target_id, reason=reason, takeover_ref="control.set_human")
        return self.resume_agent(target_id=target_id, reason=reason)

    def _validate_latest_observation(
        self, episode_id: str, observation_id: str | None, *, action: str
    ) -> dict[str, Any] | None:
        observation = self.ledger.get_observation(observation_id) if observation_id else None
        latest = self.ledger.latest_observation(episode_id)
        if observation_id is not None:
            if observation is None or observation["episode_id"] != episode_id:
                raise GuiError(STALE_OBSERVATION, f"{action} requires an observation from this episode")
            if observation["consumed"] or observation["state"] != "ACTIVE":
                raise GuiError(STALE_OBSERVATION, f"{action} requires an active observation")
            if time.monotonic() - observation["captured_mono"] > self.config.observation_ttl_s:
                raise GuiError(STALE_OBSERVATION, f"{action} observation TTL expired")
            if latest is None or latest["id"] != observation_id:
                raise GuiError(STALE_OBSERVATION, f"{action} requires the latest observation")
        return observation

    def observe_multimodal(
        self,
        *,
        episode_id: str,
        include_screen: bool = True,
        include_video: bool = True,
        include_audio: bool = True,
        video_frames: int | None = None,
        video_interval_ms: int | None = None,
        previous_observation_id: str | None = None,
        model_route: str | None = None,
    ) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        self._require_agent_control(episode["target_id"])
        self.ensure_events_open(episode["session_id"])
        screen_obs = None
        screen_ref = None
        if include_screen:
            screen_obs = self.observe(episode_id=episode_id, previous_observation_id=previous_observation_id)
            screen_ref = {"observation_id": screen_obs["observation_id"],
                          "visual_purity": screen_obs["bundle"].get("visual_purity"),
                          "source": "SCREEN_RAW",
                          "capture_monotonic": screen_obs.get("captured_mono")}
        video = None
        audio_pair = None
        screen_id = screen_obs["observation_id"] if screen_obs else None
        if include_video and include_audio:
            # M5 audio-video tasks need overlapping capture windows. Start the
            # audio device/ASR work in one thread and capture the short screen
            # frame sequence in the caller thread; the ledger/blob layers are
            # lock- or content-addressed, so both can publish safely.
            with ThreadPoolExecutor(max_workers=1) as pool:
                audio_future = pool.submit(
                    self.multimodal.capture_audio,
                    episode_id=episode_id,
                    observation_id=screen_id,
                )
                try:
                    video = self.multimodal.capture_video(
                        episode_id=episode_id,
                        observation_id=screen_id,
                        frames=video_frames, interval_ms=video_interval_ms,
                    )
                except Exception:
                    # Context exit joins the audio worker; do not leave a
                    # capture in flight on a failed observe.
                    raise
                audio_pair = audio_future.result()
        else:
            if include_video:
                video = self.multimodal.capture_video(
                    episode_id=episode_id,
                    observation_id=screen_id,
                    frames=video_frames, interval_ms=video_interval_ms,
                )
            if include_audio:
                audio_pair = self.multimodal.capture_audio(
                    episode_id=episode_id,
                    observation_id=screen_id,
                )
        bundle = self.multimodal.bundle(
            episode_id=episode_id,
            observation_id=screen_obs["observation_id"] if screen_obs else None,
            video=video, audio=audio_pair["audio"] if audio_pair else None,
            asr=audio_pair["asr"] if audio_pair else None, screen=screen_ref,
            model_route=model_route,
        )
        # Audio/video events retain source/time metadata and never replace the
        # screen visual-purity label.
        if video is not None and video.get("frames"):
            self.events.publish(
                session_id=episode["session_id"], kind="video.sequence", source_class="SCREEN_RAW",
                priority="telemetry", target_id=episode["target_id"], episode_id=episode_id,
                payload={"capture_seq_start": video.get("capture_seq_start"), "capture_seq_end": video.get("capture_seq_end"),
                         "frames": len(video.get("frames", [])), "mode": video.get("mode")},
            )
        if audio_pair is not None:
            self.events.publish(
                session_id=episode["session_id"], kind="audio.window", source_class="AUDIO_RAW",
                priority="telemetry", target_id=episode["target_id"], episode_id=episode_id,
                payload={"audio_id": audio_pair["audio"]["audio_id"], "clock_domain": audio_pair["audio"]["clock_domain"],
                         "raw_audio_model_exposed": False},
            )
            self.events.publish(
                session_id=episode["session_id"], kind="asr.segments", source_class="AUDIO_DERIVED",
                priority="telemetry", target_id=episode["target_id"], episode_id=episode_id,
                payload={"model": audio_pair["asr"].get("model"), "version": audio_pair["asr"].get("version"),
                         "segments": len(audio_pair["asr"].get("segments", [])),
                         "injection_flag": audio_pair["asr"].get("injection_flag")},
            )
        self.ledger.append_audit("multimodal.bundle", {
            "episode_id": episode_id, "observation_id": bundle.get("observation_id"),
            "modalities": bundle.get("modalities"), "visual_purity": bundle.get("visual_purity"),
            "audio_raw_model_exposed": False, "native_audio_content": False,
            "native_video_content": False, "video_frames": len((video or {}).get("frames", [])),
            "asr_segments": len((audio_pair or {}).get("asr", {}).get("segments", [])),
        }, episode_id=episode_id)
        return {"episode_id": episode_id, "target_id": episode["target_id"], "bundle": bundle,
                "screen_observation": screen_obs}

    def observe(
        self,
        *,
        episode_id: str,
        previous_observation_id: str | None = None,
        previous_action: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        if episode["state"] == "STATE_UNKNOWN":
            raise GuiError(OUTCOME_UNKNOWN, "episode state is unknown; close or recover explicitly")
        self._require_agent_control(episode["target_id"])
        self.ensure_events_open(episode["session_id"])
        if previous_observation_id is not None:
            self._validate_latest_observation(episode_id, previous_observation_id, action="wait")
        budget_plan = self.budget.plan_for(episode_id)
        allow_ocr = True if budget_plan is None else bool(budget_plan.get("allow_ocr", True))
        scene = self.hub.scene_for_observation(
            episode_id=episode_id,
            previous_action=previous_action,
            allow_ocr=allow_ocr,
        )
        raw_frame = scene["raw_frame"]
        stability = scene["stability"]
        bundle = scene["bundle"]
        observation_id = f"obs_{self.ledger.next_observation_seq():08d}"
        bundle["observation_id"] = observation_id
        self.budget.complete(episode_id, observation_id, bundle)
        view_id = bundle["slots"][0]["view_id"]
        observation = self.ledger.insert_observation(
            observation_id=observation_id,
            episode_id=episode_id,
            target_id=episode["target_id"],
            raw_frame_id=raw_frame["id"],
            view_id=view_id,
            capture_seq=raw_frame["capture_seq"],
            captured_mono=raw_frame["captured_mono"],
            width=raw_frame["width"],
            height=raw_frame["height"],
            raw_hash=raw_frame["raw_hash"],
            blob_ref=raw_frame["blob_ref"],
            stable=bool(stability.get("stable")),
            bundle=bundle,
        )
        self.ledger.append_audit(
            "observation.published",
            {
                "observation_id": observation_id,
                "raw_frame_id": raw_frame["id"],
                "view_id": view_id,
                "capture_seq": raw_frame["capture_seq"],
                "capture_seqs": stability.get("capture_seqs"),
                "raw_hash": raw_frame["raw_hash"],
                "visual_purity": bundle.get("visual_purity"),
                "rendering": self.config.rendering,
                "stable": stability.get("stable"),
                "perception_profile": self.config.perception_profile,
                "ocr_items": sum(
                    1
                    for slot in bundle.get("slots", [])
                    if slot.get("kind") == "text_boxes"
                    for _ in slot.get("items", [])
                ),
            },
            episode_id=episode_id,
        )
        return {
            "episode_id": episode_id,
            "target_id": episode["target_id"],
            "observation_id": observation_id,
            "bundle": bundle,
            "captured_mono": raw_frame["captured_mono"],
            "expires_at_mono": raw_frame["captured_mono"] + self.config.observation_ttl_s,
        }

    def zoom(
        self,
        *,
        episode_id: str,
        observation_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
        scale: float,
        raw: bool,
    ) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        if episode["state"] == "STATE_UNKNOWN":
            raise GuiError(OUTCOME_UNKNOWN, "episode state is unknown; close or recover explicitly")
        self._require_agent_control(episode["target_id"])
        self.ensure_events_open(episode["session_id"])
        observation = self._validate_latest_observation(episode_id, observation_id, action="zoom")
        assert observation is not None
        if not isinstance(x, int) or not isinstance(y, int) or not isinstance(width, int) or not isinstance(height, int):
            raise GuiError(SCHEMA_UNSUPPORTED, "zoom x/y/width/height must be integers")
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale <= 0:
            raise GuiError(SCHEMA_UNSUPPORTED, "zoom scale must be positive")
        if not isinstance(raw, bool):
            raise GuiError(SCHEMA_UNSUPPORTED, "zoom raw must be boolean")
        raw_frame = self.ledger.get_raw_frame(observation["raw_frame_id"])
        if raw_frame is None:
            raise GuiError(SENSOR_UNAVAILABLE, "raw frame is unavailable for zoom")
        parent_view = self.ledger.get_view(observation["view_id"])
        if parent_view is None:
            raise GuiError(STALE_OBSERVATION, "current view is unavailable for zoom")
        if observation.get("bundle_json"):
            try:
                current_bundle = json.loads(observation["bundle_json"])
            except Exception:
                current_bundle = self._bundle(observation)
        else:
            current_bundle = self._bundle(observation)
        current_bundle["stable"] = bool(observation["stable"]) if observation["stable"] is not None else None
        current_bundle["stability"] = current_bundle.get("stability")
        current_bundle["visual_purity"] = current_bundle.get("visual_purity", self.config.observation_visual_purity)
        previous_action = self.hub._previous_action(episode_id)
        budget_plan = self.budget.plan_for(episode_id)
        allow_ocr = True if budget_plan is None else bool(budget_plan.get("allow_ocr", True))
        zoomed = self.hub.zoom(
            episode_id=episode_id,
            raw_frame=raw_frame,
            parent_view=parent_view,
            observation=current_bundle,
            x=x,
            y=y,
            width=width,
            height=height,
            scale=float(scale),
            raw=raw,
            previous_action=previous_action,
            allow_ocr=allow_ocr,
        )
        bundle = zoomed["bundle"]
        new_observation_id = f"obs_{self.ledger.next_observation_seq():08d}"
        bundle["observation_id"] = new_observation_id
        self.budget.complete(episode_id, new_observation_id, bundle)
        view = zoomed["view"]
        new_observation = self.ledger.insert_observation(
            observation_id=new_observation_id,
            episode_id=episode_id,
            target_id=episode["target_id"],
            raw_frame_id=raw_frame["id"],
            view_id=view["id"],
            capture_seq=raw_frame["capture_seq"],
            captured_mono=raw_frame["captured_mono"],
            width=raw_frame["width"],
            height=raw_frame["height"],
            raw_hash=raw_frame["raw_hash"],
            blob_ref=raw_frame["blob_ref"],
            stable=observation["stable"],
            bundle=bundle,
            consume_previous_id=observation_id,
        )
        self.ledger.append_audit(
            "observation.zoom_published",
            {
                "observation_id": new_observation_id,
                "parent_observation_id": observation_id,
                "raw_frame_id": raw_frame["id"],
                "parent_view_id": parent_view["id"],
                "view_id": view["id"],
                "source_rect": view.get("transform", {}).get("source_rect"),
                "scale": view.get("transform", {}).get("scale"),
                "raw": raw,
                "view_hash": view.get("view_hash"),
                "visual_purity": bundle.get("visual_purity"),
            },
            episode_id=episode_id,
        )
        return {
            "episode_id": episode_id,
            "target_id": episode["target_id"],
            "observation_id": new_observation_id,
            "bundle": bundle,
            "view": view,
            "captured_mono": raw_frame["captured_mono"],
            "expires_at_mono": raw_frame["captured_mono"] + self.config.observation_ttl_s,
        }

    def _bundle(self, observation: dict[str, Any]) -> dict[str, Any]:
        geometry = {
            "space": "screen_px",
            "x": 0,
            "y": 0,
            "width": observation["width"],
            "height": observation["height"],
        }
        return {
            "schema_version": "gui.observation/v0",
            "observation_id": observation["id"],
            "episode_id": observation["episode_id"],
            "target_id": observation["target_id"],
            "visual_purity": "P0",
            "modalities": ["screen"],
            "sources": ["SCREEN_RAW"],
            "slots": [
                {
                    "sensor": "capture",
                    "kind": "image",
                    "ref": observation["blob_ref"],
                    "raw_frame_id": observation["raw_frame_id"],
                    "view_id": observation["view_id"],
                    "rendering": "raw",
                    "provenance": {
                        "source_class": "SCREEN_RAW",
                        "visual_purity": "P0",
                        "chain": ["capture"],
                    },
                    "geometry": geometry,
                    "tokens_estimate": 0,
                    "prio": 0,
                }
            ],
            "events": [],
            "control_hints": [],
        }

    def get_video_frame(self, *, episode_id: str, frame_id: str) -> dict[str, Any]:
        """Return one recent raw frame blob for the current multimodal episode.

        The Host uses this only to project the video frames returned by
        ``observe_multimodal``. The frame must be a raw frame belonging to this
        target and captured after the episode opened; no Host path or arbitrary
        blob id is accepted.
        """
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        self._require_agent_control(episode["target_id"])
        if not isinstance(frame_id, str) or not frame_id:
            raise GuiError(SCHEMA_UNSUPPORTED, "video.frame.get requires frame_id")
        frame = self.ledger.get_raw_frame(frame_id)
        if frame is None:
            raise GuiError(SCHEMA_UNSUPPORTED, "video frame is unknown")
        if frame["target_id"] != self.config.target_id:
            raise GuiError(POLICY_DENIED, "video frame belongs to another target")
        if float(frame.get("created_at") or 0.0) + 1e-6 < float(episode.get("created_at") or 0.0):
            raise GuiError(STALE_OBSERVATION, "video frame predates this episode")
        data = self.blobs.read(frame["blob_ref"])
        return {
            "frame_id": frame["id"],
            "raw_frame_id": frame["id"],
            "episode_id": episode_id,
            "target_id": frame["target_id"],
            "capture_seq": frame["capture_seq"],
            "captured_mono": frame["captured_mono"],
            "width": frame["width"],
            "height": frame["height"],
            "raw_hash": frame["raw_hash"],
            "blob_ref": frame["blob_ref"],
            "media_type": "image/png",
            "data_base64": base64.b64encode(data).decode("ascii"),
        }

    def get_blob(
        self,
        *,
        episode_id: str,
        observation_id: str,
        view_id: str,
        max_bytes: int | None = None,
    ) -> dict[str, Any]:
        episode = self.ledger.get_episode(episode_id)
        if episode is None or episode["state"] == "CLOSED":
            raise GuiError(STALE_OBSERVATION, "episode is not active")
        self._require_agent_control(episode["target_id"])
        observation = self.ledger.get_observation(observation_id)
        if observation is None or observation["episode_id"] != episode_id:
            raise GuiError(STALE_OBSERVATION, "observation is not part of this episode")
        if observation["state"] == "INVALID":
            raise GuiError(STALE_OBSERVATION, "observation is invalid")
        if observation["view_id"] != view_id:
            raise GuiError(STALE_OBSERVATION, "view does not belong to this observation")
        view = self.ledger.get_view(view_id)
        if view is not None and view["raw_frame_id"] != observation["raw_frame_id"]:
            raise GuiError(STALE_OBSERVATION, "view does not belong to this raw frame")
        blob_ref = view["blob_ref"] if view is not None else observation["blob_ref"]
        data = self.blobs.read(blob_ref)
        if max_bytes is not None and len(data) > int(max_bytes):
            raise GuiError(
                SCHEMA_UNSUPPORTED,
                "blob exceeds requested max_bytes",
                details={"bytes": len(data), "max_bytes": max_bytes},
            )
        payload = {
            "episode_id": episode_id,
            "observation_id": observation_id,
            "raw_frame_id": observation["raw_frame_id"],
            "view_id": view_id,
            "ref": blob_ref,
            "raw_hash": observation["raw_hash"],
            "media_type": "image/png",
            "bytes": len(data),
            "data_base64": base64.b64encode(data).decode("ascii"),
        }
        if view is not None:
            payload["view_hash"] = view["view_hash"]
            payload["rendering"] = view["rendering"]
            payload["width"] = view["width"]
            payload["height"] = view["height"]
            payload["transform"] = view.get("transform", {})
        return payload

    def health(self, *, probe_capture: bool = True) -> dict[str, Any]:
        target = self.config.target_id
        target_state = self._target_control(target)
        payload = {
            "protocol_version": PROTOCOL_VERSION,
            "version": "0.1.0-m5",
            "sidecar_version": "0.1.0-m5",
            "target_id": target,
            "target_states": self.ledger.target_states(),
            "capabilities": self.config.capabilities(),
            "emergency": {"socket": str(self.config.emergency_socket_path)},
        }
        if self.hub.registry is not None:
            payload["capabilities"]["registry"] = self.hub.registry.declarations()
        if target_state["control_state"] == "AGENT_ACTIVE":
            payload["capture_healthy"] = self.capture.health() if probe_capture else None
            payload["ocr_healthy"] = self.hub.ocr.health() if (self.config.ocr_enabled and probe_capture) else True
        else:
            payload["capture_healthy"] = False
            payload["ocr_healthy"] = False
            payload["human_control"] = target_state.get("reason")
        return payload
