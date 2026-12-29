"""Raw X11 capture for the M0 reference backend.

M0 deliberately emits only a raw view: no OCR, no scaffold and no stability
claim.  Capture bytes are immutable and land in the blob store before an
observation is published.
"""

from __future__ import annotations

import hashlib
import io
import time
from dataclasses import dataclass

from PIL import Image

try:  # Imported lazily in tests that use a fake capture backend.
    import mss
except Exception:  # pragma: no cover - production environment installs mss
    mss = None  # type: ignore[assignment]

from ..errors import (
    GuiError,
    SCHEMA_UNSUPPORTED,
    SENSOR_UNAVAILABLE,
    TRANSFORM_MISMATCH,
)


@dataclass(frozen=True)
class CapturedFrame:
    raw_frame_id: str
    view_id: str
    capture_seq: int
    captured_mono: float
    width: int
    height: int
    png: bytes
    raw_hash: str
    blob_ref: str
    stable: bool | None = None
    time_start: float = 0.0
    time_end: float = 0.0
    display_id: str = ""
    scale_factor: float = 1.0
    topology_revision: int = 1


class CaptureSensor:
    """Capture one configured X11 monitor without modifying the environment."""

    version = "mss-x11/0.1"
    sensor_id = "capture"
    source_class = "SCREEN_RAW"

    def __init__(self, config, blobs, ledger) -> None:
        self.config = config
        self.blobs = blobs
        self.ledger = ledger

    def _raw_png(self) -> tuple[bytes, int, int]:
        if mss is None:
            raise GuiError(SENSOR_UNAVAILABLE, "mss is not installed")
        try:
            with mss.MSS(display=self.config.display, with_cursor=False) as surface:
                monitors = surface.monitors
                if not monitors or len(monitors) < 2:
                    raise GuiError(SENSOR_UNAVAILABLE, "no monitor reported by mss")
                monitor = monitors[1]
                if monitor["width"] != self.config.width or monitor["height"] != self.config.height:
                    raise GuiError(
                        TRANSFORM_MISMATCH,
                        "captured display geometry does not match configured screen_px",
                        details={
                            "expected": [self.config.width, self.config.height],
                            "actual": [monitor["width"], monitor["height"]],
                        },
                    )
                shot = surface.grab(monitor)
                image = Image.frombytes("RGB", shot.size, shot.rgb)
                out = io.BytesIO()
                image.save(out, format="PNG", optimize=False)
                return out.getvalue(), shot.size[0], shot.size[1]
        except GuiError:
            raise
        except Exception as exc:
            raise GuiError(
                SENSOR_UNAVAILABLE,
                f"X11 capture failed: {type(exc).__name__}: {exc}",
            ) from exc

    def capture(self) -> CapturedFrame:
        start = time.monotonic()
        png, width, height = self._raw_png()
        end = time.monotonic()
        seq = self.ledger.next_capture_seq()
        blob_ref, raw_hash = self.blobs.put(png)
        raw_frame_id = f"f{seq:08d}"
        view_id = f"view_raw_{seq:08d}"
        return CapturedFrame(
            raw_frame_id=raw_frame_id,
            view_id=view_id,
            capture_seq=seq,
            captured_mono=(start + end) / 2.0,
            width=width,
            height=height,
            png=png,
            raw_hash=raw_hash,
            blob_ref=blob_ref,
            stable=None,
            time_start=start,
            time_end=end,
            display_id=self.config.resolved_display_id,
            scale_factor=self.config.scale_factor,
            topology_revision=self.config.topology_revision,
        )

    def health(self) -> bool:
        try:
            self._raw_png()
            return True
        except GuiError:
            return False
