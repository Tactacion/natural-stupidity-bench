"""Cost guard: estimate token spend before any paid run.

Measured where it can be, guessed (pessimistically, where it can be) where it can't:

* measured      = when the cache records earlier paid requests of the same model and settings
  (cache id), each request is costed at the mean input and output tokens per request observed for
  that task and score column, else for that task (`ObservedUsage`; output includes thinking
  tokens, which the API bills as output). A one-item probe run (--limit 1) is the cheap way to a
  realistic estimate for the full run.
* input tokens  = otherwise ceil(chars / 3) per request, every sample costed as its own request
  even where the API bills the prompt once for n choices. (Chat formatting and system overhead
  mean this can still under-count: the Claude pilots used ~30% more.)
* output tokens = otherwise the prompt's token cap plus the model's assumed thinking tokens per
  request (`thinking_tokens` in configs/models/prices.yaml), which over-counted 10-40x on the
  Claude pilots, whose answers are mostly short.
* worst case    = every request uses its full max_tokens budget (observations don't change it).

Only requests that are not already in the sample cache are costed. The estimate decides whether
--max-usd refuses up front; the in-flight cap on recorded spend is what actually stops a run.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nsb.models.base import Kind, Prompt

CHARS_PER_TOKEN = 3.0


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def prompt_input_tokens(prompt: Prompt, kind: Kind) -> int:
    if kind == "completion":
        return estimate_tokens(prompt.text)
    # ~4 tokens of chat formatting overhead per message
    return sum(estimate_tokens(c) + 4 for _, c in prompt.messages)


def prompt_output_cap(prompt: Prompt, kind: Kind) -> int:
    return prompt.max_tokens if kind == "completion" else prompt.chat_max_tokens


@dataclass
class Tally:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, requests: int, input_tokens: int, output_tokens: int) -> None:
        self.requests += requests
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens

    @property
    def in_per_request(self) -> float:
        return self.input_tokens / self.requests

    @property
    def out_per_request(self) -> float:
        return self.output_tokens / self.requests

    def observation(self, level: str) -> Observation:
        return Observation(self.in_per_request, self.out_per_request, self.requests, level)


@dataclass(frozen=True)
class Observation:
    in_per_request: float
    out_per_request: float
    requests: int  # how many measured requests the mean rests on
    level: str  # "column" (this task and score column) or "task" (this task, any column)


@dataclass
class ObservedUsage:
    """Output tokens per request measured on earlier paid runs of one cache id."""

    by_column: dict[tuple[str, str], Tally] = field(default_factory=dict)
    by_task: dict[str, Tally] = field(default_factory=dict)

    @classmethod
    def from_rows(cls, rows: Iterable[Sequence[Any]]) -> ObservedUsage:
        """Rows as SampleCache.usage_rows gives them: (task, mode | None, requests, in, out).
        A cache mode such as 'be_crowd.personas:p01@v1' counts toward its column."""
        by_column: dict[tuple[str, str], Tally] = defaultdict(Tally)
        by_task: dict[str, Tally] = defaultdict(Tally)
        for task, mode, requests, inp, out in rows:
            if requests <= 0:
                continue
            if mode is not None:
                by_column[(task, mode.split(":")[0])].add(requests, inp, out)
            by_task[task].add(requests, inp, out)
        return cls(dict(by_column), dict(by_task))

    @classmethod
    def from_cache(cls, cache: Any, model: str) -> ObservedUsage:
        rows = cache.usage_rows(model) if hasattr(cache, "usage_rows") else []
        return cls.from_rows(rows)

    def __bool__(self) -> bool:
        return bool(self.by_task)

    def lookup(self, task: str, column: str) -> Observation | None:
        t = self.by_column.get((task, column))
        if t is not None:
            return t.observation("column")
        t = self.by_task.get(task)
        if t is not None:
            return t.observation("task")
        return None


@dataclass
class CostEstimate:
    model: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    worst_output_tokens: int = 0
    cached_requests: int = 0
    observed_requests: int = 0  # requests whose output is costed from observations
    # (task, column) -> the observation used for it, for the printout
    observed: dict[tuple[str, str], Observation] = field(default_factory=dict)
    price: Mapping[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    def add(
        self,
        prompt: Prompt,
        kind: Kind,
        n: int,
        *,
        max_tokens_override: int | None = None,
        thinking: int = 0,
        observed: Observation | None = None,
        where: tuple[str, str] | None = None,
    ) -> None:
        cap = prompt_output_cap(prompt, kind)
        self.requests += n
        if observed is None:
            self.input_tokens += n * prompt_input_tokens(prompt, kind)
            self.output_tokens += n * (cap + thinking)
        else:
            self.input_tokens += math.ceil(n * observed.in_per_request)
            self.output_tokens += math.ceil(n * observed.out_per_request)
            self.observed_requests += n
            if where is not None:
                self.observed[where] = observed
        self.worst_output_tokens += n * max(max_tokens_override or 0, cap + thinking)

    def observed_lines(self) -> list[str]:
        """One line per task: the measured tokens per request the estimate used, per score
        column where the column has its own observations, else the task's mean."""
        cols: dict[str, list[str]] = defaultdict(list)
        task_mean: dict[str, Observation] = {}
        for (task, column), o in sorted(self.observed.items()):
            if o.level == "column":
                cols[task].append(f"{column} {_per_request(o)}")
            else:
                task_mean[task] = o
        lines = []
        for task in sorted(set(cols) | set(task_mean)):
            parts = list(cols[task])
            if task in task_mean:
                label = "other columns: task mean" if parts else "task mean"
                parts.append(f"{label} {_per_request(task_mean[task])}")
            lines.append(f"{task}: {'; '.join(parts)}")
        return lines

    def usd(self, output_tokens: int | None = None) -> float | None:
        if not self.price:
            return None
        out = self.output_tokens if output_tokens is None else output_tokens
        return (
            self.input_tokens * float(self.price["input"]) + out * float(self.price["output"])
        ) / 1e6

    @property
    def worst_usd(self) -> float | None:
        return self.usd(self.worst_output_tokens)


