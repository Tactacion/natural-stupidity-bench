"""Rewrite every stored item file at the current schema version: `python -m nsb.migrate [task]`."""

from __future__ import annotations

import sys

from nsb.io import migrate_stored

if __name__ == "__main__":
    for path, n in migrate_stored(sys.argv[1] if len(sys.argv) > 1 else None).items():
        print(f"{path}: {n} items")
