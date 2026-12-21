# owner: C | the name the page puts on itself: data/project.yaml -> /api/info (frontend contract)
"""What the dashboard is called, and the questions the page suggests.

One file says it, `data/project.yaml`:

    slug: egypt_houses
    name: Egypt Houses
    title: سوق العقارات في مصر
    suggestions:
      - إيه وسيط سعر المتر للشقق؟

`name` is the dataset label in the header, `title` completes the landing line
("اسأل عن ..."), and `suggestions` are the question chips under it. Point
AskBoard at another dashboard and you write those lines once; the page reads
`/api/info` and labels itself, so nothing in `web/` carries a dataset name.

Nothing here calls a model. The words are written by the person who knows what
the data is: a title guessed by a model would need a key, and the page has to
be right offline against the mock. A model could fill the file in at build
time, but the request path stays deterministic.

With no file, the label falls back to the `project:` the cards carry
(`egypt_houses` -> "Egypt Houses"), so a folder of cards with no project file
still labels itself instead of showing nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from askboard.cards import CardError, parse_yaml

__all__ = ["Project", "DEFAULT_PROJECT_FILE", "load_project"]

_LOG = logging.getLogger("askboard.project")

# askboard/project.py -> askboard/ -> the repository root, beside data/cards.
DEFAULT_PROJECT_FILE = Path(__file__).resolve().parents[1] / "data" / "project.yaml"

FALLBACK_SLUG = "askboard"


@dataclass(frozen=True)
class Project:
    """The words the page shows about the data it is answering from."""

    slug: str
    name: str
    title: str
    suggestions: tuple[str, ...] = field(default_factory=tuple)
    source: str = ""  # the file it came from, or "cards" / "default" for a fallback

    def as_info(self) -> dict:
        """The three fields `/api/info` adds, in the shape the page reads."""
        return {
            "project": self.slug,
            "project_name": self.name,
            "project_title": self.title,
            "suggestions": list(self.suggestions),
        }


def load_project(
    path: str | Path | None = None,
    fallback_slug: str = "",
) -> Project:
    """Read `data/project.yaml`, falling back to the card slug on anything missing.

    A missing, empty or broken file is not an error: the page still has to
    label itself, so every field that is absent comes from the fallback.
    """
    file = Path(path) if path is not None else DEFAULT_PROJECT_FILE
    slug = _text(fallback_slug)
    name = title = ""
    suggestions: tuple[str, ...] = ()
    source = "default"

    if slug:
        source = "cards"

    if file.is_file():
        try:
            values = parse_yaml(file.read_text(encoding="utf-8").splitlines(), str(file))
        except (CardError, OSError, UnicodeDecodeError):
            _LOG.warning("could not read the project file %s, labelling from the cards", file)
            values = {}
        if isinstance(values, dict):
            slug = _text(values.get("slug")) or slug
            name = _text(values.get("name"))
            title = _text(values.get("title"))
            suggestions = _lines(values.get("suggestions"))
            source = str(file)

    if not name:
        name = display_name(slug) or "AskBoard"
    if not slug:
        slug = FALLBACK_SLUG
    if not title:
        title = name

    return Project(slug=slug, name=name, title=title, suggestions=suggestions, source=source)


def display_name(slug: str) -> str:
    """`egypt_houses` -> `Egypt Houses`, the label when the file names nothing."""
    words = [word for word in _text(slug).replace("-", "_").split("_") if word]
    return " ".join(word[:1].upper() + word[1:] for word in words)


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _lines(value) -> tuple[str, ...]:
    """A YAML list of suggestions, or a single string, as clean lines."""
    if isinstance(value, str):
        return (_text(value),) if _text(value) else ()
    if isinstance(value, list):
        return tuple(line for line in (_text(item) for item in value) if line)
    return ()
