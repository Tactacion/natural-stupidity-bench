"""Validation against the Sim2Real paper (arXiv:2603.11245): does our Be-Crowd score rank the 31
simulators the way the paper's realism scores (USI) do?

Inputs
* configs/models/sim2real_usi.csv: one row per simulator: its name in the paper and two realism
  scores, `usi_overall` and `usi_v2` (the two paper versions). The source of truth for USI values.
* configs/models/sim2real_31.yaml: the hand-written mapping, paper name -> our model spec, with
  `match: exact | probable | uncertain | none` and a `match_note`. `nsb sim2real --init` writes a
  skeleton from the CSV; specs and matches are then filled in by hand. Entries without a spec
  (no API/HF equivalent) are skipped by `nsb run`.
* runs/results/<split>/...: our results for those specs (`nsb run --models sim2real_31.yaml`).

Output: Spearman's rho (average ranks for ties) between each model's Be-Crowd score (both
strategies, plus the NSB score) and each USI column, with a bootstrap 95% CI over models and a
two-sided permutation p-value, computed three ways: every mapped model, confident matches only
(exact + probable), and exact matches only. Nothing here calls a model.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from nsb import paths
from nsb.eval.itemsets import SplitError, parse_splits, split_tag
from nsb.eval.normalize import SCALE
from nsb.models.config import CONFIG_DIR, scope

USI_COLUMNS = ("usi_overall", "usi_v2")
MATCH_LEVELS = ("exact", "probable", "uncertain", "none")
SUBSETS = {
    "all_matches": ("exact", "probable", "uncertain"),
    "confident": ("exact", "probable"),
    "exact_only": ("exact",),
}
OUR_SCORES = ("be_crowd.temperature", "be_crowd.personas", "nsb")
NAME_COLUMNS = ("simulator", "model", "name", "model_name", "paper_name")
DEFAULT_CSV = CONFIG_DIR / "sim2real_usi.csv"
DEFAULT_MAPPING = CONFIG_DIR / "sim2real_31.yaml"


# ---- inputs ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PaperRow:
    name: str
    usi: dict[str, float | None]


NA_TOKENS = frozenset({"", "na", "n/a", "nan", "none", "null", "-", "–", "—"})


def _float(x: str | None, where: str = "") -> float | None:
    if x is None or str(x).strip().lower() in NA_TOKENS:
        return None
    try:
        v = float(str(x).strip())
    except ValueError:
        raise ValueError(f"{where}: {x!r} is not a number (leave the cell empty or NA)") from None
    return v if math.isfinite(v) else None


def load_csv(path: Path) -> list[PaperRow]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip().lower(): c for c in reader.fieldnames or []}
        name_col = next((cols[c] for c in NAME_COLUMNS if c in cols), None)
        missing = [c for c in USI_COLUMNS if c not in cols]
        if name_col is None or missing:
            raise ValueError(
                f"{path}: needs a name column (one of {NAME_COLUMNS}) and {USI_COLUMNS}; "
                f"found {reader.fieldnames}"
            )
        rows = [
            PaperRow(
                r[name_col].strip(),
                {c: _float(r[cols[c]], f"{path.name} line {n}, {c}") for c in USI_COLUMNS},
            )
            for n, r in enumerate(reader, start=2)
            if (r.get(name_col) or "").strip()
        ]
    names = [r.name for r in rows]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"{path}: duplicate simulator names {dupes}")
    return rows


def _yaml():
    import yaml

    return yaml


def load_mapping(path: Path) -> list[dict[str, Any]]:
    data = _yaml().safe_load(path.read_text()) or {}
    out = []
    for i, m in enumerate(data.get("models") or []):
        if not isinstance(m, Mapping) or "paper_name" not in m:
            raise ValueError(f"{path}: models[{i}] needs a paper_name")
        match = m.get("match", "none" if not m.get("spec") else "uncertain")
        if match not in MATCH_LEVELS:
            raise ValueError(f"{path}: models[{i}] match must be one of {MATCH_LEVELS}")
        if m.get("spec") and match == "none":
            raise ValueError(f"{path}: models[{i}] has a spec but match: none")
        out.append({**m, "match": match})
    return out


def init_mapping(rows: Sequence[PaperRow], path: Path, *, source: str = "arXiv:2603.11245") -> None:
    """Write a mapping skeleton: one entry per CSV row, no specs, match: none."""
    if path.exists() and (_yaml().safe_load(path.read_text()) or {}).get("models"):
        raise FileExistsError(f"{path} already has models; edit it by hand instead of --init")
    header = (
        "# The 31 simulators of arXiv:2603.11245 mapped to model specs, for `nsb sim2real`.\n"
        "# USI values are copied from sim2real_usi.csv (the CSV stays the source of truth).\n"
        "# Fill `spec` by hand. match: exact (same weights/API id), probable (same model, version\n"
        "# or date unclear), uncertain (closest available stand-in), none (no equivalent: spec\n"
        "# stays empty and `nsb run` skips the entry). Say why in match_note.\n"
    )
    models = [
        {
            "paper_name": r.name,
            "spec": None,
            "label": r.name,
            "match": "none",
            "match_note": "TODO",
            **{c: r.usi[c] for c in USI_COLUMNS},
        }
        for r in rows
    ]
    body = {"source": source, "status": "draft", "expected_count": len(rows), "models": models}
    path.write_text(header + _yaml().safe_dump(body, sort_keys=False, allow_unicode=True))


# ---- statistics ------------------------------------------------------------------------------


def rankdata(x: Sequence[float]) -> np.ndarray:
    """Ranks 1..n with ties given their average rank."""
    a = np.asarray(x, dtype=float)
    order = np.argsort(a, kind="mergesort")
    ranks = np.empty(len(a), dtype=float)
    sa = a[order]
    i = 0
    while i < len(a):
        j = i
        while j + 1 < len(a) and sa[j + 1] == sa[i]:
            j += 1
        ranks[order[i : j + 1]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    if len(x) != len(y):
        raise ValueError("x and y differ in length")
    if len(x) < 3:
        return None
    rx, ry = rankdata(x), rankdata(y)
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def spearman_report(
    x: Sequence[float],
    y: Sequence[float],
    *,
    n_boot: int = 1000,
    n_perm: int = 10000,
    seed: int = 0,
) -> dict[str, Any]:
    """rho, bootstrap 95% CI over pairs, and a two-sided permutation p-value."""
    n = len(x)
    rho = spearman(x, y)
    out: dict[str, Any] = {"n": n, "rho": rho, "ci": None, "p_perm": None}
    if rho is None:
        return out
    rng = np.random.default_rng(seed)
    xa, ya = np.asarray(x, float), np.asarray(y, float)
    boots = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, n)
        r = spearman(xa[idx], ya[idx])
        if r is not None:
            boots.append(r)
    if boots:
        out["ci"] = [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))]
    rx, ry = rankdata(xa), rankdata(ya)
    # all permutations at once: Pearson on ranks = centred dot product / norms
    cx, cy = rx - rx.mean(), ry - ry.mean()
    perms = rng.permuted(np.tile(cy, (n_perm, 1)), axis=1)
    r_perm = perms @ cx / (np.linalg.norm(cx) * np.linalg.norm(cy))
    hits = int(np.sum(np.abs(r_perm) >= abs(rho) - 1e-12))
    out["p_perm"] = (hits + 1) / (n_perm + 1)
    return out


# ---- our scores ------------------------------------------------------------------------------


def our_scores(
    results_dir: Path, split: str, *, include_toy: bool = False, primary_crowd: str = "temperature"
) -> dict[str, dict[str, Any]]:
    """{model spec: {score name: value, 'tasks': [...]}} from the leaderboard aggregation."""
    from nsb.leaderboard.build import build_board, collect

    board = build_board(
        collect(results_dir, split, include_toy=include_toy),
        split=split,
        include_toy=include_toy,
        primary_crowd=primary_crowd,
        n_boot=0,
    )
    out: dict[str, dict[str, Any]] = {}
    for m in board["models"]:
        row = {k: m["scores"]["all"][k]["value"] for k in OUR_SCORES}
        row["tasks"] = sorted(m["tasks"])
        row["partial"] = m["partial"]
        out[m["model"]] = row
        out.setdefault(m["id"], row)
    return out


# ---- report ----------------------------------------------------------------------------------


def correlate(
    paper: Sequence[PaperRow],
    mapping: Sequence[Mapping[str, Any]],
    ours: Mapping[str, Mapping[str, Any]],
    *,
    n_boot: int = 1000,
    n_perm: int = 10000,
) -> dict[str, Any]:
    by_name = {r.name: r for r in paper}
    rows, problems = [], []
    for m in mapping:
        name = m["paper_name"]
        if name not in by_name:
            problems.append(f"{name!r} is in the mapping but not in the CSV")
            continue
        pr = by_name[name]
        for c in USI_COLUMNS:
            v = m.get(c)
            if v is not None and pr.usi[c] is not None and not math.isclose(v, pr.usi[c]):
                problems.append(f"{name}: {c} is {v} in the mapping but {pr.usi[c]} in the CSV")
        spec = m.get("spec")
        score = ours.get(spec) if spec else None
        rows.append(
            {
                "paper_name": name,
                "spec": spec,
                "match": m["match"],
                **{c: pr.usi[c] for c in USI_COLUMNS},
                **{k: (score or {}).get(k) for k in OUR_SCORES},
                "has_result": score is not None,
                "tasks": (score or {}).get("tasks"),
            }
        )
    mapped = {m["paper_name"] for m in mapping}
    problems += [
        f"{r.name!r} is in the CSV but not in the mapping" for r in paper if r.name not in mapped
    ]

    results: dict[str, Any] = {}
    for subset, levels in SUBSETS.items():
        for ours_key in OUR_SCORES:
            for usi in USI_COLUMNS:
                pairs = [
                    (r[ours_key], r[usi])
                    for r in rows
                    if r["match"] in levels and r[ours_key] is not None and r[usi] is not None
                ]
                rep = spearman_report(
                    [a for a, _ in pairs], [b for _, b in pairs], n_boot=n_boot, n_perm=n_perm
                )
                results.setdefault(subset, {}).setdefault(ours_key, {})[usi] = rep
    task_sets = {tuple(r["tasks"]) for r in rows if r["tasks"]}
    if len(task_sets) > 1:
        problems.append("models were scored on different task sets; correlations mix them")
    return {
        # CLAUDE-ONLY PILOT note when every model with our results is Claude
        "scope": scope(r["spec"] for r in rows if r["has_result"]),
        "scale": SCALE,
        "n_paper": len(paper),
        "n_mapped": sum(1 for r in rows if r["spec"]),
        "n_with_results": sum(1 for r in rows if r["has_result"]),
        "match_counts": {lv: sum(1 for r in rows if r["match"] == lv) for lv in MATCH_LEVELS},
        "correlations": results,
        "rows": rows,
        "problems": problems,
    }


def format_report(rep: Mapping[str, Any]) -> str:
    lines = [rep["scope"]] if rep.get("scope") else []
    lines += [
        f"Sim2Real validation: {rep['n_paper']} simulators in the CSV, {rep['n_mapped']} mapped "
        f"to a spec, {rep['n_with_results']} with our results.",
        "matches: " + ", ".join(f"{k} {v}" for k, v in rep["match_counts"].items()),
        f"(our scores {rep.get('scale') or SCALE})",
        "",
        f"{'subset':<13}{'our score':<22}{'vs':<13}{'n':>3}  {'rho':>6}  {'95% CI':<16}{'p':>7}",
    ]
    for subset, by_ours in rep["correlations"].items():
        for ours_key, by_usi in by_ours.items():
            for usi, r in by_usi.items():
                rho = "–" if r["rho"] is None else f"{r['rho']:+.3f}"
                ci = "" if not r["ci"] else f"[{r['ci'][0]:+.2f}, {r['ci'][1]:+.2f}]"
                p = "" if r["p_perm"] is None else f"{r['p_perm']:.3f}"
                lines.append(
                    f"{subset:<13}{ours_key:<22}{usi:<13}{r['n']:>3}  {rho:>6}  {ci:<16}{p:>7}"
                )
    if rep["problems"]:
        lines += ["", "problems:"] + [f"  - {p}" for p in rep["problems"]]
    return "\n".join(lines)


def main(args: argparse.Namespace) -> int:
    try:
        splits = parse_splits(args.split)  # "a,b" or "a+b"
    except SplitError as e:
        print(e)
        return 2
    if "test_private" in splits:  # it reads the leaderboard's aggregation: same rule
        print("Held-back (test_private) benchmark items are never published.")
        return 1
    split = split_tag(splits)
    csv_path = Path(args.csv) if args.csv else DEFAULT_CSV
    mapping_path = Path(args.mapping) if args.mapping else DEFAULT_MAPPING
    if not csv_path.exists():
        print(
            f"error: {csv_path} not found. Put the paper's CSV there (columns: simulator name, "
            f"{', '.join(USI_COLUMNS)}) or pass --csv."
        )
        return 2
    paper = load_csv(csv_path)
    if args.init:
        init_mapping(paper, mapping_path)
        print(f"wrote a {len(paper)}-entry skeleton to {mapping_path}; fill in spec and match")
        return 0
    mapping = load_mapping(mapping_path)
    if not mapping:
        print(f"error: {mapping_path} has no models; run `nsb sim2real --init` first")
        return 2
    results_dir = Path(args.results) if args.results else paths.ROOT / "runs" / "results"
    ours = our_scores(results_dir, split, include_toy=args.include_toy)
    rep = correlate(paper, mapping, ours)
    rep["split"] = split
    rep["csv"] = csv_path.name
    rep["mapping"] = mapping_path.name
    out = Path(args.out) if args.out else paths.ROOT / "runs" / "sim2real.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=2) + "\n")
    print(format_report(rep))
    print(f"\nreport: {out}")
    return 0
