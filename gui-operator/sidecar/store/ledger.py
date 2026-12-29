"""SQLite WAL/control ledger for the M0 sidecar.

The ledger is the sidecar's recovery truth.  A session becomes product-visible
truth only through the Host's tool results, but input is never dispatched until
the corresponding ActionIntent transition has been committed here.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from ..errors import GuiError, OUTCOME_UNKNOWN, SCHEMA_UNSUPPORTED


_FIELDS = {
    "state",
    "lease_id",
    "lease_epoch",
    "fencing_token",
    "not_after_mono",
    "decision_ref",
    "error_json",
    "final_outcome",
    "observation_id",
    "result_json",
    "safety_decision",
    "safety_rule",
}
_ACTION_STATES = {
    "RECEIVED",
    "VALIDATED",
    "POLICY_CHECKED",
    "LEASE_ACQUIRED",
    "PREPARED",
    "DISPATCHED",
    "RESULT_RECORDED",
    "DENIED",
    "FAILED_BEFORE_DISPATCH",
    "OUTCOME_UNKNOWN",
}
_EPISODE_STATES = {"ACTIVE", "STATE_UNKNOWN", "CLOSED"}
_TARGET_STATES = {"AGENT_ACTIVE", "TAKEOVER_REQUESTED", "AGENT_QUIESCED", "HUMAN_ACTIVE"}
_AUTONOMY = {"agent_only", "assisted_hint", "assisted_takeover"}


def _now() -> float:
    return time.time()


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(
            str(path), isolation_level=None, check_same_thread=False, timeout=30
        )
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS targets (
                    target_id TEXT PRIMARY KEY,
                    control_state TEXT NOT NULL DEFAULT 'AGENT_ACTIVE',
                    active_episode_id TEXT,
                    updated_at REAL NOT NULL,
                    reason TEXT
                );
                CREATE TABLE IF NOT EXISTS episodes (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    health TEXT NOT NULL DEFAULT 'HEALTHY',
                    controller_nonce TEXT NOT NULL,
                    config_version TEXT,
                    run_profile_json TEXT,
                    derived_from TEXT,
                    final_autonomy TEXT NOT NULL DEFAULT 'agent_only',
                    assistance_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    closed_at REAL,
                    closed_reason TEXT,
                    last_heartbeat_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observations (
                    id TEXT PRIMARY KEY,
                    episode_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    raw_frame_id TEXT NOT NULL,
                    view_id TEXT NOT NULL,
                    capture_seq INTEGER NOT NULL,
                    captured_mono REAL NOT NULL,
                    captured_wall REAL NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    raw_hash TEXT NOT NULL,
                    blob_ref TEXT NOT NULL,
                    stable INTEGER,
                    state TEXT NOT NULL,
                    consumed INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (episode_id) REFERENCES episodes(id)
                );
                CREATE TABLE IF NOT EXISTS action_intents (
                    id TEXT PRIMARY KEY,
                    client_action_id TEXT NOT NULL,
                    episode_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    observation_id TEXT,
                    action_json TEXT NOT NULL,
                    action_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    lease_id TEXT,
                    lease_epoch INTEGER,
                    fencing_token INTEGER,
                    not_after_mono REAL,
                    decision_ref TEXT,
                    error_json TEXT,
                    final_outcome TEXT,
                    result_json TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(episode_id, client_action_id),
                    FOREIGN KEY (episode_id) REFERENCES episodes(id)
                );
                CREATE TABLE IF NOT EXISTS assistance_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    source TEXT,
                    actor TEXT,
                    at REAL NOT NULL,
                    session_ref TEXT,
                    action_id TEXT,
                    approval_ref TEXT,
                    takeover_ref TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_assistance_episode ON assistance_events(episode_id, id);
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_ref TEXT PRIMARY KEY,
                    episode_id TEXT NOT NULL,
                    action_id TEXT,
                    action_hash TEXT NOT NULL,
                    session_id TEXT,
                    target_id TEXT,
                    tool_call_id TEXT,
                    decision TEXT,
                    outcome TEXT NOT NULL,
                    allowed_once INTEGER NOT NULL DEFAULT 0,
                    requested_at REAL,
                    decided_at REAL,
                    expires_at REAL,
                    consumed_at REAL,
                    token_hash TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_approvals_action ON approvals(action_id, approval_ref);
                CREATE TABLE IF NOT EXISTS budget_grants (
                    id TEXT PRIMARY KEY,
                    episode_id TEXT NOT NULL,
                    observation_id TEXT,
                    model_route TEXT,
                    allowance INTEGER NOT NULL,
                    allocation_json TEXT NOT NULL DEFAULT '{}',
                    caps_json TEXT NOT NULL DEFAULT '{}',
                    image_estimate INTEGER NOT NULL DEFAULT 0,
                    ocr_estimate INTEGER NOT NULL DEFAULT 0,
                    grounding_estimate INTEGER NOT NULL DEFAULT 0,
                    reserved INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    plan_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    released_at REAL,
                    release_reason TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_budget_episode ON budget_grants(episode_id, created_at);
                CREATE TABLE IF NOT EXISTS usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT,
                    session_id TEXT,
                    request_id TEXT,
                    provider TEXT,
                    model TEXT,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    cache_read_tokens INTEGER,
                    cache_write_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    total_tokens INTEGER,
                    budget_grant_id TEXT,
                    estimated_current_bundle INTEGER,
                    estimate_method TEXT,
                    source TEXT,
                    purpose TEXT,
                    received_at REAL NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_usage_episode ON usage_events(episode_id, id);
                CREATE TABLE IF NOT EXISTS event_bus_state (
                    session_id TEXT PRIMARY KEY,
                    max_seq INTEGER NOT NULL DEFAULT 0,
                    paused INTEGER NOT NULL DEFAULT 0,
                    paused_reason TEXT,
                    generation INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS event_bus_events (
                    event_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    source_class TEXT NOT NULL,
                    causation_id TEXT,
                    correlation_id TEXT,
                    coalesce_key TEXT,
                    protected INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    coalesced_count INTEGER NOT NULL DEFAULT 0,
                    target_id TEXT,
                    episode_id TEXT,
                    payload_ref TEXT,
                    cancelled INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(session_id, seq)
                );
                CREATE INDEX IF NOT EXISTS idx_events_session_seq ON event_bus_events(session_id, seq);
                CREATE TABLE IF NOT EXISTS event_bus_cursors (
                    session_id TEXT NOT NULL,
                    consumer_id TEXT NOT NULL,
                    cursor INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(session_id, consumer_id)
                );
                CREATE TABLE IF NOT EXISTS event_bus_drops (
                    session_id TEXT NOT NULL,
                    source_class TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(session_id, source_class)
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT,
                    action_id TEXT,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS raw_frames (
                    id TEXT PRIMARY KEY,
                    target_id TEXT NOT NULL,
                    display_id TEXT NOT NULL,
                    capture_seq INTEGER NOT NULL,
                    time_start REAL NOT NULL,
                    time_end REAL NOT NULL,
                    captured_mono REAL NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    scale_factor REAL NOT NULL,
                    topology_revision INTEGER NOT NULL,
                    blob_ref TEXT NOT NULL,
                    raw_hash TEXT NOT NULL,
                    sensor TEXT NOT NULL,
                    sensor_version TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS views (
                    id TEXT PRIMARY KEY,
                    raw_frame_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    episode_id TEXT,
                    rendering TEXT NOT NULL,
                    blob_ref TEXT NOT NULL,
                    view_hash TEXT NOT NULL,
                    width INTEGER NOT NULL,
                    height INTEGER NOT NULL,
                    transform_json TEXT NOT NULL,
                    overlay_manifest_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    algorithm_version TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS raw_frame_ocr (
                    raw_frame_id TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    truncated INTEGER NOT NULL,
                    omitted_count INTEGER NOT NULL,
                    provenance_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_obs_latest
                    ON observations(episode_id, captured_mono DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_views_raw
                    ON views(raw_frame_id);
                CREATE INDEX IF NOT EXISTS idx_intent_state
                    ON action_intents(state, updated_at);
                """
            )
            columns = {
                row["name"]
                for row in self.conn.execute("PRAGMA table_info(action_intents)").fetchall()
            }
            if "result_json" not in columns:
                self.conn.execute("ALTER TABLE action_intents ADD COLUMN result_json TEXT")
            if "approval_ref" not in columns:
                self.conn.execute("ALTER TABLE action_intents ADD COLUMN approval_ref TEXT")
            if "safety_decision" not in columns:
                self.conn.execute("ALTER TABLE action_intents ADD COLUMN safety_decision TEXT")
            if "safety_rule" not in columns:
                self.conn.execute("ALTER TABLE action_intents ADD COLUMN safety_rule TEXT")
            observation_columns = {
                row["name"]
                for row in self.conn.execute("PRAGMA table_info(observations)").fetchall()
            }
            if "bundle_json" not in observation_columns:
                self.conn.execute("ALTER TABLE observations ADD COLUMN bundle_json TEXT")
            event_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(event_bus_events)").fetchall()}
            for column, ddl in (
                ("target_id", "ALTER TABLE event_bus_events ADD COLUMN target_id TEXT"),
                ("episode_id", "ALTER TABLE event_bus_events ADD COLUMN episode_id TEXT"),
                ("payload_ref", "ALTER TABLE event_bus_events ADD COLUMN payload_ref TEXT"),
                ("cancelled", "ALTER TABLE event_bus_events ADD COLUMN cancelled INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in event_columns:
                    self.conn.execute(ddl)
            state_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(event_bus_state)").fetchall()}
            if "generation" not in state_columns:
                self.conn.execute("ALTER TABLE event_bus_state ADD COLUMN generation INTEGER NOT NULL DEFAULT 1")
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('epoch','0')"
            )
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('capture_seq','0')"
            )
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('action_seq','0')"
            )
            existing_observation_seq = self.conn.execute(
                "SELECT value FROM meta WHERE key='observation_seq'"
            ).fetchone()
            if existing_observation_seq is None:
                max_capture = self.conn.execute(
                    "SELECT COALESCE(MAX(capture_seq),0) AS value FROM observations"
                ).fetchone()["value"]
                self.conn.execute(
                    "INSERT INTO meta(key,value) VALUES('observation_seq',?)",
                    (str(max_capture),),
                )
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('view_seq','0')"
            )

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # -- metadata ---------------------------------------------------------
    def _incr(self, key: str) -> int:
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT value FROM meta WHERE key=?", (key,)
            ).fetchone()
            value = int(row["value"]) + 1 if row else 1
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            return value

    def next_epoch(self) -> int:
        return self._incr("epoch")

    def next_capture_seq(self) -> int:
        return self._incr("capture_seq")

    def next_observation_seq(self) -> int:
        return self._incr("observation_seq")

    def next_view_seq(self) -> int:
        return self._incr("view_seq")

    def _next_action_seq(self) -> int:
        return self._incr("action_seq")

    def max_capture_seq(self) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(capture_seq),0) AS value FROM observations"
            ).fetchone()
            raw = self.conn.execute(
                "SELECT COALESCE(MAX(capture_seq),0) AS value FROM raw_frames"
            ).fetchone()
        return max(int(row["value"]), int(raw["value"]))

    # -- episodes and targets --------------------------------------------
    def create_episode(
        self,
        episode_id: str,
        target_id: str,
        session_id: str,
        controller_nonce: str,
        config_version: str | None,
        run_profile: dict[str, Any] | None,
        derived_from: str | None = None,
        final_autonomy: str = "agent_only",
    ) -> dict[str, Any]:
        if final_autonomy not in _AUTONOMY:
            raise ValueError(f"invalid final autonomy {final_autonomy}")
        now = _now()
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO targets(target_id,control_state,active_episode_id,updated_at,reason) "
                "VALUES(?, 'AGENT_ACTIVE', NULL, ?, NULL) "
                "ON CONFLICT(target_id) DO NOTHING",
                (target_id, now),
            )
            self.conn.execute(
                "INSERT INTO episodes(id,session_id,target_id,state,controller_nonce,"
                "config_version,run_profile_json,derived_from,final_autonomy,created_at,last_heartbeat_at) "
                "VALUES(?,?,?,'ACTIVE',?,?,?,?,?,?,?)",
                (
                    episode_id,
                    session_id,
                    target_id,
                    controller_nonce,
                    config_version,
                    json.dumps(run_profile, sort_keys=True)
                    if run_profile is not None
                    else None,
                    derived_from,
                    final_autonomy,
                    now,
                    now,
                ),
            )
            self.conn.execute(
                "UPDATE targets SET active_episode_id=?, updated_at=? WHERE target_id=?",
                (episode_id, now, target_id),
            )
        return self.get_episode(episode_id)

    def get_episode(self, episode_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM episodes WHERE id=?", (episode_id,)
            ).fetchone()
        return dict(row) if row else None

    def active_episode(self, target_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM episodes WHERE target_id=? AND state IN ('ACTIVE','STATE_UNKNOWN') "
                "ORDER BY created_at DESC LIMIT 1",
                (target_id,),
            ).fetchone()
        return dict(row) if row else None

    def active_episode_for_targets(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM episodes WHERE state IN ('ACTIVE','STATE_UNKNOWN')"
            ).fetchall()
        return [dict(r) for r in rows]

    def latest_fork_source_episode(self, target_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM episodes WHERE target_id=? AND closed_reason='FORKED_TO_NEW_SESSION' "
                "ORDER BY closed_at DESC LIMIT 1",
                (target_id,),
            ).fetchone()
        return dict(row) if row else None

    def latest_episode_for_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM episodes WHERE session_id=? ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return dict(row) if row else None

    def active_episode_for_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM episodes WHERE session_id=? AND state IN ('ACTIVE','STATE_UNKNOWN') "
                "ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return dict(row) if row else None

    def update_episode(
        self,
        episode_id: str,
        *,
        state: str | None = None,
        health: str | None = None,
        controller_nonce: str | None = None,
        final_autonomy: str | None = None,
        assistance: list[dict[str, Any]] | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if state is not None:
            if state not in _EPISODE_STATES:
                raise ValueError(f"invalid episode state {state}")
            fields.append("state=?")
            values.append(state)
        if health is not None:
            fields.append("health=?")
            values.append(health)
        if controller_nonce is not None:
            fields.append("controller_nonce=?")
            values.append(controller_nonce)
        if final_autonomy is not None:
            fields.append("final_autonomy=?")
            values.append(final_autonomy)
        if assistance is not None:
            fields.append("assistance_json=?")
            values.append(json.dumps(assistance, sort_keys=True))
        if not fields:
            return
        fields.append("last_heartbeat_at=?")
        values.append(_now())
        values.append(episode_id)
        with self._lock, self.conn:
            self.conn.execute(
                f"UPDATE episodes SET {', '.join(fields)} WHERE id=?", values
            )

    def close_episode(self, episode_id: str, reason: str) -> dict[str, Any] | None:
        now = _now()
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT target_id, state FROM episodes WHERE id=?", (episode_id,)
            ).fetchone()
            if row is None:
                return None
            if row["state"] != "CLOSED":
                self.conn.execute(
                    "UPDATE episodes SET state='CLOSED', closed_at=?, closed_reason=?, "
                    "last_heartbeat_at=? WHERE id=?",
                    (now, reason, now, episode_id),
                )
            self.conn.execute(
                "UPDATE targets SET active_episode_id=NULL, updated_at=? "
                "WHERE target_id=? AND active_episode_id=?",
                (now, row["target_id"], episode_id),
            )
            self.conn.execute(
                "UPDATE observations SET state='INVALID', consumed=1 WHERE episode_id=?",
                (episode_id,),
            )
        return self.get_episode(episode_id)

    def heartbeat(self, episode_id: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE episodes SET last_heartbeat_at=? WHERE id=? AND state != 'CLOSED'",
                (_now(), episode_id),
            )

    def close_expired_controllers(self, ttl_s: float) -> list[str]:
        cutoff = _now() - ttl_s
        with self._lock, self.conn:
            rows = self.conn.execute(
                "SELECT id,target_id FROM episodes WHERE state IN ('ACTIVE','STATE_UNKNOWN') "
                "AND last_heartbeat_at < ?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                self.conn.execute(
                    "UPDATE episodes SET state='CLOSED', closed_at=?, closed_reason='CONTROLLER_LOST' "
                    "WHERE id=?",
                    (_now(), row["id"]),
                )
                self.conn.execute(
                    "UPDATE targets SET active_episode_id=NULL, updated_at=? "
                    "WHERE target_id=? AND active_episode_id=?",
                    (_now(), row["target_id"], row["id"]),
                )
                self.conn.execute(
                    "UPDATE observations SET state='INVALID', consumed=1 WHERE episode_id=?",
                    (row["id"],),
                )
        return [row["id"] for row in rows]

    def set_target_control(self, target_id: str, state: str, reason: str) -> None:
        if state not in _TARGET_STATES:
            raise ValueError(f"invalid target state {state}")
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO targets(target_id,control_state,active_episode_id,updated_at,reason) "
                "VALUES(?,?,NULL,?,?) "
                "ON CONFLICT(target_id) DO UPDATE SET control_state=excluded.control_state, "
                "updated_at=excluded.updated_at, reason=excluded.reason",
                (target_id, state, _now(), reason),
            )

    def get_target(self, target_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM targets WHERE target_id=?", (target_id,)
            ).fetchone()
        return dict(row) if row else None

    def target_states(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT t.target_id,t.control_state,t.active_episode_id,t.reason,e.session_id "
                "FROM targets t LEFT JOIN episodes e ON e.id=t.active_episode_id"
            ).fetchall()
        return [dict(r) for r in rows]

    # -- immutable raw frames, views and OCR ---------------------------------
    def insert_raw_frame(
        self,
        *,
        raw_frame_id: str,
        target_id: str,
        display_id: str,
        capture_seq: int,
        time_start: float,
        time_end: float,
        captured_mono: float,
        width: int,
        height: int,
        scale_factor: float,
        topology_revision: int,
        blob_ref: str,
        raw_hash: str,
        sensor: str,
        sensor_version: str,
    ) -> dict[str, Any]:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO raw_frames(id,target_id,display_id,capture_seq,time_start,time_end,"
                "captured_mono,width,height,scale_factor,topology_revision,blob_ref,raw_hash,"
                "sensor,sensor_version,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    raw_frame_id,
                    target_id,
                    display_id,
                    capture_seq,
                    time_start,
                    time_end,
                    captured_mono,
                    width,
                    height,
                    scale_factor,
                    topology_revision,
                    blob_ref,
                    raw_hash,
                    sensor,
                    sensor_version,
                    _now(),
                ),
            )
        row = self.get_raw_frame(raw_frame_id)
        assert row is not None
        return row

    def get_raw_frame(self, raw_frame_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM raw_frames WHERE id=?", (raw_frame_id,)
            ).fetchone()
        return dict(row) if row else None

    def insert_view(
        self,
        *,
        view_id: str,
        raw_frame_id: str,
        target_id: str,
        episode_id: str | None,
        rendering: str,
        blob_ref: str,
        view_hash: str,
        width: int,
        height: int,
        transform: dict[str, Any],
        overlay_manifest: dict[str, Any],
        provenance: dict[str, Any],
        algorithm_version: str,
    ) -> dict[str, Any]:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO views(id,raw_frame_id,target_id,episode_id,rendering,blob_ref,"
                "view_hash,width,height,transform_json,overlay_manifest_json,provenance_json,"
                "algorithm_version,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    view_id,
                    raw_frame_id,
                    target_id,
                    episode_id,
                    rendering,
                    blob_ref,
                    view_hash,
                    width,
                    height,
                    json.dumps(transform, sort_keys=True),
                    json.dumps(overlay_manifest, sort_keys=True),
                    json.dumps(provenance, sort_keys=True),
                    algorithm_version,
                    _now(),
                ),
            )
        row = self.get_view(view_id)
        assert row is not None
        return row

    def get_view(self, view_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM views WHERE id=?", (view_id,)
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        try:
            result["transform"] = json.loads(result.pop("transform_json"))
        except Exception:
            result["transform"] = {}
        try:
            result["overlay_manifest"] = json.loads(result.pop("overlay_manifest_json"))
        except Exception:
            result["overlay_manifest"] = {}
        try:
            result["provenance"] = json.loads(result.pop("provenance_json"))
        except Exception:
            result["provenance"] = {}
        return result

    def insert_raw_frame_ocr(
        self,
        *,
        raw_frame_id: str,
        model: str,
        model_version: str,
        params: dict[str, Any],
        items: list[dict[str, Any]],
        truncated: bool,
        omitted_count: int,
        provenance: dict[str, Any],
    ) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO raw_frame_ocr(raw_frame_id,model,model_version,params_json,"
                "items_json,truncated,omitted_count,provenance_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    raw_frame_id,
                    model,
                    model_version,
                    json.dumps(params, sort_keys=True),
                    json.dumps(items, sort_keys=True),
                    int(truncated),
                    omitted_count,
                    json.dumps(provenance, sort_keys=True),
                    _now(),
                ),
            )

    def get_raw_frame_ocr(self, raw_frame_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM raw_frame_ocr WHERE raw_frame_id=?", (raw_frame_id,)
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        for key, converted in (("params_json", "params"), ("items_json", "items"), ("provenance_json", "provenance")):
            try:
                result[converted] = json.loads(result.pop(key))
            except Exception:
                result[converted] = [] if converted == "items" else {}
        result["truncated"] = bool(result.get("truncated"))
        provenance = result.get("provenance", {})
        result["dropped"] = bool(provenance.get("dropped", False))
        result["drop_reason"] = provenance.get("drop_reason")
        result["visual_purity"] = provenance.get("visual_purity", "P1")
        return result

    def latest_recorded_action(self, episode_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM action_intents WHERE episode_id=? AND state='RESULT_RECORDED' "
                "ORDER BY updated_at DESC, id DESC LIMIT 1",
                (episode_id,),
            ).fetchone()
        return dict(row) if row else None

    # -- observations -----------------------------------------------------
    def insert_observation(
        self,
        observation_id: str,
        episode_id: str,
        target_id: str,
        raw_frame_id: str,
        view_id: str,
        capture_seq: int,
        captured_mono: float,
        width: int,
        height: int,
        raw_hash: str,
        blob_ref: str,
        stable: bool | None,
        bundle: dict[str, Any] | None = None,
        consume_previous_id: str | None = None,
    ) -> dict[str, Any]:
        now_wall = _now()
        with self._lock, self.conn:
            if consume_previous_id is not None:
                self.conn.execute(
                    "UPDATE observations SET consumed=1, state='CONSUMED' "
                    "WHERE id=? AND episode_id=? AND state='ACTIVE'",
                    (consume_previous_id, episode_id),
                )
            self.conn.execute(
                "INSERT INTO observations(id,episode_id,target_id,raw_frame_id,view_id,"
                "capture_seq,captured_mono,captured_wall,width,height,raw_hash,blob_ref,"
                "stable,state,bundle_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    observation_id,
                    episode_id,
                    target_id,
                    raw_frame_id,
                    view_id,
                    capture_seq,
                    captured_mono,
                    now_wall,
                    width,
                    height,
                    raw_hash,
                    blob_ref,
                    None if stable is None else int(stable),
                    "ACTIVE",
                    json.dumps(bundle, sort_keys=True) if bundle is not None else None,
                ),
            )
        got = self.get_observation(observation_id)
        assert got is not None
        return got

    def get_observation(self, observation_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM observations WHERE id=?", (observation_id,)
            ).fetchone()
        return dict(row) if row else None

    def latest_observation(self, episode_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM observations WHERE episode_id=? AND state='ACTIVE' "
                "ORDER BY captured_mono DESC, id DESC LIMIT 1",
                (episode_id,),
            ).fetchone()
        return dict(row) if row else None

    def consume_observation(self, episode_id: str, observation_id: str) -> bool:
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE observations SET consumed=1, state='CONSUMED' "
                "WHERE id=? AND episode_id=? AND consumed=0 AND state='ACTIVE'",
                (observation_id, episode_id),
            )
            return cur.rowcount == 1

    def invalidate_observations(self, episode_id: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE observations SET state='INVALID', consumed=1 WHERE episode_id=?",
                (episode_id,),
            )

    # -- action intents ---------------------------------------------------
    def next_action_id(self) -> str:
        return f"act_{self._next_action_seq():08d}"

    def insert_intent(
        self,
        action_id: str,
        client_action_id: str,
        episode_id: str,
        target_id: str,
        observation_id: str,
        action: dict[str, Any],
        action_hash: str,
    ) -> dict[str, Any]:
        now = _now()
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO action_intents(id,client_action_id,episode_id,target_id,"
                "observation_id,action_json,action_hash,state,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,'RECEIVED',?,?)",
                (
                    action_id,
                    client_action_id,
                    episode_id,
                    target_id,
                    observation_id,
                    json.dumps(action, sort_keys=True, separators=(",", ":")),
                    action_hash,
                    now,
                    now,
                ),
            )
        got = self.get_intent(action_id)
        assert got is not None
        return got

    def get_intent(self, action_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM action_intents WHERE id=?", (action_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_intent_by_client(
        self, episode_id: str, client_action_id: str
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM action_intents WHERE episode_id=? AND client_action_id=?",
                (episode_id, client_action_id),
            ).fetchone()
        return dict(row) if row else None

    def mark_dispatched(self, action_id: str, observation_id: str) -> None:
        """Atomically consume the observation and cross the dispatch boundary.

        DISPATCHED is committed before the executor is called.  If this
        transaction fails, no input is sent.
        """
        now = _now()
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT state FROM action_intents WHERE id=?", (action_id,)
            ).fetchone()
            if row is None or row["state"] != "PREPARED":
                raise GuiError("STALE_LEASE", "action is not prepared for dispatch")
            cur = self.conn.execute(
                "UPDATE observations SET consumed=1, state='CONSUMED' "
                "WHERE id=? AND consumed=0 AND state='ACTIVE'",
                (observation_id,),
            )
            if cur.rowcount != 1:
                raise GuiError("STALE_OBSERVATION", "observation was already consumed or invalidated")
            self.conn.execute(
                "UPDATE action_intents SET state='DISPATCHED', updated_at=? WHERE id=? AND state='PREPARED'",
                (now, action_id),
            )

    def update_intent(self, action_id: str, **fields: Any) -> None:
        unknown = set(fields) - _FIELDS
        if unknown:
            raise ValueError(f"unknown action intent fields: {sorted(unknown)}")
        if "state" in fields and fields["state"] not in _ACTION_STATES:
            raise ValueError(f"invalid action intent state {fields['state']}")
        if not fields:
            return
        assignments = ", ".join(f"{key}=?" for key in fields)
        values = list(fields.values()) + [_now(), action_id]
        with self._lock, self.conn:
            self.conn.execute(
                f"UPDATE action_intents SET {assignments}, updated_at=? WHERE id=?",
                values,
            )

    def recover_incomplete_intents(self) -> list[dict[str, Any]]:
        """Mark crash-window intents before a new request is served.

        PREPARED and DISPATCHED had reached the side effect boundary, so a
        missing terminal result is OUTCOME_UNKNOWN.  LEASE_ACQUIRED had not yet
        crossed that boundary and is conservatively failed before dispatch.
        """
        changed: list[dict[str, Any]] = []
        with self._lock, self.conn:
            rows = self.conn.execute(
                "SELECT * FROM action_intents WHERE state IN "
                "('LEASE_ACQUIRED','PREPARED','DISPATCHED')"
            ).fetchall()
            for row in rows:
                if row["state"] in ("PREPARED", "DISPATCHED"):
                    new_state = "OUTCOME_UNKNOWN"
                    error = {
                        "code": OUTCOME_UNKNOWN,
                        "reason": "sidecar restarted after the dispatch boundary",
                        "severity": "error",
                        "retryable": False,
                        "zero_input_required": False,
                    }
                else:
                    new_state = "FAILED_BEFORE_DISPATCH"
                    error = {
                        "code": "STALE_LEASE",
                        "reason": "sidecar restarted before dispatch preparation completed",
                        "severity": "error",
                        "retryable": True,
                        "zero_input_required": True,
                    }
                self.conn.execute(
                    "UPDATE action_intents SET state=?, error_json=?, updated_at=? WHERE id=?",
                    (new_state, json.dumps(error, sort_keys=True), _now(), row["id"]),
                )
                if new_state == "OUTCOME_UNKNOWN":
                    self.conn.execute(
                        "UPDATE episodes SET state='STATE_UNKNOWN', health='STATE_UNKNOWN' "
                        "WHERE id=? AND state='ACTIVE'",
                        (row["episode_id"],),
                    )
                changed.append(
                    dict(row)
                    | {
                        "prior_state": row["state"],
                        "state": new_state,
                        "error_json": json.dumps(error),
                    }
                )
        return changed

    # -- approvals and assistance ----------------------------------------
    def record_approval(
        self,
        *,
        approval_ref: str,
        episode_id: str,
        action_id: str,
        action_hash: str,
        session_id: str | None,
        target_id: str | None,
        tool_call_id: str | None,
        decision: str,
        outcome: str,
        allowed_once: bool,
        requested_at: float | None,
        decided_at: float | None,
        expires_at: float | None,
        token_hash: str | None,
        payload: dict[str, Any] | None = None,
        assistance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if outcome not in ("allowed-once", "rejected", "cancelled", "unavailable"):
            raise ValueError(f"invalid approval outcome {outcome}")
        now = _now()
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO approvals(approval_ref,episode_id,action_id,action_hash,session_id,target_id,"
                "tool_call_id,decision,outcome,allowed_once,requested_at,decided_at,expires_at,token_hash,payload_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    approval_ref, episode_id, action_id, action_hash, session_id, target_id,
                    tool_call_id, decision, outcome, int(allowed_once), requested_at, decided_at,
                    expires_at, token_hash, json.dumps(payload or {}, sort_keys=True),
                ),
            )
            self.conn.execute("UPDATE action_intents SET approval_ref=?, updated_at=? WHERE id=?",
                              (approval_ref, now, action_id))
            if assistance is not None:
                kind = assistance.get("kind")
                if kind not in ("HUMAN_APPROVAL", "HUMAN_HINT", "HUMAN_ACTION", "HUMAN_TAKEOVER"):
                    raise ValueError(f"invalid assistance kind {kind}")
                self.conn.execute(
                    "INSERT INTO assistance_events(episode_id,kind,source,actor,at,session_ref,action_id,approval_ref,takeover_ref,payload_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        episode_id, kind, assistance.get("source", "host_safety"),
                        assistance.get("actor", "approval"), now, session_id, action_id,
                        approval_ref, assistance.get("takeover_ref"),
                        json.dumps(assistance.get("payload", {}), sort_keys=True),
                    ),
                )
                episode = self.conn.execute("SELECT final_autonomy FROM episodes WHERE id=?", (episode_id,)).fetchone()
                current = episode["final_autonomy"] if episode is not None else "agent_only"
                if kind in ("HUMAN_ACTION", "HUMAN_TAKEOVER"):
                    autonomy = "assisted_takeover"
                elif kind == "HUMAN_HINT":
                    autonomy = "assisted_takeover" if current == "assisted_takeover" else "assisted_hint"
                else:
                    autonomy = current
                self.conn.execute(
                    "UPDATE episodes SET final_autonomy=? WHERE id=?", (autonomy, episode_id)
                )
        return self.get_approval(action_id=action_id)

    def get_approval(self, *, action_id: str | None = None, approval_ref: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            if approval_ref is not None:
                row = self.conn.execute("SELECT * FROM approvals WHERE approval_ref=?", (approval_ref,)).fetchone()
            else:
                row = self.conn.execute(
                    "SELECT * FROM approvals WHERE action_id=? ORDER BY rowid DESC LIMIT 1", (action_id,)
                ).fetchone()
        return dict(row) if row else None

    def consume_approval(self, action_id: str, action_hash: str, token_hash: str | None) -> tuple[bool, str]:
        now = _now()
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT * FROM approvals WHERE action_id=? ORDER BY rowid DESC LIMIT 1", (action_id,)
            ).fetchone()
            if row is None:
                return False, "approval_ref_missing"
            if row["action_hash"] != action_hash:
                return False, "approval_action_hash_mismatch"
            if row["outcome"] != "allowed-once" or not row["allowed_once"]:
                return False, "approval_not_allowed_once"
            if row["consumed_at"] is not None:
                return False, "approval_replayed"
            if row["expires_at"] is not None and row["expires_at"] < now:
                return False, "approval_expired"
            if row["token_hash"] != token_hash:
                return False, "approval_token_mismatch"
            self.conn.execute(
                "UPDATE approvals SET consumed_at=? WHERE approval_ref=? AND consumed_at IS NULL",
                (now, row["approval_ref"]),
            )
        return True, "consumed"

    def rebuild_final_autonomy(self) -> int:
        """Rebuild every episode autonomy from durable assistance events."""
        changed = 0
        with self._lock, self.conn:
            for row in self.conn.execute("SELECT id,final_autonomy FROM episodes").fetchall():
                kinds = [event["kind"] for event in self.conn.execute(
                    "SELECT kind FROM assistance_events WHERE episode_id=?", (row["id"],)
                ).fetchall()]
                autonomy = "agent_only"
                if any(kind in ("HUMAN_ACTION", "HUMAN_TAKEOVER") for kind in kinds):
                    autonomy = "assisted_takeover"
                elif any(kind == "HUMAN_HINT" for kind in kinds):
                    autonomy = "assisted_hint"
                if autonomy != row["final_autonomy"]:
                    self.conn.execute("UPDATE episodes SET final_autonomy=? WHERE id=?", (autonomy, row["id"]))
                    changed += 1
            self.conn.execute(
                "UPDATE episodes SET assistance_json=COALESCE((SELECT json_group_array(json_object('kind',kind,'actor',actor,'at',at,'payload',json(payload_json))) FROM assistance_events WHERE episode_id=episodes.id),'[]')"
            )
        return changed

    def append_assistance_event(
        self,
        *,
        episode_id: str,
        kind: str,
        source: str,
        actor: str,
        payload: dict[str, Any] | None = None,
        session_ref: str | None = None,
        action_id: str | None = None,
        approval_ref: str | None = None,
        takeover_ref: str | None = None,
    ) -> dict[str, Any]:
        if kind not in ("HUMAN_APPROVAL", "HUMAN_HINT", "HUMAN_ACTION", "HUMAN_TAKEOVER"):
            raise ValueError(f"invalid assistance kind {kind}")
        now = _now()
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO assistance_events(episode_id,kind,source,actor,at,session_ref,action_id,approval_ref,takeover_ref,payload_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (episode_id, kind, source, actor, now, session_ref, action_id, approval_ref, takeover_ref, json.dumps(payload or {}, sort_keys=True)),
            )
            episode = self.conn.execute("SELECT final_autonomy FROM episodes WHERE id=?", (episode_id,)).fetchone()
            current = episode["final_autonomy"] if episode is not None else "agent_only"
            if kind in ("HUMAN_ACTION", "HUMAN_TAKEOVER"):
                autonomy = "assisted_takeover"
            elif kind == "HUMAN_HINT":
                autonomy = "assisted_takeover" if current == "assisted_takeover" else "assisted_hint"
            else:
                autonomy = current
            self.conn.execute(
                "UPDATE episodes SET final_autonomy=?, assistance_json=(SELECT json_group_array(json_object('kind',kind,'actor',actor,'at',at,'payload',json(payload_json))) FROM assistance_events WHERE episode_id=?) WHERE id=?",
                (autonomy, episode_id, episode_id),
            )
        return self.same_episode_assistance(episode_id)[-1]

    def same_episode_assistance(self, episode_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM assistance_events WHERE episode_id=? ORDER BY id", (episode_id,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
            result.append(item)
        return result

    def final_autonomy(self, episode_id: str) -> str:
        with self._lock:
            row = self.conn.execute("SELECT final_autonomy FROM episodes WHERE id=?", (episode_id,)).fetchone()
        return row["final_autonomy"] if row is not None else "agent_only"

    # -- M3 budget and usage ---------------------------------------------
    def create_budget_grant(
        self,
        *,
        grant_id: str,
        episode_id: str,
        model_route: str | None,
        allowance: int,
        allocation: dict[str, Any],
        caps: dict[str, Any],
        image_estimate: int,
        ocr_estimate: int,
        grounding_estimate: int,
        reserved: int,
        status: str,
        plan: dict[str, Any],
    ) -> dict[str, Any]:
        now = _now()
        with self._lock, self.conn:
            # A new grant supersedes an uncommitted previous grant atomically.
            self.conn.execute(
                "UPDATE budget_grants SET status='released', released_at=?, release_reason='superseded' "
                "WHERE episode_id=? AND status='pending'",
                (now, episode_id),
            )
            self.conn.execute(
                "INSERT INTO budget_grants(id,episode_id,model_route,allowance,allocation_json,caps_json,"
                "image_estimate,ocr_estimate,grounding_estimate,reserved,status,plan_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    grant_id, episode_id, model_route, allowance, json.dumps(allocation, sort_keys=True),
                    json.dumps(caps, sort_keys=True), image_estimate, ocr_estimate, grounding_estimate,
                    reserved, status, json.dumps(plan, sort_keys=True), now,
                ),
            )
        return self.get_budget_grant(grant_id)

    def get_budget_grant(self, grant_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM budget_grants WHERE id=?", (grant_id,)).fetchone()
        return dict(row) if row else None

    def pending_budget(self, episode_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM budget_grants WHERE episode_id=? AND status='pending' ORDER BY created_at DESC LIMIT 1",
                (episode_id,),
            ).fetchone()
        return dict(row) if row else None

    def complete_budget(self, grant_id: str, *, observation_id: str, plan: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE budget_grants SET observation_id=?, status='reserved', plan_json=? WHERE id=? AND status='pending'",
                (observation_id, json.dumps(plan, sort_keys=True), grant_id),
            )
        return self.get_budget_grant(grant_id)

    def release_budgets(self, episode_id: str, reason: str) -> int:
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE budget_grants SET status='released', released_at=?, release_reason=? "
                "WHERE episode_id=? AND status IN ('pending','reserved')",
                (_now(), reason, episode_id),
            )
            return cur.rowcount

    def release_all_budgets(self, reason: str) -> int:
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE budget_grants SET status='released', released_at=?, release_reason=? "
                "WHERE status IN ('pending','reserved')",
                (_now(), reason),
            )
            return cur.rowcount

    def latest_budget(self, episode_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM budget_grants WHERE episode_id=? ORDER BY created_at DESC LIMIT 1",
                (episode_id,),
            ).fetchone()
        return dict(row) if row else None

    def record_usage(
        self,
        *,
        episode_id: str | None,
        session_id: str | None,
        provider: str | None,
        model: str | None,
        usage: dict[str, Any] | None,
        budget_grant_id: str | None = None,
        estimated_current_bundle: int | None = None,
        estimate_method: str | None = None,
        source: str = "assistant/message",
        purpose: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now()
        values = usage or {}
        def as_int(key: str) -> int | None:
            value = values.get(key)
            return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        with self._lock, self.conn:
            cur = self.conn.execute(
                "INSERT INTO usage_events(episode_id,session_id,provider,model,input_tokens,output_tokens,"
                "cache_read_tokens,cache_write_tokens,reasoning_tokens,total_tokens,budget_grant_id,"
                "estimated_current_bundle,estimate_method,source,purpose,received_at,payload_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    episode_id, session_id, provider, model, as_int("inputTokens"), as_int("outputTokens"),
                    as_int("cacheReadTokens"), as_int("cacheWriteTokens"), as_int("reasoningTokens"),
                    as_int("totalTokens"), budget_grant_id, estimated_current_bundle, estimate_method,
                    source, purpose, now, json.dumps(payload or {"usage": values, "null_usage": usage is None}, sort_keys=True),
                ),
            )
        row = self.conn.execute("SELECT * FROM usage_events WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row) if row else {}

    def usage_events(self, episode_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM usage_events WHERE episode_id=? ORDER BY id", (episode_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def budget_summary(self, episode_id: str) -> dict[str, Any]:
        grant = self.latest_budget(episode_id)
        usage = self.usage_events(episode_id)
        input_tokens = sum(int(row.get("input_tokens") or 0) for row in usage)
        output_tokens = sum(int(row.get("output_tokens") or 0) for row in usage)
        return {
            "episode_id": episode_id,
            "grant": grant,
            "usage_records": len(usage),
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens},
            "usage_missing": sum(1 for row in usage if row.get("input_tokens") is None or row.get("output_tokens") is None),
        }

    # -- M3 EventBus ------------------------------------------------------
    def _event_state_locked(self, session_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM event_bus_state WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            now = _now()
            self.conn.execute(
                "INSERT INTO event_bus_state(session_id,max_seq,paused,paused_reason,updated_at) VALUES(?,0,0,NULL,?)",
                (session_id, now),
            )
            row = self.conn.execute("SELECT * FROM event_bus_state WHERE session_id=?", (session_id,)).fetchone()
        return dict(row)

    def _event_pending_locked(self, session_id: str) -> int:
        min_cursor = self.conn.execute(
            "SELECT MIN(cursor) AS c FROM event_bus_cursors WHERE session_id=?", (session_id,)
        ).fetchone()
        after = int(min_cursor["c"]) if min_cursor and min_cursor["c"] is not None else 0
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM event_bus_events WHERE session_id=? AND seq>? AND cancelled=0", (session_id, after)
        ).fetchone()
        return int(row["n"])

    def append_event(
        self, *, session_id: str, kind: str, source_class: str, priority: str,
        payload: dict[str, Any] | None = None, event_id: str | None = None,
        causation_id: str | None = None, correlation_id: str | None = None,
        coalesce_key: str | None = None, protected: bool = False, queue_limit: int = 256,
        target_id: str | None = None, episode_id: str | None = None, payload_ref: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        with self._lock, self.conn:
            state = self._event_state_locked(session_id)
            if event_id is not None:
                existing = self.conn.execute("SELECT * FROM event_bus_events WHERE event_id=?", (event_id,)).fetchone()
                if existing is not None:
                    row = dict(existing)
                    return {"accepted": True, "duplicate": True, "sequence": row["seq"], "event_id": row["event_id"],
                            "paused": bool(state["paused"]), "coalesced": False}
            if state["paused"]:
                if protected:
                    return {"accepted": False, "dropped": False, "paused": True, "sequence": None,
                            "reason": state["paused_reason"] or "paused", "event_id": None, "coalesced": False}
                self._event_drop_locked(session_id, source_class)
                return {"accepted": False, "dropped": True, "paused": False, "sequence": None,
                        "reason": "backpressure", "event_id": None, "coalesced": False}
            pending = self._event_pending_locked(session_id)
            if pending >= queue_limit:
                if protected:
                    self.conn.execute(
                        "UPDATE event_bus_state SET paused=1, paused_reason=?, updated_at=? WHERE session_id=?",
                        ("protected_event_backpressure", now, session_id),
                    )
                    return {"accepted": False, "dropped": False, "paused": True, "sequence": None,
                            "reason": "protected_event_backpressure", "event_id": None, "coalesced": False}
                self._event_drop_locked(session_id, source_class)
                return {"accepted": False, "dropped": True, "paused": False, "sequence": None,
                        "reason": "backpressure", "event_id": None, "coalesced": False}
            if coalesce_key and not protected:
                existing = self.conn.execute(
                    "SELECT * FROM event_bus_events WHERE session_id=? AND coalesce_key=? AND protected=0 AND cancelled=0 "
                    "ORDER BY seq DESC LIMIT 1", (session_id, coalesce_key)
                ).fetchone()
                if existing is not None:
                    row = dict(existing)
                    self.conn.execute(
                        "UPDATE event_bus_events SET payload_json=?, coalesced_count=coalesced_count+1 "
                        "WHERE event_id=?", (json.dumps(payload or {}, sort_keys=True), row["event_id"]),
                    )
                    return {"accepted": True, "coalesced": True, "duplicate": False, "sequence": row["seq"],
                            "event_id": row["event_id"], "paused": False}
            seq = int(state["max_seq"]) + 1
            eid = event_id or ("evt_" + uuid.uuid4().hex[:16])
            self.conn.execute(
                "UPDATE event_bus_state SET max_seq=?, updated_at=? WHERE session_id=?", (seq, now, session_id)
            )
            self.conn.execute(
                "INSERT INTO event_bus_events(event_id,session_id,seq,kind,priority,source_class,causation_id,"
                "correlation_id,coalesce_key,protected,payload_json,created_at,coalesced_count,"
                "target_id,episode_id,payload_ref,cancelled) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,0)",
                (eid, session_id, seq, kind, priority, source_class, causation_id, correlation_id,
                 coalesce_key, 1 if protected else 0, json.dumps(payload or {}, sort_keys=True), now,
                 target_id, episode_id, payload_ref),
            )
            return {"accepted": True, "coalesced": False, "duplicate": False, "sequence": seq,
                    "event_id": eid, "paused": False}

    def _event_drop_locked(self, session_id: str, source_class: str) -> None:
        self.conn.execute(
            "INSERT INTO event_bus_drops(session_id,source_class,count,updated_at) VALUES(?,?,1,?) "
            "ON CONFLICT(session_id,source_class) DO UPDATE SET count=count+1, updated_at=excluded.updated_at",
            (session_id, source_class, _now()),
        )

    def event_consume(self, session_id: str, consumer_id: str, limit: int) -> dict[str, Any]:
        with self._lock:
            row = self.conn.execute(
                "SELECT cursor FROM event_bus_cursors WHERE session_id=? AND consumer_id=?",
                (session_id, consumer_id),
            ).fetchone()
            cursor = int(row["cursor"]) if row else 0
            rows = self.conn.execute(
                "SELECT * FROM event_bus_events WHERE session_id=? AND seq>? AND cancelled=0 ORDER BY seq LIMIT ?",
                (session_id, cursor, max(0, int(limit))),
            ).fetchall()
        return {"session_id": session_id, "consumer_id": consumer_id, "cursor": cursor,
                "events": [dict(r) for r in rows]}

    def event_ack(self, session_id: str, consumer_id: str, sequence: int) -> dict[str, Any]:
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT cursor FROM event_bus_cursors WHERE session_id=? AND consumer_id=?",
                (session_id, consumer_id),
            ).fetchone()
            current = int(row["cursor"]) if row else 0
            new = max(current, int(sequence))
            if row is None:
                self.conn.execute(
                    "INSERT INTO event_bus_cursors(session_id,consumer_id,cursor,updated_at) VALUES(?,?,?,?)",
                    (session_id, consumer_id, new, _now()),
                )
            else:
                self.conn.execute(
                    "UPDATE event_bus_cursors SET cursor=?, updated_at=? WHERE session_id=? AND consumer_id=?",
                    (new, _now(), session_id, consumer_id),
                )
        return {"session_id": session_id, "consumer_id": consumer_id, "cursor": new}

    def event_cursor(self, session_id: str, consumer_id: str) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT cursor FROM event_bus_cursors WHERE session_id=? AND consumer_id=?",
                (session_id, consumer_id),
            ).fetchone()
        return int(row["cursor"]) if row else 0

    def event_status(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._event_state_locked(session_id)
            drops = [dict(r) for r in self.conn.execute(
                "SELECT source_class,count FROM event_bus_drops WHERE session_id=? ORDER BY source_class",
                (session_id,),
            ).fetchall()]
            cursors = [dict(r) for r in self.conn.execute(
                "SELECT consumer_id,cursor FROM event_bus_cursors WHERE session_id=? ORDER BY consumer_id",
                (session_id,),
            ).fetchall()]
            pending = self._event_pending_locked(session_id)
            events = self.conn.execute(
                "SELECT COUNT(*) AS n FROM event_bus_events WHERE session_id=?", (session_id,)
            ).fetchone()
        cancelled = self.conn.execute(
            "SELECT COUNT(*) AS n FROM event_bus_events WHERE session_id=? AND cancelled=1", (session_id,)
        ).fetchone()
        return {"session_id": session_id, "max_seq": state["max_seq"],
                "generation": state.get("generation", 1),
                "paused": bool(state["paused"]), "paused_reason": state["paused_reason"],
                "pending": pending, "events": int(events["n"]), "cancelled": int(cancelled["n"]),
                "drops": drops, "cursors": cursors}

    def event_invalidate(self, session_id: str, reason: str) -> dict[str, Any]:
        """Cancel pending events and advance generation on a target-state change."""
        with self._lock, self.conn:
            state = self._event_state_locked(session_id)
            cursor_row = self.conn.execute(
                "SELECT MIN(cursor) AS c FROM event_bus_cursors WHERE session_id=?", (session_id,)
            ).fetchone()
            after = int(cursor_row["c"]) if cursor_row and cursor_row["c"] is not None else 0
            cur = self.conn.execute(
                "UPDATE event_bus_events SET cancelled=1 WHERE session_id=? AND seq>? AND cancelled=0",
                (session_id, after),
            )
            generation = int(state.get("generation", 1)) + 1
            self.conn.execute(
                "UPDATE event_bus_state SET generation=?, updated_at=? WHERE session_id=?",
                (generation, _now(), session_id),
            )
            # Existing consumer cursors are invalidated by the generation. The
            # consumer cannot treat a pre-change cursor as a valid replay point.
            self.conn.execute("UPDATE event_bus_cursors SET cursor=? WHERE session_id=?", (after, session_id))
        return {"session_id": session_id, "generation": generation, "cancelled": cur.rowcount, "reason": reason}

    def event_resume(self, session_id: str) -> dict[str, Any]:
        with self._lock, self.conn:
            self._event_state_locked(session_id)
            self.conn.execute(
                "UPDATE event_bus_state SET paused=0, paused_reason=NULL, updated_at=? WHERE session_id=?",
                (_now(), session_id),
            )
        return self.event_status(session_id)

    # -- audit ------------------------------------------------------------
    def append_audit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        episode_id: str | None = None,
        action_id: str | None = None,
    ) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO audit_events(episode_id,action_id,kind,payload_json,created_at) "
                "VALUES(?,?,?,?,?)",
                (episode_id, action_id, kind, json.dumps(payload, sort_keys=True), _now()),
            )

    def audit_events(self, episode_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM audit_events WHERE episode_id=? ORDER BY id",
                (episode_id,),
            ).fetchall()
        return [dict(r) for r in rows]
