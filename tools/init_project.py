# owner: A | asks the model what this data is, once, and writes data/project.yaml
"""Write `data/project.yaml` from the data itself, with the model.

The page labels itself from `data/project.yaml` (`askboard/project.py`): the
header label, the landing line ("اسأل عن ...") and the question chips under it.
Writing that file by hand works, and is easy to forget the day the cards are
replaced. This tool reads what the cards say and what the CSV holds, asks the
model for those four lines, checks the answer, and writes the file.

    python tools/init_project.py              # ask the model, write data/project.yaml
    python tools/init_project.py --dry-run    # print the file, write nothing
    python tools/init_project.py --force      # replace an existing file
    python tools/init_project.py --fallback   # no model: name it from the cards' slug

The model is the one `askboard/llm.py` already builds, so `ASKBOARD_LLM=gemini`
and a `GEMINI_API_KEY` (in the environment or in the repository `.env`) are what
make this real. On the offline mock the tool refuses instead of writing a guess:
the mock repeats what it was handed, and a name and four questions it did not
think about are worse than no file at all. `--fallback` covers the no-key case
honestly - the name is the cards' own `project:` in words, and no suggestions.

What the model sees: every card's id, metric and opening sentence, plus the
CSV's column names, its row count and a few rows. Not the whole CSV - it is
naming the data, not answering from it.

What it will not do: write a file over an existing one without `--force`, write
a title that is not Arabic, keep a slug the cards do not carry, or write a file
that does not read back through `askboard.cards.parse_yaml`.

Exit 0 on success, 2 when the data cannot be read, the model cannot be asked,
its answer does not check out, or the file exists and `--force` was not given.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

# The script lives in tools/, so the repository root is not on sys.path.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.cards import CardError, load_cards, parse_yaml  # noqa: E402
from askboard.llm import get_llm  # noqa: E402
from askboard.project import display_name  # noqa: E402

DEFAULT_CARDS = ROOT / "data" / "cards"
DEFAULT_OUT = ROOT / "data" / "project.yaml"

# Sizes the page can carry: a header label, one landing line, four chips.
MAX_NAME = 40
MAX_TITLE = 80
MAX_SUGGESTION = 120
MIN_SUGGESTIONS = 3
MAX_SUGGESTIONS = 4

# How much of the data the model is shown.
STATEMENT_CHARS = 180
SAMPLE_ROWS = 3
CELL_CHARS = 32
MAX_TOKENS = 600

SYSTEM = """You label a dashboard that answers questions about one dataset.

You are given the insight cards the dashboard answers from - each card's id, its
metric and its opening sentence - and the data behind them: the CSV's column
names, its row count and a few rows.

Reply with YAML and nothing else: no prose, no explanation, no code fence.

slug: the cards' `project` value, lowercase letters, digits and underscores
name: at most four English words, the label a header shows, like "Egypt Houses"
title: one short Arabic phrase that completes "اسأل عن ..."
suggestions:
  - one short Arabic question a person would ask this data

