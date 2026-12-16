# owner: A | mine candidate cards from the dashboard pages for human review
"""Mine candidate insight cards and print them for a human to review.

For each metric in data/vocabulary.yaml, each dimension the metric is not
already about, and each value of that dimension with enough rows, this tool
computes the number a card would carry and keeps the combinations that say
something: the group differs from the same recipe over the whole table by at
least --min-gap percent, or it is the top or bottom group of its dimension.
Combinations that an existing card already covers are left out. The result is
a short markdown list (or JSON) of questions, recipes and headline numbers.

Nothing in the project depends on this tool, and it never writes a card. It
does not touch data/cards except when --out points inside it, and then only a
file whose name starts with "_" (load_cards skips those) that this tool wrote
earlier. The numbers use the same conventions as tools/build_cards.py, so a
candidate that becomes a card should pass that tool's check.


Exit 0 on success, 2 when an input is unreadable or --out is refused.
Standard library only, no network.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import operator
import os
import re
import statistics
import sys
import tempfile

import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Callable, Sequence

# The script lives in tools/, so the repo root is not on sys.path by default.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.cards import CardError, load_cards, parse_yaml  # noqa: E402
from askboard.models import Card  # noqa: E402


DEFAULT_DATA = ROOT / "data" / "egypt_houses.csv"
DEFAULT_VOCAB = ROOT / "data" / "vocabulary.yaml"
DEFAULT_CARDS = ROOT / "data" / "cards"
DEFAULT_XLSX = ROOT / "data" / "export.xlsx"
DEFAULT_PAGES = ("Overview", "Cities", "Listings", "Pricing", "Types")

# Written into every file this tool produces, so a re-run may replace it and
# nothing else is ever overwritten.
MARKER = "askboard-mine candidates file"

# Cells that mean "no value". A card pinned to Compound=Unknown says nothing.
PLACEHOLDERS = {"", "nan", "none", "null", "na", "n/a", "-", "unknown", "not provided", "unspecified"}
MISSING_TOKENS = {"", "nan", "none", "null", "na", "n/a", "-"}

PLURALS = {
    "City": "cities",

    "Type": "types",
    "Bedrooms": "bedroom counts",
    "Bathrooms": "bathroom counts",
    "Area": "areas",
    "Furnished": "furnishing options",
    "Level": "levels",
    "Compound": "compounds",
    "Payment_Option": "payment options",
    "Delivery_Date": "delivery dates",
    "Delivery_Term": "delivery terms",
}
PAGE_STEMS = {"Cities": ("cit",), "Types": ("type",), "Pricing": ("pric",), "Listings": ("listing",)}

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_EXPR_RE = re.compile(r"^\s*(\w+)\s*(?:([-+*/])\s*(\w+))?\s*$")
_OPS: dict[str, Callable[[float, float], float]] = {

    "+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv,
}
NUMERIC_AGGS = ("median", "mean", "sum")

Row = dict[str, str]


class ToolError(Exception):
    """Anything that should end the run with exit code 2."""


@dataclass(frozen=True)
class MetricSpec:
    agg: str
    value: str
    kind: str  # "money", "share" or "count"

    unit: str
    phrase: str


# The vocabulary names a metric and its agg; the column it runs on is not in
# it, so the recipe for each known metric lives here, next to the card README.
METRIC_SPECS: dict[str, MetricSpec] = {
    "median_price_egp": MetricSpec("median", "Price", "money", "EGP", "median price"),
    "mean_price_egp": MetricSpec("mean", "Price", "money", "EGP", "mean price"),
    "median_price_per_sqm_egp": MetricSpec("median", "Price / Area", "money", "EGP per m2", "median price per m2"),
    "unit_type_share_pct": MetricSpec("share", "Type", "share", "", "share"),
    "listing_count": MetricSpec("count", "Price", "count", "listings", "number of listings"),
}


@dataclass(frozen=True)

class Metric:
    name: str
    agg: str
    value: str
    kind: str
    unit: str
    phrase: str
    target: str | None  # share metrics: the value of the value column being counted
    row_values: list[float | None]
    excluded: frozenset[str]  # dimensions this metric is already about


@dataclass(frozen=True)
class Coverage:
    table: str
    agg: str

    value: str
    filters: dict[str, Any]
    base_filters: dict[str, Any]
    breakdown: frozenset[str]


@dataclass(frozen=True)
class GroupScore:
    metric: Metric
    dimension: str
    group: str
    size: int
    rows_used: int
    number: float
    baseline: float
    gap: float | None

    is_top: bool
    is_bottom: bool
    n_groups: int
    covered: bool


@dataclass(frozen=True)
class Candidate:
    rank: int
    id: str
    question: str
    page: str
    metric: str
    agg: str
    value: str
    filters: dict[str, str]

    base_filters: dict[str, str]
    headline: str
    why: str
    dimension: str
    group: str
    target: str | None
    number: float
    baseline: float
    gap_pct: float | None
    listings: int
    rows_used: int


@dataclass(frozen=True)
class Report:
    header: str

    summary: dict[str, Any]
    notes: list[str]
    candidates: list[Candidate]


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def display(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)



def parse_number(text: str) -> float | None:
    cleaned = text.strip().replace(",", "")
    if cleaned.lower() in MISSING_TOKENS:
        return None
    try:
        number = float(cleaned)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def same_value(left: Any, right: Any) -> bool:
    a, b = str(left).strip(), str(right).strip()
    if a == b:
        return True
    # "3" and "3.0" select the same rows in a recipe, so they count as one value.

    x, y = parse_number(a), parse_number(b)
    return x is not None and y is not None and x == y


def norm_value(text: str) -> str:
    return re.sub(r"\s+", "", text)


def display_group(text: str) -> str:
    """A cell that holds a whole number reads as one: 7, not 7.0."""
    number = parse_number(text)
    if number is not None and number.is_integer():
        return str(int(number))
    return text


def half_up(number: float, places: str) -> Decimal:
    # round() is banker's rounding; cards round half up (22580.65 -> 22,581).
    return Decimal(repr(number)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def signed_percent(gap: float | None) -> str:
    if gap is None:
        return "n/a"

    whole = int(half_up(gap, "1"))
    return f"+{whole}%" if whole > 0 else f"{whole}%"


def braces(pairs: dict[str, str]) -> str:
    return "{" + ", ".join(f"{key}: {value}" for key, value in pairs.items()) + "}"


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------

def load_rows(path: Path) -> tuple[list[str], list[Row]]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)

            columns = list(reader.fieldnames or [])
            rows = [{k: (v or "") for k, v in row.items() if k is not None} for row in reader]
    except FileNotFoundError:
        raise ToolError(f"data file not found: {path}") from None
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise ToolError(f"cannot read {path}: {exc}") from exc
    if not columns or not rows:
        raise ToolError(f"{path} has no header or no rows")
    return columns, rows


def named_entries(section: Any) -> dict[str, dict[str, Any]]:
    """Accept a mapping or a list in the vocabulary and return name -> fields."""
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(section, dict):
        for key, body in section.items():

            entries[str(key)] = body if isinstance(body, dict) else {}
    elif isinstance(section, list):
        for item in section:
            if isinstance(item, str):
                entries[item] = {}
            elif isinstance(item, dict):
                name = item.get("name") or item.get("id") or item.get("key")
                if name:
                    entries[str(name)] = item
                elif len(item) == 1:
                    (key, body), = item.items()
                    entries[str(key)] = body if isinstance(body, dict) else {}
    return entries


def load_vocabulary(path: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ToolError(f"vocabulary not found: {path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ToolError(f"cannot read {path}: {exc}") from exc
    data = parse_yaml(text.splitlines(), str(path))
    if not isinstance(data, dict):
        raise ToolError(f"{path} is not a mapping")
    metrics = named_entries(data.get("metrics"))
    dimensions = list(named_entries(data.get("dimensions")))
    if not metrics or not dimensions:
        raise ToolError(f"{path} must list metrics and dimensions")
    return metrics, dimensions



def read_sheet_names(path: Path) -> tuple[list[str] | None, str]:
    """Return (sheet names, reason). The reason is "absent" or "unreadable" when there are none."""
    if not path.is_file():
        return None, "absent"
    try:
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("xl/workbook.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError):
        return None, "unreadable"
    names = [
        el.get("name", "")
        for el in root.iter(f"{_NS}sheet")
        if el.get("name") and el.get("state") not in ("hidden", "veryHidden")
    ]
    return (names, "") if names else (None, "unreadable")



def ordered_card_pages(cards: Sequence[Card]) -> list[str]:
    pages: list[str] = []
    for card in cards:
        page = str(card.page or "").strip()
        if page and page not in pages:
            pages.append(page)
    # The dashboard pages that no card uses yet are still places a card can go.
    pages.extend(name for name in DEFAULT_PAGES if name not in pages)
    return pages


def choose_page(pages: Sequence[str], dimension: str, metric: Metric) -> str:
    if dimension == "City":
        preferred = "Cities"
    elif dimension == "Type":

        preferred = "Types"
    elif metric.kind == "money":
        preferred = "Pricing"
    else:
        preferred = "Listings"
    for page in pages:
        if page.casefold() == preferred.casefold():
            return page
    for page in pages:
        if any(stem in page.casefold() for stem in PAGE_STEMS[preferred]):
            return page
    return pages[0] if pages else preferred


# --------------------------------------------------------------------------
# Coverage: what the existing cards already say

# --------------------------------------------------------------------------

def coverage_from_cards(cards: Sequence[Card]) -> list[Coverage]:
    found: list[Coverage] = []
    for card in cards:
        recipe = card.recipe if isinstance(card.recipe, dict) else {}
        agg = str(recipe.get("agg") or "").strip().lower()
        table = str(recipe.get("table") or "").strip()
        value = str(recipe.get("value") or "").strip()
        if not (agg and table and value):
            continue
        group_by = recipe.get("group_by") or []
        if isinstance(group_by, str):
            group_by = [group_by]
        filters = recipe.get("filters") if isinstance(recipe.get("filters"), dict) else {}
        base = recipe.get("base_filters") if isinstance(recipe.get("base_filters"), dict) else {}

        breakdown = {str(c) for c in group_by} | {str(c) for c in (card.dimensions or [])}
        found.append(Coverage(
            Path(table).as_posix(), agg, norm_value(value),
            {str(k): v for k, v in filters.items()},
            {str(k): v for k, v in base.items()},
            frozenset(breakdown),
        ))
    return found


def is_covered(metric: Metric, table: str, dimension: str, group: str, coverage: Sequence[Coverage]) -> bool:
    for card in coverage:
        if card.table != table or card.agg != metric.agg or card.value != norm_value(metric.value):
            continue
        if metric.target is not None:
            pinned = card.filters.get(metric.value)

            if pinned is None or not same_value(pinned, metric.target):
                continue
        if dimension in card.breakdown:
            return True
        for pins in (card.filters, card.base_filters):
            if dimension in pins and same_value(pins[dimension], group):
                return True
    return False


def next_ids(cards: Sequence[Card], count: int) -> list[str]:
    parsed = [m for m in (re.fullmatch(r"([A-Za-z]+)-(\d+)", c.id) for c in cards) if m]
    if not parsed:
        return [f"HS-{n:03d}" for n in range(1, count + 1)]
    prefixes = Counter(m.group(1) for m in parsed)
    prefix = sorted(prefixes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    numbers = [m.group(2) for m in parsed if m.group(1) == prefix]
    width = max(len(n) for n in numbers)
    start = max(int(n) for n in numbers) + 1
    return [f"{prefix}-{n:0{width}d}" for n in range(start, start + count)]


# --------------------------------------------------------------------------
# Metrics: one per-row number list each, so groups are cheap to score
# --------------------------------------------------------------------------

def numeric_reader(value: str, columns: Sequence[str]) -> Callable[[Row], float | None] | None:
    """Read "Col" or "Col / Col" (also + - *). Returns None for anything else."""
    match = _EXPR_RE.match(value)
    if match is None:
        return None
    left, op, right = match.groups()

    if left not in columns or (right is not None and right not in columns):
        return None

    def read(row: Row) -> float | None:
        a = parse_number(row.get(left, ""))
        if a is None or op is None:
            return a
        b = parse_number(row.get(right, ""))
        if b is None:
            return None
        try:
            result = _OPS[op](a, b)
        except ZeroDivisionError:
            return None
        return result if math.isfinite(result) else None


    return read


def share_targets(
    coverage: Sequence[Coverage], table: str, value: str, rows: Sequence[Row]
) -> list[str]:
    """The values a share metric counts: those existing share cards use, else the most common."""
    targets = {
        str(card.filters[value])
        for card in coverage
        if card.agg == "share" and card.table == table and card.value == norm_value(value) and value in card.filters
    }
    if targets:
        return sorted(targets)
    counts = Counter(
        row.get(value, "").strip() for row in rows

        if row.get(value, "").strip().casefold() not in PLACEHOLDERS
    )
    if not counts:
        return []
    return [sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]]


def build_metrics(
    vocab: dict[str, dict[str, Any]],
    columns: Sequence[str],
    rows: Sequence[Row],
    coverage: Sequence[Coverage],
    table: str,
    notes: list[str],
) -> list[Metric]:
    metrics: list[Metric] = []

    for name, entry in vocab.items():
        spec = METRIC_SPECS.get(name)
        if spec is None:
            notes.append(f"metric {name} skipped: mine.py has no recipe for it")
            continue
        agg = spec.agg
        said = str(entry.get("agg") or "").strip().lower()
        if said and said != spec.agg:
            if spec.kind == "money" and said in NUMERIC_AGGS:
                agg = said  # the vocabulary is the authority on the agg
            else:
                notes.append(f"metric {name}: vocabulary agg {said} does not fit, using {spec.agg}")
        value = str(entry.get("value") or spec.value).strip()
        used = set(re.findall(r"[A-Za-z_]\w*", value))
        if not used <= set(columns):
            notes.append(f"metric {name} skipped: column(s) {', '.join(sorted(used - set(columns)))} not in the CSV")

            continue
        excluded = frozenset(used)

        if spec.kind == "share":
            for target in share_targets(coverage, table, value, rows):
                values = [1.0 if row.get(value, "").strip() == target else 0.0 for row in rows]
                metrics.append(Metric(name, agg, value, "share", "", spec.phrase, target, values, excluded))
            continue
        if spec.kind == "count":
            if value in columns:
                values = [1.0 if row.get(value, "").strip() else None for row in rows]
            else:
                reader = numeric_reader(value, columns)
                if reader is None:
                    notes.append(f"metric {name} skipped: cannot read value {value!r}")
                    continue

                values = [None if reader(row) is None else 1.0 for row in rows]
            metrics.append(Metric(name, agg, value, "count", spec.unit, spec.phrase, None, values, excluded))
            continue
        reader = numeric_reader(value, columns)
        if reader is None:
            notes.append(f"metric {name} skipped: cannot read value {value!r}")
            continue
        metrics.append(Metric(name, agg, value, "money", spec.unit, spec.phrase, None,
                              [reader(row) for row in rows], excluded))
    return metrics


def aggregate(agg: str, values: Sequence[float]) -> float:
    if agg == "median":
        return float(statistics.median(values))
    if agg == "mean":

        return statistics.fmean(values)
    if agg == "sum":
        return math.fsum(values)
    if agg == "count":
        return float(len(values))
    return 100.0 * math.fsum(values) / len(values)  # share


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def group_rows(rows: Sequence[Row], column: str) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        value = row.get(column, "").strip()

        if value.casefold() in PLACEHOLDERS:
            continue
        groups.setdefault(value, []).append(index)
    return dict(sorted(groups.items()))


def score_groups(
    metric: Metric,
    dimension: str,
    groups: dict[str, list[int]],
    whole: float,
    min_rows: int,
    table: str,
    coverage: Sequence[Coverage],
) -> list[GroupScore]:
    measured: list[tuple[str, int, float, int]] = []

    for group, indices in groups.items():
        values = [v for i in indices if (v := metric.row_values[i]) is not None]
        if len(values) < min_rows:
            continue
        measured.append((group, len(indices), aggregate(metric.agg, values), len(values)))
    if not measured:
        return []
    numbers = [m[2] for m in measured]
    # A group's listing count against the whole table's would always be tiny, so
    # counts are compared with the average group of the same dimension.
    baseline = math.fsum(numbers) / len(numbers) if metric.agg == "count" else whole
    high, low = max(numbers), min(numbers)
    ranked = len(measured) >= 2 and high != low
    scores: list[GroupScore] = []
    for group, size, number, used in measured:
        gap = None if baseline == 0 else 100.0 * (number - baseline) / abs(baseline)

        scores.append(GroupScore(
            metric, dimension, display_group(group), size, used, number, baseline, gap,
            ranked and number == high, ranked and number == low, len(measured),
            is_covered(metric, table, dimension, group, coverage),
        ))
    return scores


def keeps(score: GroupScore, min_gap: float) -> bool:
    big_gap = score.gap is not None and abs(score.gap) >= min_gap
    return big_gap or score.is_top or score.is_bottom


def sort_key(score: GroupScore) -> tuple[float, int, str]:
    gap = 0.0 if score.gap is None else abs(score.gap)
    label = f"{score.metric.name}|{score.metric.target or ''}|{score.dimension}|{score.group}"

    return (-gap, -score.size, label)


# --------------------------------------------------------------------------
# Wording
# --------------------------------------------------------------------------

def figure(metric: Metric, number: float, labelled: bool) -> str:
    if metric.kind == "share":
        pct = f"{half_up(number, '0.1')}%"
        return f"{metric.target} share {pct}" if labelled else pct
    whole = f"{half_up(number, '1'):,}"
    if metric.kind == "count":
        return f"{whole} listings" if labelled else whole
    return f"{whole} {metric.unit}" if labelled else whole



def clause(dimension: str, group: str) -> tuple[str | None, str]:
    """A location phrase when one reads naturally, plus the generic "where" form."""
    where = f"where {dimension.replace('_', ' ').lower()} is {group}"
    if dimension == "City":
        return f"in {group}", where
    if dimension == "Compound":
        return f"in the {group} compound", where
    return None, where


def question_for(score: GroupScore) -> str:
    metric = score.metric
    place, where = clause(score.dimension, score.group)
    if metric.kind == "share":
        return f"What share of listings {place or where} are {metric.target}?"

    if metric.kind == "count":
        return f"How many listings are there {place or where}?"
    return f"What is the {metric.phrase} {place or 'for listings ' + where}?"


def headline_for(score: GroupScore) -> str:
    metric = score.metric
    baseline_label = "whole table" if metric.agg != "count" else f"average {score.dimension} group"
    head = figure(metric, score.number, labelled=True)
    if metric.kind != "count":
        head += f" on {score.size:,} listings"
    return (
        f"{head}, {signed_percent(score.gap)} against "
        f"{figure(metric, score.baseline, labelled=False)} for the {baseline_label}"
    )



def why_for(score: GroupScore, min_rows: int, min_gap: float) -> str:
    parts: list[str] = []
    plural = PLURALS.get(score.dimension, f"{score.dimension.replace('_', ' ').lower()} values")
    scope = f"{score.n_groups} {plural} with at least {min_rows:,} listings"
    if score.is_top:
        parts.append(f"highest of {scope}")
    elif score.is_bottom:
        parts.append(f"lowest of {scope}")
    if score.gap is not None and abs(score.gap) >= min_gap:
        percent = abs(int(half_up(score.gap, "1")))
        base = "whole table" if score.metric.agg != "count" else "average group"
        parts.append(f"{percent}% {'above' if score.gap > 0 else 'below'} the {base}")
    return "; ".join(parts)



def recipe_filters(score: GroupScore) -> tuple[dict[str, str], dict[str, str]]:
    metric = score.metric
    if metric.kind == "share" and metric.target is not None:
        # share = rows matching filters / rows matching base_filters, so the
        # group is the denominator and the counted value is the numerator.
        return {metric.value: metric.target}, {score.dimension: score.group}
    return {score.dimension: score.group}, {}


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------

def mine(args: argparse.Namespace) -> Report:
    data_path = args.data or DEFAULT_DATA
    table = display(data_path)

    columns, rows = load_rows(data_path)
    vocab_metrics, vocab_dimensions = load_vocabulary(args.vocabulary or DEFAULT_VOCAB)
    cards = load_cards(args.cards_dir)
    coverage = coverage_from_cards(cards)

    notes: list[str] = []
    sheets, reason = read_sheet_names(args.xlsx or DEFAULT_XLSX)
    xlsx_name = display(args.xlsx or DEFAULT_XLSX)
    if sheets is not None:
        pages, pages_source = sheets, f"workbook {xlsx_name} (sheets: {', '.join(sheets)})"
    else:
        pages = ordered_card_pages(cards)
        why_not = "is absent" if reason == "absent" else "could not be read"
        pages_source = f"existing cards and the default pages because {xlsx_name} {why_not} ({', '.join(pages)})"

    metrics = build_metrics(vocab_metrics, columns, rows, coverage, table, notes)

    dimensions = [d for d in vocab_dimensions if d in columns]
    for missing in (d for d in vocab_dimensions if d not in columns):
        notes.append(f"dimension {missing} skipped: not a column of the CSV")

    wholes: dict[int, float] = {}
    for position, metric in enumerate(metrics):
        usable = [v for v in metric.row_values if v is not None]
        if usable:
            wholes[position] = aggregate(metric.agg, usable)
        else:
            notes.append(f"metric {metric.name} skipped: no usable values")

    scored = covered = 0
    kept: list[GroupScore] = []
    for dimension in dimensions:
        groups = {g: idx for g, idx in group_rows(rows, dimension).items() if len(idx) >= args.min_rows}

        if not groups:
            continue
        for position, metric in enumerate(metrics):
            if position not in wholes or dimension in metric.excluded:
                continue
            for score in score_groups(metric, dimension, groups, wholes[position], args.min_rows, table, coverage):
                # Rank claims above use every qualifying group; only now are
                # covered ones dropped, so "highest of 12" stays true.
                if score.covered:
                    covered += 1
                    continue
                scored += 1
                if keeps(score, args.min_gap):
                    kept.append(score)

    kept.sort(key=sort_key)

    chosen = kept[: args.limit]
    ids = next_ids(cards, len(chosen))
    candidates: list[Candidate] = []
    for rank, (score, card_id) in enumerate(zip(chosen, ids), start=1):
        filters, base_filters = recipe_filters(score)
        candidates.append(Candidate(
            rank=rank, id=card_id, question=question_for(score),
            page=choose_page(pages, score.dimension, score.metric),
            metric=score.metric.name, agg=score.metric.agg, value=score.metric.value,
            filters=filters, base_filters=base_filters,
            headline=headline_for(score), why=why_for(score, args.min_rows, args.min_gap),
            dimension=score.dimension, group=score.group, target=score.metric.target,
            number=round(score.number, 4), baseline=round(score.baseline, 4),
            gap_pct=None if score.gap is None else round(score.gap, 2),
            listings=score.size, rows_used=score.rows_used,
        ))


    card_ids = [c.id for c in cards]
    cards_text = f"{len(cards)} existing cards" + (f" ({card_ids[0]}..{card_ids[-1]})" if card_ids else "")
    summary = {
        "data": table, "rows": len(rows), "vocabulary": display(args.vocabulary or DEFAULT_VOCAB),
        "metrics": len(vocab_metrics), "dimensions": len(vocab_dimensions),
        "existing_cards": len(cards), "pages": pages, "pages_source": pages_source,
        "scored": scored, "already_covered": covered, "kept": len(kept), "shown": len(candidates),
        "min_rows": args.min_rows, "min_gap_pct": args.min_gap, "limit": args.limit,
    }
    header = (
        f"Read {table} ({len(rows):,} rows), {summary['vocabulary']} "
        f"({len(vocab_metrics)} metrics, {len(vocab_dimensions)} dimensions) and {cards_text}; "
        f"pages from {pages_source}. Scored {scored:,} combinations "
        f"({covered:,} more were already covered by a card), {len(kept):,} met the "
        f"{args.min_gap:g}% gap or top/bottom rule, showing {len(candidates)}. "

        f"These are suggestions for a human to review, not cards"
        + (f"; nothing was written to data/cards." if not getattr(args, "out", None) else ".")
    )
    return Report(header, summary, notes, candidates)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def render_markdown(report: Report, stamp: bool) -> str:
    lines = [report.header + (f" <!-- {MARKER} -->" if stamp else ""), ""]
    if report.notes:
        lines += ["Notes: " + "; ".join(report.notes), ""]
    if not report.candidates:
        lines.append("No combination met the thresholds.")
    for c in report.candidates:

        lines += [
            f"### Candidate {c.rank}: {c.question}",
            f"- page: {c.page}",
            f"- metric: {c.metric}, agg: {c.agg}, value: {c.value}",
            f"- filters: {braces(c.filters)}",
        ]
        if c.base_filters:
            lines.append(f"- base_filters: {braces(c.base_filters)}")
        lines += [
            f"- headline: {c.headline}",
            f"- why: {c.why}",
            f"- id: {c.id} (next free id, a suggestion only)",
            "",
        ]
    return "\n".join(lines).rstrip("\n") + "\n"



def render_json(report: Report) -> str:
    payload = {
        "generator": MARKER,
        "note": "suggestions for a human to review, not cards",
        "summary": report.summary,
        "notes": report.notes,
        "candidates": [asdict(c) for c in report.candidates],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def check_output_path(out: Path, cards_dirs: Sequence[Path]) -> None:
    target = out.resolve()
    for directory in cards_dirs:
        root = directory.resolve()

        if (target == root or root in target.parents) and not out.name.startswith("_"):
            raise ToolError(f"refusing {out}: files inside {display(directory)} must start with '_' so load_cards skips them")
    if target.is_dir():
        raise ToolError(f"{out} is a directory")
    if target.exists():
        try:
            head = target.read_text(encoding="utf-8")[:2000]
        except (OSError, UnicodeDecodeError):
            head = ""
        if MARKER not in head:
            raise ToolError(f"refusing to overwrite {out}: it is not a candidates file written by tools/mine.py")


def write_output(out: Path, text: str) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the target and swap in, so an interrupted run leaves the old file.

    fd, tmp_name = tempfile.mkstemp(dir=out.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp_name, out)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(

        prog="mine.py",
        description="Propose candidate insight cards for human review. Never writes a card.",
    )
    parser.add_argument("--min-rows", type=int, default=200, help="smallest group to consider (default 200)")
    parser.add_argument("--min-gap", type=float, default=15.0,
                        help="smallest gap against the whole table, in percent (default 15)")
    parser.add_argument("--limit", type=int, default=12, help="candidates to show (default 12)")
    parser.add_argument("--out", type=Path, help="write here instead of stdout")
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of markdown")
    parser.add_argument("--data", type=Path, help="CSV to mine (default: data/egypt_houses.csv)")
    parser.add_argument("--vocabulary", type=Path, help="vocabulary file (default: data/vocabulary.yaml)")
    parser.add_argument("--cards-dir", type=Path, help="existing cards (default: data/cards)")
    parser.add_argument("--xlsx", type=Path, help="source workbook for page names (default: data/export.xlsx)")
    args = parser.parse_args(argv)
    if args.min_rows < 1 or args.limit < 1 or args.min_gap < 0:
        parser.error("--min-rows and --limit must be at least 1 and --min-gap at least 0")

    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.out:
            check_output_path(args.out, [DEFAULT_CARDS, args.cards_dir or DEFAULT_CARDS])
        report = mine(args)
        text = render_json(report) if args.json else render_markdown(report, stamp=bool(args.out))
        if args.out:
            write_output(args.out, text)
            print(f"wrote {len(report.candidates)} candidates to {args.out}")
        else:
            sys.stdout.write(text)
    except (ToolError, CardError, OSError) as exc:

        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
