# owner: A | read a card from markdown and validate the required fields and unique ids (contract 1)
"""The card reader for contract 1.

One card is one markdown file, ``data/cards/<ID>.md``: YAML frontmatter between
two ``---`` fences, then one ``## Heading`` section per text field. A file can
hold several cards, each introduced by the ``<!-- card -->`` marker
(``fixtures/cards_fixture.md`` does), and a card directory holds files that are
documentation rather than cards (``data/cards/README.md``); those are skipped.

What this module guarantees about every card it returns:

* the contract-1 fields are all present and none of the text is empty;
* ``recipe`` is a dict with the keys the compute tool needs, and ``agg`` is one
  of the five values the card format allows;
* ``dimensions`` is a list, empty on a KPI card;
* no two cards in one load share an id, compared case-insensitively.

Anything it cannot check raises :class:`CardError`. It never returns a card it
could not validate, and it never repairs a card quietly.

    python -m askboard.cards            # list the cards in data/cards
    python -m askboard.cards data/cards # or in another directory
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Card (contract 1)
# ---------------------------------------------------------------------------
# Contract 1 puts Card in askboard/models.py, which lane C owns. Until that
# file lands, this module uses a fallback of exactly the same shape so lane A
# can run its own tests. The moment askboard/models.py defines Card, that class
# is the one used here and the fallback stops mattering.
try:  # pragma: no cover - which branch runs depends on lane C
    from askboard.models import Card  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    try:
        from .models import Card  # type: ignore[attr-defined]
    except ImportError:
        Card = None  # type: ignore[assignment]

if Card is None:  # pragma: no cover - exercised until lane C lands models.py

    @dataclass(frozen=True)
    class Card:  # type: ignore[no-redef]
        id: str
        project: str
        page: str
        metric: str
        date_range: str
        source: str
        statement: str
        evidence: str
        method: str
        so_what: str
        recipe: dict
        dimensions: list[str]
        body_ar: str | None = None


# ---------------------------------------------------------------------------
# The card format
# ---------------------------------------------------------------------------

CARD_MARKER = "<!-- card -->"
FRONTMATTER_FENCE = "---"

REQUIRED_FIELDS = (
    "id",
    "project",
    "page",
    "metric",
    "date_range",
    "source",
    "recipe",
    "dimensions",
)
REQUIRED_SECTIONS = ("statement", "evidence", "method", "so_what")
RECIPE_REQUIRED = ("table", "agg", "value", "filters", "group_by")
ALLOWED_AGGS = ("median", "mean", "sum", "count", "share")

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

DEFAULT_CARDS_DIR = Path(__file__).resolve().parents[1] / "data" / "cards"

_HEADING_TO_FIELD = {
    "statement": "statement",
    "evidence": "evidence",
    "method": "method",
    "so what": "so_what",
}
_FIELD_TO_HEADING = {
    "statement": "Statement",
    "evidence": "Evidence",
    "method": "Method",
    "so_what": "So what",
}
_FIELD_TO_SECTION = {
    "statement": "statement",
    "evidence": "evidence",
    "method": "method",
    "so_what": "so what",
}
_AR_SUFFIX = "(ar)"
_AR_ORDER = ("statement (ar)", "evidence (ar)", "method (ar)", "so what (ar)")

# Files in a card directory that are documentation, not cards.
_DOC_FILE_PREFIXES = ("readme", "_")

__all__ = [
    "Card",
    "CardError",
    "ALLOWED_AGGS",
    "CARD_MARKER",
    "DEFAULT_CARDS_DIR",
    "RECIPE_REQUIRED",
    "REQUIRED_FIELDS",
    "REQUIRED_SECTIONS",
    "load_card_file",
    "load_cards",
    "parse_card",
    "parse_cards",
    "parse_yaml",
    "read_frontmatter",
    "read_sections",
    "validate_against_vocabulary",
]


class CardError(ValueError):
    """A card is missing a field, a section, a recipe key, or repeats an id."""


# ---------------------------------------------------------------------------
# Reading a card file
# ---------------------------------------------------------------------------


def parse_cards(text: str, origin: str = "<string>") -> list[Card]:
    """Read every card in one markdown text.

    Text with no card in it (a README, the header comment of the fixture) gives
    an empty list, so a whole directory can be handed over one file at a time.
    A repeated id anywhere in the text is an error.
    """
    blocks = text.split(CARD_MARKER) if CARD_MARKER in text else [text]
    cards: list[Card] = []
    seen: dict[str, str] = {}
    for number, block in enumerate(blocks, 1):
        if not _has_frontmatter(block):
            continue
        label = f"{origin}, card {number}" if len(blocks) > 1 else origin
        card = _build_card(block, label)
        key = card.id.strip().casefold()
        if key in seen:
            raise CardError(
                f"{label}: duplicate card id {card.id!r}, already read from {seen[key]}"
            )
        seen[key] = label
        cards.append(card)
    return cards


def parse_card(text: str, origin: str = "<string>") -> Card:
    """Read exactly one card. Anything else is an error."""
    cards = parse_cards(text, origin=origin)
    if not cards:
        raise CardError(f"{origin}: no card found (no frontmatter)")
    if len(cards) > 1:
        ids = ", ".join(card.id for card in cards)
        raise CardError(f"{origin}: expected one card, found {len(cards)} ({ids})")
    return cards[0]


def load_card_file(path: str | Path) -> list[Card]:
    """Read every card in one file, naming the file in any error."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise CardError(f"cannot read {path}: {error}") from error
    return parse_cards(text, origin=str(path))


