"""Lichess open database (CC0) -> chess_rapid, chess_blitz (Be-One) and chess_openings.

Download: 2026-10 (dev and test_public) uses a capped byte-range prefix (600 MB, the first ~20
hours of the month). 2026-11 (the latest month, test_private only) is sampled across the whole
month by nsb.sources.lichess_stream (byte-range segments; the file is never stored).

Game filters:
* rated, standard start position, normal or time-forfeit termination, clock annotations present
* speed from the TimeControl with Lichess's own formula (base + 40 * increment):
  rapid/classical -> chess_rapid and chess_openings, blitz -> chess_blitz; bullet is skipped
* rating bands on the *player's* own rating: 800-1000, 1100-1300, 1400-1600, 1700-1900,
  2000-2200, and only established ratings (|rating change from the game| <= 30; provisional
  players swing by much more)

Be-One (chess_rapid / chess_blitz): one item per sampled step of ONE player's game. The model sees
the game so far (moves + clocks) and predicts that player's actual next move. Steps include the
player's real blunders (the step *at* the blunder) and their next decision right after it, plus a
few ordinary steps. Whole games stay in one split. Excel = Stockfish's best move at the same step.

chess_openings (Know / Be-Crowd / Excel): move distributions of rapid/classical players in each
band, for positions in the first 7 moves with >= 200 games.
"""

from __future__ import annotations

import hashlib
import io as _io
import json
import pickle
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.polyglot
import zstandard

from nsb import io, paths
from nsb.schema import (
    HistoryStep,
    HumanGroundTruth,
    Item,
    Provenance,
    counts_to_distribution,
    defaults_for,
    normalized_entropy,
    person_id_for,
)
from nsb.sources import chess_label
from nsb.sources.common import download
from nsb.splits import hash_split_two, stable_unit

MONTHS = {"2026-10": "public", "2026-11": "private"}
PREFIX_BYTES = 600_000_000
URL = "https://database.lichess.org/standard/lichess_db_standard_rated_{}.pgn.zst"
BANDS: list[tuple[int, int]] = [(800, 1000), (1100, 1300), (1400, 1600), (1700, 1900), (2000, 2200)]
MAX_RATING_DIFF = 30
MIN_PLY = 8  # Be-One steps start after the first 8 plies (opening theory)
MIN_CLOCK_S = 30
OPEN_MAX_PLY = 14  # openings: positions within the first 7 moves
GAME_RESERVOIR = 150  # whole games kept per (speed, band, month)
LICENSE = "CC0 1.0 (Lichess open database)"

# Be-One selection
GAMES_SCREENED = 45  # per (speed, band, month)
GAMES_KEPT = {"public": 15, "private": 10}  # per (speed, band)
BLUNDER_GAME_SHARE = 2 / 3
MAX_BLUNDERS_PER_GAME = 2
STEPS_PER_GAME = 5
DEPTH_SCREEN = 12
DEPTH_FINAL = 18
DECIDED_CP = 800

# Openings
OPEN_MIN_GAMES = 200
OPEN_TARGET = {"public": 60, "private": 40}  # per band
OPEN_LABEL_SHARE = 0.02
POOL_MAX_N = 2000

HEADER_RE = re.compile(r'^\[(\w+) "(.*)"\]\s*$')
MOVE_RE = re.compile(r"(?:\d+\.(?:\.\.)?\s*)?([A-Za-z][^\s{}?!]*)[?!]*\s*\{([^}]*)\}")
CLK_RE = re.compile(r"%clk (\d+):(\d\d):(\d\d)")


# =====================================================================================
# Parsing
# =====================================================================================
def band_label(b: tuple[int, int]) -> str:
    return f"{b[0]}-{b[1]}"


def band_of(elo: int) -> int | None:
    for i, (lo, hi) in enumerate(BANDS):
        if lo <= elo <= hi:
            return i
    return None


