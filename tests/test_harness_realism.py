"""Be-One realism (nsb.eval.realism): the hook, both methods' helpers, normalization, reporting."""

from __future__ import annotations

import socket
from dataclasses import replace

import numpy as np
import pytest

from nsb.eval.cache import SampleCache
from nsb.eval.dummy import toy_arithmetic
from nsb.eval.realism import (
    auc,
    auc_realism,
    crossfit_discriminator,
    likelihood_realism,
)
from nsb.eval.runner import RunConfig, evaluate, plan_task
from nsb.eval.stats import summarize_tasks
from nsb.leaderboard.build import build_board, merge, task_data
from nsb.models import load_model
from nsb.models.config import make_entry


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, tmp_path):
    monkeypatch.setenv("NSB_CACHE", str(tmp_path / "default-cache.sqlite"))

    def refuse(*a, **k):
        raise RuntimeError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


# ---- helpers ----------------------------------------------------------------------------------


def test_auc_counts_ties_half_and_realism_maps_it_to_0_1():
    assert auc([1, 1], [0, 0]) == 1.0 and auc([0], [1]) == 0.0
    assert auc([1, 0], [1, 0]) == 0.5
    assert auc([], [1]) is None
    same = auc_realism([0.4, 0.6], [0.4, 0.6])
    assert (same["score"], same["floor"], same["ceiling"]) == (0.5, 0.0, 0.5)  # -> 1
    apart = auc_realism([0.9, 0.8], [0.1, 0.2])
    assert apart["score"] == 0.0 and apart["auc"] == 1.0  # -> 0


def test_likelihood_realism_means_model_random_and_human():
    r = likelihood_realism([-1.0, -3.0], [-5.0, -7.0], -1.5)
    assert (r["score"], r["floor"], r["ceiling"], r["method"]) == (-2.0, -6.0, -1.5, "likelihood")
    assert likelihood_realism([float("-inf"), -2.0], -4.0, -1.0)["score"] == -2.0  # non-finite out


def _features(rng, ids, shift):
    model = {i: rng.normal(shift, 1.0, size=(10, 3)).tolist() for i in ids}
    human = {i: rng.normal(0.0, 1.0, size=(10, 3)).tolist() for i in ids}
    return model, human


def _task_realism(scores) -> float:
    """The task-level normalized value: mean score / mean ceiling (floor 0)."""
    parts = [auc_realism(m, h) for m, h in scores.values()]
    return float(np.mean([p["score"] for p in parts]) / np.mean([p["ceiling"] for p in parts]))


def test_crossfit_discriminator_tells_obvious_models_apart_and_not_humans():
    rng = np.random.default_rng(0)
    ids = [f"i{k}" for k in range(30)]
    groups = {i: f"g{k // 3}" for k, i in enumerate(ids)}  # 3 items per cluster
    model, human = _features(rng, ids, shift=3.0)
    out = crossfit_discriminator(model, human, groups, folds=5)
    assert set(out) == set(ids) and all(len(m) == 10 and len(h) == 10 for m, h in out.values())
    assert _task_realism(out) < 0.1  # a model far from humans: realism near 0
    model, human = _features(rng, ids, shift=0.0)
    assert _task_realism(crossfit_discriminator(model, human, groups)) > 0.6  # near 1


# ---- the hook, end to end ---------------------------------------------------------------------


def _hook(items, answers):
    """A likelihood-style realism: 1 when the answer equals the true next action; a random
    answer scores 0.1, a held-out human 1.9 (the item's floor and ceiling)."""
    out = {}
    for it in items:
        target = str(it.next_action)
        got = answers[it.id]
        model = [1.0 if a is not None and str(a) == target else 0.0 for a in got]
        out[it.id] = {**likelihood_realism(model, 0.1, 1.9), "n": len(got)}
    return out


def _run(tmp_path, spec, variant="oracle"):
    cfg = RunConfig(
        splits=("test_public",), modes=("be_one",), limit=0, out_root=tmp_path / "runs",
        progress=False, n_boot=200,
    )  # fmt: skip
    model = load_model(f"stub:{variant}")
    return evaluate(
        model, make_entry(f"stub:{variant}"), spec, cfg, SampleCache(tmp_path / "c.sqlite"),
        plan=plan_task(spec, cfg),
    )  # fmt: skip


def test_realism_is_a_normalized_column_next_to_be_one(tmp_path):
    spec = replace(toy_arithmetic(), be_one_realism=_hook)
    res = _run(tmp_path, spec)
    items = [i for i in res["items"] if "be_one_realism" in i["v"]]
    assert items, "realism scored"
    assert all(i["bd"]["be_one_realism"] == [0.1, 1.9] for i in items)
    raws = [i["r"]["be_one_realism"] for i in items]
    expected = (np.mean(raws) - 0.1) / 1.8  # normalized after averaging
    assert 0.3 < expected < 1.0  # not clipped: the test checks the arithmetic
    e = res["scores"]["all"]["be_one_realism"]
    assert e["value"] == pytest.approx(expected)
    assert e["ci"] is not None and e["n_items"] == len(items)
    assert res["metrics"]["be_one_realism"]["n"] >= 1  # the hook's extra keys are metrics
    assert "be_one_realism" not in res["parse_rates"]  # it parses nothing of its own
    # NSB doesn't include it
    td = task_data(res, "personas")
    plain = summarize_tasks([task_data({**res, "items": [
        {**i, "v": {k: v for k, v in i["v"].items() if k != "be_one_realism"}}
        for i in res["items"]]}, "personas")], n_boot=0)  # fmt: skip
    assert summarize_tasks([td], n_boot=0)["nsb"]["value"] == pytest.approx(plain["nsb"]["value"])
    # the board reports it and keeps it with Be-One's run
    board = build_board([res], split="test_public", include_toy=True, n_boot=0)
    assert board["models"][0]["scores"]["all"]["be_one_realism"]["value"] == pytest.approx(expected)
    older = {**res, "created": "2000-01-01", "settings_hash": "old", "items": [
        {**i, "v": {k: v for k, v in i["v"].items() if k != "be_one_realism"}}
        for i in res["items"]]}  # fmt: skip
    merged = merge([older, res])
    assert merged["sources"]["be_one_realism"] == merged["sources"]["be_one"]


def test_a_broken_realism_hook_leaves_be_one_alone(tmp_path):
    def broken(items, answers):
        raise ValueError("boom")

    res = _run(tmp_path, replace(toy_arithmetic(), be_one_realism=broken))
    assert res["scores"]["all"]["be_one"]["value"] is not None
    assert res["scores"]["all"]["be_one_realism"]["value"] is None
    assert any("Be-One realism failed" in w for w in res["warnings"])


def test_legacy_tasks_supply_realism_with_a_method():
    from dataclasses import dataclass

    from nsb.eval.registry import from_legacy_task
    from nsb.tasks.base import Task as LegacyTask

    @dataclass
    class Plain(LegacyTask):
        name = "plain_realism_legacy"
        area = "math"

    @dataclass
    class Real(Plain):
        name = "real_realism_legacy"

        def be_one_realism(self, items, answers):
            return {}

    assert from_legacy_task(Plain()).be_one_realism is None
    assert from_legacy_task(Real()).be_one_realism is not None