def load_cards(directory: str | Path | None = None) -> list[Card]:
    """Read every card in a directory, sorted by id, with unique ids.

    Documentation files (``README.md`` and files starting with ``_``) are
    skipped. Any other ``.md`` file that holds no card is an error, because in a
    card directory that is a card that failed to parse.
    """
    root = Path(directory) if directory is not None else DEFAULT_CARDS_DIR
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[1] / root
    if not root.is_dir():
        raise CardError(f"no card directory at {root}")

    cards: list[Card] = []
    origins: dict[str, str] = {}
    for path in sorted(root.glob("*.md")):
        if path.name.lower().startswith(_DOC_FILE_PREFIXES):
            continue
        found = load_card_file(path)
        if not found:
            raise CardError(f"{path}: no card found (no frontmatter), and it is not a README")
        for card in found:
            key = card.id.strip().casefold()
            if key in origins:
                raise CardError(
                    f"{path}: duplicate card id {card.id!r}, already read from {origins[key]}"
                )
            origins[key] = str(path)
            cards.append(card)

    if not cards:
        raise CardError(f"no cards in {root}")
    return sorted(cards, key=lambda card: card.id)


def read_frontmatter(text: str, origin: str = "<string>") -> dict[str, Any]:
    """Read the YAML frontmatter of a card into a dict.

    A small YAML subset is enough for the card format: ``key: value``,
    ``key: [a, b]``, ``key: {a: b}`` and one level of indented block, which is
    what ``recipe`` is. Values stay strings, so a filter value is compared to
    the CSV as written.
    """
    lines = text.splitlines()
    start, end = _frontmatter_bounds(lines, origin)
    data = parse_yaml(lines[start:end], origin)
    if not isinstance(data, dict):
        raise CardError(f"{origin}: frontmatter is not a mapping")
    return data


def read_sections(text: str) -> dict[str, str]:
    """Read the ``## Heading`` sections of a card, keyed by normalized heading.

    ``## So what`` becomes ``so what`` and ``## Statement (AR)`` becomes
    ``statement (ar)``. The Arabic sections are kept here in full so a caller
    that wants the parts separately does not have to re-parse the file.
    """
    lines = text.splitlines()
    try:
        _, end = _frontmatter_bounds(lines, "<text>")
        body = lines[end + 1 :]
    except CardError:
        body = lines

    sections: dict[str, str] = {}
    heading: str | None = None
    buffer: list[str] = []
    for line in body:
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            if heading is not None:
                sections[heading] = "\n".join(buffer).strip()
            heading = _normalize_heading(match.group(1))
            buffer = []
        elif heading is not None:
            buffer.append(line)
    if heading is not None:
        sections[heading] = "\n".join(buffer).strip()
    return sections