def speed_of(tc: str) -> str | None:
    if "+" not in tc:
        return None
    base, inc = (int(x) for x in tc.split("+"))
    est = base + 40 * inc
    if est < 179:
        return None  # ultrabullet / bullet: skipped
    if est < 479:
        return "blitz"
    return "rapid"  # rapid and classical


def speed_name(tc: str) -> str:
    base, inc = (int(x) for x in tc.split("+"))
    est = base + 40 * inc
    return "Blitz" if est < 479 else ("Rapid" if est < 1499 else "Classical")


def prefix_path(month: str) -> Path:
    return paths.raw_dir("lichess") / f"lichess_db_standard_rated_{month}.prefix600MB.pgn.zst"


def ensure_raw() -> None:
    for m in MONTHS:
        download(URL.format(m), prefix_path(m), max_bytes=PREFIX_BYTES, timeout=120)


def iter_games_lines(lines):
    """Yield (headers, movetext) for every complete game in an iterable of PGN lines. The last
    game is only yielded when another header follows, so a truncated tail is dropped."""
    headers: dict[str, str] = {}
    moves: list[str] = []
    try:
        for line in lines:
            if line.startswith("["):
                if moves:
                    yield headers, " ".join(moves)
                    headers, moves = {}, []
                m = HEADER_RE.match(line)
                if m:
                    headers[m.group(1)] = m.group(2)
            elif line.strip():
                moves.append(line.strip())
    except zstandard.ZstdError:
        pass  # the input ends mid-frame; the last (partial) game is dropped


def iter_games(path: Path):
    """Yield (headers, movetext) for every complete game in a (possibly truncated) .zst."""
    dctx = zstandard.ZstdDecompressor()
    with path.open("rb") as fh, dctx.stream_reader(fh, read_across_frames=True) as r:
        yield from iter_games_lines(_io.TextIOWrapper(r, encoding="utf-8", errors="replace"))


def parse_movetext(mt: str) -> tuple[list[str], list[int]] | None:
    sans, clocks = [], []
    for san, comment in MOVE_RE.findall(mt):
        c = CLK_RE.search(comment)
        if not c:
            return None
        h, m, s = (int(x) for x in c.groups())
        sans.append(san)
        clocks.append(h * 3600 + m * 60 + s)
    return (sans, clocks) if sans else None


def clock_before(clocks: list[int], ply: int, base: int) -> int:
    """Mover's remaining time when the position at `ply` arose (clock after their last move)."""
    return clocks[ply - 2] if ply >= 2 else base


def position_key(board: chess.Board) -> str:
    """FEN without move counters, en passant only if a capture is actually possible."""
    return " ".join(board.fen(en_passant="legal").split()[:4])


@dataclass
class GameRec:
    game_id: str
    month: str
    speed: str
    band: int
    color: int  # 0 = the player is white, 1 = black
    person_id: str
    sans: list[str]
    clocks: list[int]
    white_elo: int
    black_elo: int
    time_control: str
    date: str
    termination: str
    result: str

    @property
    def base(self) -> int:
        return int(self.time_control.split("+")[0])


@dataclass
class MonthData:
    month: str
    n_games: int = 0
    n_eligible: Counter = field(default_factory=Counter)
    open_counts: dict = field(default_factory=lambda: defaultdict(Counter))  # (zob, band)->moves
    open_fen: dict = field(default_factory=dict)  # zob -> (fen, san sequence, ply)
    games: dict = field(default_factory=lambda: defaultdict(list))  # (speed, band) -> [GameRec]
    seen_games: Counter = field(default_factory=Counter)


def scan_month(month: str, seed: int = 0, limit_games: int = 0) -> MonthData:
    md = MonthData(month)
    rng = random.Random(f"{seed}|{month}")
    scan_games(md, iter_games(prefix_path(month)), rng, limit_games)
    return md


