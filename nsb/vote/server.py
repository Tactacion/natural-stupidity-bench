"""Tiny local web page for blind pairwise votes.

    uv run python -m nsb.vote.server --candidates runs/vote/candidates.jsonl
        --votes runs/vote/votes.jsonl
    # then open http://127.0.0.1:8765

Each screen shows two results for the same task (left/right randomized) and asks two separate
questions: which is MORE USEFUL and which is MORE SURPRISING (each: left / tie / right). Every
submitted vote is appended to the votes JSONL immediately, so stopping the server loses nothing.

Blinding: the server loads only the public candidates file (opaque ids, content, context). It
never sees models or accident sources, and it sends voters neither the candidate ids nor the
group ids, only a one-time token per pair. Each side carries its own task context, because
transplant variants differ in their intro.

Scheduling: within each group, every unordered pair is a "match". A voter gets the match with
the fewest votes so far that they have not voted on yet (ties broken at random). A voter has at
most one outstanding token; asking again before voting returns that same pair and token. A voter
may vote on each pair once; voter names are stripped and casefolded.
Binds to 127.0.0.1 only and rejects Host headers other than 127.0.0.1 / localhost on this port
(DNS-rebinding guard); no authentication (it is meant for a laptop passed around a room).
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import random
import secrets
import sys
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
MAX_BODY = 10_000
HANDLER_TIMEOUT_S = 30


class DuplicateVote(Exception):
    """The voter has already voted on this pair."""


def norm_voter(name: Any) -> str:
    return str(name).strip().casefold()


def _read_jsonl_lines(path: Path) -> list[str]:
    # split on "\n" only: str.splitlines() also breaks on U+2028 etc., which may occur in notes
    return [x for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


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
        self.pending: dict[str, str] = {}  # voter -> their one outstanding token
        self.count: Counter = Counter()
        self.by_voter: dict[str, set] = defaultdict(set)
        self._needs_newline = False
        if votes_path.exists():  # resume: count earlier votes
            self._load_votes()

    def _load_votes(self) -> None:
        raw = self.votes_path.read_bytes()
        # a truncated last line has no newline; start the next append on a fresh line
        self._needs_newline = bool(raw) and not raw.endswith(b"\n")
        for n, line in enumerate(_read_jsonl_lines(self.votes_path), 1):
            try:
                v = json.loads(line)
                m = tuple(sorted((v["left"], v["right"])))
                voter = norm_voter(v["voter"])
            except (ValueError, KeyError, TypeError) as e:
                print(
                    f"warning: skipping unreadable line {n} in {self.votes_path}: {e}",
                    file=sys.stderr,
                )
                continue
            self.count[m] += 1
            self.by_voter[voter].add(m)

    def next_pair(self, voter: str) -> dict[str, Any]:
        voter = norm_voter(voter)
        with self.lock:
            self._purge()
            tok = self.pending.get(voter)
            if tok in self.tokens:  # reload / second tab: hand out the same pair again
                self.tokens[tok]["t"] = time.time()
                return self._issue(tok, voter)
            todo = [m for m in self.matches if m not in self.by_voter[voter]]
            if not todo:
                return {"done": True, "progress": self._progress(voter)}
            low = min(self.count[m] for m in todo)
            m = self.rng.choice([m for m in todo if self.count[m] == low])
            left, right = m if self.rng.random() < 0.5 else (m[1], m[0])
            token = secrets.token_urlsafe(12)
            self.tokens[token] = {"left": left, "right": right, "voter": voter, "t": time.time()}
            self.pending[voter] = token
            return self._issue(token, voter)

    def _issue(self, token: str, voter: str) -> dict[str, Any]:
        t = self.tokens[token]
        return {
            "token": token,
            "left": _side(self.cands[t["left"]]),
            "right": _side(self.cands[t["right"]]),
            "progress": self._progress(voter),
        }

    def _progress(self, voter: str) -> dict[str, int]:
        return {"done": len(self.by_voter[voter]), "total": len(self.matches)}

    def _forget(self, token: str) -> None:
        t = self.tokens.pop(token, None)
        if t is not None and self.pending.get(t["voter"]) == token:
            del self.pending[t["voter"]]

    def _purge(self) -> None:
        now = time.time()
        for tok in [k for k, t in self.tokens.items() if now - t["t"] > TOKEN_TTL_S]:
            self._forget(tok)

    def record(self, token: str, useful: str, surprising: str, note: str = "") -> dict[str, Any]:
        if useful not in CHOICES or surprising not in CHOICES:
            raise ValueError("answers must be left, right or tie")
        with self.lock:
            self._purge()
            t = self.tokens.get(token)
            if t is None:
                raise KeyError("unknown or used token")
            voter = t["voter"]
            m = tuple(sorted((t["left"], t["right"])))
            if m in self.by_voter[voter]:
                self._forget(token)
                raise DuplicateVote("you have already voted on this pair")
            row = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "voter": voter,
                "left": t["left"],
                "right": t["right"],
                "useful": useful,
                "surprising": surprising,
                "note": note[:500],
            }
            line = json.dumps(row, ensure_ascii=False) + "\n"
            if self._needs_newline:
                line = "\n" + line
            self.votes_path.parent.mkdir(parents=True, exist_ok=True)
            # the token is consumed only once the line is written; on OSError it stays valid
            with self.votes_path.open("a", encoding="utf-8") as f:
                f.write(line)
            self._needs_newline = False
            self._forget(token)
            self.count[m] += 1
            self.by_voter[voter].add(m)
            return {"ok": True, "progress": self._progress(voter)}


def _side(c: dict[str, Any]) -> dict[str, Any]:
    return {"kind": c["kind"], "content": c["content"], "context": c.get("context", "")}


def make_handler(state: VoteState):
    class Handler(BaseHTTPRequestHandler):
        timeout = HANDLER_TIMEOUT_S  # socket timeout: a stalled client cannot hold a thread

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

        def _host_ok(self) -> bool:
            port = self.server.server_address[1]
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def do_GET(self):
            if not self._host_ok():
                return self._json(403, {"error": "bad Host header"})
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
            if not self._host_ok():
                return self._json(403, {"error": "bad Host header"})
            if urlparse(self.path).path != "/api/vote":
                return self._json(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._json(400, {"error": "bad Content-Length"})
            if n < 0:
                return self._json(400, {"error": "bad Content-Length"})
            if n > MAX_BODY:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too large"})
            try:
                raw = self.rfile.read(n)
            except OSError:  # includes socket timeout
                return self._json(400, {"error": "could not read request body"})
            if len(raw) != n:
                return self._json(400, {"error": "incomplete request body"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "body must be JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "body must be a JSON object"})
            try:
                result = state.record(
                    str(body.get("token", "")),
                    str(body.get("useful", "")),
                    str(body.get("surprising", "")),
                    str(body.get("note", "")),
                )
            except DuplicateVote as e:
                return self._json(409, {"error": str(e)})
            except (ValueError, KeyError) as e:
                return self._json(400, {"error": str(e)})
            except OSError as e:
                print(f"error: could not save vote: {e}", file=sys.stderr)
                return self._json(500, {"error": "could not save the vote; please retry"})
            return self._json(200, result)

    return Handler


def serve(
    candidates: Path, votes: Path, port: int = 8765, seed: int | None = None
) -> ThreadingHTTPServer:
    rows = [json.loads(x) for x in _read_jsonl_lines(candidates)]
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