def validate_against_vocabulary(
    cards: list[Card], vocabulary_path: str | Path | None = None
) -> bool:
    """Check every card's metric and dimensions against data/vocabulary.yaml.

    Contract 11 says a metric that is not in the vocabulary is "not covered",
    so a card naming one is a card that can never be cited. Returns True, or
    raises :class:`CardError` naming every card and key that is missing.
    """
    path = (
        Path(vocabulary_path)
        if vocabulary_path is not None
        else Path(__file__).resolve().parents[1] / "data" / "vocabulary.yaml"
    )
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise CardError(f"cannot read {path}: {error}") from error
    vocabulary = parse_yaml(text.splitlines(), str(path))
    if not isinstance(vocabulary, dict):
        raise CardError(f"{path}: not a mapping")

    metrics = set((vocabulary.get("metrics") or {}).keys())
    dimensions = set((vocabulary.get("dimensions") or {}).keys())
    problems: list[str] = []
    for card in cards:
        if card.metric not in metrics:
            problems.append(f"{card.id}: metric {card.metric!r} is not in the vocabulary")
        for dimension in card.dimensions:
            if dimension not in dimensions:
                problems.append(f"{card.id}: dimension {dimension!r} is not in the vocabulary")
    if problems:
        raise CardError("; ".join(problems))
    return True


# ---------------------------------------------------------------------------
# Building and checking one card
# ---------------------------------------------------------------------------


def _build_card(block: str, label: str) -> Card:
    meta = read_frontmatter(block, label)

    for field in REQUIRED_FIELDS:
        if field not in meta:
            raise CardError(f"{label}: missing required field {field!r} (contract 1)")
        value = meta[field]
        if value is None or (isinstance(value, str) and not value.strip()):
            raise CardError(f"{label}: required field {field!r} is empty (contract 1)")

    card_id = _text(meta["id"], "id", label)
    if not ID_PATTERN.match(card_id):
        raise CardError(f"{label}: id {card_id!r} is not a plain id such as HS-001")

    recipe = _check_recipe(meta["recipe"], label)
    dimensions = _check_dimensions(meta["dimensions"], label)

    sections = read_sections(block)
    body = {}
    for field in REQUIRED_SECTIONS:
        text = sections.get(_FIELD_TO_SECTION[field], "").strip()
        if not text:
            heading = _FIELD_TO_HEADING[field]
            raise CardError(f"{label}: missing section '## {heading}' (contract 1)")
        body[field] = text

    return _make_card(
        label=label,
        id=card_id,
        project=_text(meta["project"], "project", label),
        page=_text(meta["page"], "page", label),
        metric=_text(meta["metric"], "metric", label),
        date_range=_text(meta["date_range"], "date_range", label),
        source=_text(meta["source"], "source", label),
        statement=body["statement"],
        evidence=body["evidence"],
        method=body["method"],
        so_what=body["so_what"],
        recipe=recipe,
        dimensions=dimensions,
        body_ar=_arabic_body(sections),
    )


def _make_card(**kwargs: Any) -> Card:
    """Build the contract Card, and say so plainly when the class disagrees."""
    label = kwargs.pop("label")
    try:
        return Card(**kwargs)  # type: ignore[operator]
    except TypeError as error:
        raise CardError(
            f"{label}: the Card class in askboard/models.py does not take the contract-1 "
            f"fields ({error})"
        ) from error