def _per_request(o: Observation) -> str:
    return f"{o.in_per_request:,.0f} in / {o.out_per_request:,.0f} out (n={o.requests:,d})"


def actual_usd(usage: Mapping[str, int], price: Mapping[str, Any] | None) -> float | None:
    """Spend so far from an adapter's recorded usage."""
    if not price:
        return None
    return (
        usage.get("input_tokens", 0) * float(price["input"])
        + usage.get("output_tokens", 0) * float(price["output"])
    ) / 1e6


def find_price(prices: Mapping[str, Mapping[str, Any]], spec: str) -> Mapping[str, Any] | None:
    """Exact spec match, else the longest matching prefix ending in '*' (e.g. 'openrouter:*')."""
    if spec in prices:
        return prices[spec]
    best = None
    for k, v in prices.items():
        if k.endswith("*") and spec.startswith(k[:-1]) and (best is None or len(k) > len(best[0])):
            best = (k, v)
    return best[1] if best else None


def fmt_usd(x: float | None) -> str:
    return "unknown" if x is None else f"${x:,.2f}"


def format_estimates(estimates: list[CostEstimate]) -> str:
    lines = [
        "Paid-run cost estimate (uncached requests only):",
        f"  {'model':40s} {'requests':>9s} {'in tok':>11s} {'out tok':>11s} "
        f"{'estimate':>10s} {'worst case':>11s}",
    ]
    for e in estimates:
        lines.append(
            f"  {e.model[:40]:40s} {e.requests:>9,d} {e.input_tokens:>11,d} "
            f"{e.output_tokens:>11,d} {fmt_usd(e.usd()):>10s} {fmt_usd(e.worst_usd):>11s}"
        )
        if e.cached_requests:
            lines.append(f"    ({e.cached_requests:,d} requests already cached: free)")
        if e.observed_requests:
            lines.append(
                f"    tokens for {e.observed_requests:,d} of {e.requests:,d} requests: means per "
                "request measured on earlier runs of this model and settings (cache):"
            )
            lines.extend(f"      {line}" for line in e.observed_lines())
        lines.extend(f"    note: {n}" for n in e.notes)
    total = [e.usd() for e in estimates]
    if all(t is not None for t in total):
        lines.append(f"  total estimate: {fmt_usd(sum(total))}")  # type: ignore[arg-type]
    return "\n".join(lines)


USAGE_FIELDS = ("requests", "input_tokens", "output_tokens")


def usage_delta(after: Mapping[str, int], before: Mapping[str, int]) -> dict[str, int]:
    """Usage between two snapshots of an adapter's running totals."""
    return {k: int(after.get(k, 0)) - int(before.get(k, 0)) for k in USAGE_FIELDS}


def task_usage_from_results(files: Iterable[Path]) -> list[dict[str, Any]]:
    """Per-task usage of earlier paid runs, from their result files.

    Results written before the cache recorded usage carry only the adapter's running total
    (`usage`), which one `nsb run` process accumulates across its tasks. Each task's share is the
    difference from the previous result of the same cache id in the same output root, in order
    of `created`; a total that falls, or rises by fewer requests than the task's cache misses,
    starts a new process. Usage of a task that failed (and wrote no result) lands on the next
    one. Newer results (with `task_usage`) are skipped: their runs recorded usage per sample in
    the cache they used.
    """
    seen: set[tuple[Any, ...]] = set()
    runs: dict[tuple[str, str], list[tuple[str, str, Path, dict[str, Any]]]] = defaultdict(list)
    for f in files:
        try:
            r = json.loads(Path(f).read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(r, dict) or not r.get("usage") or not r.get("cache_id"):
            continue
        if "task_usage" in r:
            continue
        ident = (r["cache_id"], r.get("task"), r.get("created"), r.get("settings_hash"))
        if ident in seen:  # the same result under <run dir>/ and results/
            continue
        seen.add(ident)
        root = str(Path(f).resolve().parent.parent)
        runs[(root, r["cache_id"])].append((r.get("created") or "", Path(f).parent.name, f, r))
    out: list[dict[str, Any]] = []
    for (_root, model), rs in runs.items():
        prev: Mapping[str, int] = {}
        for _created, run_dir, _f, r in sorted(rs, key=lambda x: (x[0], x[1])):
            total = r["usage"]
            delta = usage_delta(total, prev)
            misses = int((r.get("cache") or {}).get("misses", 0))
            if min(delta.values()) < 0 or delta["requests"] < misses:
                delta = {k: int(total.get(k, 0)) for k in USAGE_FIELDS}  # a new process
            prev = total
            if delta["requests"] > 0:
                out.append({"model": model, "task": r["task"], "source": run_dir, **delta})
    return out
