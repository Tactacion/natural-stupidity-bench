"""Model lists: configs/models/*.yaml -> ModelEntry.

    models:
      - spec: hf-base:Qwen/Qwen2.5-7B          # required
        label: Qwen2.5 7B (base)               # optional; shown on the leaderboard
        family: qwen2.5-7b                     # optional; pairs base with instruct on the chart
        variant: base                          # optional; base | instruct | api | reference
        options: {dtype: bfloat16}             # optional; passed to the adapter
        notes: free text

A file whose `status` is `placeholder` holds no runnable models yet (e.g. sim2real_31.yaml).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nsb import paths
from nsb.models import PROVIDERS, parse_spec, provider_info

CONFIG_DIR = paths.ROOT / "configs" / "models"
PRICES_FILE = CONFIG_DIR / "prices.yaml"
ENTRY_KEYS = frozenset({"spec", "label", "family", "variant", "options", "notes"})
# extra keys of validation lists (sim2real_31.yaml): which paper model an entry stands for
MAPPING_KEYS = frozenset({"paper_name", "match", "match_note", "usi_overall", "usi_v2"})


@dataclass(frozen=True)
class ModelEntry:
    spec: str
    label: str
    family: str
    variant: str
    options: dict[str, Any] = field(default_factory=dict)
    notes: str = ""

    @property
    def reference(self) -> bool:
        return self.variant == "reference"


def _yaml():
    try:
        import yaml
    except ModuleNotFoundError as e:  # pragma: no cover - pyyaml ships with the dev group
        raise RuntimeError("reading configs/models/*.yaml needs pyyaml: `uv sync`") from e
    return yaml


def infer_family(spec: str) -> str:
    """Base and instruct checkpoints of one model share a family:
    hf-base:Qwen/Qwen2.5-7B and hf-instruct:Qwen/Qwen2.5-7B-Instruct -> qwen2.5-7b."""
    provider, name = parse_spec(spec)
    if not name:
        return provider
    base = name.rsplit("/", 1)[-1].lower()
    base = re.sub(r"(?:^|[-_.])(instruct|chat|it)(?=$|[-_.])", "", base)
    return base or name.lower()


CLAUDE_ONLY = (
    "CLAUDE-ONLY PILOT: every model here is Claude; results do not generalize to other families"
)


def vendor(spec: str) -> str | None:
    """The model maker's family of a language-model spec ('claude', 'qwen', 'gpt', ...), or None
    for reference baselines and engines (stub, maia3), which are no model family."""
    provider, _, name = spec.partition(":")  # any string: results can name unknown providers
    info = PROVIDERS.get(provider)
    if info is not None and info.kind == "native":
        return None
    low = (name or provider).lower()
    if provider == "anthropic" or re.search(r"(^|/)claude", low):
        return "claude"
    head = low.rsplit("/", 1)[-1]
    m = re.match(r"[a-z]+", head)
    return m.group(0) if m else provider


def scope(specs: Iterable[str]) -> str | None:
    """CLAUDE_ONLY when every language model among `specs` is Claude (reference baselines
    don't count), else None. Derived from the specs each time, never set per run."""
    families = {vendor(s) for s in specs} - {None}
    return CLAUDE_ONLY if families == {"claude"} else None


def make_entry(spec: str, **over: Any) -> ModelEntry:
    info = provider_info(spec)
    provider, name = parse_spec(spec)
    variant = over.get("variant") or info.variant
    label = over.get("label") or (f"{provider}:{name}" if name else provider)
    return ModelEntry(
        spec=spec,
        label=label,
        family=over.get("family") or infer_family(spec),
        variant=variant,
        options=dict(over.get("options") or {}),
        notes=over.get("notes") or "",
    )


def load_model_file(path: str | Path) -> tuple[list[ModelEntry], dict[str, Any]]:
    """Returns (entries, file metadata). Raises ValueError on malformed files."""
    p = Path(path)
    if not p.exists() and (CONFIG_DIR / p).exists():
        p = CONFIG_DIR / p
    data = _yaml().safe_load(p.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{p}: expected a mapping with a `models:` list")
    meta = {k: v for k, v in data.items() if k != "models"}
    raw = data.get("models") or []
    if not isinstance(raw, list):
        raise ValueError(f"{p}: `models` must be a list")
    entries: list[ModelEntry] = []
    skipped: list[str] = []
    for i, m in enumerate(raw):
        if isinstance(m, str):
            m = {"spec": m}
        if not isinstance(m, dict):
            raise ValueError(f"{p}: models[{i}] must be a mapping")
        unknown = set(m) - ENTRY_KEYS - MAPPING_KEYS
        if unknown:
            raise ValueError(f"{p}: models[{i}] has unknown keys {sorted(unknown)}")
        if not m.get("spec"):
            if "paper_name" not in m:
                raise ValueError(f"{p}: models[{i}] needs a `spec`")
            skipped.append(str(m["paper_name"]))  # a validation entry with no runnable model
            continue
        entries.append(
            make_entry(m["spec"], **{k: v for k, v in m.items() if k in ENTRY_KEYS - {"spec"}})
        )
    if skipped:
        meta["skipped"] = skipped
    return entries, meta


def load_prices(path: str | Path = PRICES_FILE) -> dict[str, dict[str, float]]:
    """spec -> {input, output (USD per 1M tokens), thinking_tokens (assumed per request)}."""
    p = Path(path)
    if not p.exists():
        return {}
    data = _yaml().safe_load(p.read_text()) or {}
    return {str(k): dict(v) for k, v in (data.get("prices") or {}).items()}