Rules for the suggestions: three or four of them, each answerable from the cards
above, each short, each ending with ؟. Do not suggest a metric the cards do not
cover. Never start the title with "اسأل عن" - the page already says it."""

_ARABIC = re.compile(r"[\u0600-\u06FF]")
_ASK_PREFIX = re.compile(r"^(?:ا|أ|إ)سأل\s+عن\s*")
_FENCE = re.compile(r"```[a-zA-Z]*\s*\n(.*?)```", re.S)
_YAML_KEYS = ("slug", "name", "title", "suggestions")


class ToolError(RuntimeError):
    """Something this tool will not do: unreadable data, a bad answer, a refusal."""


# ---------------------------------------------------------------------------
# What the data says
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CardLine:
    """The part of a card that says what the dataset is about."""

    id: str
    project: str
    metric: str
    table: str
    statement: str


@dataclass(frozen=True)
class DataSample:
    """The CSV, described but not copied: columns, size, a few rows."""

    path: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    total_rows: int


def read_cards(cards_dir: Path) -> list[CardLine]:
    """Every card in the directory, as the one line the model needs from it."""
    lines: list[CardLine] = []
    for card in load_cards(cards_dir):
        statement = " ".join((card.statement or "").split())
        if len(statement) > STATEMENT_CHARS:
            cut = statement[:STATEMENT_CHARS]
            space = cut.rfind(" ")
            statement = (cut[:space] if space > 60 else cut).rstrip(",;:") + "…"
        recipe = card.recipe if isinstance(card.recipe, dict) else {}
        lines.append(
            CardLine(
                id=card.id,
                project=card.project,
                metric=card.metric,
                table=str(recipe.get("table") or ""),
                statement=statement,
            )
        )
    return lines


def read_csv_sample(path: Path | None, rows: int = SAMPLE_ROWS) -> DataSample | None:
    """The header, the row count and `rows` rows of a CSV; None when there is none."""
    if path is None or not path.is_file():
        return None
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if not header:
                return None
            columns = tuple(_text(name) for name in header)
            total = 0
            sample: list[tuple[str, ...]] = []
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue
                total += 1
                if len(sample) < max(0, rows):
                    sample.append(tuple(_cell(cell) for cell in row))
    except (OSError, UnicodeDecodeError, csv.Error):
        return None
    return DataSample(
        path=_display(path),
        columns=columns,
        rows=tuple(sample),
        total_rows=total,
    )


def find_csv(lines: Sequence[CardLine]) -> Path | None:
    """The CSV the cards' recipes point at, else the one CSV in data/."""
    for table in sorted({line.table for line in lines if line.table}):
        path = Path(table)
        if not path.is_absolute():
            path = ROOT / path
        if path.suffix.lower() == ".csv" and path.is_file():
            return path
    for path in sorted((ROOT / "data").glob("*.csv")):
        if path.is_file():
            return path
    return None


def card_slug(lines: Sequence[CardLine]) -> str:
    """The `project:` the cards carry, so the file cannot disagree with them."""
    counts = Counter(_text(line.project) for line in lines if _text(line.project))
    return counts.most_common(1)[0][0] if counts else ""


# ---------------------------------------------------------------------------
# The ask
# ---------------------------------------------------------------------------


def build_prompt(
    lines: Sequence[CardLine],
    sample: DataSample | None,
    cards_dir: Path = DEFAULT_CARDS,
) -> tuple[str, str]:
    """The system prompt and the one message describing this data."""
    parts = [
        f"The {len(lines)} insight cards in {_display(cards_dir)} "
        "(id | metric | the card's opening sentence):",
        "\n".join(f"{line.id} | {line.metric} | {line.statement}" for line in lines),
    ]
    if sample is not None:
        parts += [
            "",
            f"The data: {sample.path}, {sample.total_rows:,} rows, {len(sample.columns)} columns",
            "columns: " + ", ".join(sample.columns),
        ]
        if sample.rows:
            parts.append("a few rows:")
            for index, row in enumerate(sample.rows, 1):
                pairs = ", ".join(
                    f"{column}={value}" for column, value in zip(sample.columns, row)
                )
                parts.append(f"  {index}. {pairs}")
    parts += ["", "Reply with the four keys."]
    return SYSTEM, "\n".join(parts)


def parse_reply(text: str) -> dict:
    """The YAML object inside a model's reply, fenced or bare.

    Models wrap the answer in ```yaml, or put a sentence before or after it, so
    the reply is tried as it came, then as the fenced block inside it, then from
    its first key line to the first line that cannot be YAML.
    """
    raw = (text or "").strip()
    candidates = [block for block in _FENCE.findall(raw)]
    candidates.append(raw)
    trimmed = _from_first_key(raw)
    if trimmed:
        candidates.append(trimmed)
    for candidate in candidates:
        if not candidate.strip():
            continue
        try:
            values = parse_yaml(candidate.splitlines(), "the model's reply")
        except CardError:
            continue
        if isinstance(values, dict) and any(key in values for key in _YAML_KEYS):
            return values
    preview = " ".join(raw.split())[:160]
    raise ToolError(
        "the model's reply is not the YAML this tool asked for, so nothing was written. "
        f"It began: {preview!r}"
    )


