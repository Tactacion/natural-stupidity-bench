"""Stockfish labeling: best move, centipawn loss of the human move, forced-move detection.

Scores are from the mover's point of view, mate scores mapped to +-10000 and every score
clamped to +-1000 cp before differencing, so a still-winning "blunder" in a completely won
position does not show up as a 5,000 cp loss.

Each worker process owns one Stockfish (Threads=1, Hash=64 MB), so results are reproducible
for a given depth.
"""

from __future__ import annotations

import multiprocessing as mp
import shutil
from typing import Any

import chess
import chess.engine

CLAMP = 1000
MISTAKE_CP = 100
BLUNDER_CP = 300
FORCED_GAP_CP = 300

_engine: chess.engine.SimpleEngine | None = None


def stockfish_path() -> str:
    p = shutil.which("stockfish")
    if not p:
        raise FileNotFoundError("stockfish not on PATH (brew install stockfish)")
    return p


def stockfish_version() -> str:
    eng = chess.engine.SimpleEngine.popen_uci(stockfish_path())
    try:
        return eng.id.get("name", "stockfish")
    finally:
        eng.quit()


def _init() -> None:
    global _engine
    _engine = chess.engine.SimpleEngine.popen_uci(stockfish_path())
    _engine.configure({"Threads": 1, "Hash": 64})


def _cp(score: chess.engine.PovScore, turn: chess.Color) -> int:
    v = score.pov(turn).score(mate_score=10000)
    return max(-CLAMP, min(CLAMP, v))


def label_position(task: dict[str, Any]) -> dict[str, Any]:
    """task: {key, fen, human (uci or None), depth, last (uci of the previous move, or None),
    moves (optional list of uci to score)}. A FEN has no move history, so the previous move
    must be passed in for recapture detection."""
    assert _engine is not None
    board = chess.Board(task["fen"])
    turn = board.turn
    limit = chess.engine.Limit(depth=task["depth"])
    legal = list(board.legal_moves)
    _engine.configure({"Clear Hash": None})
    infos = _engine.analyse(board, limit, multipv=min(2, len(legal)))
    best = infos[0]["pv"][0]
    best_cp = _cp(infos[0]["score"], turn)
    second_cp = _cp(infos[1]["score"], turn) if len(infos) > 1 else None
    out: dict[str, Any] = {
        "key": task["key"],
        "best": best.uci(),
        "best_san": board.san(best),
        "best_cp": best_cp,
        "second_cp": second_cp,
        "mate_for_mover": infos[0]["score"].pov(turn).is_mate(),
        "n_legal": len(legal),
        "in_check": board.is_check(),
    }
    last = chess.Move.from_uci(task["last"]) if task.get("last") else None
    out["recapture_best"] = bool(
        last is not None and board.is_capture(best) and best.to_square == last.to_square
    )
    scored: dict[str, int] = {best.uci(): best_cp}
    wanted = list(task.get("moves") or [])
    if task.get("human"):
        wanted.append(task["human"])
    for u in dict.fromkeys(wanted):
        if u in scored:
            continue
        mv = chess.Move.from_uci(u)
        info = _engine.analyse(board, limit, root_moves=[mv])
        scored[u] = _cp(info["score"], turn)
    out["move_cp"] = scored
    if task.get("human"):
        h = task["human"]
        out["human_cp"] = scored[h]
        out["cp_loss"] = max(0, best_cp - scored[h])
        out["is_mistake"] = out["cp_loss"] > MISTAKE_CP
        out["is_blunder"] = out["cp_loss"] > BLUNDER_CP
    out["forced"] = len(legal) == 1 or (
        second_cp is not None
        and best_cp - second_cp >= FORCED_GAP_CP
        and (out["recapture_best"] or out["in_check"])
    )
    return out


def label_many(tasks: list[dict[str, Any]], workers: int = 8) -> dict[str, dict[str, Any]]:
    if not tasks:
        return {}
    ctx = mp.get_context("spawn")
    with ctx.Pool(workers, initializer=_init) as pool:
        results = pool.map(label_position, tasks, chunksize=8)
    return {r["key"]: r for r in results}
