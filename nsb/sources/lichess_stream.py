"""Sample a whole Lichess month without downloading it (approved by the user for 2026-11).

The 600 MB prefix of a monthly dump covers only the first ~20 hours of the month. The dump is
written as many small independent zstd frames (~4.7 MB, each preceded by a 12-byte skippable
frame), so decoding can start at any frame. This module reads SEG_BYTES from byte offsets spread
over the whole file with HTTP Range requests, decodes the complete games in each segment and
feeds them to the same scanner as the prefix version (same filters, same per-(speed, band)
reservoirs, same opening counts).

Segment order: pass 0 reads one segment per day of the month, then each later pass fills the
gaps between earlier segments (van der Corput fractions), so every prefix of the reading order
covers the whole month. Reading stops once the item targets are met, but never before pass 0 is
complete. Nothing is written to disk except the extracted games and opening counts
(data/interim/lichess/scan_stream_<month>.pkl) and a small JSON summary.

    python -m nsb.sources.lichess_stream 2026-11
"""

from __future__ import annotations

import calendar
import io as _io
import json
import pickle
import random
import sys
import time
from collections import Counter
from pathlib import Path

import chess
import httpx
import zstandard

from nsb import paths
from nsb.sources import lichess as L
from nsb.sources.common import USER_AGENT
from nsb.splits import stable_unit

SEG_BYTES = 48_000_000  # ~10 frames, ~140k games per segment
MAX_PASSES = 8  # at most 8 segments per day (~11.5 GB), far below the 31 GB file
MIN_SEEN = 3000  # eligible games seen per (speed, band) before its reservoir counts as done
OPEN_BUFFER = 1.5  # want 1.5x the private openings target per band, for later filtering
SKIPPABLE = b"\x50\x2a\x4d\x18"  # pzstd writes one before every frame: magic + size(4) + 4 bytes
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def stream_path(month: str) -> Path:
    return paths.interim_dir("lichess") / f"scan_stream_{month}.pkl"


def _vdc(k: int) -> float:
    """Van der Corput fraction (base 2), shifted so pass 0 lands mid-interval: 0.5, 0.25, ..."""
    x, denom = 0.0, 1.0
    k += 1
    while k:
        denom *= 2
        x += (k % 2) / denom
        k //= 2
    return x


def segment_offsets(size: int, days: int, passes: int) -> list[tuple[int, int, int]]:
    """(pass, day_slot, byte offset) in reading order; every prefix spans the whole file."""
    out = []
    for p in range(passes):
        frac = _vdc(p)
        for d in range(days):
            off = int((d + frac) / days * size)
            out.append((p, d, min(off, max(0, size - SEG_BYTES))))
    return out


def file_size(client: httpx.Client, url: str) -> int:
    r = client.head(url, follow_redirects=True)
    r.raise_for_status()
    return int(r.headers["content-length"])


def fetch(client: httpx.Client, url: str, start: int, n: int) -> bytes:
    for attempt in range(8):
        try:
            r = client.get(url, headers={"Range": f"bytes={start}-{start + n - 1}"})
            if r.status_code == 206:
                return r.content
            r.raise_for_status()
        except httpx.HTTPError as e:
            print(f"    range {start}: {e!r}; retry {attempt + 1}", flush=True)
        time.sleep(min(60, 5 * 2**attempt))
    raise RuntimeError(f"could not fetch bytes {start}+{n}")


def first_frame(buf: bytes) -> int:
    """Offset of the first decodable zstd frame (a hit can be a false positive in the data)."""
    pos = 0
    while True:
        i = buf.find(SKIPPABLE, pos)
        j = buf.find(ZSTD_MAGIC, pos)
        cands = [x for x in (i, j) if x >= 0]
        if not cands:
            return -1
        k = min(cands)
        if k == i and buf[k + 4 : k + 8] != b"\x04\x00\x00\x00":
            pos = k + 1  # pzstd's skippable frames always carry a 4-byte payload
            continue
        try:
            d = zstandard.ZstdDecompressor().decompressobj()
            d.decompress(buf[k : k + 1_000_000])
            return k
        except zstandard.ZstdError:
            pos = k + 1


