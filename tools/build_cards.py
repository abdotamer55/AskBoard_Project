# owner: A | card build and check: re-run every recipe, assert the numbers, write the vector store
"""Card build and check tool.

Every insight card carries a recipe: the query that produces its headline
number. Cards are hand-written, so nothing stops a number from drifting away
from the data after the CSV is refreshed. This tool re-runs each recipe against
the CSV, formats the result the way the cards do, and asserts that the figure
appears in the card's Statement. Evidence lines tagged
"(same recipe, filter Column=Value)" are re-run with that filter substituted
and their leading figure is checked the same way.

It never writes or edits card text. When every check passes it also builds the
card vector store (askboard.embed.build_vectors). A missing embed module or an
embedding failure is reported but never fails the card check.

Exit codes: 0 all checks pass, 1 a card disagrees with the data, 2 usage or

parse error (bad card, missing CSV, unknown agg, unknown column).

Standard library only, no network.
"""
from __future__ import annotations

import argparse
import ast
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
from dataclasses import asdict, dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Callable, Sequence

# The script lives in tools/, so the repo root is not on sys.path by default.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.cards import CardError, load_cards, validate_against_vocabulary  # noqa: E402
from askboard.models import Card  # noqa: E402


DEFAULT_DATA = ROOT / "data" / "egypt_houses.csv"
AGGS = ("median", "mean", "sum", "count", "share")
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"

Row = dict[str, str]
Reader = Callable[[Row], "float | None"]

# Bullets and "1." list markers are stripped before looking for a leading figure.
LIST_MARKER_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
# A figure is a number with optional thousands separators, decimals and a percent
# sign. The lookarounds keep "6th" and "Q3" from being read as figures.
NUMBER_RE = re.compile(r"(?<![\w,.])\d[\d,]*(?:\.\d+)?%?(?!\w)")
# An evidence line points back at the card's recipe in one of three ways:
#   (same recipe, filter City=Sheikh Zayed)   - same query, another filter value
#   (same recipe, no city filter)             - the card's own filter dropped
#   (same recipe with agg=share, filter ...)  - same query, another aggregation
# Anything else is left to the human: a figure with no marker cannot be re-run.
EVIDENCE_RE = re.compile(
    r"\(same recipe"
    r"(?:\s+with\s+agg=(?P<agg>[a-z]+))?"
    r"(?:,\s*(?:filter\s+(?P<spec>[^()]+?)|no\s+(?P<no_column>[A-Za-z_]+)\s+filter))?"
    r"\s*\)",
    re.IGNORECASE,
)
MISSING_TOKENS = {"", "nan", "none", "null", "na", "n/a", "-"}



class ToolError(Exception):
    """Anything that should end the run with exit code 2."""


class RecipeError(ToolError):
    """A recipe that cannot be run: unknown agg, unknown column, bad expression."""


class NoRowsError(ValueError):
    """The recipe's filters matched no usable rows."""


@dataclass(frozen=True)
class Table:
    columns: list[str]
    rows: list[Row]



@dataclass(frozen=True)
class Recipe:
    table: str
    agg: str
    value: str | None
    filters: dict[str, Any]
    base_filters: dict[str, Any]
    group_by: list[str]

    @classmethod
    def from_dict(cls, raw: Any) -> "Recipe":
        if not isinstance(raw, dict):
            raise RecipeError("recipe is not a mapping")
        agg = str(raw.get("agg", "")).strip().lower()

        if agg not in AGGS:
            raise RecipeError(f"unknown agg {raw.get('agg')!r} (expected one of {', '.join(AGGS)})")
        table = raw.get("table")
        if not table:
            raise RecipeError("recipe has no table")
        value = raw.get("value")
        value = None if value is None else str(value).strip() or None
        if agg in ("median", "mean", "sum") and value is None:
            raise RecipeError(f"agg {agg} needs a value")
        group_by = raw.get("group_by") or []
        if isinstance(group_by, str):
            group_by = [group_by]
        return cls(
            table=str(table),
            agg=agg,
            value=value,

            filters=_mapping(raw.get("filters"), "filters"),
            base_filters=_mapping(raw.get("base_filters"), "base_filters"),
            group_by=[str(c) for c in group_by],
        )


@dataclass(frozen=True)
class Computed:
    value: float
    kind: str  # "money", "share" or "count"
    rows_used: int
    rows_skipped: int
    numerator: int | None = None


@dataclass(frozen=True)