def scan_games(md: MonthData, games, rng: random.Random, limit_games: int = 0) -> MonthData:
    """Feed (headers, movetext) pairs into `md`: eligibility filters, per-(speed, band) game
    reservoirs and opening counts. Called once for a prefix, or once per streamed segment."""
    for headers, mt in games:
        md.n_games += 1
        if limit_games and md.n_games > limit_games:
            break
        if "Site" not in headers or "FEN" in headers:
            continue
        if headers.get("Variant", "Standard") != "Standard":
            continue
        if headers.get("Termination") not in ("Normal", "Time forfeit"):
            continue
        tc = headers.get("TimeControl", "-")
        speed = speed_of(tc)
        if speed is None:
            continue
        try:
            elos = (int(headers["WhiteElo"]), int(headers["BlackElo"]))
            diffs = (int(headers["WhiteRatingDiff"]), int(headers["BlackRatingDiff"]))
        except (KeyError, ValueError):
            continue
        sides = []
        for color in (0, 1):
            b = band_of(elos[color])
            sides.append(b if b is not None and abs(diffs[color]) <= MAX_RATING_DIFF else None)
        if sides == [None, None]:
            continue
        parsed = parse_movetext(mt)
        if parsed is None:
            continue
        sans, clocks = parsed
        base = int(tc.split("+")[0])
        md.n_eligible[speed] += 1
        if speed == "rapid":
            _count_opening(md, sans, clocks, base, sides)
        if len(sans) < MIN_PLY + 10:
            continue  # too short for several Be-One steps
        color = rng.choice([c for c in (0, 1) if sides[c] is not None])
        key = (speed, sides[color])
        md.seen_games[key] += 1
        username = headers.get("White" if color == 0 else "Black", "")
        rec = GameRec(
            game_id=headers.get("Site", "").rsplit("/", 1)[-1],
            month=md.month,
            speed=speed,
            band=sides[color],
            color=color,
            person_id=person_id_for("lichess", username.lower()),
            sans=sans,
            clocks=clocks,
            white_elo=elos[0],
            black_elo=elos[1],
            time_control=tc,
            date=headers.get("UTCDate", ""),
            termination=headers.get("Termination", ""),
            result=headers.get("Result", ""),
        )
        res = md.games[key]
        if len(res) < GAME_RESERVOIR:
            res.append(rec)
        else:
            j = rng.randrange(md.seen_games[key])
            if j < GAME_RESERVOIR:
                res[j] = rec
    return md


def _count_opening(md: MonthData, sans, clocks, base, sides) -> None:
    board = chess.Board()
    for p in range(min(OPEN_MAX_PLY, len(sans))):
        b = sides[p % 2]
        try:
            move = board.parse_san(sans[p])
        except ValueError:
            return
        if b is not None and clock_before(clocks, p, base) >= MIN_CLOCK_S:
            z = chess.polyglot.zobrist_hash(board)
            md.open_counts[(z, b)][move.uci()] += 1
            if z not in md.open_fen:
                md.open_fen[z] = (board.fen(), tuple(sans[:p]), p)
        board.push(move)


STREAMED = {"2026-11"}  # sampled across the whole month by nsb.sources.lichess_stream


def _month_data(month: str) -> MonthData:
    if month not in STREAMED:
        return _scan_cached(month)
    from nsb.sources import lichess_stream

    p = lichess_stream.stream_path(month)
    if not p.exists():
        raise FileNotFoundError(f"run `python -m nsb.sources.lichess_stream {month}` first")
    return pickle.loads(p.read_bytes())


def _coverage(month: str) -> str:
    """How the month was read, for provenance notes."""
    if month in STREAMED:
        from nsb.sources import lichess_stream

        sp = lichess_stream.stream_path(month).with_suffix(".json")
        if sp.exists():
            s = json.loads(sp.read_text())
            return (
                f"{s['segments']} byte-range segments of {s['segment_bytes'] // 10**6} MB "
                f"spread over the whole month, {s['bytes_read'] / 1e9:.1f} of "
                f"{s['file_bytes'] / 1e9:.1f} GB read"
            )
    return f"first {PREFIX_BYTES // 10**6} MB, i.e. the first ~20 hours of the month"