def _check_recipe(recipe: Any, label: str) -> dict:
    if not isinstance(recipe, dict):
        raise CardError(f"{label}: recipe must be a mapping with {', '.join(RECIPE_REQUIRED)}")
    for key in RECIPE_REQUIRED:
        if key not in recipe:
            raise CardError(f"{label}: recipe is missing {key!r} (contract 1)")
        if recipe[key] is None:
            raise CardError(f"{label}: recipe key {key!r} is empty")
    if not isinstance(recipe["filters"], dict):
        raise CardError(f"{label}: recipe filters must be a mapping, got {recipe['filters']!r}")
    if not isinstance(recipe["group_by"], list):
        raise CardError(f"{label}: recipe group_by must be a list, got {recipe['group_by']!r}")
    if "base_filters" in recipe and not isinstance(recipe["base_filters"], dict):
        raise CardError(f"{label}: recipe base_filters must be a mapping")
    agg = recipe["agg"]
    if agg not in ALLOWED_AGGS:
        raise CardError(
            f"{label}: recipe agg {agg!r} is not one of {', '.join(ALLOWED_AGGS)}"
        )
    for key in ("table", "value"):
        if not isinstance(recipe[key], str) or not recipe[key].strip():
            raise CardError(f"{label}: recipe {key} must be a non-empty string")
    for key in ("filters", "base_filters"):
        for column, value in (recipe.get(key) or {}).items():
            if not isinstance(column, str) or not column.strip():
                raise CardError(f"{label}: recipe {key} has an empty column name")
            if isinstance(value, (dict, list)):
                raise CardError(
                    f"{label}: recipe {key} value for {column!r} must be a single value"
                )
    return dict(recipe)


def _check_dimensions(dimensions: Any, label: str) -> list[str]:
    if not isinstance(dimensions, list):
        raise CardError(
            f"{label}: dimensions must be a list ([] on a KPI card), got {dimensions!r}"
        )
    out: list[str] = []
    for dimension in dimensions:
        if not isinstance(dimension, str) or not dimension.strip():
            raise CardError(f"{label}: dimensions must be column names, got {dimension!r}")
        out.append(dimension.strip())
    return out


def _arabic_body(sections: dict[str, str]) -> str | None:
    parts = [sections[key].strip() for key in _AR_ORDER if sections.get(key, "").strip()]
    return "\n\n".join(parts) if parts else None


def _text(value: Any, field: str, label: str) -> str:
    if not isinstance(value, str):
        raise CardError(f"{label}: {field} must be text, got {value!r}")
    return value.strip()


# ---------------------------------------------------------------------------
# Frontmatter: a small YAML subset
# ---------------------------------------------------------------------------


def _frontmatter_bounds(lines: list[str], origin: str) -> tuple[int, int]:
    start = _skip_preamble(lines, 0)
    if start >= len(lines) or lines[start].strip() != FRONTMATTER_FENCE:
        raise CardError(f"{origin}: no frontmatter, the text does not open with '---'")
    for index in range(start + 1, len(lines)):
        if lines[index].strip() == FRONTMATTER_FENCE:
            return start + 1, index
    raise CardError(f"{origin}: unterminated frontmatter, no closing '---'")


def _skip_preamble(lines: list[str], index: int) -> int:
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            index += 1
            continue
        if stripped.startswith("<!--"):
            if "-->" in stripped:
                index += 1
                continue
            index += 1
            while index < len(lines) and "-->" not in lines[index]:
                index += 1
            index += 1
            continue
        break
    return index


def _has_frontmatter(text: str) -> bool:
    try:
        _frontmatter_bounds(text.splitlines(), "<text>")
    except CardError:
        return False
    return True


def parse_yaml(lines: list[str], origin: str) -> Any:
    entries: list[tuple[int, str]] = []
    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if raw[:indent].count("\t"):
            raise CardError(f"{origin}: tab used for indentation in the frontmatter")
        entries.append((indent, raw.strip()))
    if not entries:
        return {}
    value, index = _parse_node(entries, 0, entries[0][0], origin)
    if index != len(entries):
        raise CardError(f"{origin}: unexpected indentation near {entries[index][1]!r}")
    return value


