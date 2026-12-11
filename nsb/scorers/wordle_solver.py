"""Wordle rules + a max-entropy solver (the "too smart" bar).

Patterns are base-3 integers: digit i (from the left, most significant first) is
0 = absent, 1 = present elsewhere, 2 = correct, computed with the standard duplicate-letter rule.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import numpy as np

EMOJI = {0: "⬛", 1: "🟨", 2: "🟩"}
EMOJI_IN = {"⬛": 0, "⬜": 0, "🟨": 1, "🟦": 1, "🟩": 2, "🟧": 2}  # incl. high-contrast mode


def feedback(guess: str, answer: str) -> tuple[int, ...]:
    res = [0] * 5
    rem: Counter = Counter()
    for i in range(5):
        if guess[i] == answer[i]:
            res[i] = 2
        else:
            rem[answer[i]] += 1
    for i in range(5):
        if res[i] == 0 and rem[guess[i]] > 0:
            res[i] = 1
            rem[guess[i]] -= 1
    return tuple(res)


def to_int(fb: Sequence[int]) -> int:
    v = 0
    for d in fb:
        v = v * 3 + d
    return v


def to_emoji(fb: Sequence[int]) -> str:
    return "".join(EMOJI[d] for d in fb)


def _encode(words: Sequence[str]) -> np.ndarray:
    return np.array([[ord(c) - 65 for c in w] for w in words], dtype=np.int8)


def pattern_matrix(guesses: Sequence[str], answers: Sequence[str], chunk: int = 1500) -> np.ndarray:
    """P[g, a] = base-3 pattern of guess g against answer a (uint8)."""
    G, A = _encode(guesses), _encode(answers)
    out = np.zeros((len(G), len(A)), dtype=np.uint8)
    for s in range(0, len(G), chunk):
        g = G[s : s + chunk]
        green = g[:, None, :] == A[None, :, :]  # (g, a, 5)
        yellow = np.zeros_like(green)
        for i in range(5):
            li = g[:, i][:, None]  # (g, 1)
            avail = ((A[None, :, :] == li[:, :, None]) & ~green).sum(-1)  # same letter, not green
            used = np.zeros(avail.shape, dtype=np.int16)
            for k in range(i):
                same = (g[:, k] == g[:, i])[:, None]
                used += (same & yellow[:, :, k]).astype(np.int16)
            yellow[:, :, i] = ~green[:, :, i] & (avail > used)
        digits = green.astype(np.uint8) * 2 + yellow.astype(np.uint8)
        out[s : s + chunk] = (
            digits[..., 0] * 81 + digits[..., 1] * 27 + digits[..., 2] * 9 + digits[..., 3] * 3
        ) + digits[..., 4]
    return out


class Solver:
    def __init__(self, guesses: Sequence[str], answers: Sequence[str]) -> None:
        self.guesses = list(guesses)
        self.answers = list(answers)
        self.gidx = {w: i for i, w in enumerate(self.guesses)}
        self.P = pattern_matrix(self.guesses, self.answers)
        self.is_answer = np.zeros(len(self.guesses), dtype=bool)
        aset = set(self.answers)
        for i, w in enumerate(self.guesses):
            self.is_answer[i] = w in aset

    def candidates(self, board: Sequence[tuple[str, tuple[int, ...]]]) -> np.ndarray:
        mask = np.ones(len(self.answers), dtype=bool)
        for guess, fb in board:
            mask &= self.P[self.gidx[guess]] == to_int(fb)
        return np.flatnonzero(mask)

    def best_guess(self, board: Sequence[tuple[str, tuple[int, ...]]], hard: bool = False) -> str:
        cand = self.candidates(board)
        if len(cand) == 0:
            raise ValueError("no candidate answers consistent with board")
        if len(cand) <= 2:
            return self.answers[cand[0]]
        rows = np.arange(len(self.guesses))
        if hard:  # simplification: restrict to words that could still be the answer
            cset = {self.answers[c] for c in cand}
            rows = np.array([self.gidx[w] for w in cset if w in self.gidx])
        sub = self.P[np.ix_(rows, cand)].astype(np.int64)
        off = sub + 243 * np.arange(len(rows))[:, None]
        counts = np.bincount(off.ravel(), minlength=243 * len(rows)).reshape(len(rows), 243)
        p = counts / len(cand)
        with np.errstate(divide="ignore", invalid="ignore"):
            ent = -(np.where(p > 0, p * np.log2(p), 0.0)).sum(1)
        # tie-break: prefer words that could be the answer, then alphabetical
        cset_idx = set(cand.tolist())
        bonus = np.array(
            [1e-9 if self.answers_index(self.guesses[r]) in cset_idx else 0 for r in rows]
        )
        best = rows[int(np.argmax(ent + bonus))]
        return self.guesses[best]

    def answers_index(self, w: str) -> int:
        if not hasattr(self, "_aidx"):
            self._aidx = {a: i for i, a in enumerate(self.answers)}
        return self._aidx.get(w, -1)
