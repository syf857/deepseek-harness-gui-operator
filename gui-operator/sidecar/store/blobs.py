"""Content-addressed blob storage for immutable frames."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from ..errors import GuiError, SCHEMA_UNSUPPORTED


class BlobStore:
    def __init__(self, root: Path, max_bytes: int) -> None:
        self.root = root
        self.max_bytes = max_bytes
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, data: bytes, suffix: str = "") -> tuple[str, str]:
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            raise GuiError(SCHEMA_UNSUPPORTED, "empty blob")
        if len(data) > self.max_bytes:
            raise GuiError(
                SCHEMA_UNSUPPORTED,
                "blob exceeds configured maximum",
                details={"bytes": len(data), "max_bytes": self.max_bytes},
            )
        digest = hashlib.sha256(data).hexdigest()
        ref = f"blob://sha256/{digest}"
        path = self.root / digest
        if not path.exists():
            # A temp file + atomic replace means a crash never publishes a
            # partial blob under its content address.
            fd, tmp = tempfile.mkstemp(prefix=".blob-", dir=self.root)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, path)
            finally:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
        return ref, f"sha256:{digest}"

    def path_for(self, ref: str) -> Path:
        prefix = "blob://sha256/"
        if not isinstance(ref, str) or not ref.startswith(prefix):
            raise GuiError(SCHEMA_UNSUPPORTED, "invalid blob reference")
        digest = ref[len(prefix):]
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise GuiError(SCHEMA_UNSUPPORTED, "invalid blob digest")
        return self.root / digest

    def read(self, ref: str) -> bytes:
        path = self.path_for(ref)
        try:
            data = path.read_bytes()
        except FileNotFoundError as exc:
            raise GuiError(SCHEMA_UNSUPPORTED, "blob not found", details={"ref": ref}) from exc
        actual = hashlib.sha256(data).hexdigest()
        expected = ref.rsplit("/", 1)[-1]
        if actual != expected:
            raise GuiError(SCHEMA_UNSUPPORTED, "blob digest mismatch", details={"ref": ref})
        return data
