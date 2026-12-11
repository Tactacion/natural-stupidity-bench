"""nsb/vote: blind candidates, the local vote server and the Bradley-Terry / Elo fit."""

import http.client
import json
import random
import threading
import time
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


def test_bradley_terry_handles_zero_prior_without_log_error():
    bt = fit.bradley_terry([("a", "b", 1.0)] * 5, prior=0.0)  # b never wins: strength -> 0
    assert all(abs(v) < 1e3 for v in bt.values()) and bt["a"] > bt["b"]


def _write_key_and_votes(tmp_path, votes):
    key = [
        {"cand_id": "c1", "item_id": "t1", "model": "mA", "group_label": "u|mA"},
        {"cand_id": "c2", "item_id": "t2", "model": "mA", "group_label": "u|mA"},
        {"cand_id": "c3", "item_id": "t3", "model": "mB", "group_label": "u|mB"},
    ]
    (tmp_path / "key.jsonl").write_text("".join(json.dumps(k) + "\n" for k in key))
    (tmp_path / "votes.jsonl").write_text("".join(json.dumps(v) + "\n" for v in votes))
    return ["--votes", str(tmp_path / "votes.jsonl"), "--key", str(tmp_path / "key.jsonl")]


def test_by_model_with_no_games_exits_with_explanation(tmp_path, capsys):
    votes = [{"left": "c1", "right": "c2", "useful": "left", "surprising": "tie"}]  # both mA
    rc = fit.main([*_write_key_and_votes(tmp_path, votes), "--by", "model"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "0 of 1 votes can be compared" in err and "same group" in err


def test_by_without_key_is_an_argparse_error(tmp_path, capsys):
    (tmp_path / "votes.jsonl").write_text("")
    with pytest.raises(SystemExit) as e:
        fit.main(["--votes", str(tmp_path / "votes.jsonl"), "--by", "model"])
    assert e.value.code == 2 and "--by needs --key" in capsys.readouterr().err


def test_dropped_votes_are_counted_on_stderr(tmp_path, capsys):
    votes = [
        {"left": "c1", "right": "c3", "useful": "left", "surprising": "tie"},
        {"left": "c1", "right": "c9", "useful": "left", "surprising": "tie"},  # c9 not in key
    ]
    rc = fit.main([*_write_key_and_votes(tmp_path, votes), "--by", "model", "--bootstrap", "0"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "dropped 1 of 2 votes (missing_label=1)" in captured.err
    assert json.loads(captured.out)["n_votes"] == 1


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
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path / "votes.jsonl", httpd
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
    base, votes_path, _ = live_server
    assert b"More useful" in urllib.request.urlopen(base + "/").read()
    seen = []
    while True:
        nxt = get(base + "/api/next?voter=ana")
        if nxt.get("done"):
            break
        assert set(nxt) == {"token", "left", "right", "progress"}
        assert set(nxt["left"]) == {"kind", "content", "context"}  # no ids, groups or labels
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
    base, _, _ = live_server
    with pytest.raises(urllib.error.HTTPError):
        get(base + "/api/next?voter=")
    nxt = get(base + "/api/next?voter=bo")
    code, _ = post(
        base + "/api/vote", {"token": nxt["token"], "useful": "both", "surprising": "tie"}
    )
    assert code == 400


def test_server_resumes_counts_from_existing_votes(live_server):
    base, votes_path, _ = live_server
    nxt = get(base + "/api/next?voter=cy")
    post(base + "/api/vote", {"token": nxt["token"], "useful": "right", "surprising": "left"})
    state = server.VoteState(
        [{"cand_id": f"c{i}", "group": "g", "kind": "text", "content": ""} for i in range(3)],
        votes_path,
    )
    assert sum(state.count.values()) == 1 and len(state.by_voter["cy"]) == 1


def _raw_post(base, body: bytes, headers: dict[str, str]):
    """POST with explicit headers (a Content-Length the urllib client would never send)."""
    port = int(base.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", "/api/vote", body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read() or b"{}")
    finally:
        conn.close()


def test_second_next_reissues_the_same_token_and_pair(live_server):
    base, _, httpd = live_server
    st = httpd.state
    first = get(base + "/api/next?voter=Dee")
    second = get(base + "/api/next?voter=%20dee%20")  # same voter after normalization
    assert second["token"] == first["token"]
    assert second["left"] == first["left"] and second["right"] == first["right"]
    assert len(st.tokens) == 1


def test_duplicate_vote_on_same_pair_is_rejected(live_server):
    base, votes_path, httpd = live_server
    st = httpd.state
    nxt = get(base + "/api/next?voter=eve")
    # simulate a second outstanding token for the same (voter, pair), e.g. from an old tab
    st.tokens["other"] = {**st.tokens[nxt["token"]], "t": time.time()}
    assert (
        post(base + "/api/vote", {"token": nxt["token"], "useful": "left", "surprising": "tie"})[0]
        == 200
    )
    code, body = post(
        base + "/api/vote", {"token": "other", "useful": "right", "surprising": "left"}
    )
    assert code == 409 and "already voted" in body["error"]
    assert len(votes_path.read_text().splitlines()) == 1


def test_expired_tokens_are_purged(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "TOKEN_TTL_S", -1)  # everything is already expired
    cands = [
        {"cand_id": c, "group": "g", "kind": "text", "content": c, "context": ""} for c in "xyz"
    ]
    st = server.VoteState(cands, tmp_path / "votes.jsonl", seed=0)
    old = st.next_pair("fay")["token"]
    st.next_pair("fay")
    assert len(st.tokens) == 1 and old not in st.tokens
    with pytest.raises(KeyError):
        st.record(old, "left", "tie")


def test_each_side_carries_its_own_context_and_nothing_else(tmp_path):
    cands = [
        {"cand_id": "x", "group": "g", "kind": "text", "content": "one", "context": "intro-one"},
        {"cand_id": "y", "group": "g", "kind": "text", "content": "two", "context": "intro-two"},
    ]
    st = server.VoteState(cands, tmp_path / "votes.jsonl", seed=0)
    nxt = st.next_pair("gil")
    by_content = {
        nxt["left"]["content"]: nxt["left"]["context"],
        nxt["right"]["content"]: nxt["right"]["context"],
    }
    assert by_content == {"one": "intro-one", "two": "intro-two"}
    blob = json.dumps(nxt)
    assert "cand_id" not in blob and '"x"' not in blob and '"y"' not in blob and '"g"' not in blob


def test_post_rejects_negative_content_length_without_hanging(live_server):
    base, votes_path, _ = live_server
    code, body = _raw_post(
        base, b"{}", {"Content-Type": "application/json", "Content-Length": "-1"}
    )
    assert code == 400 and "Content-Length" in body["error"]
    assert not votes_path.exists()


def test_post_rejects_non_object_json_with_400(live_server):
    base, votes_path, _ = live_server
    raw = json.dumps([1, 2]).encode()
    code, body = _raw_post(
        base, raw, {"Content-Type": "application/json", "Content-Length": str(len(raw))}
    )
    assert code == 400 and "object" in body["error"]
    assert not votes_path.exists()


def test_post_rejects_foreign_host_header(live_server):
    base, _, _ = live_server
    port = int(base.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/", headers={"Host": "evil.example"})
    assert conn.getresponse().status == 403
    conn.close()


def test_resume_skips_corrupt_trailing_line_and_appends_cleanly(tmp_path, capsys):
    cands = [
        {"cand_id": c, "group": "g", "kind": "text", "content": c, "context": ""} for c in "xyz"
    ]
    votes = tmp_path / "votes.jsonl"
    good = {"voter": "hal", "left": "x", "right": "y", "useful": "left", "surprising": "tie"}
    votes.write_text(json.dumps(good) + "\n" + '{"voter": "hal", "left": "x", "ri')  # truncated
    st = server.VoteState(cands, votes, seed=0)
    assert sum(st.count.values()) == 1 and st.by_voter["hal"] == {("x", "y")}
    assert "skipping unreadable line 2" in capsys.readouterr().err
    # the next vote must not be glued onto the truncated line
    nxt = st.next_pair("hal")
    st.record(nxt["token"], "right", "right")
    again = server.VoteState(cands, votes, seed=0)
    assert sum(again.count.values()) == 2
