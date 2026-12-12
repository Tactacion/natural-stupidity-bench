#!/usr/bin/env python3
"""Find held-back (test_private) or restricted content in files headed for git, or in git history.

Fingerprints are built at run time from the local, gitignored private data, so this file never
holds any of it:
  * test_private: pool/private/**, benchmark/private/* (item ids, long text strings, the salt)
  * restricted:   pool/restricted/** (licence-restricted items and the wordle persona file)
A fingerprint is either an item id (matched as a whole token) or a text string of at least
MIN_WORDS words and MIN_CHARS characters (matched as a word sequence, case and punctuation
ignored) taken from a content field (TEXT_KEYS: questions, answers, typed sentences, persona
text). Metadata shared by every item of a source (licence, URL, description, notes) and public
game or drawing data (chess notation, strokes) are not fingerprinted; ids cover those items.
Strings that also appear in public material (benchmark/public, pool/public) are dropped.

Usage:
  private_guard.py staged     pre-commit: check the staged version of every added/changed file
  private_guard.py history    check every object in the repository's object store
                              (reachable or not: commits, trees, blobs, packs and loose)
Exit 1 when anything matches. Matches are reported by file/object and kind, never by text.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_WORDS = 5
MIN_CHARS = 16
SKIP_KEYS = {
    "fen",
    "pgn",
    "moves",
    "history",
    "uci",
    "san",
    "board",
    "boards",
    "strokes",
    "drawing",
    "drawings",
    "guesses",
    "line",
    "moves_uci",
    "moves_san",
}
TEXT_KEYS = {
    "question",
    "question_normalized",
    "answer",
    "answers",
    "cluster",
    "context",
    "context_line",
    "correct_answer",
    "text",
    "next_action",
    "who",
    "sentence",
    "target",
    "typed",
    "prompt",
}
# Fields that often hold generated text (a typist description, a persona line): a string there
# counts only if at most MAX_SHARED items carry it, else it is template output. A wordle persona's
# `setting` (its solving stats) is pure template text and is not fingerprinted; its `who` line
# (exact post counts and span) is.
TEMPLATE_KEYS = {"context_line", "context", "who", "prompt"}
MAX_SHARED = 2
ID_KEYS = {"id", "item_id", "original_id", "episode", "episode_id", "person", "persona_id"}
WORD = re.compile(r"[a-z0-9']+")
TOKEN = re.compile(r"[A-Za-z0-9_\-:.@/]+")
DISTINCT_ID = re.compile(r"[0-9_\-:]")


def words(text: str) -> list[str]:
    return WORD.findall(text.lower())


def records(path: Path):
    if path.suffix == ".jsonl":
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
    elif path.suffix == ".json":
        try:
            yield json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            return


def leaves(obj, key: str | None = None):
    """(key, string) for every string leaf, skipping notation/drawing fields."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in SKIP_KEYS:
                continue
            yield from leaves(v, str(k))
    elif isinstance(obj, list):
        for v in obj:
            yield from leaves(v, key)
    elif isinstance(obj, str):
        yield key, obj


def collect(paths: list[Path]) -> tuple[set[str], set[tuple[str, ...]]]:
    ids: set[str] = set()
    texts: set[tuple[str, ...]] = set()
    shared: dict[tuple[str, ...], int] = defaultdict(int)  # template-prone strings: item count
    for p in paths:
        for rec in records(p):
            for key, s in leaves(rec):
                if key in ID_KEYS and len(s) >= 6 and DISTINCT_ID.search(s):
                    ids.add(s)  # plain words (typos' original_id is the target word) are not ids
                w = words(s)
                if key in TEXT_KEYS and len(w) >= MIN_WORDS and len(s) >= MIN_CHARS:
                    if key in TEMPLATE_KEYS:
                        shared[tuple(w)] += 1
                    else:
                        texts.add(tuple(w))
    texts.update(t for t, n in shared.items() if n <= MAX_SHARED)
    return ids, texts


def files(root: Path, *globs: str) -> list[Path]:
    out: list[Path] = []
    for g in globs:
        out.extend(sorted(root.glob(g)))
    return [p for p in out if p.is_file()]