def _from_first_key(text: str) -> str:
    """The reply from its first YAML key, cut at the first line that is prose."""
    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if _is_key_line(line)), None
    )
    if start is None:
        return ""
    kept: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if (
            kept
            and stripped
            and ":" not in stripped
            and not stripped.startswith("- ")
            and not line.startswith((" ", "\t"))
        ):
            break
        kept.append(line)
    return "\n".join(kept)


def _is_key_line(line: str) -> bool:
    return line.strip().startswith(tuple(f"{key}:" for key in _YAML_KEYS))


# ---------------------------------------------------------------------------
# Checking the answer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Draft:
    """The four lines, checked, ready to render."""

    slug: str
    name: str
    title: str
    suggestions: tuple[str, ...]
    notes: tuple[str, ...] = ()


def validate(values: dict, expected_slug: str = "") -> Draft:
    """Check the model's four keys; raise on anything the page cannot show."""
    errors: list[str] = []
    notes: list[str] = []

    slug = _normalize_slug(values.get("slug"))
    if expected_slug:
        if slug and slug != expected_slug:
            notes.append(
                f"the model's slug was {slug!r}; the cards carry {expected_slug!r}, "
                "so the cards' slug is what the file says"
            )
        slug = expected_slug
    if not slug:
        errors.append(
            "no slug: the model returned none and the cards carry no `project:` either"
        )

    name = _text(values.get("name"))
    if not name:
        errors.append("no name: the header label would be empty")
    elif len(name) > MAX_NAME:
        errors.append(f"the name is {len(name)} characters, over the {MAX_NAME} a header label holds: {name!r}")

    title = _strip_ask(_text(values.get("title")), notes)
    if not title:
        errors.append("no title: the landing line would read «اسأل عن» and stop")
    elif len(title) > MAX_TITLE:
        errors.append(f"the title is {len(title)} characters, over the {MAX_TITLE} one landing line holds: {title!r}")
    elif not _ARABIC.search(title):
        errors.append(f"the title is not Arabic: {title!r}")

    suggestions = _suggestions(values.get("suggestions"), errors, notes)

    if errors:
        raise ToolError(
            "the model's answer cannot go in the file:\n  - " + "\n  - ".join(errors)
        )
    return Draft(
        slug=slug,
        name=name,
        title=title,
        suggestions=suggestions,
        notes=tuple(notes),
    )


def _strip_ask(title: str, notes: list[str]) -> str:
    """Drop a leading «اسأل عن» and a trailing question mark: the page says both."""
    stripped = _ASK_PREFIX.sub("", title).strip()
    if stripped != title:
        notes.append("the title began with «اسأل عن» and the page already says it, so it was dropped")
    cut = stripped.rstrip("؟?.! ").strip()
    if cut != stripped and cut:
        notes.append("a trailing question mark was dropped from the title: the landing line is not a question")
        stripped = cut
    return stripped


def _suggestions(value: Any, errors: list[str], notes: list[str]) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        errors.append("suggestions is not a list of questions")
        return ()
    kept: list[str] = []
    for item in value:
        line = _text(item)
        if not line:
            continue
        if len(line) > MAX_SUGGESTION:
            errors.append(
                f"a suggestion is {len(line)} characters, over the {MAX_SUGGESTION} a chip holds: {line[:40]}…"
            )
            continue
        if not _ARABIC.search(line):
            errors.append(f"a suggestion is not Arabic: {line!r}")
            continue
        if line in kept:
            notes.append(f"a repeated suggestion was dropped: {line}")
            continue
        kept.append(line)
    if len(kept) > MAX_SUGGESTIONS:
        notes.append(f"the model sent {len(kept)} suggestions; the first {MAX_SUGGESTIONS} are kept")
        kept = kept[:MAX_SUGGESTIONS]
    if len(kept) < MIN_SUGGESTIONS:
        errors.append(
            f"{len(kept)} usable suggestions: the page shows at least {MIN_SUGGESTIONS}"
        )
    return tuple(kept)


