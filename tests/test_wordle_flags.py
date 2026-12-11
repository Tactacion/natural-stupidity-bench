"""The person-level assisted-play flag: implausible luck, and matching the solver across days."""

import datetime as dt
import random

import pytest

from nsb.scorers.wordle import feedback, to_emoji
from nsb.sources import wordle as W

rng = random.Random(7)
LETTERS = "ABCDEFGHIKLMNOPRSTU"
ANSWERS = sorted({"".join(rng.choice(LETTERS) for _ in range(5)) for _ in range(300)})
EXTRA = sorted({"".join(rng.choice(LETTERS) for _ in range(5)) for _ in range(100)} - set(ANSWERS))
DAYS = 40


def _game(i: int, author: str, day: int, guesses: list[str], target: str) -> dict:
    rows = [to_emoji(feedback(g, target)) for g in guesses]
    d = dt.date(2022, 2, 1) + dt.timedelta(days=day)
    return {
        "gid": f"g{i:05d}",
        "src": f"t1_c{i}",
        "date": d.isoformat(),
        "created_utc": int(dt.datetime(d.year, d.month, d.day, 12, tzinfo=dt.UTC).timestamp()),
        "puzzle": (d - W.PUZZLE_ZERO).days,
        "author_key": author,
        "author_bot": False,
        "guesses": guesses,
        "rows": rows,
        "target": target,
        "solved": rows[-1] == "🟩" * 5,
    }


def _left(board: list[tuple[str, tuple]]) -> list[str]:
    return [a for a in ANSWERS if all(feedback(g, a) == fb for g, fb in board)]


def _play(target: str, opener: str, pick) -> list[str]:
    guesses = [opener]
    while guesses[-1] != target and len(guesses) < 6:
        board = [(g, feedback(g, target)) for g in guesses]
        guesses.append(pick(board))
    return guesses


@pytest.fixture(scope="module")
def setup():
    sc = W._SolverCache(set(ANSWERS) | set(EXTRA), ANSWERS)
    people: dict[str, list[dict]] = {}
    i = 0
    prng = random.Random(1)
    for day in range(DAYS):
        target = ANSWERS[(day * 37) % len(ANSWERS)]
        for p in range(30):  # typical players: a fixed opener, then any answer still possible
            opener = EXTRA[p]
            g = _play(target, opener, lambda b: prng.choice(_left(b)))
            people.setdefault(f"typ{p:02d}", []).append(_game(i, f"typ{p:02d}", day, g, target))
            i += 1
        # knows the answer: a normal opener, then the answer straight away
        g = [EXTRA[50], target] if EXTRA[50] != target else [target]
        people.setdefault("lucky", []).append(_game(i, "lucky", day, g, target))
        i += 1

        # skilled but honest: when only a few answers are left, a better-than-uniform eye
        # for the answer (like favouring common words); otherwise a typical player
        def skilled(b, target=target):
            left = _left(b)
            if len(left) <= 4 and prng.random() < 0.25:
                return target
            return prng.choice(left)

        g = _play(target, EXTRA[52], skilled)
        people.setdefault("skilled", []).append(_game(i, "skilled", day, g, target))
        i += 1
        # follows the solver every step
        g = _play(target, EXTRA[51], lambda b: sc.best(b, False)[0])
        people.setdefault("solver", []).append(_game(i, "solver", day, g, target))
        i += 1
    return people, sc


def test_tail_at_least_matches_binomial():
    from math import comb

    p, n = 0.1, 20
    exact = sum(comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(5, n + 1))
    assert W.tail_at_least([p] * n, 5) == pytest.approx(exact)
    assert W.tail_at_least([0.5], 0) == 1.0 and W.tail_at_least([], 1) == 0.0


def test_flags_the_lucky_and_the_solver_follower_only(setup):
    people, sc = setup
    flags, rep = W.person_flags(people, sc)
    assert "implausible_luck" in flags["lucky"]
    assert "matches_solver" in flags["solver"]
    assert not any(a.startswith("typ") for a in flags), flags
    assert "skilled" not in flags  # an edge, not an implausible one
    assert rep["people_judged"] == 33 and rep["flagged"] == len(flags)
    assert 0.5 < rep["luck_scale_median_player"] < 2.0  # typical players are the null
    assert all(r["person_id"].startswith("p_") for r in rep["flagged_people"])
    assert all("hit_ps" not in r for r in rep["flagged_people"])


def test_few_games_are_never_judged(setup):
    people, sc = setup
    few = {"lucky": people["lucky"][: W.FLAG_MIN_GAMES - 1]}
    flags, rep = W.person_flags(few, sc)
    assert flags == {} and rep["people_judged"] == 0


def test_evidence_counts_hits_and_decisions(setup):
    people, sc = setup
    e = W.person_evidence(people["lucky"], sc)
    assert e["hits"] == sum(g["solved"] for g in people["lucky"])
    assert e["expected_hits"] < e["hits"] / 3  # far luckier than a uniform pick
    s = W.person_evidence(people["solver"], sc)
    assert s["decisions"] > 0 and s["matches"] / s["decisions"] > 0.8


def test_excluded_counts_per_split(setup):
    people, _ = setup
    out = W._excluded_counts(people, {"lucky": ["implausible_luck"]})
    assert out == {
        "people": 1,
        "games_by_split": {"dev": DAYS},
        "users_10plus_by_split": {"dev": 1},
    }


def test_fast_best_matches_solver_up_to_exact_ties(setup):
    from collections import Counter

    people, sc = setup
    S = sc.solver
    boards = [
        [(w, feedback(w, g["target"])) for w in g["guesses"][:k]]
        for gs in people.values()
        for g in gs[:3]
        for k in range(1, len(g["guesses"]))
    ]
    checked = 0
    for b in boards:
        cand = S.candidates(b)
        if len(cand) < 3:
            continue
        ours, ref = sc.best(b, False)[0], S.best_guess(b)
        checked += 1
        if ours != ref:  # only an exact tie may differ: same partition, same answer status

            def part(w, cand=cand):
                return sorted(Counter(S.P[S.gidx[w], cand].tolist()).values())

            cs = {S.answers[i] for i in cand}
            assert part(ours) == part(ref) and (ours in cs) == (ref in cs)
            assert ours < ref or ours in cs  # the documented tie-break
    assert checked >= 5


def test_parallel_evidence_equals_serial(setup):
    people, sc = setup
    some = dict(list(people.items())[:8])
    serial = W._all_evidence(some, sc, workers=1)
    parallel = W._all_evidence(some, sc, workers=2)
    assert serial.keys() == parallel.keys()
    for a in serial:
        assert serial[a] == parallel[a]  # deterministic: same numbers either way


def test_solver_test_looks_at_capped_games(setup, monkeypatch):
    people, sc = setup
    monkeypatch.setattr(W, "SOLVER_MAX_GAMES", 5)
    e = W.person_evidence(people["solver"], sc)
    full = len(people["solver"])
    assert e["games"] == full and e["match_days"] <= 5


def test_luck_needs_a_large_effect_not_just_significance(setup, monkeypatch):
    people, sc = setup
    monkeypatch.setattr(W, "LUCK_MIN_RATIO", 1e9)  # nobody is that lucky
    flags, rep = W.person_flags(people, sc)
    assert "implausible_luck" not in flags.get("lucky", [])
    assert rep["thresholds"]["luck_min_ratio"] == 1e9
    assert set(rep["luck_ratio_quantiles_by_games"]) == {"10-24", "25-49", "50-99", "100+"}