_parse_yaml = parse_yaml  # kept so a branch that imported the old private name still runs


def _parse_node(
    entries: list[tuple[int, str]], index: int, indent: int, origin: str
) -> tuple[Any, int]:
    if entries[index][1].startswith("- "):
        items: list[Any] = []
        while (
            index < len(entries)
            and entries[index][0] == indent
            and entries[index][1].startswith("- ")
        ):
            items.append(_scalar(entries[index][1][2:], origin))
            index += 1
        if index < len(entries) and entries[index][0] > indent:
            raise CardError(f"{origin}: unexpected indentation under a list item")
        return items, index

    mapping: dict[str, Any] = {}
    while index < len(entries) and entries[index][0] == indent:
        text = entries[index][1]
        if text.startswith("- "):
            raise CardError(f"{origin}: list item inside a mapping: {text!r}")
        key, separator, rest = text.partition(":")
        if not separator:
            raise CardError(f"{origin}: frontmatter line without a key: {text!r}")
        key = key.strip()
        rest = rest.strip()
        index += 1
        if rest:
            mapping[key] = _scalar(rest, origin)
            if index < len(entries) and entries[index][0] > indent:
                raise CardError(f"{origin}: unexpected indentation after {key!r}")
        elif index < len(entries) and entries[index][0] > indent:
            mapping[key], index = _parse_node(entries, index, entries[index][0], origin)
        else:
            mapping[key] = None
    if index < len(entries) and entries[index][0] > indent:
        raise CardError(f"{origin}: unexpected indentation near {entries[index][1]!r}")
    return mapping, index


def _scalar(text: str, origin: str) -> Any:
    value = text.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value == "[]":
        return []
    if value == "{}":
        return {}
    if value in ("null", "~", "None"):
        return None
    if value.startswith("[") and value.endswith("]"):
        return [
            _scalar(part, origin) for part in _split_inline(value[1:-1], origin) if part.strip()
        ]
    if value.startswith("{") and value.endswith("}"):
        out: dict[str, Any] = {}
        for part in _split_inline(value[1:-1], origin):
            if not part.strip():
                continue
            key, separator, rest = part.partition(":")
            if not separator:
                raise CardError(f"{origin}: inline mapping entry without ':': {part!r}")
            out[key.strip()] = _scalar(rest, origin)
        return out
    return value


def _split_inline(text: str, origin: str) -> list[str]:
    """Split on commas that are not inside quotes or brackets."""
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    quote: str | None = None
    for char in text:
        if quote:
            buffer.append(char)
            if char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
            buffer.append(char)
            continue
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise CardError(f"{origin}: unbalanced brackets in {text!r}")
        if char == "," and depth == 0:
            parts.append("".join(buffer))
            buffer = []
            continue
        buffer.append(char)
    if quote or depth:
        raise CardError(f"{origin}: unterminated quote or bracket in {text!r}")
    parts.append("".join(buffer))
    return parts


def _normalize_heading(heading: str) -> str:
    return " ".join(heading.strip().rstrip(":").lower().split())


# ---------------------------------------------------------------------------
# Quick look from the command line
# ---------------------------------------------------------------------------


def _main(argv: list[str]) -> int:
    directory = argv[1] if len(argv) > 1 else None
    try:
        cards = load_cards(directory)
        validate_against_vocabulary(cards)
    except CardError as error:
        print(f"cards: {error}")
        return 1
    for card in cards:
        dimensions = ", ".join(card.dimensions) if card.dimensions else "-"
        arabic = "ar" if card.body_ar else "--"
        print(f"{card.id}  {card.project:14} {card.page:10} {card.metric:28} {dimensions:16} {arabic}")
    print(f"{len(cards)} cards, all fields present, ids unique, metrics in the vocabulary")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys

    raise SystemExit(_main(sys.argv))
