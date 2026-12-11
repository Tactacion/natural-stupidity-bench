"""Programmatic "too clean" drawings: negatives for the human-likeness discriminator.

Nothing here is human data; it is only ever used as the *negative* class. Three families:

* `procedural(word, rng)`: SVG-style clip art for each quick_draw category built from perfect
  primitives (exact circles, rectangles, regular polygons, symmetric limbs).
* `geometric(rng)`: category-free compositions of perfect primitives, mirrored left/right.
* `clean_version(strokes, rng)`: a real human doodle "cleaned up": loops become exact
  ellipses/rectangles, wobbly lines become straight or smoothed, the figure is mirrored to be
  perfectly symmetric, or snapped to a grid. These are the hard negatives: same layout as a
  human doodle, wrong texture.

Every output goes through `normalize` (Google's simplification) like the human data does.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

from nsb.render.strokes import Strokes, bbox, normalize, rdp

TAU = 2 * math.pi
PI = math.pi

# ---- primitives ------------------------------------------------------------------------------


def ellipse(cx, cy, rx, ry, *, rot=0.0, a0=0.0, a1=TAU, n=72) -> np.ndarray:
    t = np.linspace(a0, a1, n)
    x, y = rx * np.cos(t), ry * np.sin(t)
    c, s = math.cos(rot), math.sin(rot)
    return np.column_stack([cx + c * x - s * y, cy + s * x + c * y])


def circle(cx, cy, r, **kw) -> np.ndarray:
    return ellipse(cx, cy, r, r, **kw)


def arc(cx, cy, r, a0, a1, n=36) -> np.ndarray:
    return ellipse(cx, cy, r, r, a0=a0, a1=a1, n=n)


def line(*xy: float) -> np.ndarray:
    return np.asarray(xy, dtype=float).reshape(-1, 2)


def rect(x0, y0, x1, y1) -> np.ndarray:
    return line(x0, y0, x1, y0, x1, y1, x0, y1, x0, y0)


def polygon(cx, cy, r, k, rot=-PI / 2) -> np.ndarray:
    a = rot + np.arange(k + 1) * TAU / k
    return np.column_stack([cx + r * np.cos(a), cy + r * np.sin(a)])


def spiral(cx, cy, r0, r1, turns, n=240) -> np.ndarray:
    t = np.linspace(0, turns * TAU, n)
    r = np.linspace(r0, r1, n)
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


def wave(x0, y0, x1, y1, amp, periods, n=80) -> np.ndarray:
    t = np.linspace(0, 1, n)
    d = np.array([x1 - x0, y1 - y0], dtype=float)
    normal = np.array([-d[1], d[0]]) / (np.hypot(*d) or 1.0)
    off = amp * np.sin(t * periods * TAU)
    return np.column_stack([x0 + t * d[0], y0 + t * d[1]]) + off[:, None] * normal


def mirror(s: np.ndarray, xc: float) -> np.ndarray:
    m = np.asarray(s, dtype=float).copy()
    m[:, 0] = 2 * xc - m[:, 0]
    return m


def chaikin(points: np.ndarray, iterations: int = 3) -> np.ndarray:
    """Corner-cutting smoothing; keeps both endpoints."""
    p = np.asarray(points, dtype=float)
    for _ in range(iterations):
        if len(p) < 3:
            return p
        q = 0.75 * p[:-1] + 0.25 * p[1:]
        r = 0.25 * p[:-1] + 0.75 * p[1:]
        mid = np.empty((2 * len(q), 2))
        mid[0::2], mid[1::2] = q, r
        p = np.vstack([p[:1], mid[1:-1], p[-1:]])
    return p


# ---- clip-art templates (one per category) -------------------------------------------------------


def _sym(*strokes: np.ndarray, xc: float = 128.0) -> list[np.ndarray]:
    """Each stroke plus its mirror image about x = xc."""
    out = []
    for s in strokes:
        out += [s, mirror(s, xc)]
    return out


def _apple(g: np.random.Generator) -> Strokes:
    r = 80 * g.uniform(0.9, 1.1)
    return [
        circle(128, 150, r),
        line(128, 150 - r, 138, 150 - r - 35),
        ellipse(155, 150 - r - 20, 18, 8, rot=-0.5),
    ]


def _bicycle(g: np.random.Generator) -> Strokes:
    r, y = 42 * g.uniform(0.9, 1.1), 170
    return [
        circle(70, y, r),
        circle(190, y, r),
        line(70, y, 120, y, 165, 115, 100, 115, 70, y),
        line(120, y, 100, 100),
        line(190, y, 165, 115, 160, 95),
        line(150, 95, 175, 95),
        line(88, 100, 112, 100),
    ]


def _car(g: np.random.Generator) -> Strokes:
    r = 22 * g.uniform(0.9, 1.1)
    return [
        line(30, 170, 30, 130, 80, 130, 105, 95, 175, 95, 205, 130, 230, 130, 230, 170, 30, 170),
        circle(75, 172, r),
        circle(185, 172, r),
        rect(112, 103, 168, 128),
    ]


def _cat(g: np.random.Generator) -> Strokes:
    r = 70 * g.uniform(0.9, 1.1)
    out = [
        circle(128, 140, r),
        polygon(128, 152, 7, 3, rot=PI / 2),
        *_sym(line(78, 95, 85, 45, 118, 72), circle(103, 125, 8)),
    ]
    out += [arc(118, 158, 10, 0, PI), arc(138, 158, 10, 0, PI)]
    for dy in (-8, 0, 8):
        out += _sym(line(40, 150 + dy * 1.5, 95, 152 + dy * 0.5))
    return out


def _clock(g: np.random.Generator) -> Strokes:
    r = 100.0
    ticks = [
        line(
            128 + 0.85 * r * math.cos(a),
            128 + 0.85 * r * math.sin(a),
            128 + r * math.cos(a),
            128 + r * math.sin(a),
        )
        for a in np.arange(12) * TAU / 12
    ]
    return [
        circle(128, 128, r),
        *ticks,
        line(128, 128, 128, 60),
        line(128, 128, 128 + 50 * g.uniform(0.8, 1.2), 128),
    ]


def _dog(g: np.random.Generator) -> Strokes:
    r = 60 * g.uniform(0.9, 1.1)
    return [
        circle(128, 135, r),
        *_sym(ellipse(70, 120, 18, 40), circle(108, 120, 7)),
        circle(128, 152, 9),
        arc(118, 165, 10, 0, PI),
        arc(138, 165, 10, 0, PI),
    ]


def _elephant(g: np.random.Generator) -> Strokes:
    legs = [rect(x, 180, x + 22, 235) for x in (90, 120, 160, 190)]
    return [
        ellipse(150, 145, 80, 50 * g.uniform(0.9, 1.1)),
        circle(70, 110, 38),
        wave(45, 125, 40, 215, 6, 1.0),
        ellipse(88, 110, 20, 30),
        circle(60, 100, 4),
        line(230, 140, 245, 175),
        *legs,
    ]


def _eyeglasses(g: np.random.Generator) -> Strokes:
    r = 40 * g.uniform(0.9, 1.1)
    return [*_sym(circle(80, 128, r), line(80 - r, 128, 10, 110)), arc(128, 128, 16, PI, TAU)]


def _face(g: np.random.Generator) -> Strokes:
    return [
        circle(128, 128, 100),
        *_sym(circle(95, 105, 10 * g.uniform(0.8, 1.2))),
        line(128, 115, 128, 145),
        arc(128, 140, 40, 0.2 * PI, 0.8 * PI),
    ]


def _fish(g: np.random.Generator) -> Strokes:
    return [
        ellipse(115, 128, 75, 45 * g.uniform(0.85, 1.15)),
        line(185, 128, 235, 95, 235, 161, 185, 128),
        circle(75, 118, 6),
        arc(95, 128, 30, -0.3 * PI, 0.3 * PI),
    ]


def _flamingo(g: np.random.Generator) -> Strokes:
    t = np.linspace(0, 1, 60)
    neck = np.column_stack([110 - 25 * np.sin(t * PI), 105 - 80 * t])
    return [
        ellipse(150, 110, 45, 28 * g.uniform(0.9, 1.1)),
        neck,
        circle(108, 18, 10),
        line(116, 18, 132, 28),
        line(145, 138, 145, 240),
        line(158, 138, 160, 190, 178, 205),
    ]


def _house(g: np.random.Generator) -> Strokes:
    h = 120 * g.uniform(0.9, 1.1)
    return [
        rect(60, 230 - h, 196, 230),
        line(45, 230 - h, 128, 230 - h - 80, 211, 230 - h),
        rect(110, 170, 146, 230),
        *_sym(rect(75, 140, 100, 165)),
    ]


def _hurricane(g: np.random.Generator) -> Strokes:
    return [spiral(128, 128, 5, 110, turns=g.choice([2.5, 3.0, 3.5]))]


def _kangaroo(g: np.random.Generator) -> Strokes:
    return [
        ellipse(130, 140, 45, 65, rot=0.3),
        ellipse(100, 60, 22, 16),
        line(92, 48, 88, 25),
        line(106, 47, 108, 24),
        line(160, 190, 240, 230),
        line(120, 200, 95, 235, 140, 235),
        line(100, 120, 80, 140 * g.uniform(0.95, 1.05)),
    ]


def _octopus(g: np.random.Generator) -> Strokes:
    amp = 8 * g.uniform(0.7, 1.3)
    tent = [wave(128 + (i - 3.5) * 14, 140, 128 + (i - 3.5) * 30, 240, amp, 1.5) for i in range(4)]
    return [ellipse(128, 90, 60, 55), *_sym(circle(105, 85, 8)), *_sym(*tent)]


def _snowman(g: np.random.Generator) -> Strokes:
    k = g.uniform(0.9, 1.1)
    return [
        circle(128, 200, 50 * k),
        circle(128, 125, 38 * k),
        circle(128, 65, 26 * k),
        *_sym(circle(119, 60, 3), line(95, 125, 50, 100)),
        circle(128, 115, 3),
        circle(128, 135, 3),
    ]


def _sun(g: np.random.Generator) -> Strokes:
    n = int(g.choice([8, 12, 16]))
    rays = [
        line(
            128 + 65 * math.cos(a),
            128 + 65 * math.sin(a),
            128 + 110 * math.cos(a),
            128 + 110 * math.sin(a),
        )
        for a in np.arange(n) * TAU / n
    ]
    return [circle(128, 128, 50), *rays]


def _mona_lisa(g: np.random.Generator) -> Strokes:
    return [
        rect(30, 10, 226, 246),
        ellipse(128, 95, 35, 45 * g.uniform(0.9, 1.1)),
        *_sym(arc(128, 95, 52, 0.55 * PI, 1.45 * PI, n=40), line(108, 88, 120, 88)),
        line(60, 246, 80, 160, 176, 160, 196, 246),
        arc(128, 110, 14, 0.25 * PI, 0.75 * PI),
    ]


def _tree(g: np.random.Generator) -> Strokes:
    if g.random() < 0.5:
        return [rect(113, 160, 143, 240), circle(128, 100, 70 * g.uniform(0.9, 1.1))]
    return [rect(113, 190, 143, 240), line(40, 190, 128, 20, 216, 190, 40, 190)]


def _yoga(g: np.random.Generator) -> Strokes:
    out = [circle(128, 40, 18), line(128, 58, 128, 150)]
    if g.random() < 0.5:  # tree pose
        return [
            *out,
            line(70, 40, 128, 85, 186, 40),
            line(128, 150, 128, 240),
            line(128, 150, 165, 175, 128, 195),
        ]
    return [*out, *_sym(line(128, 85, 40, 85), line(128, 150, 70, 240))]  # star pose


TEMPLATES: dict[str, Callable[[np.random.Generator], Strokes]] = {
    "apple": _apple, "bicycle": _bicycle, "car": _car, "cat": _cat, "clock": _clock,
    "dog": _dog, "elephant": _elephant, "eyeglasses": _eyeglasses, "face": _face,
    "fish": _fish, "flamingo": _flamingo, "house": _house, "hurricane": _hurricane,
    "kangaroo": _kangaroo, "octopus": _octopus, "snowman": _snowman, "sun": _sun,
    "The Mona Lisa": _mona_lisa, "tree": _tree, "yoga": _yoga,
}  # fmt: skip


def procedural(word: str, rng: np.random.Generator) -> Strokes:
    """Clip-art version of `word` (falls back to a geometric composition)."""
    fn = TEMPLATES.get(word)
    return normalize(fn(rng)) if fn else geometric(rng)


def geometric(rng: np.random.Generator) -> Strokes:
    """2-6 perfect primitives arranged symmetrically about the vertical axis."""
    out: list[np.ndarray] = []
    for _ in range(int(rng.integers(2, 7))):
        kind = rng.choice(["circle", "rect", "polygon", "line"])
        dx, y, s = rng.uniform(0, 70), rng.uniform(40, 216), rng.uniform(12, 60)
        x = 128 - dx
        if kind == "circle":
            prim = circle(x, y, s)
        elif kind == "rect":
            prim = rect(x - s, y - s * 0.6, x + s, y + s * 0.6)
        elif kind == "polygon":
            prim = polygon(x, y, s, int(rng.integers(3, 7)))
        else:
            prim = line(x, y, x - s, y + rng.uniform(-s, s))
        out += [prim] if dx < 8 else _sym(prim)
    return normalize(out)


# ---- cleaning real doodles -------------------------------------------------------------------


def _path_len(s: np.ndarray) -> float:
    return float(np.hypot(*np.diff(s, axis=0).T).sum()) if len(s) > 1 else 0.0


def idealize_stroke(s: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Closed loops -> exact rectangle/polygon/ellipse; open strokes -> straight or smooth."""
    s = np.asarray(s, dtype=float)
    if len(s) < 3:
        return s
    length = _path_len(s)
    (x0, y0), (x1, y1) = s.min(0), s.max(0)
    w, h = x1 - x0, y1 - y0
    size = max(w, h, 1.0)
    gap = float(np.hypot(*(s[0] - s[-1])))
    if length > 0 and gap < 0.2 * length and min(w, h) > 0.15 * size:
        corners = rdp(s, 0.12 * size)
        if len(corners) == 5:
            return rect(x0, y0, x1, y1)
        if len(corners) in (4, 6):
            return np.vstack([corners[:-1], corners[:1]])
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if 0.8 < w / max(h, 1e-9) < 1.25:
            return circle(cx, cy, (w + h) / 4)
        return ellipse(cx, cy, w / 2, h / 2)
    simple = rdp(s, 0.06 * size)
    if len(simple) <= 3 or rng.random() < 0.5:
        return simple
    return chaikin(simple, 3)


