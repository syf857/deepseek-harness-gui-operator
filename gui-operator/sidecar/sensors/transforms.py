"""Deterministic project-view geometry and image transforms (M1).

The canonical source coordinate space is ``screen_px`` with a top-left origin.
A ViewTransform describes one deterministic crop/rotation/scale/letterbox from
that source space into a view image.  All rounding is half-up and occurs once at
the API boundary; this module never clamps out-of-range coordinates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from PIL import Image


def round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def to_json(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    @property
    def x2(self) -> int:
        return self.x + self.width

    @property
    def y2(self) -> int:
        return self.y + self.height

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x < self.x2 and self.y <= y < self.y2

    def intersects(self, other: "Rect") -> bool:
        return not (
            self.x2 <= other.x
            or other.x2 <= self.x
            or self.y2 <= other.y
            or other.y2 <= self.y
        )

    def intersection(self, other: "Rect") -> "Rect | None":
        x1 = max(self.x, other.x)
        y1 = max(self.y, other.y)
        x2 = min(self.x2, other.x2)
        y2 = min(self.y2, other.y2)
        if x2 <= x1 or y2 <= y1:
            return None
        return Rect(x1, y1, x2 - x1, y2 - y1)


@dataclass(frozen=True)
class ViewTransform:
    source_rect: Rect
    scale: float
    output_width: int
    output_height: int
    rotation_degrees: int = 0
    pad_x: int = 0
    pad_y: int = 0
    resampling: str = "lanczos"
    algorithm_version: str = "view-transform/1"
    route_projection: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.rotation_degrees not in (0, 90, 180, 270):
            raise ValueError("rotation must be 0, 90, 180 or 270 degrees")
        if self.scale <= 0:
            raise ValueError("scale must be positive")
        if self.output_width <= 0 or self.output_height <= 0:
            raise ValueError("view output dimensions must be positive")

    @property
    def rotated_size(self) -> tuple[int, int]:
        if self.rotation_degrees in (90, 270):
            return self.source_rect.height, self.source_rect.width
        return self.source_rect.width, self.source_rect.height

    @property
    def content_size(self) -> tuple[int, int]:
        width, height = self.rotated_size
        return max(1, round_half_up(width * self.scale)), max(1, round_half_up(height * self.scale))

    def screen_to_view(self, x: float, y: float) -> tuple[float, float]:
        """Map a screen_px point to continuous view-image coordinates."""
        local_x = x - self.source_rect.x
        local_y = y - self.source_rect.y
        width = self.source_rect.width
        height = self.source_rect.height
        if self.rotation_degrees == 0:
            rotated_x, rotated_y = local_x, local_y
        elif self.rotation_degrees == 90:
            rotated_x, rotated_y = height - local_y, local_x
        elif self.rotation_degrees == 180:
            rotated_x, rotated_y = width - local_x, height - local_y
        else:
            rotated_x, rotated_y = local_y, width - local_x
        return (
            rotated_x * self.scale + self.pad_x,
            rotated_y * self.scale + self.pad_y,
        )

    def view_to_screen(self, view_x: float, view_y: float) -> tuple[float, float]:
        """Inverse mapping; only valid inside the transformed content."""
        rotated_x = (view_x - self.pad_x) / self.scale
        rotated_y = (view_y - self.pad_y) / self.scale
        width = self.source_rect.width
        height = self.source_rect.height
        if self.rotation_degrees == 0:
            local_x, local_y = rotated_x, rotated_y
        elif self.rotation_degrees == 90:
            local_x, local_y = rotated_y, height - rotated_x
        elif self.rotation_degrees == 180:
            local_x, local_y = width - rotated_x, height - rotated_y
        else:
            local_x, local_y = width - rotated_y, rotated_x
        return self.source_rect.x + local_x, self.source_rect.y + local_y

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source_rect": self.source_rect.to_json(),
            "scale": self.scale,
            "rotation_degrees": self.rotation_degrees,
            "letterbox": {
                "pad_x": self.pad_x,
                "pad_y": self.pad_y,
                "width": self.output_width,
                "height": self.output_height,
            },
            "resampling": self.resampling,
            "algorithm_version": self.algorithm_version,
            "output": {"width": self.output_width, "height": self.output_height},
        }
        if self.route_projection is not None:
            payload["route_projection"] = self.route_projection
        return payload

    @classmethod
    def identity(cls, width: int, height: int) -> "ViewTransform":
        return cls(Rect(0, 0, width, height), 1.0, width, height)

    @classmethod
    def crop_scale(
        cls,
        source: Rect,
        scale: float = 1.0,
        *,
        rotation_degrees: int = 0,
        pad_x: int = 0,
        pad_y: int = 0,
        output_width: int | None = None,
        output_height: int | None = None,
        resampling: str = "lanczos",
    ) -> "ViewTransform":
        rotated_w, rotated_h = (
            (source.height, source.width) if rotation_degrees in (90, 270) else (source.width, source.height)
        )
        content_w = max(1, round_half_up(rotated_w * scale))
        content_h = max(1, round_half_up(rotated_h * scale))
        width = content_w + 2 * pad_x if output_width is None else output_width
        height = content_h + 2 * pad_y if output_height is None else output_height
        return cls(
            source,
            scale,
            width,
            height,
            rotation_degrees=rotation_degrees,
            pad_x=pad_x,
            pad_y=pad_y,
            resampling=resampling,
        )

    def render(self, image: Image.Image) -> Image.Image:
        """Render the view without modifying the source image."""
        if self.source_rect.x < 0 or self.source_rect.y < 0:
            raise ValueError("source_rect is outside the image")
        if self.source_rect.x2 > image.width or self.source_rect.y2 > image.height:
            raise ValueError("source_rect is outside the image")
        crop = image.crop(
            (
                self.source_rect.x,
                self.source_rect.y,
                self.source_rect.x2,
                self.source_rect.y2,
            )
        )
        if self.rotation_degrees == 90:
            crop = crop.transpose(Image.Transpose.ROTATE_270)
        elif self.rotation_degrees == 180:
            crop = crop.transpose(Image.Transpose.ROTATE_180)
        elif self.rotation_degrees == 270:
            crop = crop.transpose(Image.Transpose.ROTATE_90)
        content_w, content_h = self.content_size
        if crop.size != (content_w, content_h):
            resample = {
                "nearest": Image.Resampling.NEAREST,
                "bilinear": Image.Resampling.BILINEAR,
                "bicubic": Image.Resampling.BICUBIC,
                "lanczos": Image.Resampling.LANCZOS,
            }.get(self.resampling)
            if resample is None:
                raise ValueError(f"unsupported resampling mode {self.resampling!r}")
            crop = crop.resize((content_w, content_h), resample=resample)
        if self.pad_x == 0 and self.pad_y == 0 and crop.size == (self.output_width, self.output_height):
            return crop
        canvas = Image.new(image.mode, (self.output_width, self.output_height), (255, 255, 255))
        canvas.paste(crop, (self.pad_x, self.pad_y))
        return canvas


def scale_rect(rect: Rect, scale: float) -> Rect:
    """Scale a source-space rectangle without clamping (used by metadata helpers)."""
    return Rect(
        round_half_up(rect.x * scale),
        round_half_up(rect.y * scale),
        max(1, round_half_up(rect.width * scale)),
        max(1, round_half_up(rect.height * scale)),
    )