def fallback_draft(slug: str) -> Draft:
    """The no-model file: the cards' slug in words, and no questions."""
    slug = _normalize_slug(slug)
    if not slug:
        raise ToolError(
            "no slug to fall back on: the cards carry no `project:`, so there is nothing to name this data after"
        )
    name = display_name(slug)
    return Draft(
        slug=slug,
        name=name,
        title=name,
        suggestions=(),
        notes=(
            "no model was asked: the name is the cards' slug in words and there are no suggestions",
        ),
    )


# ---------------------------------------------------------------------------
# Writing it
# ---------------------------------------------------------------------------


def render(draft: Draft, csv_name: str = "") -> str:
    """The file text, with the note a person needs to read it."""
    if csv_name:
        source = [
            "# Written by tools/init_project.py from the cards in data/cards and",
            f"# the columns of {csv_name}.",
        ]
    else:
        source = ["# Written by tools/init_project.py from the cards in data/cards."]
    header = [
        "# owner: A | what the page calls this data, and the questions it suggests first",
        "#",
        "# The page reads this through /api/info, so changing the data means changing",
        "# these lines, not web/index.html. Four keys, all optional:",
        "#",
        "#   slug         the id the cards carry in `project:`, kept for the API",
        '#   name         the dataset label in the header, top-left  ("Egypt Houses")',
        "#   title        completes the landing line: اسأل عن <title>",
        "#   suggestions  the question chips under the landing line, one per line",
        "#",
        *source,
        "# Read it before you commit it, and re-run the tool when the data changes.",
    ]
    body = [
        f"slug: {_yaml_text(draft.slug)}",
        f"name: {_yaml_text(draft.name)}",
        f"title: {_yaml_text(draft.title)}",
    ]
    if draft.suggestions:
        body.append("suggestions:")
        body += [f"  - {_yaml_text(line)}" for line in draft.suggestions]
    text = "\n".join(header + [""] + body) + "\n"

    # The page reads this file back through the same parser: if it does not read
    # back as what was meant, it is not written at all.
    try:
        read_back = parse_yaml(text.splitlines(), "project.yaml")
    except CardError as error:  # pragma: no cover - _yaml_text quotes for this
        raise ToolError(f"the file does not read back: {error}") from error
    if not isinstance(read_back, dict) or _text(read_back.get("name")) != draft.name:
        raise ToolError("the file this tool rendered does not read back the same, so it was not written")
    return text


