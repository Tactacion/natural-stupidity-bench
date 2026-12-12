"""Matcher label workflow: blind split, model pre-labels with src, blind check, sliced scoring.
No paid calls: a fake labeller stands in for the API model."""

from __future__ import annotations

import json
import re

import pytest

from nsb.scorers import survey_labels as L


def _pairs(n: int = 50) -> list[dict]:
    return [
        {
            "pair_id": f"P{i:03d}",
            "item_id": f"item{i}",
            "split": "dev",
            "question": f"Question {i}?",
            "answer": f"answer{i}",
            "clusters": [
                {"key": f"a{i}", "answers": [f"a{i}", f"alpha{i}"]},
                {"key": f"b{i}", "answers": [f"b{i}"]},
            ],
        }
        for i in range(1, n + 1)
    ]


@pytest.fixture
def files(tmp_path, monkeypatch):
    for name in (
        "LABELS_MD",
        "BLIND_MD",
        "PAIRS_JSON",
        "PREDICTIONS_JSON",
        "VALIDATION_JSON",
        "PRELABELS_JSON",
        "BLIND_MODEL_JSON",
    ):
        suffix = ".md" if name.endswith("_MD") else ".json"
        monkeypatch.setattr(L, name, tmp_path / f"{name.lower()}{suffix}")
    L.PAIRS_JSON.write_text(json.dumps(_pairs()))
    return tmp_path


class FakeLabeller:
    """Says group 1 for odd pairs, 0 for even ones, '?' for pair 7; counts usage."""

    client = object()

    def __init__(self):
        self.usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}
        self.sample_stats = {"refused": 0}
        self.seen: list[str] = []

    def request(self, prompt):
        return prompt

    def _one(self, req, client):
        _, turns = req.split_system()
        i = int(re.search(r"Answer: answer(\d+)", turns[0]["content"]).group(1))
        self.seen.append(f"P{i:03d}")
        self.usage["requests"] += 1
        label = "?" if i == 7 else ("1" if i % 2 else "0")
        return f"Label: {label}\nReason: fake reason {i}"


def test_blind_split_sets_aside_pairs_no_model_sees(files):
    assert L.main(["blind", "--n", "10"]) == 0
    pairs = json.loads(L.PAIRS_JSON.read_text())
    blind = {p["pair_id"] for p in pairs if p["set"] == "blind"}
    assert len(blind) == 10
    blind_md, assisted_md = L.read_md(L.BLIND_MD), L.read_md(L.LABELS_MD)
    assert set(blind_md) == blind and not set(assisted_md) & blind
    assert len(assisted_md) == 40
    assert "src:" not in L.BLIND_MD.read_text() and "Reason:" not in L.BLIND_MD.read_text()
    assert L.main(["blind", "--n", "10"]) == 1  # never re-drawn


def test_model_labels_need_the_blind_split_first(files):
    assert L.main(["prelabel", "--allow-paid"], model=FakeLabeller()) == 1


def test_prelabel_fills_only_blank_assisted_pairs_with_src_fable(files):
    L.main(["blind", "--n", "10"])
    pairs = json.loads(L.PAIRS_JSON.read_text())
    first = next(p for p in pairs if p["set"] == "assisted")
    md = L.read_md(L.LABELS_MD)
    md[first["pair_id"]] = {"value": "2", "src": "human", "reason": ""}  # a person got there first
    L.write_assisted_md(pairs, md)

    fake = FakeLabeller()
    assert L.main(["prelabel", "--allow-paid"], model=fake) == 0
    blind = {p["pair_id"] for p in pairs if p["set"] == "blind"}
    assert not set(fake.seen) & blind  # the model never saw a blind pair
    assert first["pair_id"] not in fake.seen and len(fake.seen) == 39
    md = L.read_md(L.LABELS_MD)
    assert md[first["pair_id"]] == {"value": "2", "src": "human", "reason": ""}
    others = [lab for pid, lab in md.items() if pid != first["pair_id"]]
    assert all(lab["src"] == "fable" and lab["reason"].startswith("fake reason") for lab in others)
    assert json.loads(L.PRELABELS_JSON.read_text())["usage"]["requests"] == 39
    assert L.read_md(L.BLIND_MD) and all(not v["value"] for v in L.read_md(L.BLIND_MD).values())