class Fingerprints:
    def __init__(self, root: Path = ROOT) -> None:
        priv = files(root, "pool/private/**/*.jsonl", "benchmark/private/*.jsonl")
        restr = files(root, "pool/restricted/**/*.jsonl", "pool/restricted/**/*.json")
        pub = files(root, "benchmark/public/*.jsonl", "pool/public/**/*.jsonl")
        self.available = bool(priv)
        pub_ids, pub_texts = collect(pub)
        p_ids, p_texts = collect(priv)
        r_ids, r_texts = collect(restr)
        self.ids = {i: "test_private id" for i in p_ids - pub_ids}
        self.ids.update({i: "restricted id" for i in r_ids - pub_ids - p_ids})
        self.texts = {t: "test_private text" for t in p_texts - pub_texts}
        self.texts.update({t: "restricted text" for t in r_texts - pub_texts - p_texts})
        salt = root / "benchmark/private/salt.txt"
        self.salt = salt.read_text().strip() if salt.exists() else ""
        self.index: dict[tuple[str, ...], list[tuple[str, ...]]] = defaultdict(list)
        for t in self.texts:
            self.index[t[:3]].append(t)

    def matches(self, text: str) -> tuple[set[str], set[tuple[str, ...]], bool]:
        """(private ids, private word sequences, salt present) found in `text`."""
        ids = {t for t in (m.strip(".:/-") for m in TOKEN.findall(text)) if t in self.ids}
        ids |= {t for t in TOKEN.findall(text) if t in self.ids}
        seqs: set[tuple[str, ...]] = set()
        w = words(text)
        for i in range(len(w) - 2):
            for t in self.index.get((w[i], w[i + 1], w[i + 2]), ()):
                if tuple(w[i : i + len(t)]) == t:
                    seqs.add(t)
        salt = bool(self.salt) and len(self.salt) >= 8 and self.salt in text
        return ids, seqs, salt

    def scan(self, data: bytes) -> list[str]:
        """Kinds of private content found in `data` (empty if none)."""
        ids, seqs, salt = self.matches(data.decode("utf-8", errors="replace"))
        hits = {self.ids[i] for i in ids} | {self.texts[t] for t in seqs}
        if salt:
            hits.add("benchmark salt")
        return sorted(hits)

    def redact(self, text: str) -> str:
        """`text` with every private id, word sequence and the salt replaced by a marker.
        JSON Lines content (every line an object) loses whole lines instead, so no partial
        item survives."""
        ids, seqs, salt = self.matches(text)
        if not (ids or seqs or salt):
            return text
        lines = text.splitlines(keepends=True)
        if lines and all(ln.lstrip().startswith("{") for ln in lines if ln.strip()):
            return "".join(ln for ln in lines if not self.scan(ln.encode()))
        for t in sorted(seqs, key=len, reverse=True):
            pat = r"(?<![a-z0-9'])" + r"[^a-z0-9']+".join(map(re.escape, t)) + r"(?![a-z0-9'])"
            marker = (
                "[restricted text removed]"
                if "restricted" in self.texts[t]
                else ("[held-back text removed]")
            )
            text = re.sub(pat, marker, text, flags=re.IGNORECASE)
        for i in sorted(ids, key=len, reverse=True):
            text = re.sub(
                r"(?<![A-Za-z0-9_\-])" + re.escape(i) + r"(?![A-Za-z0-9_])",
                "held-back-id-removed",
                text,
            )
        if salt:
            text = text.replace(self.salt, "[salt removed]")
        return text


def git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=ROOT, input=data, capture_output=True, check=True
    ).stdout


def staged(fp: Fingerprints) -> int:
    names = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split(b"\0")
    bad = 0
    for raw in filter(None, names):
        name = raw.decode()
        try:
            blob = git("show", f":{name}")
        except subprocess.CalledProcessError:
            continue
        if b"\0" in blob[:8000]:  # binary
            continue
        kinds = fp.scan(blob)
        if kinds:
            print(f"Refusing to commit {name}: contains {', '.join(kinds)}")
            bad += 1
    return 1 if bad else 0


def history(fp: Fingerprints) -> int:
    paths: dict[str, str] = {}
    for line in git("rev-list", "--all", "--objects").decode(errors="replace").splitlines():
        sha, _, path = line.partition(" ")
        if path:
            paths.setdefault(sha, path)
    proc = subprocess.Popen(
        ["git", "cat-file", "--batch-all-objects", "--batch", "--unordered"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None
    n = found = 0
    while True:
        header = proc.stdout.readline()
        if not header:
            break
        sha, typ, size = header.decode().split()
        body = proc.stdout.read(int(size))
        proc.stdout.read(1)  # trailing newline
        n += 1
        if typ not in ("blob", "commit", "tag"):
            continue
        kinds = fp.scan(body)
        if kinds:
            found += 1
            where = paths.get(sha, "(unreachable or commit message)")
            print(f"{typ} {sha[:12]} {where}: {', '.join(kinds)}")
    proc.wait()
    print(f"scanned {n} objects; {found} contain private content")
    return 1 if found else 0


def load(root: Path = ROOT) -> Fingerprints:
    """Fingerprints from this checkout's private data, else from the main worktree's: branch
    worktrees share one repository but only the main checkout holds pool/private."""
    fp = Fingerprints(root)
    if fp.available:
        return fp
    try:
        common = Path(
            subprocess.run(
                ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        )
    except (subprocess.CalledProcessError, OSError):
        return fp
    main_root = common.parent
    return Fingerprints(main_root) if main_root.resolve() != root.resolve() else fp


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "staged"
    fp = load()
    if not fp.available:
        print("private_guard: no local private data (pool/private); content check skipped")
        return 0
    if mode == "history":
        print(f"fingerprints: {len(fp.ids)} ids, {len(fp.texts)} text strings")
        return history(fp)
    return staged(fp)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
