from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

from sidecar.errors import GuiError, POLICY_DENIED
from sidecar.rpc_server import _serve_stdio


class FakeRuntime:
    def __init__(self) -> None:
        self.recovery = {"intents": 0, "closed_expired_episodes": 0}

    def dispatch(self, method: str, params: dict):
        if method == "health.check":
            return {"protocol_version": "gui.rpc/v0", "target_id": "t", "capture_healthy": True}
        if method == "policy.denied":
            raise GuiError(POLICY_DENIED, "blocked", zero_input_required=True)
        return {"method": method, "params": params}


class FakeConfig:
    pass


def _run(lines: list[dict | str], token: str = "secret") -> list[dict]:
    stdin = io.StringIO("".join(
        (line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines
    ))
    stdout = io.StringIO()
    old_in, old_out, old_err = sys.stdin, sys.stdout, sys.stderr
    sys.stdin, sys.stdout, sys.stderr = stdin, stdout, io.StringIO()
    try:
        assert _serve_stdio(FakeConfig(), FakeRuntime(), token) == 0
    finally:
        sys.stdin, sys.stdout, sys.stderr = old_in, old_out, old_err
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def test_auth_and_structured_errors_are_line_delimited():
    responses = _run(
        [
            {"jsonrpc": "2.0", "protocol": "gui.rpc/v0", "id": 1, "method": "health.check", "params": {}, "auth": "wrong"},
            {"jsonrpc": "2.0", "protocol": "gui.rpc/v0", "id": 2, "method": "health.check", "params": {}, "auth": "secret"},
            {"jsonrpc": "2.0", "protocol": "gui.rpc/v0", "id": 3, "method": "policy.denied", "params": {}, "auth": "secret"},
            {"jsonrpc": "2.0", "id": 5, "method": "health.check", "params": {}, "auth": "secret"},
            "{not-json",
        ]
    )
    assert responses[0]["error"]["code"] == -32001
    assert responses[1]["result"]["protocol_version"] == "gui.rpc/v0"
    assert responses[2]["error"]["code"] == -32000
    assert responses[2]["error"]["data"]["code"] == "POLICY_DENIED"
    assert responses[3]["error"]["code"] == -32002
    assert responses[3]["error"]["data"]["code"] == "SCHEMA_UNSUPPORTED"
    # Invalid JSON is a parse error, not a crash.
    assert responses[4]["error"]["code"] == -32700


def test_missing_token_exits_before_config_or_display_access():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GUI_OPERATOR_")}
    env["PATH"] = os.environ.get("PATH", "")
    proc = subprocess.run(
        [sys.executable, "-m", "sidecar.rpc_server"],
        env=env,
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 2
    assert "GUI_OPERATOR_TOKEN is required" in proc.stderr