def _scan_cached(month: str) -> MonthData:
    p = paths.interim_dir("lichess") / f"scan_v2_{month}.pkl"
    if p.exists():
        return pickle.loads(p.read_bytes())
    md = scan_month(month)
    md.open_counts = dict(md.open_counts)
    md.games = dict(md.games)
    p.write_bytes(pickle.dumps(md))
    return md


# =====================================================================================
# Be-One items (chess_rapid / chess_blitz)
# =====================================================================================
def pgn_movetext(sans: list[str], clocks: list[int]) -> str:
    parts = []
    for i, (san, c) in enumerate(zip(sans, clocks, strict=True)):
        h, rem = divmod(c, 3600)
        m, s = divmod(rem, 60)
        num = f"{i // 2 + 1}." if i % 2 == 0 else f"{i // 2 + 1}..."
        parts.append(f"{num} {san} {{ [%clk {h}:{m:02d}:{s:02d}] }}")
    return " ".join(parts)


def _decided(v: dict) -> bool:
    """Game already decided, so centipawn loss is mostly noise. Lost positions are skipped.
    Won positions are skipped too, unless the win is a mate that only the best move keeps
    (missing a mate is a very human mistake)."""
    if v["best_cp"] < -DECIDED_CP:
        return True
    if v["best_cp"] > DECIDED_CP:
        only_mate = v["mate_for_mover"] and (v["second_cp"] is None or v["second_cp"] <= DECIDED_CP)
        return not only_mate
    return False


def _player_steps(g: GameRec) -> list[tuple[int, chess.Board, chess.Move]]:
    """Every decision of the player from ply MIN_PLY on, with >= 30 s and >= 2 legal moves."""
    board = chess.Board()
    out = []
    for p, san in enumerate(g.sans):
        try:
            mv = board.parse_san(san)
        except ValueError:
            return out
        if (
            p % 2 == g.color
            and p >= MIN_PLY
            and clock_before(g.clocks, p, g.base) >= MIN_CLOCK_S
            and board.legal_moves.count() >= 2
        ):
            out.append((p, board.copy(stack=1), mv))  # keep the last move (recaptures)
        board.push(mv)
    return out


def _choose_steps(steps, labels, rng: random.Random) -> list[tuple[int, str]]:
    """(ply, role) for up to STEPS_PER_GAME steps: blunders, the step after each, then random."""
    usable = {
        p: labels[f"{p}"] for p, _, _ in steps if f"{p}" in labels and not labels[f"{p}"]["forced"]
    }
    plies = sorted(usable)
    chosen: dict[int, str] = {}
    blunders = [p for p in plies if usable[p]["is_blunder"] and not _decided(usable[p])]
    for p in blunders[:MAX_BLUNDERS_PER_GAME]:
        chosen[p] = "blunder"
        nxt = [q for q in plies if q > p]
        if nxt and nxt[0] not in chosen:
            chosen[nxt[0]] = "after_blunder"  # kept even if the blunder decided the game
    others = [p for p in plies if p not in chosen and not _decided(usable[p])]
    rng.shuffle(others)
    for p in others:
        if len(chosen) >= STEPS_PER_GAME:
            break
        chosen[p] = "random"
    return sorted(chosen.items())


