"""Single-writer channel leases with fencing.

M0 has no actuator queue.  A lease is acquired atomically for every required
channel, and the executor re-checks the exact lease/token immediately before
input.  Epochs come from durable metadata and therefore never reset on restart.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

from ..errors import GuiError, STALE_LEASE


@dataclass
class Lease:
    lease_id: str
    episode_id: str
    target_id: str
    holder: str
    channels: frozenset[str]
    epoch: int
    fencing_token: int
    expires_at_mono: float

    def to_wire(self) -> dict:
        return {
            "lease_id": self.lease_id,
            "episode_id": self.episode_id,
            "target_id": self.target_id,
            "holder": self.holder,
            "channels": sorted(self.channels),
            "epoch": self.epoch,
            "fencing_token": self.fencing_token,
            "expires_at_mono": self.expires_at_mono,
        }


@dataclass
class _State:
    leases: dict[str, Lease] = field(default_factory=dict)


class Arbiter:
    def __init__(self, ledger, ttl_s: float) -> None:
        self.ledger = ledger
        self.ttl_s = ttl_s
        self._lock = threading.RLock()
        self._state = _State()

    def _purge_locked(self, now: float) -> None:
        expired = [ch for ch, lease in self._state.leases.items() if lease.expires_at_mono <= now]
        for ch in expired:
            self._state.leases.pop(ch, None)

    def acquire(
        self,
        *,
        episode_id: str,
        target_id: str,
        holder: str,
        channels: set[str] | frozenset[str],
        ttl_s: float | None = None,
    ) -> Lease:
        if not channels:
            raise GuiError(STALE_LEASE, "no channels requested")
        if not holder:
            raise GuiError(STALE_LEASE, "lease holder is required")
        ttl = self.ttl_s if ttl_s is None else float(ttl_s)
        if ttl <= 0:
            raise GuiError(STALE_LEASE, "lease ttl must be positive")
        with self._lock:
            now = time.monotonic()
            self._purge_locked(now)
            conflicts = [ch for ch in channels if ch in self._state.leases]
            if conflicts:
                raise GuiError(
                    STALE_LEASE,
                    "channel already leased",
                    details={"channels": sorted(conflicts)},
                )
            # All required channels are checked before any state changes.
            epoch = self.ledger.next_epoch()
            lease = Lease(
                lease_id=f"lease_{uuid.uuid4().hex[:12]}",
                episode_id=episode_id,
                target_id=target_id,
                holder=holder,
                channels=frozenset(channels),
                epoch=epoch,
                fencing_token=epoch,
                expires_at_mono=now + ttl,
            )
            for channel in channels:
                self._state.leases[channel] = lease
            return lease

    def holds(self, lease: Lease, required: set[str] | None = None) -> bool:
        with self._lock:
            now = time.monotonic()
            self._purge_locked(now)
            if lease.expires_at_mono <= now:
                return False
            channels = required or set(lease.channels)
            for channel in channels:
                current = self._state.leases.get(channel)
                if current is None:
                    return False
                if (
                    current.lease_id != lease.lease_id
                    or current.epoch != lease.epoch
                    or current.fencing_token != lease.fencing_token
                    or current.episode_id != lease.episode_id
                ):
                    return False
            return True

    def release(self, lease: Lease) -> None:
        with self._lock:
            for channel in list(lease.channels):
                current = self._state.leases.get(channel)
                if current is not None and current.lease_id == lease.lease_id:
                    self._state.leases.pop(channel, None)

    def revoke_episode(self, episode_id: str) -> int:
        with self._lock:
            removed = 0
            for channel, lease in list(self._state.leases.items()):
                if lease.episode_id == episode_id:
                    self._state.leases.pop(channel, None)
                    removed += 1
            return removed

    def revoke_all(self) -> int:
        with self._lock:
            count = len(self._state.leases)
            self._state.leases.clear()
            return count

    def snapshot(self) -> list[dict]:
        with self._lock:
            self._purge_locked(time.monotonic())
            return [lease.to_wire() for lease in self._state.leases.values()]
