"""On-disk sample cache: reruns are free.

Raw model text is cached (before parsing), so a parser or scorer fix never needs new samples.
Key: (model, task, item_id, mode, k, temperature, prompt_hash). The prompt hash covers exactly what
the adapter is sent, so editing a template or the exemplars re-samples instead of silently
reusing stale outputs; everything else that matters is in the key explicitly.

One SQLite file (WAL mode) so several runs can share it. Default: runs/cache/samples.sqlite,
override with NSB_CACHE or --cache.

Paid samples also record what they cost (requests, input and output tokens; table `usage`), so
the cost guard can estimate a later run of the same model and settings from measured output
lengths instead of guessing (nsb.eval.cost.ObservedUsage). Results written before this was
recorded can be backfilled per task with `nsb backfill-usage` (table `task_usage`).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import threading
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any

from nsb import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    model TEXT NOT NULL,
    task TEXT NOT NULL,
    item_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    k INTEGER NOT NULL,
    temperature REAL NOT NULL,
    prompt_hash TEXT NOT NULL,
    samples TEXT NOT NULL,
    created TEXT NOT NULL,
    PRIMARY KEY (model, task, item_id, mode, k, temperature, prompt_hash)
)
"""
KV_SCHEMA = "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    model TEXT NOT NULL,
    task TEXT NOT NULL,
    item_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    k INTEGER NOT NULL,
    temperature REAL NOT NULL,
    prompt_hash TEXT NOT NULL,
    requests INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    PRIMARY KEY (model, task, item_id, mode, k, temperature, prompt_hash)
)
"""
TASK_USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_usage (
    model TEXT NOT NULL,
    task TEXT NOT NULL,
    source TEXT NOT NULL,
    requests INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    PRIMARY KEY (model, task, source)
)
"""

# (task, mode or None for a whole-task row, requests, input_tokens, output_tokens)
UsageRow = tuple[str, str | None, int, int, int]


def default_path() -> Path:
    return Path(os.environ.get("NSB_CACHE") or paths.RUNS / "cache" / "samples.sqlite")


@dataclass(frozen=True)
class SampleKey:
    model: str
    task: str
    item_id: str
    mode: str
    k: int
    temperature: float
    prompt_hash: str


class SampleCache:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(SCHEMA)
        self._db.execute(KV_SCHEMA)
        self._db.execute(USAGE_SCHEMA)
        self._db.execute(TASK_USAGE_SCHEMA)
        self._db.commit()
        self.hits = 0
        self.misses = 0

    def get(self, key: SampleKey) -> list[str] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT samples FROM samples WHERE model=? AND task=? AND item_id=? AND mode=? "
                "AND k=? AND temperature=? AND prompt_hash=?",
                astuple(key),
            ).fetchone()
        if row is None:
            self.misses += 1
            return None
        self.hits += 1
        return json.loads(row[0])

    def put(self, key: SampleKey, samples: list[str]) -> None:
        if len(samples) != key.k:
            raise ValueError(f"expected {key.k} samples, got {len(samples)}")
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    *astuple(key),
                    json.dumps(samples, ensure_ascii=False),
                    dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                ),
            )
            self._db.commit()

    def contains(self, key: SampleKey) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM samples WHERE model=? AND task=? AND item_id=? AND mode=? "
                "AND k=? AND temperature=? AND prompt_hash=?",
                astuple(key),
            ).fetchone()
        return row is not None

    def get_json(self, key: str) -> Any | None:
        """Derived values that are costly to recompute (normalization bounds, log-likelihoods)."""
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def put_json(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))
            self._db.commit()

    def put_usage(
        self, key: SampleKey, requests: int, input_tokens: int, output_tokens: int
    ) -> None:
        """What drawing the samples under `key` cost (paid models)."""
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO usage VALUES (?,?,?,?,?,?,?,?,?,?)",
                (*astuple(key), int(requests), int(input_tokens), int(output_tokens)),
            )
            self._db.commit()

    def put_task_usage(
        self,
        model: str,
        task: str,
        source: str,
        requests: int,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        """A whole task's usage from one earlier run (`nsb backfill-usage`); `source` names
        the run, so backfilling it again replaces the row."""
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO task_usage VALUES (?,?,?,?,?,?)",
                (model, task, source, int(requests), int(input_tokens), int(output_tokens)),
            )
            self._db.commit()

    def usage_rows(self, model: str) -> list[UsageRow]:
        """Every recorded cost for `model` (a cache id): per sample key, then per task."""
        with self._lock:
            keyed = self._db.execute(
                "SELECT task, mode, requests, input_tokens, output_tokens FROM usage WHERE model=?",
                (model,),
            ).fetchall()
            tasks = self._db.execute(
                "SELECT task, NULL, requests, input_tokens, output_tokens FROM task_usage "
                "WHERE model=?",
                (model,),
            ).fetchall()
        return [tuple(r) for r in keyed + tasks]  # type: ignore[misc]

    def close(self) -> None:
        self._db.close()


class NullCache:
    """--no-cache: samples are never cached; derived values live in memory for this run only."""

    path = None

    def __init__(self) -> None:
        self.hits = 0
        self.misses = 0
        self._kv: dict[str, Any] = {}

    def get_json(self, key: str) -> Any | None:
        return self._kv.get(key)

    def put_json(self, key: str, value: Any) -> None:
        self._kv[key] = value

    def get(self, key: SampleKey) -> list[str] | None:
        self.misses += 1
        return None

    def put(self, key: SampleKey, samples: list[str]) -> None:
        pass

    def contains(self, key: SampleKey) -> bool:
        return False

    def put_usage(self, key: SampleKey, *counts: int) -> None:
        pass

    def usage_rows(self, model: str) -> list[UsageRow]:
        return []

    def close(self) -> None:
        pass