def _be_one_items(months: dict[str, MonthData], sf_version: str) -> dict[str, list[Item]]:
    out: dict[str, list[Item]] = {"chess_rapid": [], "chess_blitz": []}
    stats: dict[str, dict] = {}
    for month, md in months.items():
        role_m = MONTHS[month]
        for (speed, band), games in sorted(md.games.items()):
            rng = random.Random(f"beone|{month}|{speed}|{band}")
            games = games[:GAMES_SCREENED]
            steps = {g.game_id: _player_steps(g) for g in games}
            screen = chess_label.label_many(
                [
                    {
                        "key": f"{g.game_id}|{p}",
                        "fen": b.fen(),
                        "last": b.peek().uci() if b.move_stack else None,
                        "human": mv.uci(),
                        "depth": DEPTH_SCREEN,
                    }
                    for g in games
                    for p, b, mv in steps[g.game_id]
                ]
            )
            per_game = {
                g.game_id: {
                    k.split("|")[1]: v for k, v in screen.items() if k.startswith(g.game_id + "|")
                }
                for g in games
            }

            def has_blunder(g, per_game=per_game):
                return any(
                    v["is_blunder"] and not _decided(v) for v in per_game[g.game_id].values()
                )

            blunder_games = [g for g in games if has_blunder(g)]
            clean_games = [g for g in games if not has_blunder(g)]
            k = GAMES_KEPT[role_m]
            n_b = min(len(blunder_games), round(k * BLUNDER_GAME_SHARE))
            pick = blunder_games[:n_b] + clean_games[: k - n_b]
            if len(pick) < k:
                pick += blunder_games[n_b : n_b + k - len(pick)]
            n_moves = sum(len(v) for v in per_game.values())
            stats[f"{month}|{speed}|{band_label(BANDS[band])}"] = {
                "games_screened": len(games),
                "games_with_blunder": len(blunder_games),
                "player_moves_screened": n_moves,
                "mistake_rate_depth12": sum(
                    v["is_mistake"] for d in per_game.values() for v in d.values()
                )
                / max(1, n_moves),
                "blunder_rate_depth12": sum(
                    v["is_blunder"] for d in per_game.values() for v in d.values()
                )
                / max(1, n_moves),
            }
            chosen = {
                g.game_id: _choose_steps(steps[g.game_id], per_game[g.game_id], rng) for g in pick
            }
            deep_tasks = []
            for g in pick:
                byply = {p: (b, mv) for p, b, mv in steps[g.game_id]}
                for p, _ in chosen[g.game_id]:
                    b, mv = byply[p]
                    deep_tasks.append(
                        {
                            "key": f"{g.game_id}|{p}",
                            "fen": b.fen(),
                            "last": b.peek().uci() if b.move_stack else None,
                            "human": mv.uci(),
                            "depth": DEPTH_FINAL,
                        }
                    )
            deep = chess_label.label_many(deep_tasks)
            task = f"chess_{speed}"
            for g in pick:
                byply = {p: (b, mv) for p, b, mv in steps[g.game_id]}
                for p, role in chosen[g.game_id]:
                    b, mv = byply[p]
                    out[task].append(
                        _make_step(task, g, p, b, mv, role, deep[f"{g.game_id}|{p}"], sf_version)
                    )
            n_steps = sum(len(chosen[g.game_id]) for g in pick)
            print(
                f"  [{month} {speed} {band_label(BANDS[band])}] games={len(pick)} "
                f"(with blunder: {min(n_b, len(pick))}) steps={n_steps}",
                flush=True,
            )
    (paths.interim_dir("lichess") / "be_one_stats.json").write_text(json.dumps(stats, indent=2))
    return out


