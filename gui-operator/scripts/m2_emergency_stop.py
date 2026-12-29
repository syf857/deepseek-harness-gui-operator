#!/usr/bin/env python3
"""Independent emergency-stop client (does not use the Host RPC channel)."""

from __future__ import annotations

import argparse
import json
import socket
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--reason", default="independent emergency stop")
    parser.add_argument("--source", default="independent_safety")
    parser.add_argument("--token-file", default=None)
    args = parser.parse_args()
    data_dir = Path(args.data_dir)
    token_path = Path(args.token_file) if args.token_file else data_dir / "emergency.token"
    token = token_path.read_text(encoding="ascii").strip()
    request = {"action": "emergency_stop", "token": token, "reason": args.reason, "source": args.source}
    socket_path = data_dir / "emergency.sock"
    path_file = data_dir / "emergency.socket-path"
    if path_file.exists():
        socket_path = Path(path_file.read_text(encoding="utf-8").strip())
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(str(socket_path))
        client.sendall(json.dumps(request).encode("utf-8"))
        data = client.recv(65536)
    print(data.decode("utf-8").strip())
    response = json.loads(data.decode("utf-8"))
    return 0 if response.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
