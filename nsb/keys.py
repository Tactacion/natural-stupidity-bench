"""API keys for paid model calls: read from a key file at call time, never from the shell
environment (user rule, 2026-12-11).

Key file: the path in $NSB_KEYS_FILE (a path, not a secret), else ~/.config/nsb/keys.toml.
TOML, one line per key:

    OPENROUTER_API_KEY = "sk-or-..."
    ANTHROPIC_API_KEY = "sk-ant-..."
    OPENAI_API_KEY = "sk-..."

Rules:
- The file must be readable by you only (`chmod 600`).
- `api_key()` reads it fresh on every call and returns the one key asked for. The key is never
  put into os.environ, cached or logged, so no child process (such as the sandboxed code
  checker) can inherit it.
- Error messages name the file and the key, never the value.
- There is deliberately no fallback to environment variables. A key exported in the shell can
  be read by any process you run, sandboxed or not, through the OS process table. Keep keys out
  of your shell profile and put them here instead.
"""

from __future__ import annotations

import os
import stat
import tomllib
from pathlib import Path

DEFAULT_KEYS_FILE = Path("~/.config/nsb/keys.toml")


class KeyFileError(RuntimeError):
    """The key file is missing, too widely readable, malformed, or lacks the key."""


def keys_file() -> Path:
    return Path(os.environ.get("NSB_KEYS_FILE") or DEFAULT_KEYS_FILE).expanduser()


def api_key(name: str) -> str:
    """The value of `name` from the key file, read now."""
    path = keys_file()
    try:
        st = path.stat()
    except FileNotFoundError:
        raise KeyFileError(
            f'no key file at {path}. Create it with a line `{name} = "..."` and run '
            f"`chmod 600 {path}` (or point NSB_KEYS_FILE at another file)."
        ) from None
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise KeyFileError(f"{path} is readable by other users: run `chmod 600 {path}`.")
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError:
        raise KeyFileError(f"{path} is not valid TOML.") from None  # no line echo
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise KeyFileError(f"{path} has no `{name}` entry.")
    return value.strip()
