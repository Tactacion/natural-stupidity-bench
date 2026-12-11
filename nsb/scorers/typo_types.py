"""Rule-based typo classification (deterministic; no LLM).

Types:
  keyboard_adjacent  one letter replaced by a neighbouring QWERTY key        (teh -> tge)
  transposition      two adjacent letters swapped                            (form -> from)
  omission           one letter left out                                     (leter, becuse)
  doubling           a letter typed twice                                    (untill)
  insertion          one extra letter that isn't a doubled neighbour         (whiche)
  substitution       one letter replaced, not adjacent, not sound-alike      (bwcause)
  phonetic           spelled by sound: same phonetic key (Metaphone)         (definately, nesesary)
  word_confusion     a different real word                                   (their -> there)
  multi              anything else with two or more edits

Precedence: adjacent swaps are transpositions; then a sound-alike real word is word_confusion;
then single mechanical edits, then phonetic, then other real words, then multi.
"""

from __future__ import annotations

import difflib
import re
from functools import lru_cache

import jellyfish
from wordfreq import zipf_frequency

TYPES = (
    "keyboard_adjacent",
    "transposition",
    "omission",
    "doubling",
    "insertion",
    "substitution",
    "phonetic",
    "word_confusion",
    "multi",
)
REAL_WORD_ZIPF = 3.0  # wordfreq also contains frequent misspellings ("teh") at low frequency

_ROWS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]
_POS = {c: (r, i + 0.5 * r) for r, row in enumerate(_ROWS) for i, c in enumerate(row)}


def keyboard_adjacent(a: str, b: str) -> bool:
    if a not in _POS or b not in _POS or a == b:
        return False
    (ra, xa), (rb, xb) = _POS[a], _POS[b]
    return abs(ra - rb) <= 1 and abs(xa - xb) <= 1.0


@lru_cache(maxsize=200_000)
def is_real_word(w: str) -> bool:
    return zipf_frequency(w, "en") >= REAL_WORD_ZIPF


def _phonetic_equal(a: str, b: str) -> bool:
    try:
        return jellyfish.metaphone(a) == jellyfish.metaphone(b)
    except ValueError:
        return False


def classify_word(intended: str, typed: str) -> str | None:
    w, t = intended.lower(), typed.lower()
    if w == t:
        return None
    real = t.isalpha() and is_real_word(t)
    lw, lt = len(w), len(t)
    diff = [i for i in range(lw) if w[i] != t[i]] if lw == lt else []
    if len(diff) == 2 and diff[1] == diff[0] + 1:
        i = diff[0]
        if w[i] == t[i + 1] and w[i + 1] == t[i]:
            return "transposition"  # a swap is mechanical even if it makes a word (from/form)
    if real and _phonetic_equal(w, t):
        return "word_confusion"
    if lw == lt:
        if len(diff) == 1:
            i = diff[0]
            if keyboard_adjacent(w[i], t[i]):
                return "keyboard_adjacent"
            if _phonetic_equal(w, t):
                return "phonetic"
            return "word_confusion" if real else "substitution"
    elif lt == lw - 1:
        for i in range(lw):
            if w[:i] + w[i + 1 :] == t:
                return "omission"
    elif lt == lw + 1:
        for i in range(lt):
            if t[:i] + t[i + 1 :] == w:
                extra = t[i]
                neighbours = {t[i - 1] if i > 0 else "", t[i + 1] if i + 1 < lt else ""}
                return "doubling" if extra in neighbours else "insertion"
    if _phonetic_equal(w, t):
        return "phonetic"
    if real:
        return "word_confusion"
    return "multi"


_TOKEN = re.compile(r"\w+|[^\w\s]+|\s+")


def diff_tokens(clean: str, typed: str) -> list[tuple[str, str]]:
    """Word-level differences between the clean text and the typed text."""
    a, b = _TOKEN.findall(clean), _TOKEN.findall(typed)
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        out.append(("".join(a[i1:i2]).strip(), "".join(b[j1:j2]).strip()))
    return out


def classify_text(clean: str, typed: str) -> str | None:
    """Typo type for a text that should differ from `clean` by one natural mistake.
    None = no change; 'multi' = more than one changed region."""
    if typed.strip() == clean.strip():
        return None
    diffs = [(x, y) for x, y in diff_tokens(clean, typed) if x or y]
    if len(diffs) != 1:
        return "multi"
    x, y = diffs[0]
    if not x or not y:
        return "omission" if not y else "insertion"
    if " " in x or " " in y:
        # a space typo: "of the" -> "ofthe" (omission) / "another" -> "an other" (insertion)
        if x.replace(" ", "") == y.replace(" ", ""):
            return "omission" if len(y) < len(x) else "insertion"
        return "multi"
    return classify_word(x, y)
