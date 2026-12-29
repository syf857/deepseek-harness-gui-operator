"""Best-effort X11 clipboard ownership for M2 paste."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..errors import GuiError, INPUT_METHOD_UNSUPPORTED


class ClipboardManager:
    def __init__(self, config) -> None:
        self.config = config
        self.python = sys.executable
        self.helper = Path(__file__).with_name("clipboard_helper.py")
        self._owner: subprocess.Popen[bytes] | None = None
        self._owner_text: str | None = None
        self._temp: tempfile.TemporaryDirectory[str] | None = None
        self._seq = 0

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["DISPLAY"] = self.config.display
        return env

    def _dir(self) -> Path:
        if self._temp is None:
            self._temp = tempfile.TemporaryDirectory(prefix="gui-clipboard-")
        return Path(self._temp.name)

    def probe(self) -> bool:
        try:
            proc = subprocess.run(
                [self.python, str(self.helper), "read"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
                env=self._env(),
            )
            if proc.returncode != 0:
                return False
            json.loads(proc.stdout.strip() or "{}")
            return True
        except Exception:
            return False

    def read(self) -> str | None:
        try:
            proc = subprocess.run(
                [self.python, str(self.helper), "read"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
                env=self._env(),
            )
            payload = json.loads(proc.stdout.strip() or "{}")
            text = payload.get("text")
            return text if isinstance(text, str) else None
        except Exception:
            return None

    def _stop_owner(self) -> None:
        owner = self._owner
        self._owner = None
        self._owner_text = None
        if owner is None:
            return
        directory = self._dir()
        stop = directory / f"stop-{self._seq}"
        stop.write_text("stop", encoding="ascii")
        try:
            owner.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            owner.terminate()
            try:
                owner.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                owner.kill()
                owner.wait(timeout=1.0)

    def set(self, text: str) -> None:
        if not isinstance(text, str):
            raise GuiError(INPUT_METHOD_UNSUPPORTED, "clipboard text must be a string")
        self._stop_owner()
        self._seq += 1
        directory = self._dir()
        text_file = directory / f"text-{self._seq}"
        ready = directory / f"ready-{self._seq}"
        stop = directory / f"stop-{self._seq}"
        text_file.write_text(text, encoding="utf-8")
        for path in (ready, stop):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        owner = subprocess.Popen(
            [self.python, str(self.helper), "own", str(text_file), str(ready), str(stop)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self._env(),
        )
        self._owner = owner
        self._owner_text = text
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if ready.exists():
                return
            if owner.poll() is not None:
                self._owner = None
                self._owner_text = None
                raise GuiError(INPUT_METHOD_UNSUPPORTED, "X11 clipboard owner failed to start")
            time.sleep(0.02)
        self._stop_owner()
        raise GuiError(INPUT_METHOD_UNSUPPORTED, "X11 clipboard owner did not become ready")

    def current_owned_text(self) -> str | None:
        return self._owner_text

    def close(self) -> None:
        self._stop_owner()
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None
