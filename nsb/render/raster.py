"""Strokes -> pixels: small bitmaps for the CNNs and PNGs for human review."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from nsb.render.strokes import CANVAS, Strokes, bbox


def to_image(
    strokes: Strokes,
    size: int = CANVAS,
    *,
    line_width: int = 3,
    pad: int = 8,
    center: bool = True,
    fg: int = 0,
    bg: int = 255,
    colors: list[int] | None = None,
) -> Image.Image:
    """Draw strokes on a `size` x `size` grayscale image.

    Coordinates are mapped from the 0..255 canvas into [pad, size - pad]. With `center`, the
    drawing's bounding box is centered (simplified Quick, Draw! data is top-left aligned).
    """
    img = Image.new("L", (size, size), bg)
    if not strokes:
        return img
    draw = ImageDraw.Draw(img)
    scale = (size - 2 * pad) / (CANVAS - 1)
    dx = dy = 0.0
    if center:
        x0, y0, x1, y1 = bbox(strokes)
        dx = (CANVAS - 1 - (x1 - x0)) / 2 - x0
        dy = (CANVAS - 1 - (y1 - y0)) / 2 - y0
    r = line_width / 2
    for k, s in enumerate(strokes):
        ink = fg if colors is None else colors[k]
        pts = [(pad + (x + dx) * scale, pad + (y + dy) * scale) for x, y in np.asarray(s, float)]
        if len(pts) == 1:
            (x, y) = pts[0]
            draw.ellipse([x - r, y - r, x + r, y + r], fill=ink)
        else:
            draw.line(pts, fill=ink, width=line_width, joint="curve")
    return img


def bitmap(strokes: Strokes, size: int = 28, *, supersample: int = 2) -> np.ndarray:
    """Anti-aliased (size, size) uint8 bitmap, ink = 255, like Google's numpy_bitmap files."""
    big = size * supersample
    img = to_image(
        strokes, big, line_width=max(1, round(1.5 * supersample)), pad=2 * supersample, fg=255, bg=0
    )
    if supersample > 1:
        img = img.resize((size, size), Image.Resampling.BOX)
    return np.asarray(img, dtype=np.uint8)


def save_png(
    strokes: Strokes, path: Path, size: int = 192, *, line_width: int = 3,
    colors: list[int] | None = None,
) -> Path:  # fmt: skip
    """PNG for review; `colors` (grey level per stroke) can highlight part of a drawing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = to_image(strokes, size, line_width=line_width, pad=10, colors=colors)
    # thin grey frame so the canvas edge is visible in markdown viewers
    ImageDraw.Draw(img).rectangle([0, 0, size - 1, size - 1], outline=200)
    img.save(path, optimize=True)
    return path
