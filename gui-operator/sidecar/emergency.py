"""Independent emergency-stop control socket for the sidecar.

The socket is intentionally outside the Host RPC channel. A separately-run
safety process can revoke leases, invalidate observations and gate the target
even when the Host event loop is unresponsive.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any


class EmergencyControl:
    def __init__(self, runtime: Any, *, socket_path: Path, token: str) -> None:
        self.runtime = runtime
        self.socket_path = socket_path
        self.token = token
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._server: socket.socket | None = None

    def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        server.listen(4)
        server.settimeout(0.2)
        self._server = server
        self._thread = threading.Thread(target=self._serve, name="gui-emergency", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        server = self._server
        if server is None:
            return
        while not self._stop.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    data = conn.recv(65536)
                    request = json.loads(data.decode("utf-8") or "{}")
                    response = self._handle(request)
                except Exception as exc:  # noqa: BLE001 - report a bounded protocol failure
                    response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                conn.sendall((json.dumps(response, sort_keys=True) + "\n").encode("utf-8"))

    def _handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if request.get("token") != self.token:
            return {"ok": False, "error": "emergency token mismatch"}
        if request.get("action") != "emergency_stop":
            return {"ok": False, "error": "unsupported emergency action"}
        started = time.monotonic()
        reason = str(request.get("reason") or "emergency stop")
        source = str(request.get("source") or "independent_safety")
        target = self.runtime.config.target_id
        # This is the same trusted control-plane gate used for explicit human
        # takeover, but invoked without the Host.
        result = self.runtime.episodes.human_active(
            target_id=target, reason=reason, takeover_ref="emergency_stop"
        )
        self.runtime.arbiter.revoke_all()
        elapsed_ms = (time.monotonic() - started) * 1000.0
        self.runtime.ledger.append_audit(
            "emergency.stop",
            {
                "source": source,
                "reason": reason,
                "revocation_latency_ms": round(elapsed_ms, 3),
                "target_state": result["control_state"],
            },
        )
        return {"ok": True, **result, "revocation_latency_ms": round(elapsed_ms, 3)}

    def close(self) -> None:
        self._stop.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass


def default_socket(config) -> tuple[Path, str]:
    token = os.environ.get("GUI_OPERATOR_EMERGENCY_TOKEN", "")
    if not token:
        # Local owner-private token. The Host does not need it; an independent
        # safety process reads the same data-dir file.
        token_path = config.data_dir / "emergency.token"
        config.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            token = token_path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            token = ""
        if not token:
            import secrets

            token = secrets.token_hex(24)
            token_path.write_text(token, encoding="ascii")
            os.chmod(token_path, 0o600)
    socket_path = config.emergency_socket_path
    (config.data_dir / "emergency.socket-path").write_text(str(socket_path), encoding="utf-8")
    return socket_path, token