def test_blind_check_waits_for_every_human_label_then_reports_agreement(files):
    L.main(["blind", "--n", "10"])
    assert L.main(["blind-check", "--allow-paid"], model=FakeLabeller()) == 1  # still blank
    pairs = json.loads(L.PAIRS_JSON.read_text())
    blind = [p for p in pairs if p["set"] == "blind"]
    # the person agrees with the fake on all but one blind pair
    text = L.BLIND_MD.read_text()
    for k, p in enumerate(blind):
        i = int(p["pair_id"][1:])
        mine = "1" if i % 2 else "0"
        if k == 0:
            mine = "0" if mine == "1" else "1"
        text = text.replace(f"### {p['pair_id']}\n", f"### {p['pair_id']}\n", 1)
        a = text.index(f"### {p['pair_id']}")
        b = text.index("Label:", a)
        text = text[:b] + f"Label: {mine}" + text[b + len("Label:") :]
    L.BLIND_MD.write_text(text)
    assert L.main(["blind-check", "--allow-paid"], model=FakeLabeller()) == 0
    rep = json.loads(L.BLIND_MODEL_JSON.read_text())["agreement"]
    assert rep["n_human_definite"] == 10
    assert len(rep["disagreements"]) == 1 + sum(p["pair_id"] == "P007" for p in blind[1:])


@pytest.mark.parametrize(
    "text, value",
    [
        ("Label: 2\nReason: same thing", "2"),
        ("**Label:** 0\n**Reason:** a different thing", "0"),
        ("Label: ?\nReason: can't tell", "?"),
        ("Label: 9\nReason: too high", "?"),
        ("I think it's the first one", "?"),
        ("", "?"),
    ],
)
def test_parse_model_label(text, value):
    p = _pairs(1)[0]
    got = L.parse_model_label(text, p)
    assert got["value"] == value and got["reason"]


def test_gate_reads_human_labels_only(files):
    L.main(["blind", "--n", "10"])
    pairs = json.loads(L.PAIRS_JSON.read_text())
    by_set = {s: [p for p in pairs if p["set"] == s] for s in ("blind", "assisted")}
    # blind: human says group 1 everywhere; assisted: 5 confirmed (group 1), rest model-only (0)
    text = L.BLIND_MD.read_text().replace("Label:", "Label: 1")
    L.BLIND_MD.write_text(text)
    md = {
        p["pair_id"]: {"value": "1", "src": "human" if k < 5 else "fable", "reason": "r"}
        for k, p in enumerate(by_set["assisted"])
    }
    for k, p in enumerate(by_set["assisted"]):
        if k >= 5:
            md[p["pair_id"]]["value"] = "0"
    L.write_assisted_md(pairs, md)
    # an "llm" matcher that always picks group 1: perfect on human labels, wrong on model labels
    preds = {p["pair_id"]: {"llm": p["clusters"][0]["key"]} for p in pairs}
    L.PREDICTIONS_JSON.write_text(json.dumps(preds))
    assert L.main(["score"]) == 0
    rep = json.loads(L.VALIDATION_JSON.read_text())
    assert rep["n"] == {"blind": 10, "confirmed": 5, "unreviewed": 35, "human": 15}
    assert rep["human"]["llm"]["gate_pass"] is True
    assert rep["unreviewed"]["llm"]["agreement"] == 0.0


def test_spending_cap_stops_early_and_keeps_partial_labels(files):
    L.main(["blind", "--n", "10"])
    fake = FakeLabeller()
    pairs = [p for p in json.loads(L.PAIRS_JSON.read_text()) if p["set"] == "assisted"]
    got = L.label_with_model(fake, pairs, spent=lambda: 0.1 * len(fake.seen), max_usd=0.5)
    assert len(got) == 5


def test_predict_adds_a_named_llm_judge_and_keeps_earlier_predictions(files, monkeypatch):
    class Judge:
        def sample(self, prompt, *, k, temperature, item=None, task=None):
            return ["1"]

    pairs = json.loads(L.PAIRS_JSON.read_text())[:3]
    monkeypatch.setattr(
        L,
        "_clusters",
        lambda p: tuple(L.survey.Cluster(c["key"], 10, tuple(c["answers"])) for c in p["clusters"]),
    )
    old = {p["pair_id"]: {"llm": "kept"} for p in pairs}
    got = L.predict(pairs, (), L.llm_matchers("fake:judge", False, Judge()), old)
    for p in pairs:
        assert got[p["pair_id"]]["llm"] == "kept"
        assert got[p["pair_id"]]["llm[fake:judge]"] == p["clusters"][0]["key"]
