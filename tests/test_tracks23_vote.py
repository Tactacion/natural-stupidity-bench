"""nsb/vote: blind candidates, the local vote server and the Bradley-Terry / Elo fit."""

import json
import random
import threading
import urllib.error
import urllib.request

import pytest

from nsb.scorers import accidents, lazy
from nsb.vote import candidates, fit, server


# ---------------------------------------------------------------- fit
def synthetic_games(strengths, n=3000, tie_rate=0.1, seed=1):
    rng = random.Random(seed)
    names = list(strengths)
    games = []
    for _ in range(n):
        a, b = rng.sample(names, 2)
        if rng.random() < tie_rate:
            games.append((a, b, 0.5))
            continue
        pa = strengths[a] / (strengths[a] + strengths[b])
        games.append((a, b, 1.0 if rng.random() < pa else 0.0))
    return games


def test_bradley_terry_recovers_known_strengths():
    truth = {"real": 3.0, "model": 1.5, "noise": 0.5}
    bt = fit.bradley_terry(synthetic_games(truth))
    assert sorted(bt, key=bt.get) == ["noise", "model", "real"]
    assert abs((bt["real"] - bt["noise"]) - 1.79) < 0.25  # log(3 / 0.5)


def test_ties_count_half_and_prior_keeps_scores_finite():
    bt = fit.bradley_terry([("a", "b", 0.5)] * 10)
    assert abs(bt["a"] - bt["b"]) < 1e-6
    bt = fit.bradley_terry([("a", "b", 1.0)] * 5)
    assert bt["a"] > bt["b"] and all(abs(v) < 10 for v in bt.values())


def test_elo_and_table_agree_on_order():
    games = synthetic_games({"x": 4.0, "y": 1.0}, n=400)
    rows = fit.table(games, n_boot=50)
    assert [r["player"] for r in rows] == ["x", "y"]
    assert rows[0]["elo_avg"] > rows[1]["elo_avg"]
    lo, hi = rows[0]["ci95_elo"]
    assert lo <= rows[0]["bt_elo"] <= hi


def test_outcomes_relabel_and_drop_same_label_votes():
    votes = [
        {"left": "c1", "right": "c2", "useful": "left", "surprising": "tie"},
        {"left": "c1", "right": "c3", "useful": "right", "surprising": "left"},
    ]
    label = {"c1": "real", "c2": "model", "c3": "real"}
    assert fit.outcomes(votes, "useful", label) == [("real", "model", 1.0)]
    assert fit.outcomes(votes, "surprising") == [("c1", "c2", 0.5), ("c1", "c3", 1.0)]


def test_load_labels_joins_sources(tmp_path):
    (tmp_path / "key.jsonl").write_text(
        json.dumps({"cand_id": "c1", "item_id": "v-t2", "model": "m"}) + "\n"
    )
    (tmp_path / "src.jsonl").write_text(
        json.dumps({"variant_id": "v-t2", "source": "real_human"}) + "\n"
    )
    assert fit.load_labels(tmp_path / "key.jsonl", tmp_path / "src.jsonl", "source") == {
        "c1": "real_human"
    }
    assert fit.load_labels(tmp_path / "key.jsonl", None, "model") == {"c1": "m"}


# ---------------------------------------------------------------- candidates
def test_candidates_are_blind_and_grouped_by_task_and_model():
    variants = {v.id: v for v in lazy.read_item_files(accidents.TRACK_DIR / "transplant" / "items")}
    base = next(iter(sorted({v.meta["transplant_base"] for v in variants.values()})))
    vids = sorted(k for k, v in variants.items() if v.meta["transplant_base"] == base)
    rows = [
        {"id": vid, "model": m, "response": f"answer from {m}"}
        for vid in vids
        for m in ("mA", "mB")
    ]
    public, key = candidates.make_candidates(variants, rows, salt="s")
    assert all(set(c) == {"cand_id", "group", "kind", "content", "context"} for c in public)
    assert len({c["group"] for c in public}) == 2  # one group per (task, model)
    blob = json.dumps(public)
    assert "mA" not in json.dumps([c["group"] for c in public]) and base not in blob
    assert {k["cand_id"] for k in key} == {c["cand_id"] for c in public}


def test_drawing_candidate_shows_the_final_canvas():
    it = next(
        i
        for i in lazy.read_item_files(accidents.ITEMS_DIR)
        if i.prompt_inputs["kind"] == "drawing_stray"
    )
    kind, content = candidates.candidate_content(it, "[[[1,2],[3,4]]]")
    assert (
        kind == "strokes"
        and content[: len(it.prompt_inputs["accident_strokes"])]
        == it.prompt_inputs["accident_strokes"]
    )
    _, after_undo = candidates.candidate_content(it, "UNDO\n[[[1,2],[3,4]]]")
    assert after_undo == [[[1.0, 2.0], [3.0, 4.0]]]


# ---------------------------------------------------------------- server
@pytest.fixture()
def live_server(tmp_path):
    cands = [
        {
            "cand_id": f"c{i}",
            "group": "g",
            "kind": "text",
            "content": f"<script>x{i}</script>",
            "context": "ctx",
        }
        for i in range(3)
    ]
    cands.append(
        {"cand_id": "solo", "group": "lonely", "kind": "text", "content": "only one", "context": ""}
    )
    (tmp_path / "cands.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cands))
    httpd = server.serve(tmp_path / "cands.jsonl", tmp_path / "votes.jsonl", port=0, seed=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path / "votes.jsonl"
    httpd.shutdown()
    httpd.server_close()


def get(url):
    with urllib.request.urlopen(url) as r:
        return json.loads(r.read())


def post(url, body):
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_server_round_trip_is_blind_and_single_use(live_server):
    base, votes_path = live_server
    assert b"More useful" in urllib.request.urlopen(base + "/").read()
    seen = []
    while True:
        nxt = get(base + "/api/next?voter=ana")
        if nxt.get("done"):
            break
        assert set(nxt) == {"token", "context", "left", "right", "progress"}
        assert set(nxt["left"]) == {"kind", "content"}  # no ids, groups or labels
        code, _ = post(
            base + "/api/vote", {"token": nxt["token"], "useful": "left", "surprising": "tie"}
        )
        assert code == 200
        code, _ = post(
            base + "/api/vote", {"token": nxt["token"], "useful": "left", "surprising": "tie"}
        )
        assert code == 400  # token is single use
        seen.append(nxt)
    assert len(seen) == 3  # 3 candidates in one group -> 3 pairs; the lonely group has none
    rows = [json.loads(x) for x in votes_path.read_text().splitlines()]
    assert len(rows) == 3 and {r["voter"] for r in rows} == {"ana"}
    assert len({tuple(sorted((r["left"], r["right"]))) for r in rows}) == 3


def test_server_rejects_bad_answers_and_missing_voter(live_server):
    base, _ = live_server
    with pytest.raises(urllib.error.HTTPError):
        get(base + "/api/next?voter=")
    nxt = get(base + "/api/next?voter=bo")
    code, _ = post(
        base + "/api/vote", {"token": nxt["token"], "useful": "both", "surprising": "tie"}
    )
    assert code == 400


def test_server_resumes_counts_from_existing_votes(live_server):
    base, votes_path = live_server
    nxt = get(base + "/api/next?voter=cy")
    post(base + "/api/vote", {"token": nxt["token"], "useful": "right", "surprising": "left"})
    state = server.VoteState(
        [{"cand_id": f"c{i}", "group": "g", "kind": "text", "content": ""} for i in range(3)],
        votes_path,
    )
    assert sum(state.count.values()) == 1 and len(state.by_voter["cy"]) == 1