class CheckResult:
    card_id: str
    check: str  # "headline" or "evidence:<line number>"
    status: str
    expected: str  # what the card says
    computed: str  # what the data says
    detail: str = ""
    rows_used: int = 0
    rows_skipped: int = 0


@dataclass(frozen=True)
class VectorStatus:
    status: str  # "built", "skipped", "unavailable" or "failed"
    note: str



# --------------------------------------------------------------------------
# Recipe parsing helpers
# --------------------------------------------------------------------------

def _mapping(raw: Any, name: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RecipeError(f"{name} must be a mapping, got {type(raw).__name__}")
    return {str(k): v for k, v in raw.items()}


def _lines(value: Any) -> list[str]:
    if value is None:
        return []

    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return str(value).splitlines()


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def load_table(path: Path) -> Table:
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            columns = list(reader.fieldnames or [])
            rows = [{k: (v or "") for k, v in row.items() if k is not None} for row in reader]
    except FileNotFoundError:
        raise ToolError(f"data file not found: {path}") from None
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise ToolError(f"cannot read {path}: {exc}") from exc
    if not columns:
        raise ToolError(f"{path} has no header row")
    return Table(columns, rows)


def get_table(tables: dict[Path, Table], path: Path) -> Table:
    # Cards usually share one CSV, so read each file once per run.
    if path not in tables:
        tables[path] = load_table(path)
    return tables[path]


def parse_number(text: str) -> float | None:
    cleaned = text.strip().replace(",", "")
    if cleaned.lower() in MISSING_TOKENS:
        return None
    try:
        number = float(cleaned)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


# --------------------------------------------------------------------------
# Value expressions: a column, or arithmetic over columns, never eval()
# --------------------------------------------------------------------------

_BINOPS: dict[type, Callable[[float, float], float]] = {
    ast.Add: operator.add,

    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY: dict[type, Callable[[float], float]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class _SkipRow(Exception):
    """The row has a missing or non-numeric value, or divides by zero."""


def _validate_node(node: ast.AST, names: set[str]) -> None:
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        _validate_node(node.left, names)
        _validate_node(node.right, names)
    elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        _validate_node(node.operand, names)
    elif (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return
    elif isinstance(node, ast.Name):
        names.add(node.id)
    else:
        raise RecipeError(f"unsupported syntax in value expression: {type(node).__name__}")


def _eval_node(node: ast.AST, row: Row) -> float:
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, row)

        right = _eval_node(node.right, row)
        try:
            return _BINOPS[type(node.op)](left, right)
        except ZeroDivisionError:
            raise _SkipRow from None
    if isinstance(node, ast.UnaryOp):
        return _UNARY[type(node.op)](_eval_node(node.operand, row))
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        number = parse_number(row.get(node.id, ""))
        if number is None:
            raise _SkipRow
        return number
    raise _SkipRow  # unreachable after validation, kept so nothing is silently evaluated



def compile_expression(text: str, columns: Sequence[str]) -> Reader:
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise RecipeError(f"cannot parse value expression {text!r}: {exc.msg}") from exc
    names: set[str] = set()
    _validate_node(tree.body, names)
    unknown = sorted(names - set(columns))
    if unknown:
        raise RecipeError(f"unknown column(s) in value {text!r}: {', '.join(unknown)}")

    def read(row: Row) -> float | None:
        try:
            result = _eval_node(tree.body, row)
        except _SkipRow:
            return None
        return result if math.isfinite(result) else None

    return read


def make_reader(value: str | None, columns: Sequence[str], numeric: bool) -> Reader:
    if value is None:
        return lambda row: 1.0  # count with no value: every matching row counts
    if value in columns:
        if numeric:
            return lambda row: parse_number(row.get(value, ""))
        # count on a text column: a row counts when the cell is filled in
        return lambda row: 1.0 if row.get(value, "").strip() else None
    return compile_expression(value, columns)



# --------------------------------------------------------------------------
# Running a recipe
# --------------------------------------------------------------------------

def _same(cell: str, wanted: Any) -> bool:
    left, right = cell.strip(), str(wanted).strip()
    if left == right:
        return True
    # "3" and "3.0" should select the same rows.
    a, b = parse_number(left), parse_number(right)
    return a is not None and b is not None and a == b


def _matches(row: Row, filters: dict[str, Any]) -> bool:
    return all(_same(row.get(column, ""), wanted) for column, wanted in filters.items())



def _require_columns(table: Table, names: Sequence[str]) -> None:
    unknown = [name for name in names if name not in table.columns]
    if unknown:
        raise RecipeError(f"unknown column(s): {', '.join(unknown)}")


def share_base(recipe: Recipe, overrides: dict[str, str] | None = None) -> dict[str, Any]:
    """The population a share is a share of.

    ``base_filters`` is the denominator a card states. A filter that arrives at run
    time (``overrides``) on a column the recipe does not constrain describes the
    slice the question is about - "share of apartments *in Maadi*" - so it narrows
    the denominator as well: the answer is a share of Maadi's listings, not of the
    25,111 rows of the market. A filter that replaces the measured column, or one the
    card wrote itself, only narrows the numerator, so a card whose share is of the
    whole table keeps that meaning.
    """
    params = dict(overrides or {})
    slice_filters = {
        column: value
        for column, value in params.items()
        if column != recipe.value and column not in recipe.filters
    }
    return {**slice_filters, **recipe.base_filters}


def compute(recipe: Recipe, table: Table, overrides: dict[str, str] | None = None) -> Computed:
    filters = {**recipe.filters, **(overrides or {})}
    _require_columns(table, [*filters, *recipe.base_filters])

    if recipe.agg == "share":
        # The numerator is taken inside the base so a share can never exceed 100%,
        # and the base is the slice the recipe asks about (see share_base).
        base_filters = share_base(recipe, overrides)
        base = [row for row in table.rows if _matches(row, base_filters)]
        if not base:
            raise NoRowsError("the share's denominator matched no rows")
        hits = sum(1 for row in base if _matches(row, filters))
        return Computed(100.0 * hits / len(base), "share", len(base), 0, hits)

    picked = [row for row in table.rows if _matches(row, filters)]
    if not picked:
        raise NoRowsError("filters matched no rows")
    read = make_reader(recipe.value, table.columns, numeric=recipe.agg != "count")
    values: list[float] = []
    skipped = 0
    for row in picked:
        number = read(row)
        if number is None:
            skipped += 1
        else:
            values.append(number)

    if not values:
        raise NoRowsError("no row had a usable value")

    if recipe.agg == "count":
        return Computed(float(len(values)), "count", len(values), skipped)
    if recipe.agg == "median":
        result = float(statistics.median(values))
    elif recipe.agg == "mean":
        result = statistics.fmean(values)
    else:
        result = math.fsum(values)
    return Computed(result, "money", len(values), skipped)


# --------------------------------------------------------------------------
# Formatting and matching figures in card text

# --------------------------------------------------------------------------

def _quantize(value: float, places: str) -> Decimal:
    # round() is banker's rounding; cards round half up (22580.65 -> 22,581).
    return Decimal(repr(value)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def accepted_forms(computed: Computed) -> list[str]:
    """Spellings of the computed number a card may legitimately use, best first."""
    if computed.kind == "share":
        return [f"{_quantize(computed.value, '0.1')}%"]
    if computed.kind == "count":
        return [f"{int(round(computed.value)):,}"]
    whole = f"{_quantize(computed.value, '1'):,}"
    forms = [whole]
    two_places = f"{_quantize(computed.value, '0.01'):,.2f}"

    if two_places not in forms:
        forms.append(two_places)
    return forms


def describe(computed: Computed) -> str:
    shown = accepted_forms(computed)[0]
    if computed.kind == "money" and computed.value != int(computed.value):
        return f"{shown} (raw {computed.value:.2f})"
    return shown


def figures_in(text: str) -> list[str]:
    return [token.rstrip(",") for token in NUMBER_RE.findall(text)]



def contains_figure(text: str, figure: str) -> bool:
    pattern = r"(?<![\d,.])" + re.escape(figure) + r"(?!\d|[,.]\d)"
    return re.search(pattern, text) is not None


def leading_figure(text: str) -> str | None:
    match = NUMBER_RE.search(LIST_MARKER_RE.sub("", text, count=1))
    return match.group(0).rstrip(",") if match else None


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------

def check_headline(card: Card, recipe: Recipe, table: Table) -> CheckResult:
    try:
        computed = compute(recipe, table)
    except NoRowsError as exc:
        return CheckResult(card.id, "headline", FAIL, ", ".join(figures_in(card.statement)) or "-", "-", str(exc))
    for form in accepted_forms(computed):
        if contains_figure(card.statement, form):
            return CheckResult(
                card.id, "headline", PASS, form, describe(computed),
                rows_used=computed.rows_used, rows_skipped=computed.rows_skipped,
            )
    found = ", ".join(figures_in(card.statement)) or "no figure"
    return CheckResult(
        card.id, "headline", FAIL, found, describe(computed),
        "computed figure not found in Statement",
        computed.rows_used, computed.rows_skipped,
    )



def _parse_filter_spec(spec: str) -> dict[str, str] | None:
    parts = re.split(r",\s*(?=[^=,]+=)", spec.strip())
    pairs: dict[str, str] = {}
    for part in parts:
        column, sep, value = part.partition("=")
        if not sep or not column.strip() or not value.strip():
            return None
        pairs[column.strip()] = value.strip()
    return pairs


def check_evidence_line(card: Card, number: int, line: str, recipe: Recipe, table: Table) -> CheckResult:
    check = f"evidence:{number}"
    match = EVIDENCE_RE.search(line)
    if match is None:
        return CheckResult(card.id, check, SKIP, "-", "-", "no recipe marker")
    overrides = dict(recipe.filters)
    agg = recipe.agg
    if match.group("agg"):
        agg = match.group("agg").strip().lower()
        if agg not in AGGS:
            return CheckResult(card.id, check, SKIP, "-", "-", f"unknown agg {agg!r} in the marker")
    if match.group("no_column"):
        dropped = match.group("no_column").strip()
        overrides = {
            column: value
            for column, value in overrides.items()
            if column.casefold() != dropped.casefold()
        }
    if match.group("spec"):
        parsed = _parse_filter_spec(match.group("spec"))
        if parsed is None:
            return CheckResult(card.id, check, SKIP, "-", "-", f"cannot parse filter {match.group('spec')!r}")
        overrides.update(parsed)
    unknown = [column for column in overrides if column not in table.columns]
    if unknown:
        return CheckResult(card.id, check, SKIP, "-", "-", f"unknown column {', '.join(unknown)}")

    runnable = replace(recipe, agg=agg, filters=overrides)
    try:
        computed = compute(runnable, table)
    except NoRowsError as exc:
        return CheckResult(card.id, check, FAIL, ", ".join(figures_in(line)) or "-", "-", str(exc))

    forms = accepted_forms(computed)
    if computed.kind == "share" and computed.numerator is not None:
        forms.append(f"{computed.numerator:,}")  # "9,863 listings, 39.3%" style lead-ins
    # The figure the card states can sit anywhere before the marker: HS-003's line
    # reads "cheapest city above 800 listings: 11,310 EGP per m2", and the first
    # number in it is not the recipe's output.
    before = LIST_MARKER_RE.sub("", line[: match.start()], count=1)
    primary = accepted_forms(computed)[0]
    on_line = figures_in(before) or figures_in(line[match.end() :])
    # The headline figure wins over the row count when a line carries both.
    found = [primary] if primary in on_line else [figure for figure in on_line if figure in forms]
    status = PASS if found else FAIL
    return CheckResult(
        card.id,
        check,
        status,
        found[0] if found else (", ".join(figures_in(before)) or "-"),
        describe(computed),
        f"filter {_describe_overrides(recipe, overrides)}",
        computed.rows_used,
        computed.rows_skipped,
    )


def _describe_overrides(recipe: Recipe, overrides: dict[str, Any]) -> str:
    """The filter set the check ran with, written the way the cards write it."""
    if not overrides:
        return "none (whole table)"
    return ", ".join(f"{column}={value}" for column, value in overrides.items())


def check_card(card: Card, tables: dict[Path, Table], data_override: Path | None) -> list[CheckResult]:
    try:
        recipe = Recipe.from_dict(card.recipe)
        table = get_table(tables, data_override or ROOT / recipe.table)
        if recipe.group_by:
            # No card uses group_by yet and its headline is not a single number.

            return [CheckResult(card.id, "headline", SKIP, "-", "-", "group_by recipes are not checked")]
        results = [check_headline(card, recipe, table)]
        for number, line in enumerate(_lines(card.evidence), start=1):
            if not line.strip() or not LIST_MARKER_RE.match(line) and not figures_in(line):
                continue  # a heading or a blank line is not a figure
            results.append(check_evidence_line(card, number, line, recipe, table))
        return results
    except RecipeError as exc:
        raise RecipeError(f"{card.id}: {exc}") from exc


def run_checks(cards: Sequence[Card], data_override: Path | None) -> list[CheckResult]:
    tables: dict[Path, Table] = {}
    results: list[CheckResult] = []
    for card in cards:
        results.extend(check_card(card, tables, data_override))
    return results


# A skip is a check with nothing to compare, never a pass. The plain reasons are
# printed under the summary so a reviewer does not have to read this file to know
# why a number is not 36 out of 36.
_SKIP_PLAIN = {
    "no recipe marker": (
        'an evidence line with no "(same recipe, ...)" marker, so there is no recipe to re-run'
    ),
    "group_by recipes are not checked": (
        "a card whose recipe has a group_by, so its headline is not a single number"
    ),
}


def skip_note(results: Sequence[CheckResult]) -> str:
    """One line under the summary: how many checks were skipped, and why.

    The tool re-runs a recipe it was given. An evidence line that does not point
    back at the card's recipe gives it nothing to run, and it will not invent a
    query for one, so the line is skipped by design and stays the card author's
    to defend. ``--verbose`` prints each skipped check with its own reason.
    """
    counts: dict[str, int] = {}
    for result in results:
        if result.status != SKIP:
            continue
        reason = _SKIP_PLAIN.get(result.detail, result.detail or "no reason given")
        counts[reason] = counts.get(reason, 0) + 1
    if not counts:
        return ""
    parts = "; ".join(
        f"{count} {'check' if count == 1 else 'checks'}: {reason}"
        for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )
    return f"skipped by design, not passes, nothing to compare: {parts}. --verbose lists each one."


def summarise(cards: Sequence[Card], results: Sequence[CheckResult]) -> dict[str, int]:
    return {
        "cards": len(cards),
        "checks": len(results),
        "pass": sum(r.status == PASS for r in results),
        "fail": sum(r.status == FAIL for r in results),
        "skipped": sum(r.status == SKIP for r in results),
    }



# --------------------------------------------------------------------------
# Vector store
# --------------------------------------------------------------------------

def build_vector_store(cards: Sequence[Card]) -> VectorStatus:
    # embed.py is a one-line stub on main, so import it only when needed and
    # keep any failure here from touching the card check.
    try:
        from askboard import embed

        path = embed.VECTORS_PATH
        payload = embed.build_vectors(list(cards))
    except (ImportError, AttributeError) as exc:
        return VectorStatus("unavailable", f"vectors: skipped, askboard/embed.py is not ready ({exc})")

    except Exception as exc:  # a provider error must not hide the card result
        return VectorStatus("failed", f"vectors: not built ({type(exc).__name__}: {exc})")
    model = payload.get("model") if isinstance(payload, dict) else None
    dim = payload.get("dim") if isinstance(payload, dict) else None
    detail = f" (model {model}, dim {dim})" if model else ""
    return VectorStatus("built", f"vectors: wrote {len(cards)} cards to {path}{detail}")


# --------------------------------------------------------------------------
# xlsx extract (stdlib only: an xlsx file is a zip of XML parts)
# --------------------------------------------------------------------------

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Za-z]+", ref)
    if letters is None:
        raise ToolError(f"bad cell reference {ref!r}")

    index = 0
    for char in letters.group(0).upper():
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    for item in root.findall(f"{_NS}si"):
        # Plain strings use <t>; rich text splits into <r><t>. Phonetic runs are ignored.
        parts = item.findall(f"{_NS}t") + item.findall(f"{_NS}r/{_NS}t")
        strings.append("".join(part.text or "" for part in parts))
    return strings



def _plain_number(text: str) -> str:
    # Excel stores 2750000 as "2750000" or "2.75E6"; the CSV should read 2750000.
    try:
        number = float(text)
    except ValueError:
        return text
    if math.isfinite(number) and number.is_integer() and abs(number) < 1e15:
        return str(int(number))
    return text.strip()


def _cell_text(cell: ET.Element, shared: list[str]) -> str:
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(part.text or "" for part in cell.iter(f"{_NS}t"))
    raw = cell.find(f"{_NS}v")
    text = (raw.text or "") if raw is not None else ""
    if kind == "s":
        try:
            return shared[int(text)]
        except (ValueError, IndexError):
            raise ToolError(f"bad shared string index {text!r}") from None
    if kind == "b":
        return "True" if text.strip() == "1" else "False"
    if kind == "e":
        return ""  # error cells (#N/A, #DIV/0!) count as missing
    if kind == "str":
        return text
    return _plain_number(text) if text.strip() else ""



def read_xlsx_rows(path: Path) -> list[list[str]]:
    try:
        archive = zipfile.ZipFile(path)
    except FileNotFoundError:
        raise ToolError(f"workbook not found: {path}") from None
    except (zipfile.BadZipFile, OSError) as exc:
        raise ToolError(f"cannot open workbook {path}: {exc}") from exc
    with archive:
        if "xl/worksheets/sheet1.xml" not in archive.namelist():
            raise ToolError(f"{path} has no xl/worksheets/sheet1.xml")
        shared = _shared_strings(archive)
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    rows: list[list[str]] = []
    for row_el in root.iter(f"{_NS}row"):
        cells: dict[int, str] = {}

        for cell in row_el.findall(f"{_NS}c"):
            ref = cell.get("r")
            # Cells without a reference follow the previous one.
            index = _column_index(ref) if ref else len(cells)
            cells[index] = _cell_text(cell, shared)
        if not any(text.strip() for text in cells.values()):
            continue
        rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    if not rows:
        raise ToolError(f"{path} has no rows")
    return rows


def write_csv_extract(rows: list[list[str]], target: Path) -> int:
    header = rows[0]
    width = len(header)

    body = [(row + [""] * width)[:width] for row in rows[1:]]
    target.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the target and swap in, so an interrupted run keeps the old CSV.
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(body)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return len(body)



# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="build_cards.py",
        description="Re-run every card recipe against the CSV, assert the numbers, build the vector store.",
    )
    parser.add_argument("--cards-dir", type=Path, help="directory of card files (default: data/cards)")
    parser.add_argument("--data", type=Path, help="CSV to run every recipe on (default: each card's own table)")
    parser.add_argument("--check", action="store_true", help="check only; write nothing")
    parser.add_argument("--no-vectors", action="store_true", help="check the cards but do not build vectors")
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of the report")
    parser.add_argument("--verbose", action="store_true", help="show row counts on every line")
    parser.add_argument("--from-xlsx", type=Path, metavar="PATH",

                        help="rewrite the CSV extract from this workbook before checking")
    args = parser.parse_args(argv)
    if args.from_xlsx and args.check:
        parser.error("--from-xlsx writes the CSV, so it cannot be combined with --check")
    return args


def format_line(result: CheckResult, verbose: bool) -> str:
    line = (
        f"{result.card_id:<8}{result.check:<13}{result.status:<5}"
        f"card={result.expected}  data={result.computed}"
    )
    extras = []
    if result.detail:
        extras.append(result.detail)
    if verbose or result.rows_skipped:
        extras.append(f"rows={result.rows_used:,} skipped={result.rows_skipped:,}")
    return line + (f"  [{'; '.join(extras)}]" if extras else "")


def vector_decision(args: argparse.Namespace, summary: dict[str, int]) -> str | None:
    """Return why vectors are not built, or None when they should be."""
    if args.check:
        return "vectors: not written (--check)"
    if args.no_vectors:
        return "vectors: skipped (--no-vectors)"
    if summary["fail"]:
        return "vectors: not built while cards disagree with the data"
    return None


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        xlsx_note = ""
        if args.from_xlsx:
            target = args.data or DEFAULT_DATA
            count = write_csv_extract(read_xlsx_rows(args.from_xlsx), target)
            xlsx_note = f"xlsx: wrote {count:,} data rows to {target}"
        cards = load_cards(args.cards_dir)
        if not cards:
            raise ToolError("no cards found")
        validate_against_vocabulary(cards)
        results = run_checks(cards, args.data)
    except (CardError, ToolError, ET.ParseError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


    summary = summarise(cards, results)
    reason = vector_decision(args, summary)
    vectors = VectorStatus("skipped", reason) if reason else build_vector_store(cards)

    if args.json:
        payload = {
            "summary": summary,
            "checks": [asdict(r) for r in results],
            "vectors": asdict(vectors),
            "xlsx": xlsx_note or None,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if xlsx_note:
            print(xlsx_note)
        for result in results:
            if result.status == SKIP and not args.verbose:
                continue  # the summary still counts them
            print(format_line(result, args.verbose))
        print(
            f"{summary['cards']} cards, {summary['checks']} checks, {summary['pass']} pass, "
            f"{summary['fail']} fail, {summary['skipped']} skipped"
        )
        note = skip_note(results)
        if note:
            print(note)
        print(vectors.note)
    return 1 if summary["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
