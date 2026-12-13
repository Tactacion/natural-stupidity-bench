"""Results written before Crowd-Default (user decision, 2026-12-12), read as current ones.

Until then the one-prompt crowd was the `temperature` strategy (`be_crowd.temperature`, shown as
Crowd-T), sampled with temperature 1.0. A result from then is recognised by having no `sampling`
record. Loading it:

* Claude (`temperature_honoured: false`: the API never received the temperature) and native
  baselines (stubs, whose crowd is drawn from the data; Maia3, whose 1.0 is its engine default):
  those samples were the model's own default sampling, so the column becomes `be_crowd.default`
  (Crowd-Default) and the strategy `default`.
* any other model (local models, OpenAI) really sampled at temperature 1.0 with no truncation,
  not at its own defaults: the column stays `be_crowd.temperature`, a fixed-temperature
  experiment, and is labelled as one.

Either way the result gains the `sampling` record it would have had.
"""

from __future__ import annotations

from typing import Any

from nsb.eval.registry import EXPERIMENT_CROWD

OLD_KEY = "be_crowd.temperature"
NEW_KEY = "be_crowd.default"
NEUTRAL = {"top_p": 1.0, "top_k": 0, "min_p": 0.0, "repetition_penalty": 1.0}


def is_legacy(result: dict[str, Any]) -> bool:
    return "sampling" not in result


def was_default(result: dict[str, Any]) -> bool:
    """Whether a legacy result's crowd was drawn at the model's own default sampling: the
    temperature never reached the model, or a stub (drawn from the data), or Maia3 at its
    engine default 1.0."""
    if result.get("temperature_honoured") is False:
        return True
    if result.get("kind") != "native":
        return False
    return str(result.get("model", "")).startswith("stub") or result.get("temperature", 1.0) == 1.0


def _rename(o: Any) -> Any:
    if isinstance(o, dict):
        return {(NEW_KEY if k == OLD_KEY else k): _rename(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_rename(v) for v in o]
    return o


def _strategy(name: Any) -> Any:
    return "default" if name == EXPERIMENT_CROWD else name


def legacy_sampling(result: dict[str, Any]) -> dict[str, Any]:
    t = result.get("temperature", 1.0)
    if result.get("temperature_honoured") is False:
        return {
            "policy": "default",
            "params_sent": {},
            "source": "provider default; no sampling parameters sent",
            "legacy": True,
        }
    if was_default(result):  # a native baseline
        return {
            "policy": "default",
            "params_sent": {},
            "source": f"native baseline (temperature {t} was the engine default, if any)",
            "legacy": True,
        }
    return {
        "policy": "temperature",
        "params_sent": {"temperature": t, **NEUTRAL},
        "legacy": True,
        "note": "before Crowd-Default: a fixed temperature with no truncation, not the model's "
        "own default settings",
    }


def upgrade_result(result: dict[str, Any]) -> dict[str, Any]:
    """A result as the current harness writes it (a new dict; current results are returned
    as they are)."""
    if not is_legacy(result):
        return result
    if not was_default(result):  # a real fixed-temperature run: an experiment, keys as they are
        return {**result, "sampling": legacy_sampling(result)}
    out = _rename(result)
    out["keys"] = [NEW_KEY if k == OLD_KEY else k for k in out.get("keys") or []]
    for d in (out, out.get("settings") or {}):
        for f in ("crowd_strategy", "primary_crowd"):
            if f in d:
                d[f] = _strategy(d[f])
        if isinstance(d.get("crowd_strategies"), list):
            d["crowd_strategies"] = [_strategy(s) for s in d["crowd_strategies"]]
    out["sampling"] = legacy_sampling(result)
    return out


__all__ = ["NEW_KEY", "OLD_KEY", "is_legacy", "legacy_sampling", "upgrade_result", "was_default"]
