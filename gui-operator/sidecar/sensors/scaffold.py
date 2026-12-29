"""P0/P1 visual scaffolding rendered on a copy of a RawFrame.

Scaffolding never mutates raw pixels.  OCR must run before this module so text
boxes are derived from the unprefixed image; the SoM boxes are separate overlay
objects in the resulting ViewTransform.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .transforms import Rect, ViewTransform, round_half_up

_FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _FONT_BOLD if bold else _FONT_REGULAR
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


class ScaffoldRenderer:
    version = "scaffold/1"

    def __init__(self, config) -> None:
        self.config = config

    def _draw_badge(self, draw: ImageDraw.ImageDraw, x: int, y: int, text: str, color) -> None:
        font = _font(13, bold=True)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        width = right - left + 10
        height = bottom - top + 8
        draw.rounded_rectangle((x, y, x + width, y + height), radius=4, fill=(0, 0, 0, 150))
        draw.text((x + 5, y + 3), text, fill=color, font=font)
        return None

    def render(
        self,
        raw_image: Image.Image,
        *,
        transform: ViewTransform,
        ocr_items: list[dict[str, Any]] | None = None,
        prev_action: dict[str, Any] | None = None,
    ) -> tuple[Image.Image, dict[str, Any]]:
        base = transform.render(raw_image).convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        manifest: dict[str, Any] = {
            "algorithm_version": self.version,
            "grid": None,
            "prev_action": None,
            "som_boxes": [],
        }

        # Coordinate grid and native screen_px labels on all four edges.
        if self.config.scaffold and self.config.scaffold_grid_step > 0:
            step = self.config.scaffold_grid_step
            alpha = max(0, min(255, self.config.scaffold_grid_alpha))
            line_color = (40, 120, 220, alpha)
            label_color = (20, 70, 150, 135)
            grid_lines: list[dict[str, Any]] = []
            for x in range(0, self.config.width, step):
                vx, _ = transform.screen_to_view(x, 0)
                vx_i = round_half_up(vx)
                draw.line((vx_i, 0, vx_i, base.height), fill=line_color, width=1)
                grid_lines.append({"axis": "x", "screen_px": x, "view_px": vx_i})
            for y in range(0, self.config.height, step):
                _, vy = transform.screen_to_view(0, y)
                vy_i = round_half_up(vy)
                draw.line((0, vy_i, base.width, vy_i), fill=line_color, width=1)
                grid_lines.append({"axis": "y", "screen_px": y, "view_px": vy_i})
            if self.config.scaffold_labels:
                font = _font(11)
                for x in range(0, self.config.width, step):
                    vx, _ = transform.screen_to_view(x, 0)
                    vx_i = round_half_up(vx)
                    label = str(x)
                    draw.text((vx_i + 2, 2), label, fill=label_color, font=font)
                    draw.text((vx_i + 2, base.height - 14), label, fill=label_color, font=font)
                for y in range(0, self.config.height, step):
                    _, vy = transform.screen_to_view(0, y)
                    vy_i = round_half_up(vy)
                    label = str(y)
                    draw.text((2, vy_i + 2), label, fill=label_color, font=font)
                    bbox = draw.textbbox((0, 0), label, font=font)
                    draw.text((base.width - (bbox[2] - bbox[0]) - 2, vy_i + 2), label, fill=label_color, font=font)
            manifest["grid"] = {
                "step": step,
                "alpha": alpha,
                "labels": self.config.scaffold_labels,
                "lines": grid_lines,
            }

        # Previous agent action marker (control, never OCR).
        if self.config.scaffold and self.config.scaffold_prev_action and prev_action is not None:
            action = prev_action.get("action", {}) if isinstance(prev_action, dict) else {}
            action_type = action.get("type", "unknown")
            marker: dict[str, Any] = {
                "action_id": prev_action.get("action_id") if isinstance(prev_action, dict) else None,
                "type": action_type,
                "x": action.get("x"),
                "y": action.get("y"),
            }
            if isinstance(marker["x"], int) and isinstance(marker["y"], int):
                vx, vy = transform.screen_to_view(marker["x"], marker["y"])
                vx_i, vy_i = round_half_up(vx), round_half_up(vy)
                color = (230, 60, 60, 210)
                draw.ellipse((vx_i - 10, vy_i - 10, vx_i + 10, vy_i + 10), outline=color, width=3)
                draw.line((vx_i - 14, vy_i, vx_i + 14, vy_i), fill=color, width=2)
                draw.line((vx_i, vy_i - 14, vx_i, vy_i + 14), fill=color, width=2)
                marker["view_x"] = vx_i
                marker["view_y"] = vy_i
                self._draw_badge(draw, vx_i + 14, vy_i - 16, f"prev {action_type}", color)
            else:
                self._draw_badge(draw, 8, 8, f"prev {action_type}", (230, 60, 60, 220))
            manifest["prev_action"] = marker

        # OCR candidate boxes / SoM refs.
        if self.config.scaffold_som and ocr_items:
            for item in ocr_items:
                bbox = item.get("bbox")
                if not isinstance(bbox, list) or len(bbox) != 4:
                    continue
                x0, y0, x1, y1 = bbox
                screen = Rect(int(x0), int(y0), max(1, int(x1) - int(x0)), max(1, int(y1) - int(y0)))
                v0x, v0y = transform.screen_to_view(screen.x, screen.y)
                v1x, v1y = transform.screen_to_view(screen.x2, screen.y2)
                vx0, vy0 = round_half_up(min(v0x, v1x)), round_half_up(min(v0y, v1y))
                vx1, vy1 = round_half_up(max(v0x, v1x)), round_half_up(max(v0y, v1y))
                color = (220, 70, 20, 230)
                draw.rectangle((vx0, vy0, max(vx0 + 1, vx1), max(vy0 + 1, vy1)), outline=color, width=2)
                ref = str(item.get("ref", ""))
                if ref:
                    self._draw_badge(draw, vx0, max(0, vy0 - 16), ref, (255, 235, 230, 255))
                manifest["som_boxes"].append(
                    {
                        "ref": ref,
                        "bbox": [int(x0), int(y0), int(x1), int(y1)],
                        "text": item.get("text", ""),
                    }
                )

        combined = Image.alpha_composite(base, overlay).convert("RGB")
        return combined, manifest


def image_to_png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=False)
    return out.getvalue()
