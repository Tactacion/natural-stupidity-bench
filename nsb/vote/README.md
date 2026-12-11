# nsb/vote: blind pairwise human votes

A tiny local page where people compare two results for the same task and pick which is **more
useful** and which is **more surprising** (each: A / same / B). Votes are appended to JSONL as
they come in. `fit.py` turns them into Bradley-Terry scores, with Elo for comparison.

```bash
# model responses (rows {"id", "model", "response"}) -> blind candidates
uv run python -m nsb.vote.candidates --items pool/public tracks/happy_accidents/transplant/items --responses runs/x/responses.jsonl --out runs/x/vote
# serve on http://127.0.0.1:8765 (localhost only); stop with Ctrl-C, restart to resume
uv run python -m nsb.vote.server --candidates runs/x/vote/candidates.jsonl --votes runs/x/vote/votes.jsonl
# fit: per candidate, or per accident source via the key and a join (see below for --by model)
uv run python -m nsb.vote.fit --votes runs/x/vote/votes.jsonl --criterion surprising --key runs/x/vote/candidates_key.jsonl --join tracks/happy_accidents/transplant/sources.jsonl --by source
```

- **Blind by construction.** The server loads only `candidates.jsonl`: a random `cand_id`, an
  opaque `group`, the content and the task context. Voters get one-time tokens, never ids, and
  left/right is randomized. `candidates_key.jsonl` and any `--join` file (e.g. the transplant's
  `sources.jsonl`) are read only by `fit.py`.
- **Pairs.** Only candidates in the same group (the same task, the same model) are compared. Each
  voter gets the least-voted pair they haven't seen. Each side of a pair carries its own task
  context (transplant variants have different intros), shown above that side's response.
- **One vote per pair.** A voter has one outstanding token: reloading or opening a second tab
  returns the same pair and token. A second vote on the same pair is rejected (409), and expired
  tokens are purged after 6 hours. Voter names are stripped and casefolded, so "Ana" and " ana "
  are the same voter.
- **Robust resume.** Unreadable lines in `votes.jsonl` (for example a line truncated by a crash)
  are skipped with a warning on stderr. Requests must carry a `Host` of `127.0.0.1:<port>` or
  `localhost:<port>`, and the handler has a 30 s socket timeout.
- **`--by` needs cross-group labels.** A vote is only between candidates of one group, and a group
  is one (task, model). So `--by model` gives zero games: both sides always have the same model,
  and same-label votes are dropped. `fit.py` exits with an error when `--by` leaves no games
  (`--by model` needs groups that span models). `--by source` works, because the transplant's
  variants of one task share a group but differ in source. `--by` also requires `--key`. Votes
  dropped for a missing key entry or a same label are counted on stderr.
- **Fit.** Bradley-Terry by Hunter's MM algorithm, with ties as half-wins, a weak prior (0.5
  virtual wins and losses against a unit-strength player) and bootstrap 95% CIs. Elo is averaged
  over 200 shuffled vote orders, because single-pass Elo depends on order.
- **Untrusted text.** Model output is shown with `textContent` (never as HTML), and drawings are
  drawn from numbers into SVG.
