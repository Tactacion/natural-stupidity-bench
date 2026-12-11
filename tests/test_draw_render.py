import numpy as np
import pytest
from PIL import Image

from nsb.render import bitmap, from_google, normalize, save_png, to_points, to_stroke3
from nsb.render.clean import (
    CLEAN_OPS,
    TEMPLATES,
    circle,
    clean_version,
    geometric,
    procedural,
)
from nsb.render.strokes import from_stroke3, rdp, resample


def test_from_google_and_to_points():
    s = from_google([[[0, 10, 20], [5, 5, 30]], [[1], [2]]])
    assert [a.shape for a in s] == [(3, 2), (1, 2)]
    assert to_points(s) == [[[0, 5], [10, 5], [20, 30]], [[1, 2]]]


def test_rdp_drops_collinear_points_and_keeps_corners():
    line = np.column_stack([np.arange(0, 101), np.zeros(101)]).astype(float)
    assert rdp(line, 2.0).tolist() == [[0, 0], [100, 0]]
    corner = np.array([[0, 0], [50, 0], [100, 0], [100, 50], [100, 100]], float)
    assert rdp(corner, 2.0).tolist() == [[0, 0], [100, 0], [100, 100]]


def test_resample_spacing():
    r = resample(np.array([[0, 0], [10, 0]], float), 1.0)
    assert len(r) == 11 and r[-1].tolist() == [10, 0]


def test_normalize_matches_simplified_conventions():
    s = normalize([np.array([[50, 60], [150, 60]], float), np.array([[50, 60], [50, 110]], float)])
    allp = np.concatenate(s)
    assert allp.min() == 0
    assert allp.max() == 255
    assert all(a.dtype == np.int16 for a in s)
    c = normalize([circle(128, 128, 100, n=400)])
    assert 10 < len(c[0]) < 40  # a perfect circle simplifies to a few dozen points


def test_normalize_is_nearly_idempotent_on_simplified_data():
    once = normalize([circle(100, 90, 60, n=300), np.array([[0, 0], [30, 80], [90, 20]], float)])
    twice = normalize(once)
    for a, b in zip(once, twice, strict=True):
        assert abs(len(a) - len(b)) <= 2  # RDP may drop a borderline vertex
        assert a[0].tolist() == b[0].tolist() and a[-1].tolist() == b[-1].tolist()


def test_stroke3_roundtrip():
    s = [np.array([[0, 0], [5, 5]], float), np.array([[9, 9]], float)]
    back = from_stroke3(to_stroke3(s))
    assert [a.tolist() for a in back] == [a.tolist() for a in s]


def test_bitmap_and_png(tmp_path):
    s = normalize([circle(128, 128, 100)])
    b = bitmap(s, 28)
    assert b.shape == (28, 28) and b.dtype == np.uint8
    assert b.max() > 200 and b[14, 14] < 50  # ring is inked, center is empty
    p = save_png(s, tmp_path / "x.png", size=96)
    with Image.open(p) as img:
        assert img.size == (96, 96)


def test_bitmap_empty_and_dot():
    assert bitmap([], 28).max() == 0
    assert bitmap([np.array([[100, 100]], float)], 28).max() > 0


@pytest.mark.parametrize("word", sorted(TEMPLATES))
def test_procedural_templates_are_valid(word):
    rng = np.random.default_rng(0)
    d = procedural(word, rng)
    pts = np.concatenate(d)
    assert len(d) >= 1 and pts.min() >= 0 and pts.max() == 255


def test_geometric_and_clean_versions_valid():
    rng = np.random.default_rng(1)
    assert len(geometric(rng)) >= 2
    human = normalize(
        [
            np.array([[10, 10], [60, 14], [118, 9], [122, 70], [9, 66], [12, 12]], float),
            np.array([[30, 30], [33, 41], [52, 38]], float),
            np.array([[90, 30], [100, 52]], float),
        ]
    )
    for op in CLEAN_OPS:
        out, ops = clean_version(human, rng, [op])
        assert ops == [op]
        pts = np.concatenate(out)
        assert pts.min() >= 0 and pts.max() <= 255
    out, ops = clean_version(human, rng)
    assert ops and set(ops) <= set(CLEAN_OPS)


def test_symmetrize_makes_drawing_symmetric():
    from nsb.scorers.drawing import symmetry

    rng = np.random.default_rng(2)
    lopsided = normalize(
        [np.array([[0, 0], [40, 100], [200, 120]], float), np.array([[10, 50], [20, 60]], float)]
    )
    sym, _ = clean_version(lopsided, rng, ["symmetrize"])
    assert symmetry(sym) > symmetry(lopsided)
    assert symmetry(sym) > 0.85
