"""Post-process the HD-2D outer silhouette outline from the body alpha."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image


def _nearest_palette_color(colors, target=(20, 20, 20)):
    if not colors:
        return tuple(target)
    arr = np.asarray(colors, dtype=np.int64)
    diff = arr - np.asarray(target, dtype=np.int64)
    dist = np.sum(diff * diff, axis=1)
    if len(colors) > 1:
        dist[0] = 1 << 60
    return tuple(int(v) for v in colors[int(np.argmin(dist))])


def _dilate(mask: np.ndarray, iterations: int) -> np.ndarray:
    out = mask.copy()
    for _ in range(max(0, int(iterations))):
        p = np.pad(out, 1, mode="constant")
        out = p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:] | out
    return out


def apply_outline(body_path: str | Path, palette,
                  width: int = 1, canvas_width: int = 512) -> None:
    body_path = Path(body_path)
    body = Image.open(body_path).convert("RGBA")
    body_arr = np.asarray(body, dtype=np.uint8).copy()
    solid = body_arr[..., 3] >= 128
    if not np.any(solid):
        return

    # Only the outer contour is outlined.  Draw inward so the projected
    # silhouette/footprint stays unchanged.
    padded = np.pad(solid, 1, mode="constant")
    boundary = np.zeros_like(solid, dtype=bool)
    boundary |= solid & ~padded[:-2, 1:-1]
    boundary |= solid & ~padded[2:, 1:-1]
    boundary |= solid & ~padded[1:-1, :-2]
    boundary |= solid & ~padded[1:-1, 2:]

    scale = max(1.0, body.width / max(1, int(canvas_width)))
    raw_width = max(1, int(round(float(width) * scale)))
    iterations = max(0, int(np.ceil((raw_width - 1) / 2.0)))
    boundary = _dilate(boundary, iterations) & solid
    rgb = _nearest_palette_color(palette or [])
    body_arr[boundary, 0] = rgb[0]
    body_arr[boundary, 1] = rgb[1]
    body_arr[boundary, 2] = rgb[2]
    body_arr[boundary, 3] = 255
    Image.fromarray(body_arr, "RGBA").save(body_path)
