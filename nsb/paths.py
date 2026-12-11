"""Repository paths. Everything is relative to the repo root so the code works from any cwd."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
INTERIM = DATA / "interim"
PROCESSED = DATA / "processed"
REVIEW = DATA / "review"
TRACKS = ROOT / "tracks"
RUNS = ROOT / "runs"
MODELS_CACHE = ROOT / "models_cache"

# Partitions of processed/. Only PUBLIC is committed to git.
PUBLIC = PROCESSED / "public"
RESTRICTED = PROCESSED / "restricted"  # redistributable == False
PRIVATE = PROCESSED / "private"  # split == test_private (never public)


def raw_dir(source: str) -> Path:
    """Each source downloads into its own fresh directory under data/raw/."""
    p = RAW / source
    p.mkdir(parents=True, exist_ok=True)
    return p


def interim_dir(name: str) -> Path:
    p = INTERIM / name
    p.mkdir(parents=True, exist_ok=True)
    return p
