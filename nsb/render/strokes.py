"""Stroke geometry shared by the quick_draw source, scorers and renderer.

A drawing (`Strokes`) is a list of float/int arrays of shape (n_i, 2): one array of [x, y]
points per pen-down stroke, on a 256x256 canvas (x to the right, y downward).

`normalize` reproduces the preprocessing Google applied to the Quick, Draw! "simplified" data
(github.com/googlecreativelab/quickdraw-dataset): align the drawing to the top-left corner,
scale it uniformly so the larger side spans 0..255, then simplify every stroke with
Ramer-Douglas-Peucker at epsilon 2.0. Every drawing we score (human, model or synthetic) goes
through the same function so their statistics are comparable.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import numpy as np

Strokes = list[np.ndarray]

CANVAS = 256
MAX_COORD = 255
RDP_EPS = 2.0


def as_strokes(strokes: Iterable[Sequence[Sequence[float]]]) -> Strokes:
    """Coerce nested lists ([[[x, y], ...], ...]) into a list of (n, 2) float arrays."""
    out: Strokes = []
    for s in strokes:
        a = np.asarray(s, dtype=float).reshape(-1, 2)
        if len(a):
            out.append(a)
    return out


def from_google(drawing: Sequence[Sequence[Sequence[float]]]) -> Strokes:
    """Google's simplified format: each stroke is [[x0, x1, ...], [y0, y1, ...]]."""
    out: Strokes = []
    for stroke in drawing:
        xs, ys = stroke[0], stroke[1]
        if len(xs):
            out.append(np.column_stack([xs, ys]).astype(float))
    return out


def to_points(strokes: Strokes) -> list[list[list[int]]]:
    """JSON-ready [[[x, y], ...], ...] with integer coordinates."""
    return [np.rint(np.asarray(s, dtype=float)).astype(int).tolist() for s in strokes]


def rdp(points: np.ndarray, eps: float = RDP_EPS) -> np.ndarray:
    """Ramer-Douglas-Peucker polyline simplification (iterative, keeps both endpoints)."""
    n = len(points)
    if n < 3:
        return points.copy()
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = points[i], points[j]
        seg = points[i + 1 : j]
        d = b - a
        length = float(np.hypot(d[0], d[1]))
        if length == 0.0:
            dist = np.hypot(seg[:, 0] - a[0], seg[:, 1] - a[1])
        else:
            dist = np.abs(d[0] * (seg[:, 1] - a[1]) - d[1] * (seg[:, 0] - a[0])) / length
        k = int(np.argmax(dist))
        if dist[k] > eps:
            m = i + 1 + k
            keep[m] = True
            stack.append((i, m))
            stack.append((m, j))
    return points[keep]


def _dedupe(points: np.ndarray) -> np.ndarray:
    if len(points) < 2:
        return points
    step = np.any(np.diff(points, axis=0) != 0, axis=1)
    return points[np.concatenate([[True], step])]


def bbox(strokes: Strokes) -> tuple[float, float, float, float]:
    allp = np.concatenate(strokes)
    (x0, y0), (x1, y1) = allp.min(0), allp.max(0)
    return float(x0), float(y0), float(x1), float(y1)


def resample(points: np.ndarray, spacing: float = 1.0) -> np.ndarray:
    """Points every `spacing` pixels along the polyline (both endpoints kept)."""
    p = _dedupe(np.asarray(points, dtype=float))
    if len(p) < 2:
        return p
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
    t = np.concatenate([np.arange(0.0, cum[-1], spacing), [cum[-1]]])
    return np.column_stack([np.interp(t, cum, p[:, 0]), np.interp(t, cum, p[:, 1])])


def simplify(strokes: Strokes, eps: float = RDP_EPS, *, clip: bool = True) -> Strokes:
    """Google's resample (1 px) + round + RDP(eps), in place: no re-anchoring or rescaling.
    Used for Be-One continuations, which must stay in the prefix's coordinate frame. With
    clip=False, points off the 0..255 canvas are kept (a Be-One reply mapped back from the
    prompt's display frame may lie outside the original one)."""
    out: Strokes = []
    for s in strokes:
        q = np.rint(resample(np.asarray(s, float).reshape(-1, 2)))
        q = _dedupe(np.clip(q, 0, MAX_COORD) if clip else q)
        out.append((rdp(q, eps) if eps > 0 else q).astype(np.int16))
    return out


def normalize(strokes: Strokes, eps: float = RDP_EPS) -> Strokes:
    """Google's simplification, step for step: align to the top-left, scale uniformly so the
    larger side spans 0..255, resample at 1-pixel spacing, round, then RDP(eps).

    Already-simplified Quick, Draw! data passes through almost unchanged (RDP of a densely
    resampled RDP output recovers the same vertices), so humans, models and synthetic drawings
    all end up with the same point density."""
    pts = [np.asarray(s, dtype=float).reshape(-1, 2) for s in strokes if len(s)]
    if not pts:
        return []
    allp = np.concatenate(pts)
    lo = allp.min(0)
    extent = float((allp.max(0) - lo).max())
    scale = MAX_COORD / extent if extent > 0 else 1.0
    out: Strokes = []
    for p in pts:
        q = _dedupe(np.clip(np.rint(resample((p - lo) * scale)), 0, MAX_COORD))
        if eps > 0:
            q = rdp(q, eps)
        out.append(q.astype(np.int16))
    return out


def ink_length(strokes: Strokes) -> float:
    return float(sum(np.hypot(*np.diff(s, axis=0).T).sum() for s in strokes if len(s) > 1))


def to_stroke3(strokes: Strokes) -> np.ndarray:
    """Absolute stroke-3 array (n, 3): x, y, 1 on the last point of each stroke."""
    rows = []
    for s in strokes:
        end = np.zeros((len(s), 1))
        end[-1] = 1
        rows.append(np.hstack([np.asarray(s, dtype=float), end]))
    return np.concatenate(rows) if rows else np.zeros((0, 3))


def from_stroke3(arr: np.ndarray) -> Strokes:
    out: Strokes = []
    start = 0
    for i, row in enumerate(arr):
        if row[2] >= 0.5:
            out.append(np.asarray(arr[start : i + 1, :2], dtype=float))
            start = i + 1
    if start < len(arr):
        out.append(np.asarray(arr[start:, :2], dtype=float))
    return out
