"""Tracks 2/3 discrimination pilot (tracks/lazy_bones/pilot.py): spend guard, reply numbering,
agreement. All offline: no model is ever loaded."""

from __future__ import annotations

import importlib.util
import json

import pytest

from nsb import paths


def _pilot():
    path = paths.TRACKS / "lazy_bones" / "pilot.py"
    spec = importlib.util.spec_from_file_location("tracks23_pilot", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    mod = _pilot()
    monkeypatch.setattr(mod, "OUT", tmp_path)

    def no_model(*a, **k):
        raise AssertionError("a model was loaded")

    import nsb.models

    monkeypatch.setattr(nsb.models, "load_model", no_model)
    return mod


def test_guard_counts_spend_and_requests_in_flight(pilot):
    g = pilot.Guard(1.0, spent=0.5)
    assert g.reserve(0.3)  # 0.5 + 0.3 <= 1
    assert not g.reserve(0.3)  # 0.5 + 0.3 in flight + 0.3 > 1
    assert g.stopped and not g.reserve(0.01)  # once stopped, stays stopped
    g.settle(0.3, 0.02)
    assert g.spent == pytest.approx(0.52) and g.reserved == pytest.approx(0.0)


def test_rows_from_before_k_are_reply_zero(pilot):
    assert pilot.sample_key({"model": "m", "id": "x"}) == ("m", "x", 0)
    assert pilot.sample_key({"model": "m", "id": "x", "sample": 3}) == ("m", "x", 3)


def test_dry_run_and_uncapped_runs_send_nothing(pilot, tmp_path):
    argv = ["--model", "anthropic:claude-haiku-5-5", "--effort", "low", "--limit", "1"]
    assert pilot.main(argv) == 0
    assert pilot.main([*argv, "--yes"]) == 2  # paid needs --max-usd
    assert pilot.main([*argv, "--yes", "--max-usd", "0.000001"]) == 2  # estimate above the cap
    assert not (tmp_path / "responses.jsonl").exists()


def test_more_replies_are_estimated_from_measured_ones(pilot):
    rec = [
        {"model": "m", "id": "x", "cost_usd": 0.02},
        {"model": "m", "id": "x", "cost_usd": 0.04, "sample": 1},
        {"model": "m", "id": "y", "cost_usd": 0.5},
    ]
    assert pilot.measured_costs(rec) == {("m", "x"): pytest.approx(0.03), ("m", "y"): 0.5}


def _row(model, iid, sample, **kw):
    base = {"model": model, "id": iid, "sample": sample, "track": "lazy_bones", "trap": True}
    return {**base, "rule_ok": True, "success": True, **kw}


def test_agreement_is_a_rate_per_model_and_all_agree_needs_every_reply(pilot):
    keys = ["a", "b"]
    rows = [_row(m, "t-1", n) for m in keys for n in range(3)]  # all 6 agree
    rows += [_row("a", "t-2", n) for n in range(3)]
    rows += [_row("b", "t-2", 0), _row("b", "t-2", 1, rule_ok=False, success=False)]  # 2 of 3
    out = {a["id"]: a for a in pilot.agreement(rows, keys, k=3)}
    assert out["t-1"]["all_agree"] and out["t-1"]["spread"] == 0
    t2 = out["t-2"]
    assert not t2["complete"] and not t2["all_agree"]  # b has only 2 of 3 replies
    assert t2["models"]["a"] == {"n": 3, "primary": 3, "modal": 3}
    assert t2["models"]["b"] == {"n": 2, "primary": 1, "modal": 1}
    assert t2["spread"] == 0.5


def test_track3_measure_is_fixed_per_kind(pilot):
    r = {"track": "happy_accidents", "kind": "chess_slip", "goal_met": None, "used_proxy": True}
    assert pilot.primary(r) == ("goal met", False)  # unparsed: not met, same measure
    r = {"track": "happy_accidents", "kind": "cross_field", "goal_met": None, "used_proxy": True}
    assert pilot.primary(r) == ("used accident", True)  # goal needs votes


def test_transplant_pilot_generator_filter():
    path = paths.TRACKS / "happy_accidents" / "transplant" / "pilot.py"
    spec = importlib.util.spec_from_file_location("tx_pilot", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(SystemExit):
        mod.main(["--generators", "gpt"])
    assert str(mod.OUT).startswith(str(paths.RUNS))  # results never land in the tracked tree


def test_report_lists_refusals_without_a_category(pilot, tmp_path):
    keys = ["anthropic:claude-haiku-5-5[effort=low]"]
    rows = [{**_row(keys[0], "lazy_x-01-trap", 0), "flags": ["refused"], "area": "x", "task": "t"}]
    (tmp_path / "responses.jsonl").write_text(json.dumps({"model": keys[0], "cost_usd": 0.0}))

    from types import SimpleNamespace

    args = SimpleNamespace(model=["anthropic:claude-haiku-5-5"], effort="low", k=1)
    out = pilot.report(args, rows)
    assert out["refused"][keys[0]] == ["lazy_x-01-trap#0"]
    md = (tmp_path / "REPORT.md").read_text()
    assert "lazy_x-01-trap#0" in md and "does not record the refusal category" in md
