"""Tiny local web page for blind pairwise votes.

    uv run python -m nsb.vote.server --candidates runs/vote/candidates.jsonl
        --votes runs/vote/votes.jsonl
    # then open http://127.0.0.1:8765

Each screen shows two results for the same task (left/right randomized) and asks two separate
questions: which is MORE USEFUL and which is MORE SURPRISING (each: left / tie / right). Every
submitted vote is appended to the votes JSONL immediately, so stopping the server loses nothing.

Blinding: the server loads only the public candidates file (opaque ids, content, context). It
never sees models or accident sources, and it sends voters neither the candidate ids nor the
group ids, only a one-time token per pair.

Scheduling: within each group, every unordered pair is a "match". A voter gets the match with
the fewest votes so far that they have not voted on yet (ties broken at random).
Binds to 127.0.0.1 only; no authentication (it is meant for a laptop passed around a room).
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import random
import secrets
import threading
import time
from collections import Counter, defaultdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

PAGE = Path(__file__).with_name("page.html")
CHOICES = {"left", "right", "tie"}
TOKEN_TTL_S = 6 * 3600


class VoteState:
    def __init__(self, candidates: list[dict[str, Any]], votes_path: Path, seed: int | None = None):
        self.cands = {c["cand_id"]: c for c in candidates}
        groups: dict[str, list[str]] = defaultdict(list)
        for c in candidates:
            groups[c["group"]].append(c["cand_id"])
        self.matches = [
            tuple(sorted(p)) for g in groups.values() for p in itertools.combinations(sorted(g), 2)
        ]
        self.votes_path = votes_path
        self.lock = threading.Lock()
        self.rng = random.Random(seed)
        self.tokens: dict[str, dict[str, Any]] = {}
        self.count: Counter = Counter()
        self.by_voter: dict[str, set] = defaultdict(set)
        if votes_path.exists():  # resume: count earlier votes
            for line in votes_path.read_text().splitlines():
                if line.strip():
                    v = json.loads(line)
                    m = tuple(sorted((v["left"], v["right"])))
                    self.count[m] += 1
                    self.by_voter[v["voter"]].add(m)

    def next_pair(self, voter: str) -> dict[str, Any]:
        with self.lock:
            todo = [m for m in self.matches if m not in self.by_voter[voter]]
            if not todo:
                return {"done": True, "progress": self._progress(voter)}
            low = min(self.count[m] for m in todo)
            m = self.rng.choice([m for m in todo if self.count[m] == low])
            left, right = m if self.rng.random() < 0.5 else (m[1], m[0])
            token = secrets.token_urlsafe(12)
            self.tokens[token] = {"left": left, "right": right, "voter": voter, "t": time.time()}
            lc, rc = self.cands[left], self.cands[right]
            return {
                "token": token,
                "context": lc.get("context", ""),
                "left": {"kind": lc["kind"], "content": lc["content"]},
                "right": {"kind": rc["kind"], "content": rc["content"]},
                "progress": self._progress(voter),
            }

    def _progress(self, voter: str) -> dict[str, int]:
        return {"done": len(self.by_voter[voter]), "total": len(self.matches)}

    def record(self, token: str, useful: str, surprising: str, note: str = "") -> dict[str, Any]:
        if useful not in CHOICES or surprising not in CHOICES:
            raise ValueError("answers must be left, right or tie")
        with self.lock:
            t = self.tokens.pop(token, None)
            if t is None or time.time() - t["t"] > TOKEN_TTL_S:
                raise KeyError("unknown or used token")
            m = tuple(sorted((t["left"], t["right"])))
            row = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "voter": t["voter"],
                "left": t["left"],
                "right": t["right"],
                "useful": useful,
                "surprising": surprising,
                "note": note[:500],
            }
            self.votes_path.parent.mkdir(parents=True, exist_ok=True)
            with self.votes_path.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.count[m] += 1
            self.by_voter[t["voter"]].add(m)
            return {"ok": True, "progress": self._progress(t["voter"])}


def make_handler(state: VoteState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/":
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/next":
                voter = (parse_qs(u.query).get("voter") or [""])[0].strip()[:64]
                if not voter:
                    return self._json(400, {"error": "voter name required"})
                return self._json(200, state.next_pair(voter))
            return self._json(404, {"error": "not found"})

        def do_POST(self):
            if urlparse(self.path).path != "/api/vote":
                return self._json(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n > 10_000:
                    return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too large"})
                body = json.loads(self.rfile.read(n) or b"{}")
                return self._json(
                    200,
                    state.record(
                        str(body.get("token", "")),
                        str(body.get("useful", "")),
                        str(body.get("surprising", "")),
                        str(body.get("note", "")),
                    ),
                )
            except (ValueError, KeyError) as e:
                return self._json(400, {"error": str(e)})

    return Handler


def serve(
    candidates: Path, votes: Path, port: int = 8765, seed: int | None = None
) -> ThreadingHTTPServer:
    rows = [json.loads(x) for x in candidates.read_text().splitlines() if x.strip()]
    state = VoteState(rows, votes, seed)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    httpd.state = state  # type: ignore[attr-defined]
    return httpd


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nsb.vote.server")
    ap.add_argument("--candidates", type=Path, required=True)
    ap.add_argument("--votes", type=Path, required=True)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    httpd = serve(args.candidates, args.votes, args.port)
    st = httpd.state  # type: ignore[attr-defined]
    print(
        f"{len(st.cands)} candidates, {len(st.matches)} matches. "
        f"Open http://127.0.0.1:{args.port}  (Ctrl-C to stop)"
    )
    with contextlib.suppress(KeyboardInterrupt):
        httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