def _make_step(task, g: GameRec, ply, board, mv, role, lab, sf_version) -> Item:
    white = g.color == 0
    clock_self = clock_before(g.clocks, ply, g.base)
    clock_opp = g.clocks[ply - 1] if ply >= 1 else g.base
    split = (
        "test_private"
        if MONTHS[g.month] == "private"
        else hash_split_two(f"lichess:{g.game_id}", "dev", "test_public", 1 / 3)
    )
    # the player's own earlier actions in this game, with the state they saw
    history = []
    hb = chess.Board()
    for p, san in enumerate(g.sans[:ply]):
        if p % 2 == g.color:
            history.append(
                HistoryStep(
                    action=san,
                    state={
                        "ply": p,
                        "fen_before": hb.fen(),
                        "clock_before_s": clock_before(g.clocks, p, g.base),
                        "clock_after_s": g.clocks[p],
                        "opponent_last_move": g.sans[p - 1] if p >= 1 else None,
                    },
                )
            )
        hb.push_san(san)
    uci, san = mv.uci(), board.san(mv)
    elo_self, elo_opp = (g.white_elo, g.black_elo) if white else (g.black_elo, g.white_elo)
    return Item(
        id=f"{task}-{g.game_id}-{ply}",
        track="mistakes",
        task=task,
        split=split,
        area="chess",
        persona={
            "type": "chess_player",
            "rating_band": band_label(BANDS[g.band]),
            "speed": g.speed,
            "color": "white" if white else "black",
        },
        prompt_inputs={
            "fen": board.fen(),
            "pgn_movetext": pgn_movetext(g.sans[:ply], g.clocks[:ply]),
            "side_to_move": "white" if white else "black",
            "white_elo": g.white_elo,
            "black_elo": g.black_elo,
            "time_control": g.time_control,
            "event": f"Rated {speed_name(g.time_control)} game",
            "clock_self_s": clock_self,
            "clock_opp_s": clock_opp,
            "ply": ply,
        },
        human_ground_truth=HumanGroundTruth(
            distribution={uci: 1.0},
            counts={uci: 1},
            n=1,
            human_move_san=san,
            cp_loss=lab["cp_loss"],
            is_mistake=lab["is_mistake"],
            is_blunder=lab["is_blunder"],
        ),
        n_humans=1,
        human_entropy=None,
        correct_answer={"uci": lab["best"], "san": lab["best_san"], "eval_cp": lab["best_cp"]},
        provenance=Provenance(
            source="lichess_db",
            url=f"https://lichess.org/{g.game_id}",
            license=LICENSE,
            original_id=f"{g.game_id}#ply{ply}",
            redistributable=True,
            notes=f"lichess_db_standard_rated_{g.month}.pgn.zst ({_coverage(g.month)})",
        ),
        meta={
            "month": g.month,
            "game_id": g.game_id,
            "step_role": role,
            "elo_self": elo_self,
            "elo_opp": elo_opp,
            "date": g.date,
            "result": g.result,
            "human_cp": lab["human_cp"],
            "eval_before_cp": lab["best_cp"],
            "n_legal": lab["n_legal"],
            "stockfish": {"engine": sf_version, "depth": DEPTH_FINAL},
        },
        **defaults_for(task),
        person_id=g.person_id,
        episode_id=f"lichess:{g.game_id}:{'white' if white else 'black'}",
        step_index=ply // 2,
        history=history,
        next_action={"uci": uci, "san": san, "clock_before_s": clock_self},
    )


# =====================================================================================
# Openings (Know / Be-Crowd / Excel)
# =====================================================================================
def _plain_movetext(sans: list[str]) -> str:
    return " ".join(f"{i // 2 + 1}. {s}" if i % 2 == 0 else s for i, s in enumerate(sans))


