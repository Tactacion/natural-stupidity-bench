"""Download helpers shared by all sources.

Every download lands in its own directory under data/raw/<source>/ and is recorded in that
directory's MANIFEST.json (url, bytes, sha256, retrieval date, byte range if partial).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
from pathlib import Path

import httpx

USER_AGENT = "natural-stupidity-bench/0.1 (research dataset builder)"
MAX_BYTES_WITHOUT_ASKING = 5 * 1024**3  # ground rule: ask before any single download > ~5 GB


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest(dest: Path) -> Path:
    return dest.parent / "MANIFEST.json"


def record(dest: Path, url: str, **extra) -> None:
    mf = _manifest(dest)
    data = json.loads(mf.read_text()) if mf.exists() else {}
    data[dest.name] = {
        "url": url,
        "bytes": dest.stat().st_size,
        "sha256": sha256_file(dest),
        "retrieved": dt.date.today().isoformat(),
        **extra,
    }
    mf.write_text(json.dumps(data, indent=2, sort_keys=True))


def download(
    url: str,
    dest: Path,
    *,
    max_bytes: int | None = None,
    timeout: float = 60.0,
    retries: int = 3,
) -> Path:
    """Download `url` to `dest` (skips if already present). With `max_bytes`, fetch only the
    first `max_bytes` bytes using an HTTP Range request (used for the Lichess dumps)."""
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    limit = max_bytes or MAX_BYTES_WITHOUT_ASKING
    if max_bytes:
        headers["Range"] = f"bytes=0-{max_bytes - 1}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(retries):
        try:
            with httpx.stream(
                "GET", url, headers=headers, timeout=timeout, follow_redirects=True
            ) as r:
                r.raise_for_status()
                size = int(r.headers.get("content-length", 0))
                if size > limit:
                    raise RuntimeError(
                        f"{url} is {size / 1e9:.1f} GB; ground rules say ask before downloading"
                    )
                got = 0
                with tmp.open("wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                        got += len(chunk)
                        if got > limit:
                            raise RuntimeError(f"{url} exceeded {limit} bytes; aborting")
            tmp.rename(dest)
            record(dest, url, **({"byte_range": headers["Range"]} if max_bytes else {}))
            return dest
        except (httpx.HTTPError, OSError):
            if attempt == retries - 1:
                raise
            time.sleep(5 * (attempt + 1))
    return dest
