#!/usr/bin/env python3
"""Generate M1 deterministic geometry/transform vectors."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sidecar.sensors.transforms import Rect, ViewTransform, round_half_up  # noqa: E402


def case(name: str, transform: ViewTransform, points: list[tuple[int, int]], **extra) -> dict:
    mapped = []
    for x, y in points:
        vx, vy = transform.screen_to_view(x, y)
        sx, sy = transform.view_to_screen(vx, vy)
        mapped.append(
            {
                "screen": [x, y],
                "view": [vx, vy],
                "inverse_screen": [sx, sy],
                "error": [abs(sx - x), abs(sy - y)],
            }
        )
    return {
        "name": name,
        "source_rect": transform.source_rect.to_json(),
        "scale": transform.scale,
        "rotation_degrees": transform.rotation_degrees,
        "letterbox_pad": [transform.pad_x, transform.pad_y],
        "output": [transform.output_width, transform.output_height],
        "content": list(transform.content_size),
        "algorithm_version": transform.algorithm_version,
        "resampling": transform.resampling,
        "points": mapped,
        "inverse_max_error": max(max(p["error"]) for p in mapped),
        "transform": transform.to_json(),
        **extra,
    }


def main() -> int:
    display = Rect(0, 0, 1280, 800)
    cases = []
    for scale, name in ((1.0, "100-percent"), (1.25, "125-percent"), (1.5, "150-percent")):
        transform = ViewTransform.crop_scale(display, scale)
        cases.append(
            case(
                name,
                transform,
                [(0, 0), (1279, 799), (640, 400)],
            )
        )
    for scale, name in ((1.0, "crop-100"), (1.25, "crop-125"), (1.5, "crop-150")):
        transform = ViewTransform.crop_scale(Rect(100, 80, 640, 400), scale)
        cases.append(
            case(
                name,
                transform,
                [(100, 80), (739, 479), (420, 280)],
            )
        )
    for scale, name in ((1.0, "letterbox-100"), (1.25, "letterbox-125")):
        transform = ViewTransform.crop_scale(Rect(40, 30, 800, 500), scale, pad_x=40, pad_y=28)
        cases.append(
            case(
                name,
                transform,
                [(40, 30), (840, 530), (440, 280)],
            )
        )
    for degrees in (90, 180, 270):
        transform = ViewTransform.crop_scale(Rect(0, 0, 800, 500), 1.0, rotation_degrees=degrees)
        corners = [(0, 0), (800, 500), (400, 250)]
        cases.append(case(f"rotation-{degrees}", transform, corners))

    rounding_cases = []
    for width in (101, 103, 105):
        for scale in (1.25, 1.5):
            product = width * scale
            transform = ViewTransform.crop_scale(Rect(0, 0, width, 50), scale)
            rounding_cases.append(
                {
                    "source_width": width,
                    "scale": scale,
                    "exact": product,
                    "rounded_half_up": round_half_up(product),
                    "output_width": transform.output_width,
                    "content_width": transform.content_size[0],
                }
            )

    all_pass = all(c["inverse_max_error"] <= 1e-9 for c in cases)
    all_pass = all_pass and all(c["output"] == [c["content"][0] + 2 * c["letterbox_pad"][0],
                                               c["content"][1] + 2 * c["letterbox_pad"][1]] for c in cases)
    all_pass = all_pass and all(case["rounded_half_up"] == case["output_width"] for case in rounding_cases)
    summary = {
        "schema_version": "gui.m1-geometry-vectors/v0",
        "coordinate_space": "screen_px",
        "origin": "top-left",
        "display": {"width": 1280, "height": 800, "scale_factor": 1.0},
        "rounding": {"rule": "half_up", "point_of_application": "final ViewTransform boundary", "screen_px_clamp": False},
        "algorithm_version": "view-transform/1",
        "resampling": "lanczos",
        "cases": cases,
        "rounding_cases": rounding_cases,
        "case_count": len(cases),
        "all_inverse_exact_within_1e-9": all(c["inverse_max_error"] <= 1e-9 for c in cases),
        "all_output_dimensions_consistent": all(
            c["output"] == [c["content"][0] + 2 * c["letterbox_pad"][0],
                            c["content"][1] + 2 * c["letterbox_pad"][1]]
            for c in cases
        ),
        "all_rounding_vectors_match": all(case["rounded_half_up"] == case["output_width"] for case in rounding_cases),
        "ok": all_pass,
    }
    out = ROOT / "reports" / "M1" / "geometry-vectors.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in (
        "case_count",
        "all_inverse_exact_within_1e-9",
        "all_output_dimensions_consistent",
        "all_rounding_vectors_match",
        "ok",
    )}, ensure_ascii=False))
    return 0 if all_pass else 2


if __name__ == "__main__":
    raise SystemExit(main())
