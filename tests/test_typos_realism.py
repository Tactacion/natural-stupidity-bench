"""typos_one Be-One realism: answer features, the crowd stored on each item, and the hook.
The typings below are made-up test inputs for the code paths; they are never written as items."""

import random

import pytest

from nsb.scorers import typos as ts
from nsb.sources import typos_aalto as ta
from nsb.tasks.typos import TyposOne

CLEAN = "The red kite flew over the old barn."


def _f(typed: str) -> dict[str, float]:
    return dict(zip(ts.FEATURES, ts.answer_features(CLEAN, typed), strict=True))


def test_answer_features():
    copy = _f(CLEAN)
    assert copy["typos_0"] == 1 and copy["clean_copy"] == 1 and copy["typo_position"] == 0
    assert sum(copy[f"n_{g}"] for g in ts.TYPE_GROUPS) == 0
    swap = _f("The red kite felw over the old barn.")
    assert swap["typos_1"] == 1 and swap["n_transposition"] == 1 and swap["clean_copy"] == 0
    assert 0.3 < swap["typo_position"] < 0.6  # the middle of the sentence
    late = _f("The red kite flew over the old bran.")
    assert late["typo_position"] > swap["typo_position"]
    phone = _f("the red kite flew over the old barn")  # no capital, no full stop
    assert phone["lowercase_start"] == 1 and phone["clean_copy"] == 0
    assert phone["n_other"] == 1  # the dropped full stop (punctuation)
    assert len(ts.answer_features(CLEAN, "x")) == len(ts.FEATURES)
    assert ts.pattern(CLEAN, "The red kite felw over the old barn.") == ("1", ("transposition",))


def test_crowd_typings_leave_the_person_out_and_are_fixed():
    typed_by = {f"p{i}": CLEAN if i % 3 else CLEAN.replace("kite", "kiet") for i in range(500)}
    c = ta.crowd_typings("desktop", CLEAN, typed_by, "p7")
    assert c["n"] == ta.N_CROWD and c["of"] == 499 and sum(c["counts"].values()) == ta.N_CROWD
    assert c == ta.crowd_typings("desktop", CLEAN, typed_by, "p7")  # the same people each build
    small = ta.crowd_typings("desktop", CLEAN, {"a": CLEAN, "b": "x"}, "b")
    assert small == {"n": 1, "of": 1, "counts": {CLEAN: 1}}


def _items(n_people=40):
    parts = {
        f"{i}": {"FINGERS": "both_hands;thumbs", "WPM": "45", "USING_FEATURES": "[]"}
        for i in range(n_people)
    }
    sents = [f"Sentence number {k} is here." for k in range(10)]
    typings = []
    for i in range(n_people):
        for k, s in enumerate(sents):
            typed = s.replace("number", "nubmer") if (i + k) % 3 == 0 else s
            typings.append(ta.Typing(f"{i}", s, typed, k))
    old = ta.N_ONE
    ta.N_ONE = 20
    try:
        return ta.one_items("mobile", parts, typings)[0]
    finally:
        ta.N_ONE = old


def test_be_one_items_carry_their_crowd():
    items = _items()
    for it in items:
        crowd = it.meta["crowd_typings"]
        assert crowd["of"] == 39 and crowd["n"] == 39  # everyone else who typed the sentence
        assert set(crowd["counts"]) <= {
            it.prompt_inputs["text"],
            it.prompt_inputs["text"].replace("number", "nubmer"),
        }


def test_be_one_realism_hook():
    pytest.importorskip("nsb.eval.realism")
    items = _items()
    t = TyposOne()
    rng = random.Random(0)
    # a model that types like a random member of each sentence's crowd...
    humanlike = {
        it.id: [
            rng.choices(
                list(it.meta["crowd_typings"]["counts"]),
                weights=list(it.meta["crowd_typings"]["counts"].values()),
            )[0]
        ]
        for it in items
    }
    # ...and one that always types a three-typo version nobody produces
    odd = {it.id: ["Sentnce nmber 0 si hree"] for it in items}
    good, bad = t.be_one_realism(items, humanlike), t.be_one_realism(items, odd)
    mean = lambda r: sum(v["score"] for v in r.values()) / len(r)  # noqa: E731
    assert set(good) == {it.id for it in items}
    assert mean(good) > mean(bad)
    r = next(iter(good.values()))
    assert r["floor"] == 0.0 and r["ceiling"] == 0.5 and r["method"] == "discriminator"
    assert 0.0 <= r["run_pattern_match"] <= 1.0 and r["invalid"] == 0.0
    assert r["run_pattern_floor"] < r["run_pattern_ceiling"]  # random_edit < a held-out typist
    first = items[0].id
    assert good[first]["run_pattern_match"] > bad[first]["run_pattern_match"]
    assert good[first]["run_pattern_normalized"] > 0.5 > bad[first]["run_pattern_normalized"]
    assert good[first]["model_pattern"] in {"0", "1|transposition"}
    # an invalid answer is always told apart from a human typing
    none = t.be_one_realism(items, {it.id: [None] for it in items})
    assert all(v["score"] == 0.0 and v["auc"] == 1.0 and v["invalid"] == 1.0 for v in none.values())
    # an item without a stored crowd gets no realism score
    items[0].meta.pop("crowd_typings")
    assert items[0].id not in t.be_one_realism(items, humanlike)