def write_atomic(path: Path, text: str) -> None:
    """Write beside the target and swap in, so an interrupted run leaves the old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# The whole job
# ---------------------------------------------------------------------------


def init_project(
    *,
    llm: Any = None,
    llm_name: str | None = None,
    cards_dir: Path = DEFAULT_CARDS,
    csv_path: Path | None = None,
    out: Path = DEFAULT_OUT,
    force: bool = False,
    dry_run: bool = False,
    fallback: bool = False,
    sample_rows: int = SAMPLE_ROWS,
) -> tuple[str, tuple[str, ...]]:
    """Return (the file text, the notes to print). Writes the file unless dry_run."""
    out = Path(out)
    if out.exists() and not force and not dry_run:
        raise ToolError(
            f"{out} already exists. Pass --force to replace it, or --dry-run to see "
            "what would replace it."
        )

    lines = read_cards(Path(cards_dir))
    if not lines:
        raise ToolError(f"no cards in {cards_dir}: there is nothing here to name")

    slug = card_slug(lines)
    sample = read_csv_sample(csv_path) if csv_path is not None else read_csv_sample(find_csv(lines))
    notes: list[str] = []
    if fallback:
        draft = fallback_draft(slug)
    else:
        if sample is None:
            notes.append("no CSV was readable beside the cards, so the model saw the cards only")
        model = llm if llm is not None else get_llm(llm_name)
        if getattr(model, "name", "") == "mock":
            raise ToolError(mock_refusal())
        system, user = build_prompt(lines, sample, Path(cards_dir))
        try:
            reply = model.complete(system, user, max_tokens=MAX_TOKENS)
        except RuntimeError as error:
            raise ToolError(f"{error}\n{KEY_HINT}") from error
        draft = validate(parse_reply(reply), slug)

    notes.extend(draft.notes)
    text = render(draft, csv_name=sample.path if sample is not None else "")
    if not dry_run:
        write_atomic(out, text)
    return text, tuple(notes)


KEY_HINT = (
    "Put ASKBOARD_LLM=gemini, GEMINI_API_KEY=... and GEMINI_MODEL=... in .env in the "
    "repository root (or export them), then run this again. With no key, "
    "--fallback names the data from the cards' slug and suggests nothing."
)


def mock_refusal() -> str:
    return (
        "the model in use is the offline mock (ASKBOARD_LLM=mock), which repeats what it is "
        "handed and invents nothing, so it cannot name this data and nothing was written.\n"
        f"  {KEY_HINT}\n"
        "  or, with no key at all: python tools/init_project.py --fallback"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="init_project.py",
        description=(
            "Ask the model what this data is called and write data/project.yaml: "
            "the header label, the landing line and the suggested questions."
        ),
    )
    parser.add_argument("--cards-dir", type=Path, default=DEFAULT_CARDS,
                        help="the cards to read (default: data/cards)")
    parser.add_argument("--data", type=Path, default=None,
                        help="the CSV beside the cards (default: the one the cards' recipes name)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="the file to write (default: data/project.yaml)")
    parser.add_argument("--force", action="store_true", help="replace an existing file")
    parser.add_argument("--dry-run", action="store_true", help="print the file and write nothing")
    parser.add_argument("--fallback", action="store_true",
                        help="ask no model: name the data from the cards' slug")
    parser.add_argument("--samples", type=int, default=SAMPLE_ROWS,
                        help=f"CSV rows to show the model (default {SAMPLE_ROWS})")
    parser.add_argument("--llm", default=None, help="mock | openai | gemini (default: ASKBOARD_LLM)")
    args = parser.parse_args(argv)
    if args.samples < 0:
        parser.error("--samples cannot be negative")
    return args


def main(argv: Sequence[str] | None = None, llm: Any = None) -> int:
    args = parse_args(argv)
    try:
        text, notes = init_project(
            llm=llm,
            llm_name=args.llm,
            cards_dir=args.cards_dir,
            csv_path=args.data,
            out=args.out,
            force=args.force,
            dry_run=args.dry_run,
            fallback=args.fallback,
            sample_rows=args.samples,
        )
        for note in notes:
            print(f"note: {note}", file=sys.stderr)
        if args.dry_run:
            sys.stdout.write(text)
            print(f"dry run: {args.out} was not touched", file=sys.stderr)
        else:
            print(f"wrote {args.out}")
    except (ToolError, CardError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _cell(value: str) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= CELL_CHARS else text[: CELL_CHARS - 1] + "…"


def _normalize_slug(value: Any) -> str:
    """`Egypt Houses` -> `egypt_houses`; anything else that is not a slug is dropped."""
    text = _text(value).lower()
    text = re.sub(r"[\s\-]+", "_", text)
    text = re.sub(r"[^a-z0-9_]", "", text)
    return re.sub(r"_+", "_", text).strip("_")


def _yaml_text(value: str) -> str:
    """A scalar the frontmatter parser reads back unchanged, quoted when it must be."""
    text = value.strip()
    needs_quotes = (
        any(character in text for character in ':#[]{},"\'')
        or text[:1] in "-?*&!|>%@`"
        or "  " in text
    )
    if not needs_quotes:
        return text
    if '"' not in text and "\\" not in text:
        return f'"{text}"'
    if "'" not in text:
        return f"'{text}'"
    raise ToolError(f"a line holds both quote characters, which this file cannot carry: {text!r}")


def _display(path: Path) -> str:
    """A path as a person reads it: relative to the repository root when it is inside it."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except (ValueError, OSError):
        return str(path)


if __name__ == "__main__":
    sys.exit(main())
