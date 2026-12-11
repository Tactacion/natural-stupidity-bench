"""Cost guard: estimate token spend before any paid run.

The estimate is deliberately pessimistic where it has to guess:

* input tokens  = ceil(chars / 3) per request (real tokenizers average ~4 chars per token for
  English, so this over-counts), and every sample is costed as its own request even where the
  API bills the prompt once for n choices.
* output tokens = the expected answer length, i.e. the prompt's token cap, plus the model's
  assumed thinking tokens per request (`thinking_tokens` in configs/models/prices.yaml; for
  models that always think, this is the biggest unknown).
* worst case    = every request uses its full max_tokens budget.

Only requests that are not already in the sample cache are costed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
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
class CostEstimate:
    model: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    worst_output_tokens: int = 0
    cached_requests: int = 0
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
    ) -> None:
        cap = prompt_output_cap(prompt, kind)
        self.requests += n
        self.input_tokens += n * prompt_input_tokens(prompt, kind)
        self.output_tokens += n * (cap + thinking)
        self.worst_output_tokens += n * max(max_tokens_override or 0, cap + thinking)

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
        lines.extend(f"    note: {n}" for n in e.notes)
    total = [e.usd() for e in estimates]
    if all(t is not None for t in total):
        lines.append(f"  total estimate: {fmt_usd(sum(total))}")  # type: ignore[arg-type]
    return "\n".join(lines)