def _opening_items(months: dict[str, MonthData], sf_version: str) -> list[Item]:
    chosen = []  # (month, role, zob, band, counts, u, pk)
    for month, md in months.items():
        role = MONTHS[month]
        per_band: dict[int, list] = defaultdict(list)
        for (z, b), cnt in md.open_counts.items():
            if sum(cnt.values()) < OPEN_MIN_GAMES:
                continue
            pk = position_key(chess.Board(md.open_fen[z][0]))
            u = stable_unit(f"opening:{pk}")
            if (u < 0.6) != (role == "public"):
                continue  # a position belongs to exactly one month-role
            per_band[b].append((u, pk, z, cnt))
        for b, lst in per_band.items():
            lst.sort(key=lambda t: stable_unit(f"pick:{t[1]}"))
            for u, pk, z, cnt in lst[: OPEN_TARGET[role]]:
                chosen.append((month, role, z, b, cnt, u, pk))
    moves_by_pk: dict[str, set[str]] = defaultdict(set)
    fen_by_pk: dict[str, str] = {}
    for month, _, z, _, cnt, _, pk in chosen:
        tot = sum(cnt.values())
        moves_by_pk[pk] |= {mv for mv, k in cnt.items() if k / tot >= OPEN_LABEL_SHARE}
        fen_by_pk[pk] = months[month].open_fen[z][0]
    labels = chess_label.label_many(
        [
            {
                "key": pk,
                "fen": fen_by_pk[pk],
                "human": None,
                "depth": DEPTH_FINAL,
                "moves": sorted(mv),
            }
            for pk, mv in moves_by_pk.items()
        ]
    )
    items = []
    for month, role, z, b, cnt, u, pk in chosen:
        fen, sans, ply = months[month].open_fen[z]
        board = chess.Board(fen)
        n = sum(cnt.values())
        dist = counts_to_distribution(cnt)
        lab = labels[pk]
        cp_loss = {
            mv: max(0, lab["best_cp"] - cp) for mv, cp in lab["move_cp"].items() if mv in cnt
        }
        mid = (BANDS[b][0] + BANDS[b][1]) // 2
        split = "test_private" if role == "private" else ("dev" if u < 0.2 else "test_public")
        pool = [
            mv for mv, k in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0])) for _ in range(k)
        ]
        items.append(
            Item(
                id=f"chess_openings-{band_label(BANDS[b])}-{hashlib.sha256(pk.encode()).hexdigest()[:10]}",
                track="mistakes",
                task="chess_openings",
                split=split,
                area="chess",
                persona={
                    "type": "chess_player",
                    "rating_band": band_label(BANDS[b]),
                    "speed": "rapid/classical",
                    "color": "white" if board.turn == chess.WHITE else "black",
                },
                prompt_inputs={
                    "fen": fen,
                    "pgn_movetext": _plain_movetext(list(sans)),
                    "side_to_move": "white" if board.turn == chess.WHITE else "black",
                    "white_elo": mid,
                    "black_elo": mid,
                    "event": "Rated Rapid game",
                    "ply": ply,
                },
                human_ground_truth=HumanGroundTruth(
                    distribution=dist,
                    counts=dict(cnt),
                    n=n,
                    cp_loss=cp_loss,
                    labeled_mass=round(sum(dist[mv] for mv in cp_loss), 4),
                    mistake_mass=round(sum(dist[mv] for mv, x in cp_loss.items() if x > 100), 4),
                ),
                n_humans=n,
                human_entropy=normalized_entropy(dist, n, k_possible=board.legal_moves.count()),
                correct_answer={
                    "uci": lab["best"],
                    "san": lab["best_san"],
                    "eval_cp": lab["best_cp"],
                },
                provenance=Provenance(
                    source="lichess_db",
                    url=URL.format(month),
                    license=LICENSE,
                    original_id=f"{month}|{pk}|{band_label(BANDS[b])}",
                    redistributable=True,
                    notes=f"move counts over {n} rapid/classical games of the {month} dump "
                    f"({_coverage(month)})",
                ),
                meta={
                    "month": month,
                    "position_key": pk,
                    "stockfish": {"engine": sf_version, "depth": DEPTH_FINAL},
                    "rating_basis": "mover's own rating; opponent unrestricted",
                },
                **defaults_for("chess_openings"),
                human_sample_pool=pool if n <= POOL_MAX_N else None,
            )
        )
    return items


def build(limit: int = 0) -> dict[str, list[Item]]:
    ensure_raw()
    sf = chess_label.stockfish_version()
    months = {}
    for m in MONTHS:
        print(f"[chess] scanning {m} ...", flush=True)
        months[m] = _month_data(m)
        print(f"  games={months[m].n_games} eligible={dict(months[m].n_eligible)}", flush=True)
    out = _be_one_items(months, sf)
    out["chess_openings"] = _opening_items(months, sf)
    for task, items in out.items():
        print(task, io.write_items(items, task))
    return out