def symmetrize(strokes: Strokes, rng: np.random.Generator) -> Strokes:
    """Mirror the left half onto the right; strokes crossing the axis are made symmetric."""
    x0, _, x1, _ = bbox(strokes)
    xc, tol = (x0 + x1) / 2, 0.05 * max(x1 - x0, 1.0)
    out: Strokes = []
    for s in strokes:
        s = np.asarray(s, dtype=float)
        if s[:, 0].max() <= xc + tol:
            out += [s, mirror(s, xc)]
        elif s[:, 0].min() < xc - tol:  # crosses the axis: keep its left part + mirror
            s = idealize_stroke(s, rng)
            left = s[s[:, 0] <= xc]
            if len(left) >= 2:
                out.append(np.vstack([left, mirror(left, xc)[::-1]]))
            else:
                out.append(s)
        # strokes entirely right of the axis are replaced by mirrored left strokes
    return out or strokes


def smooth(strokes: Strokes, rng: np.random.Generator) -> Strokes:
    return [chaikin(np.asarray(s, float), 3) for s in strokes]


def snap_to_grid(strokes: Strokes, rng: np.random.Generator) -> Strokes:
    step = float(rng.choice([12, 16, 24]))
    return [np.round(np.asarray(s, float) / step) * step for s in strokes]


def idealize(strokes: Strokes, rng: np.random.Generator) -> Strokes:
    return [idealize_stroke(s, rng) for s in strokes]


CLEAN_OPS: dict[str, tuple[float, Callable[[Strokes, np.random.Generator], Strokes]]] = {
    "idealize": (0.6, idealize),
    "symmetrize": (0.5, symmetrize),
    "smooth": (0.35, smooth),
    "grid": (0.15, snap_to_grid),
}


def clean_version(
    strokes: Strokes, rng: np.random.Generator, ops: list[str] | None = None
) -> tuple[Strokes, list[str]]:
    """A cleaned-up copy of a human doodle and the operations applied (at least one)."""
    if ops is None:
        ops = [name for name, (p, _) in CLEAN_OPS.items() if rng.random() < p]
        if not ops:
            ops = [str(rng.choice(list(CLEAN_OPS)))]
    out = [np.asarray(s, dtype=float) for s in strokes]
    for name in ops:
        out = CLEAN_OPS[name][1](out, rng)
    return normalize(out), ops
