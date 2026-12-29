"""Authenticated line-delimited JSON-RPC server for the M0 sidecar."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from typing import Any

from .config import Config, PROTOCOL_VERSION
from .errors import GuiError
from .runtime import SidecarRuntime


def _response(request_id: Any, *, result: Any = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
    if error is None:
        payload["result"] = result
    else:
        payload["error"] = error
    return payload


def _serve_stdio(config: Config, runtime: SidecarRuntime, token: str) -> int:
    if runtime.recovery.get("intents", 0) or runtime.recovery.get("closed_expired_episodes"):
        print(
            "gui-operator sidecar recovered: "
            + json.dumps(runtime.recovery, sort_keys=True),
            file=sys.stderr,
        )
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        request_id: Any = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("request must be an object")
            request_id = request.get("id")
            if request.get("jsonrpc") != "2.0":
                raise ValueError("jsonrpc must be 2.0")
            if request.get("protocol") != PROTOCOL_VERSION:
                response = _response(
                    request_id,
                    error={
                        "code": -32002,
                        "message": f"SCHEMA_UNSUPPORTED: protocol must be {PROTOCOL_VERSION}",
                        "data": {
                            "code": "SCHEMA_UNSUPPORTED",
                            "expected": PROTOCOL_VERSION,
                            "actual": request.get("protocol"),
                        },
                    },
                )
            elif request.get("auth") != token:
                response = _response(
                    request_id,
                    error={
                        "code": -32001,
                        "message": "UNAUTHORIZED: invalid or missing sidecar token",
                        "data": {"code": "SCHEMA_UNSUPPORTED"},
                    },
                )
            else:
                method = request.get("method")
                params = request.get("params") or {}
                if not isinstance(method, str) or not isinstance(params, dict):
                    raise ValueError("method and params are required")
                try:
                    result = runtime.dispatch(method, params)
                    response = _response(request_id, result=result)
                except GuiError as exc:
                    response = _response(
                        request_id,
                        error={
                            "code": -32000,
                            "message": str(exc),
                            "data": exc.to_dict(),
                        },
                    )
                except Exception as exc:
                    print(
                        f"gui-operator internal error in {request.get('method')}: "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    traceback.print_exc(file=sys.stderr)
                    response = _response(
                        request_id,
                        error={
                            "code": -32603,
                            "message": "internal sidecar error",
                            "data": {"code": "OUTCOME_UNKNOWN", "reason": type(exc).__name__},
                        },
                    )
            sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        except Exception as exc:
            response = _response(
                request_id,
                error={
                    "code": -32700,
                    "message": "invalid JSON-RPC request",
                    "data": {"reason": str(exc)},
                },
            )
            sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M0 GUI operator sidecar")
    parser.add_argument("--protocol", default="stdio", choices=["stdio"])
    args = parser.parse_args(argv)
    del args
    token = os.environ.get("GUI_OPERATOR_TOKEN")
    if not token:
        print("GUI_OPERATOR_TOKEN is required", file=sys.stderr)
        return 2
    try:
        config = Config.from_env(require_token=True)
        runtime = SidecarRuntime(config)
    except Exception as exc:
        print(f"gui-operator sidecar failed to start: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    try:
        return _serve_stdio(config, runtime, token)
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
