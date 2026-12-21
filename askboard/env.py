# owner: A | reads a .env file into os.environ once, standard library only, the real environment wins
"""A small `.env` reader, so a key can live in a file instead of an export.

`python -m askboard.serve`, the eval, the tools and the tests all import the
`askboard` package, and `askboard/__init__.py` calls `load_env_file()` there, so
one `.env` in the repository root reaches every entry point.

The format is the one everybody writes:

    # a comment
    ASKBOARD_LLM=gemini
    GEMINI_API_KEY="paste the key here"
    export GEMINI_MODEL=gemini-3.8-flash

Rules:

- `KEY=VALUE` per line, `#` starts a comment, blank lines are skipped.
- A leading `export ` is allowed, so the same file can also be sourced by a shell.
- A value in single quotes is literal; in double quotes `\\n`, `\\t`, `\\r`,
  `\\\\` and `\\"` are unescaped.
- An unquoted value loses a trailing ` # comment`.
- An empty value leaves the variable unset, so `GEMINI_API_KEY=` means "no key",
  not an empty key that every caller then has to guard against.
- A variable already set in the real environment is never overwritten: the
  shell and CI win over the file. That is what makes a `.env` safe to keep next
  to a machine that exports its own keys.
- A missing `.env` is not an error: nothing is read, nothing changes.

Never commit a `.env`. It is in `.gitignore`, and `.env.example` lists the names.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

# The .env at the repository root: askboard/env.py -> askboard/ -> the root.
DEFAULT_PATH = Path(__file__).resolve().parents[1] / ".env"

_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}


def parse_env(text: str) -> dict[str, str]:
    """Read the text of a `.env` file and return the variables it sets."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export"):
            rest = line[len("export"):]
            if rest[:1] in (" ", "\t"):
                line = rest.strip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not _KEY.match(key):
            continue
        value = _clean(value)
        if value:
            values[key] = value
    return values


def load_env_file(path: str | os.PathLike[str] | None = None, *, override: bool = False) -> dict[str, str]:
    """Read `path` (the repository `.env` by default) into `os.environ`.

    Returns the variables it set, so a caller can report what it picked up
    without printing a value. With `override=False`, which is the default, a
    variable that is already in the environment keeps its value.
    """
    target = Path(path) if path is not None else DEFAULT_PATH
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return {}
    except OSError:  # missing file, a directory, no permission: nothing to load
        return {}
    loaded: dict[str, str] = {}
    for key, value in parse_env(text).items():
        if not override and key in os.environ:
            continue
        os.environ[key] = value
        loaded[key] = value
    return loaded


def _clean(value: str) -> str:
    """Strip the quotes and the comment from the right-hand side of one line."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        body = value[1:-1]
        return body if value[0] == "'" else _unescape(body)
    cut = value.find(" #")
    if cut != -1:
        value = value[:cut].rstrip()
    if value.startswith("#"):
        return ""
    return value


def _unescape(body: str) -> str:
    return re.sub(r"\\(.)", lambda match: _ESCAPES.get(match.group(1), match.group(0)), body)
