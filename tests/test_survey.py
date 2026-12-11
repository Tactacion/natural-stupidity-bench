"""survey_says: answer extraction, ProtoQA matcher, scoring, builder and prompts.

The ProtoQA-style records below are hand-written test fixtures, not benchmark data.
"""

import json
import math
import random

import pytest

from nsb import io, paths
from nsb.schema import HumanGroundTruth, Item, Provenance
from nsb.scorers import survey
from nsb.scorers.survey import (
    UNMATCHED,
    Cluster,
    ProtoQAMatcher,
    _optimal_assignment,
    _partitions,
    extract_answer,
    family_feud_metrics,
    matcher_agreement,
    score_item,
)
from nsb.sources import protoqa
from nsb.tasks import get_task
from nsb.tasks.survey_says import SurveySays, SurveySaysExpert

pytest.importorskip("nltk")


def toy_item(counts=None, members=None) -> Item:
    counts = counts or {"car": 50, "bus": 30, "bike": 20}
    members = members or {"car": ["car", "my car"], "bus": ["bus"], "bike": ["bike", "bicycle"]}
    n = sum(counts.values())
    clusters = [{"key": k, "count": v, "answers": members[k]} for k, v in counts.items()]
    return Item(
        id="survey_says-toy",
        track="mistakes",
        task="survey_says",
        split="dev",
        area="everyday",
        persona={"type": "survey_respondent"},
        prompt_inputs={"question": "Name a way to get to work."},
        human_ground_truth=HumanGroundTruth(
            distribution={k: v / n for k, v in counts.items()},
            counts=counts,
            n=n,
            clusters=clusters,
        ),
        n_humans=n,
        human_entropy=0.5,
        provenance=Provenance(
            source="toy", url="https://x", license="CC0", original_id="1", redistributable=True
        ),
    )


# ---- extraction ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw, expected",
    [
        (" Age\n", "Age"),
        ("**Age.**", "Age"),
        ("Answer: their age", "their age"),
        ("My top answer is: a car", "a car"),
        ("Survey says... the beach!", "the beach"),
        ("I'd say umbrella", "umbrella"),
        ("Probably sunscreen.", "sunscreen"),
        ("1. Dog", "Dog"),
        ("Cake (because of the eggs and sugar)", "Cake"),
        ("Cold - it keeps your hands warm", "Cold"),
        ('"Pizza"', "Pizza"),
        ("\n\nPie\nMore text", "Pie"),
        ("", None),
        ("  \n ", None),
        ("**", None),
        (None, None),
    ],
)
def test_extract_answer(raw, expected):
    assert extract_answer(raw) == expected


# ---- vendored ProtoQA pieces ----------------------------------------------------------------
def test_partitions_match_more_itertools():
    assert list(_partitions([])) == [[[]]]
    expected = [[["a", "b", "c"]], [["a"], ["b", "c"]], [["a", "b"], ["c"]], [["a"], ["b"], ["c"]]]
    assert sorted(map(str, _partitions(["a", "b", "c"]))) == sorted(map(str, expected))


def test_optimal_assignment():
    assert _optimal_assignment([[1.0, 0.0], [0.0, 1.0]]) == 2.0
    assert _optimal_assignment([[0.9, 0.8], [0.85, 0.1]]) == pytest.approx(1.65)
    assert _optimal_assignment([[0.0], [1.0], [0.5]]) == 1.0  # rectangular, transposed
    assert _optimal_assignment([]) == 0.0


def test_wordnet_score_examples():
    assert survey.wordnet_score("car", "car") == 1.0
    assert survey.wordnet_score("automobile", "car") == 1.0  # same WordNet synset
    assert survey.wordnet_score("the car", "car") == 1.0  # stopwords are dropped
    assert survey.wordnet_score("red car", "car") == 0.5  # half the tokens match
    assert survey.wordnet_score("banana", "car") == 0.0


def test_protoqa_matcher_assigns_clusters():
    clusters = survey.item_clusters(toy_item())
    m = ProtoQAMatcher("wordnet")
    assert m.match("Automobile", clusters) == "car"
    assert m.match("bicycle", clusters) == "bike"
    assert m.match("banana", clusters) is None
    assert m.match("red car", clusters) is None  # 0.5 rounds to 0 (np.round is half-to-even)
    assert ProtoQAMatcher("exact").match("automobile", clusters) is None
    assert ProtoQAMatcher("exact").match("BUS", clusters) == "bus"  # lowercased first


