"""Fit pairwise votes: Bradley-Terry (primary) and order-averaged Elo (for comparison).

    uv run python -m nsb.vote.fit --votes runs/vote/votes.jsonl --criterion useful
    # per accident source in the transplant experiment:
    uv run python -m nsb.vote.fit --votes runs/vote/votes.jsonl --criterion surprising \\
        --key runs/vote/candidates_key.jsonl \\
        --join tracks/happy_accidents/transplant/sources.jsonl --by source

Players are candidates by default. With --key (cand_id -> item_id/model) and optionally --join
(rows keyed by variant_id / item_id / id), votes are re-labelled by any field (`--by model`,
`--by source`, ...). A vote between two candidates with the same label is dropped, and so is a
vote whose cand_id is not in the key (both counts are printed to stderr). `--by` needs `--key`.

Votes are only compared within a group (same task and same model), so a label that is constant
within a group (`--by model`) leaves no games. `--by model` therefore exits with an error; use a
label that varies within a group (`--by source` for the transplant), or build cross-model groups.

Bradley-Terry: P(i beats j) = p_i / (p_i + p_j), fit by Hunter's (2004) MM algorithm. A tie
counts as half a win each way. A weak prior (`--prior`, default 0.5) adds that many virtual wins
and losses against a reference player of strength 1, which keeps everything finite when a player
wins or loses every vote. Scores are reported as log-strength (centered on the mean) and on the
Elo scale (400/ln 10 per unit), with percentile bootstrap 95% CIs from resampling votes.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ELO_PER_LOG = 400 / math.log(10)
TINY = 1e-300  # floor for strengths, so log(0) cannot happen when prior == 0


def _log(v: float) -> float:
    return math.log(max(v, TINY))


def outcomes(
    votes: Sequence[Mapping[str, Any]],
    criterion: str,
    label: Mapping[str, str] | None = None,
    stats: dict[str, int] | None = None,
) -> list[tuple[str, str, float]]:
    """(a, b, score of a) with score 1 = a better, 0 = b better, 0.5 = tie.

    Unusable votes are dropped; if `stats` is given it counts them: "missing_label" (a cand_id
    not in the key) and "same_label" (both sides carry the same label)."""

    def drop(reason: str) -> None:
        if stats is not None:
            stats[reason] = stats.get(reason, 0) + 1

    out = []
    for v in votes:
        a, b = v["left"], v["right"]
        if label is not None:
            if a not in label or b not in label:
                drop("missing_label")
                continue
            a, b = label[a], label[b]
        if a == b:
            drop("same_label")
            continue
        s = {"left": 1.0, "right": 0.0, "tie": 0.5}[v[criterion]]
        out.append((a, b, s))
    return out


def bradley_terry(
    games: Sequence[tuple[str, str, float]], prior: float = 0.5, iters: int = 500, tol: float = 1e-9
) -> dict[str, float]:
    """Log-strengths by MM with `prior` virtual wins+losses vs a unit player (centered on output).

    With prior > 0 the reference player (strength 1) fixes the scale, so the iterate is the MAP
    estimate and is not renormalized. With prior == 0 the scale is free, so each iteration is
    renormalized by the geometric mean."""
    players = sorted({p for a, b, _ in games for p in (a, b)})
    if not players:
        return {}
    wins: dict[str, float] = defaultdict(float)
    pair_n: dict[tuple[str, str], float] = defaultdict(float)
    for a, b, s in games:
        wins[a] += s
        wins[b] += 1 - s
        pair_n[(a, b)] += 1
        pair_n[(b, a)] += 1
    nbrs: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for (i, j), n in pair_n.items():
        nbrs[i].append((j, n))
    p = dict.fromkeys(players, 1.0)
    for _ in range(iters):
        new = {}
        for i in players:
            denom = sum(n / (p[i] + p[j]) for j, n in nbrs[i]) + 2 * prior / (p[i] + 1.0)
            new[i] = max((wins[i] + prior) / denom, TINY)
        if prior == 0:
            g = math.exp(sum(_log(v) for v in new.values()) / len(new))
            new = {k: v / g for k, v in new.items()}
        delta = max(abs(_log(new[k]) - _log(p[k])) for k in players)
        p = new
        if delta < tol:
            break
    logs = {k: _log(v) for k, v in p.items()}
    mu = sum(logs.values()) / len(logs)
    return {k: v - mu for k, v in logs.items()}


def elo(
    games: Sequence[tuple[str, str, float]], k: float = 16.0, shuffles: int = 200, seed: int = 0
) -> dict[str, float]:
    """Sequential Elo averaged over `shuffles` random vote orders (plain Elo depends on order)."""
    rng = random.Random(seed)
    players = sorted({p for a, b, _ in games for p in (a, b)})
    total = dict.fromkeys(players, 0.0)
    g = list(games)
    for _ in range(max(1, shuffles)):
        rng.shuffle(g)
        r = dict.fromkeys(players, 1000.0)
        for a, b, s in g:
            ea = 1 / (1 + 10 ** ((r[b] - r[a]) / 400))
            r[a] += k * (s - ea)
            r[b] -= k * (s - ea)
        for p in players:
            total[p] += r[p]
    return {p: total[p] / max(1, shuffles) for p in players}


def bootstrap(
    games: Sequence[tuple[str, str, float]], prior: float, n: int = 300, seed: int = 0
) -> dict[str, tuple[float, float]]:
    rng = random.Random(seed)
    samples: dict[str, list[float]] = defaultdict(list)
    for _ in range(n):
        res = bradley_terry([games[rng.randrange(len(games))] for _ in games], prior, iters=200)
        for k, v in res.items():
            samples[k].append(v)
    out = {}
    for k, xs in samples.items():
        xs.sort()
        out[k] = (xs[int(0.025 * (len(xs) - 1))], xs[int(0.975 * (len(xs) - 1))])
    return out


def table(
    games: Sequence[tuple[str, str, float]], prior: float = 0.5, n_boot: int = 300
) -> list[dict[str, Any]]:
    bt = bradley_terry(games, prior)
    el = elo(games)
    ci = bootstrap(games, prior, n_boot) if n_boot else {}
    rec: dict[str, dict[str, float]] = defaultdict(lambda: {"w": 0.0, "l": 0.0, "t": 0.0})
    for a, b, s in games:
        if s == 0.5:
            rec[a]["t"] += 1
            rec[b]["t"] += 1
        else:
            rec[a]["w" if s == 1 else "l"] += 1
            rec[b]["l" if s == 1 else "w"] += 1
    rows = []
    for p in sorted(bt, key=lambda x: -bt[x]):
        lo, hi = ci.get(p, (float("nan"), float("nan")))
        r = rec[p]
        rows.append(
            {
                "player": p,
                "bt_log": round(bt[p], 3),
                "bt_elo": round(bt[p] * ELO_PER_LOG, 1),
                "ci95_elo": [round(lo * ELO_PER_LOG, 1), round(hi * ELO_PER_LOG, 1)],
                "elo_avg": round(el[p], 1),
                "wins": r["w"],
                "losses": r["l"],
                "ties": r["t"],
                "n": int(r["w"] + r["l"] + r["t"]),
            }
        )
    return rows


def _lines(path: Path) -> list[str]:
    # split on "\n" only: str.splitlines() also breaks on U+2028 etc., which notes may contain
    return [x for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def read_votes(path: Path) -> list[dict]:
    """Vote rows; unreadable lines (e.g. a truncated last line after a crash) are skipped."""
    rows = []
    for n, line in enumerate(_lines(path), 1):
        try:
            rows.append(json.loads(line))
        except ValueError as e:
            print(f"warning: skipping unreadable vote line {n} in {path}: {e}", file=sys.stderr)
    return rows


def load_labels(key: Path, join: Path | None, by: str) -> dict[str, str]:
    keys = [json.loads(x) for x in _lines(key)]
    joined: dict[str, dict] = {}
    if join:
        for x in _lines(join):
            r = json.loads(x)
            joined[r.get("variant_id") or r.get("item_id") or r["id"]] = r
    out = {}
    for k in keys:
        row = {**k, **joined.get(k["item_id"], {})}
        if by in row and row[by] is not None:
            out[k["cand_id"]] = str(row[by])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nsb.vote.fit")
    ap.add_argument("--votes", type=Path, required=True)
    ap.add_argument("--criterion", choices=["useful", "surprising"], default="useful")
    ap.add_argument("--key", type=Path, help="candidates_key.jsonl (needed for --by)")
    ap.add_argument(
        "--join", type=Path, help="extra labels keyed by item id, e.g. transplant sources.jsonl"
    )
    ap.add_argument("--by", default=None, help="label field: model, source, ...")
    ap.add_argument("--prior", type=float, default=0.5)
    ap.add_argument("--bootstrap", type=int, default=300)
    args = ap.parse_args(argv)
    if args.by and not args.key:
        ap.error("--by needs --key (candidates_key.jsonl)")
    votes = read_votes(args.votes)
    label = load_labels(args.key, args.join, args.by) if args.by else None
    stats: dict[str, int] = {}
    games = outcomes(votes, args.criterion, label, stats)
    if stats:
        detail = ", ".join(f"{k}={v}" for k, v in sorted(stats.items()))
        print(f"dropped {sum(stats.values())} of {len(votes)} votes ({detail})", file=sys.stderr)
    if args.by and not games:
        print(
            f"--by {args.by}: 0 of {len(votes)} votes can be compared. Each vote pairs two "
            f"candidates from the same group (same task and same model), so a label that is "
            f"constant within a group makes every vote a same-label vote, and those are dropped. "
            f"Use a label that varies within a group (e.g. --by source for the transplant "
            f"variants), or build groups across models to fit per model.",
            file=sys.stderr,
        )
        return 2
    rows = table(games, args.prior, args.bootstrap)
    print(
        json.dumps(
            {
                "criterion": args.criterion,
                "by": args.by or "candidate",
                "n_votes": len(games),
                "ranking": rows,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