def segment_lines(buf: bytes):
    """PGN lines of one segment, starting at its first [Event header. The cut-off last game is
    dropped by the scanner, so only complete games come out. Streams; never holds the text."""
    k = first_frame(buf)
    if k < 0:
        return
    reader = zstandard.ZstdDecompressor().stream_reader(
        _io.BytesIO(buf[k:]), read_across_frames=True
    )
    started = False
    try:
        for line in _io.TextIOWrapper(reader, encoding="utf-8", errors="replace"):
            if not started:
                if not line.startswith("[Event "):
                    continue
                started = True
            yield line
    except zstandard.ZstdError:
        return  # the segment ends mid-frame


def openings_ready(md: L.MonthData, role: str, cache: dict) -> dict[int, int]:
    """Per band: positions with >= OPEN_MIN_GAMES that belong to this month-role."""
    have: Counter = Counter()
    for (z, b), cnt in md.open_counts.items():
        if sum(cnt.values()) < L.OPEN_MIN_GAMES:
            continue
        if z not in cache:
            pk = L.position_key(chess.Board(md.open_fen[z][0]))
            cache[z] = stable_unit(f"opening:{pk}") < 0.6
        if cache[z] == (role == "public"):
            have[b] += 1
    return dict(have)


def targets_met(md: L.MonthData, role: str, cache: dict) -> tuple[bool, dict]:
    keys = [(s, b) for s in ("rapid", "blitz") for b in range(len(L.BANDS))]
    seen = {f"{s}|{L.band_label(L.BANDS[b])}": md.seen_games.get((s, b), 0) for s, b in keys}
    full = all(
        md.seen_games.get(k, 0) >= MIN_SEEN and len(md.games.get(k, [])) >= L.GAME_RESERVOIR
        for k in keys
    )
    op = openings_ready(md, role, cache)
    need = int(L.OPEN_TARGET[role] * OPEN_BUFFER)
    op_ok = all(op.get(b, 0) >= need for b in range(len(L.BANDS)))
    return full and op_ok, {"seen": seen, "openings_per_band": op, "openings_needed": need}


def stream_month(month: str, seed: int = 0) -> L.MonthData:
    url = L.URL.format(month)
    role = L.MONTHS[month]
    y, m = (int(x) for x in month.split("-"))
    days = calendar.monthrange(y, m)[1]
    md = L.MonthData(month)
    rng = random.Random(f"{seed}|{month}|stream")
    cache: dict = {}
    t0, read, log = time.time(), 0, []
    with httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=600, follow_redirects=True
    ) as client:
        size = file_size(client, url)
        print(f"[stream] {month}: {size / 1e9:.1f} GB, {days} days", flush=True)
        for i, (p, d, off) in enumerate(segment_offsets(size, days, MAX_PASSES)):
            buf = fetch(client, url, off, SEG_BYTES)
            read += len(buf)
            before = md.n_games
            L.scan_games(md, L.iter_games_lines(segment_lines(buf)), rng)
            del buf
            ok, status = targets_met(md, role, cache)
            log.append({"pass": p, "slot": d, "offset": off, "games": md.n_games - before})
            print(
                f"  seg {i} pass {p} day-slot {d + 1}: +{md.n_games - before} games, "
                f"read {read / 1e9:.2f} GB, {time.time() - t0:.0f}s, "
                f"openings {status['openings_per_band']} (need {status['openings_needed']})",
                flush=True,
            )
            if ok and i + 1 >= days:  # never stop before every day has a segment
                print(f"[stream] targets met after {i + 1} segments", flush=True)
                break
    md.open_counts = dict(md.open_counts)
    md.games = dict(md.games)
    dates = Counter(g.date for gs in md.games.values() for g in gs)
    summary = {
        "month": month,
        "file_bytes": size,
        "bytes_read": read,
        "segments": len(log),
        "segment_bytes": SEG_BYTES,
        "games_decoded": md.n_games,
        "eligible": dict(md.n_eligible),
        "reservoir_games_by_date": dict(sorted(dates.items())),
        "targets": targets_met(md, role, cache)[1],
        "seconds": round(time.time() - t0),
        "log": log,
    }
    stream_path(month).write_bytes(pickle.dumps(md))
    stream_path(month).with_suffix(".json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != "log"}, indent=1), flush=True)
    return md


if __name__ == "__main__":
    stream_month(sys.argv[1] if len(sys.argv) > 1 else "2026-11")