def test_protoqa_matcher_prefers_bigger_cluster_on_ties():
    clusters = (Cluster("small", 5, ("dog",)), Cluster("big", 40, ("dog house", "dog")))
    assert ProtoQAMatcher("wordnet").match("dog", clusters) == "big"


# ---- scoring ------------------------------------------------------------------------------
def test_family_feud_metrics():
    it = toy_item()
    m = family_feud_metrics(it, ["car", "car", "bus", UNMATCHED, None])
    assert math.isclose(m["ff_score"], (0.5 + 0.5 + 0.3) / 5)
    assert math.isclose(m["ff_norm"], m["ff_score"] / 0.5)
    assert m["ff_mode"] == 0.5
    assert m["unmatched"] == 0.2


def test_score_item_matches_human_distribution():
    it = toy_item()
    perfect = score_item(it, ["car"] * 10 + ["bus"] * 6 + ["bike"] * 4)
    assert perfect["tvd"] == pytest.approx(0.0)
    assert perfect["top1"] == 1.0
    assert perfect["ff_score"] == pytest.approx(perfect["human_mass"])
    off = score_item(it, [UNMATCHED] * 20)
    assert off["tvd"] == pytest.approx(1.0)
    assert off["ff_score"] == 0.0 and off["unmatched"] == 1.0
    assert off["loglik"] < perfect["loglik"]
    assert "too_smart" not in perfect


def test_matcher_agreement_counts():
    clusters = survey.item_clusters(toy_item())
    r = matcher_agreement(
        [("car", clusters), ("automobile", clusters), ("banana", clusters)],
        ProtoQAMatcher("wordnet"),
        ProtoQAMatcher("exact"),
    )
    assert r["counts"] == {"both_same": 1, "a_only": 1, "both_unmatched": 1}
    assert r["agreement"] == pytest.approx(2 / 3)


# ---- task ---------------------------------------------------------------------------------
def test_task_registered_and_parses():
    task = get_task("survey_says")
    assert isinstance(task, SurveySays)
    it = toy_item()
    assert task.parse(it, "Answer: my car.") == "car"
    assert task.parse(it, "a spaceship") == UNMATCHED
    assert task.parse(it, "") is None


def test_stub_answers_are_board_strings():
    it = toy_item()
    rng = random.Random(0)
    strings = {a for c in survey.item_clusters(it) for a in c.answers}
    assert all(SurveySays().stub_answer(it, rng) in strings for _ in range(50))


def test_prompts_both_modes():
    it = toy_item()
    human, expert = SurveySays().prompt(it), SurveySaysExpert().prompt(it)
    for p in (human, expert):
        assert "Name a way to get to work." in p.user
        assert p.system and "$" not in p.user + p.system + p.completion
        assert p.completion.endswith(":")  # base model continues on the same line
    assert "typical" in human.system.lower() or "most people" in human.system.lower()
    assert "defensible" in expert.system.lower()
    assert human.completion != expert.completion


def test_aggregate_reports_matcher_and_mode():
    task = SurveySaysExpert()
    rows = [{"ff_score": 0.2, "tvd": 0.5}, {"ff_score": 0.4, "tvd": 0.7}]
    agg = task.aggregate(rows)
    assert agg["mode"] == "expert" and agg["matcher"] == "protoqa"
    assert agg["ff_score"] == pytest.approx(0.3)


# ---- builder ------------------------------------------------------------------------------
def _rec(qid, question, clusters, raw=None, source="umass-crowdsource"):
    return {
        "metadata": {"id": qid, "source": source},
        "question": {"original": question + " ", "normalized": question.lower()},
        "answers": {
            "raw": raw if raw is not None else {a[0]: c for a, c in clusters},
            "clusters": {
                f"{qid}.{i}": {"count": c, "answers": a} for i, (a, c) in enumerate(clusters)
            },
        },
        "num": {"answers": sum(c for _, c in clusters), "clusters": len(clusters)},
    }


