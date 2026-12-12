"""Wordle Know, share-weighted (user, 2026-12-12).

Score = the share of humans who gave the model's answer; metrics hit (top answer, ties count),
top3_hit (among the 3 most common; all answers tied for 3rd count) and human_mass; normalization
ceiling = the top answer's share (exported by the task), floor = the harness's random valid
guess under the same scorer.
"""

from __future__ import annotations

import math

import pytest

from nsb.eval.normalize import compute_bounds, normalize
from nsb.eval.registry import from_legacy_task
from nsb.schema import Item
from nsb.tasks.wordle import KNOW_SCALE, Wordle, know_metrics

WORDS = ["STEAL", "ARISE", "SLATE", "ADIEU", "CRANE", "STARE", "RAISE", "AUDIO", "TRACE", "CRONY"]


def test_score_is_the_share_of_humans_who_gave_the_answer():
    d = {"STEAL": 0.4, "ARISE": 0.3, "SLATE": 0.2, "ADIEU": 0.1}
    m = know_metrics(d, ["ARISE"])
    assert m["score"] == m["human_mass"] == pytest.approx(0.3)
    assert (m["hit"], m["top3_hit"], m["top_share"]) == (0.0, 1.0, 0.4)
    assert know_metrics(d, ["STEAL"])["hit"] == 1.0
    m = know_metrics(d, ["ADIEU", "ZZZZZ", None, "STEAL"])  # averaged over samples
    assert m["score"] == pytest.approx((0.1 + 0 + 0 + 0.4) / 4)
    assert m["hit"] == 0.25 and m["top3_hit"] == 0.25 and m["invalid"] == 0.25


def test_ties_count_for_hit_and_for_third_place():
    d = {"STEAL": 0.3, "ARISE": 0.3, "SLATE": 0.1, "ADIEU": 0.1, "CRANE": 0.1, "AUDIO": 0.1}
    assert know_metrics(d, ["ARISE"])["hit"] == 1.0  # tied for top
    # 3rd place (0.1) is a four-way tie: all four count as top 3
    for w in ("SLATE", "ADIEU", "CRANE", "AUDIO"):
        assert know_metrics(d, [w])["top3_hit"] == 1.0
    d2 = {"STEAL": 0.5, "ARISE": 0.2, "SLATE": 0.15, "ADIEU": 0.15 - 1e-12, "CRANE": 0.0001}
    assert know_metrics(d2, ["ADIEU"])["top3_hit"] == 1.0  # float-equal counts as tied
    assert know_metrics(d2, ["CRANE"])["top3_hit"] == 0.0
    # fewer than 3 answers: every answer is in the top 3
    assert know_metrics({"STEAL": 0.6, "ARISE": 0.4}, ["ARISE"])["top3_hit"] == 1.0


def test_catch_all_buckets_never_count():
    d = {"<other>": 0.5, "STEAL": 0.3, "ARISE": 0.2}
    m = know_metrics(d, ["<other>"])
    assert m["score"] == 0.0 and m["hit"] == 0.0 and m["top_share"] == 0.3
    assert know_metrics({}, ["STEAL"])["score"] is None


def _item(dist: dict[str, float], kind: str = "open") -> Item:
    return Item.model_validate(
        {
            "schema_version": 2,
            "id": f"wordle-{kind}-test",
            "track": "mistakes",
            "task": "wordle",
            "split": "dev",
            "area": "word_games",
            "persona": {"type": "wordle_player", "description": "a typical r/wordle player"},
            "prompt_inputs": {"kind": kind, "puzzle": None, "period": "2022-03",
                              "guess_number": 1, "board": []},
            "human_ground_truth": {"distribution": dist, "n": 100},
            "n_humans": 100,
            "score_modes": ["know", "be_crowd"],
            "provenance": {"source": "test", "url": "test", "license": "test",
                           "original_id": "test", "redistributable": False},
            "floor_baseline": "random_valid_guess",
        }
    )  # fmt: skip


@pytest.fixture(scope="module")
def spec():
    t = Wordle()
    t.__dict__["valid"] = set(WORDS)  # no raw word list needed
    return from_legacy_task(t)


DIST = {"STEAL": 0.06, "ARISE": 0.05, "SLATE": 0.04, "ADIEU": 0.035, "CRANE": 0.015, "CRONY": 0.8}


def test_harness_uses_the_share_weighted_scorer(spec):
    it = _item({**DIST, "CRONY": 0.0, "AUDIO": 0.8})
    s = spec.scorer(it, ["ADIEU"], "know")
    assert s.score == pytest.approx(0.035)
    assert set(s.metrics) >= {"hit", "top3_hit", "human_mass", "top_share"}
    assert s.metrics["top3_hit"] == 0.0 and s.metrics["hit"] == 0.0


def test_ceiling_is_the_top_share_and_the_floor_is_the_harness_random_guess(spec):
    d = {"STEAL": 0.3, "ARISE": 0.25, "SLATE": 0.2, "ADIEU": 0.15, "CRANE": 0.1}
    it = _item(d)
    assert spec.floor_ceiling(it, "know") == (None, 0.3)
    assert spec.floor_ceiling(it, "be_crowd") is None  # other modes: the harness's bounds
    b = compute_bounds(spec, it, "know", k=1, reps=50)
    assert b.source == "harness/task" and b.ceiling == 0.3
    # a random valid guess (10 words, 5 with human mass summing to 1): expected share 0.1
    assert b.floor == pytest.approx(0.1, abs=0.03)
    top = spec.scorer(it, ["STEAL"], "know").score
    assert normalize(top, b.floor, b.ceiling) == pytest.approx(1.0)
    runner_up = normalize(spec.scorer(it, ["ARISE"], "know").score, b.floor, b.ceiling)
    assert 0.5 < runner_up < 1.0  # a near-tied second answer now earns most of the credit


def test_aggregate_labels_the_know_scale():
    rows = [{"score": 0.03, "human_mass": 0.03, "hit": 0.0, "top3_hit": 1.0, "top_share": 0.06}]
    out = Wordle().aggregate(rows)
    assert out["scale"] == KNOW_SCALE
    assert KNOW_SCALE == (
        "Know: 0 = random valid guess, 1 = always naming the most common human answer "
        "(share-weighted)"
    )
    assert "scale" not in Wordle().aggregate([{"score": 0.5, "tvd": 0.5}])
    assert math.isclose(out["top3_hit"], 1.0)