@pytest.fixture
def fake_files(tmp_path):
    crowd = [
        _rec(
            "r9q1",
            "Name a pet.",
            [(["dog", "puppy"], 60), (["cat"], 38)],
            raw={"dog": 55, "puppy": 5, "cat": 38, "asdf": 1},
        )
    ]
    site = "https://www.familyfeudinfo.com"
    q3 = [(["monday"], 90), (["friday"], 30), (["sunday"], 5)]
    scraped = [
        _rec("s1", "Name a fruit.", [(["apple"], 50), (["banana"], 30), (["pear"], 9)], None, site),
        _rec("s2", "Name a color.", [(["red"], 0), (["blue"], 40), (["green"], 20)], None, site),
        _rec("s3", "Name a day.", q3, None, site),
        _rec("s4", "Name a car.", [(["ford"], 60), (["bmw"], 30)], None, site),
        _rec("s5", "Name a pet.", [(["dog"], 60), (["cat"], 20), (["fish"], 10)], None, site),
        _rec("s6", "Name a tree.", [(["oak"], 20), (["pine"], 10), (["elm"], 5)], None, site),
        _rec("s7", "Name a bad word.", [(["x"], 50), (["y"], 30), (["z"], 10)], None, site),
    ]
    omitted = [_rec("o1", "Name a bad word.", [(["x"], 50)], None, site)]
    files = {}
    for name, rows in [("crowdsourced", crowd), ("scraped_dev", scraped), ("omitted", omitted)]:
        p = tmp_path / f"{name}.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
        files[name] = p
    return files


def test_build_items_filters_and_provenance(fake_files):
    items, dropped = protoqa.build_items(fake_files)
    by_id = {it.provenance.original_id: it for it in items}
    assert set(by_id) == {"r9q1", "s1"}
    assert dropped == {
        "scraped_dev:zero_count_cluster": 1,
        "scraped_dev:board_total_over_100": 1,
        "scraped_dev:fewer_than_3_clusters": 1,
        "scraped_dev:duplicate_question": 1,  # same question as the crowdsourced r9q1
        "scraped_dev:board_total_under_50": 1,
        "scraped_dev:omitted_by_protoqa": 1,
    }
    crowd, scraped = by_id["r9q1"], by_id["s1"]
    assert crowd.split in ("test_public", "test_private")
    assert scraped.split == "dev"
    assert "SCRAPED" in scraped.provenance.notes and scraped.meta["collection"] == "scraped"
    assert scraped.provenance.license == "CC BY 4.0" and protoqa.COMMIT in scraped.provenance.url
    gt = crowd.human_ground_truth
    assert gt.n == crowd.n_humans == 98
    assert gt.counts == {"dog": 60, "cat": 38}
    assert gt.model_extra["clusters"][0]["answers"] == ["dog", "puppy"]
    assert gt.model_extra["clusters"][0]["raw_counts"] == {"dog": 55, "puppy": 5}
    assert gt.model_extra["raw_unclustered"] == {"asdf": 1}
    assert gt.model_extra["n_raw_responses"] == 99
    assert crowd.prompt_inputs["question"] == "Name a pet."
    assert 0 < crowd.human_entropy < 1


def test_cluster_labels_are_unique():
    rec = _rec("q", "Q", [(["a", "b"], 5), (["a"], 3)], raw={"a": 6, "b": 2})
    clusters, _ = protoqa.build_clusters(rec)
    keys = [c["key"] for c in clusters]
    assert len(set(keys)) == 2 and keys[0] == "a"


def test_build_writes_review_and_partitions(fake_files, tmp_path, monkeypatch):
    for name, sub in [("PUBLIC", "public"), ("RESTRICTED", "restricted"), ("PRIVATE", "private")]:
        monkeypatch.setattr(paths, name, tmp_path / sub)
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    items, dropped = protoqa.build_items(fake_files)
    io.write_items(items, "survey_says")
    review = protoqa.write_review(items, dropped, tmp_path / "review.md")
    text = review.read_text()
    assert "Name a fruit." in text and "apple — 50" in text
    loaded = io.load_items("survey_says")
    assert {it.id for it in loaded} == {it.id for it in items}


def test_check_license(tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.write_text("Attribution 4.0 International\n\n====")
    bad.write_text("MIT License")
    protoqa.check_license(good)
    with pytest.raises(RuntimeError):
        protoqa.check_license(bad)


def test_entropy_histogram():
    it = toy_item()
    assert protoqa.entropy_histogram([it]) == {"dev": {"0.5-0.6": 1}}
