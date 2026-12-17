# owner: A | the candidate miner: thresholds, real numbers, and it never writes a card
"""Tests for tools/mine.py.

The miner only suggests, so what matters is that the suggestions are honest: the
thresholds it advertises are the ones it applies, the number it prints is the
number the data gives, a combination a card already covers is dropped, and it
cannot be talked into writing anything into a card directory.

Everything runs offline against a small CSV written into a temporary directory,
plus one run on `fixtures/sales_fixture.csv` so the real fixture keeps working.
"""

from __future__ import annotations

import contextlib
import io
import json
import statistics
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.cards import load_cards  # noqa: E402
from tools import mine as mn  # noqa: E402

CARD_TEMPLATE = """---
id: {id}
project: egypt_houses
page: Pricing
metric: median_price_egp
date_range: test snapshot
source: test fixture
dimensions: {dimensions}
recipe:
  table: {table}
  agg: median
  value: Price
  filters: {filters}
  base_filters: {{}}
  group_by: []
---

## Statement
A test card, so the miner has something it may consider already covered.

## Evidence
- Median asking price: 1,000 EGP

## Method
Median of Price over the rows the filter selects.

## So what
It exists to be covered, not to be right.
"""


def city_rows() -> str:
    lines = ["City,Type,Price,Area,Payment_Option"]
    for city, price in (("A", 100), ("B", 1000), ("C", 500), ("D", 800)):
        for _ in range(3):
            lines.append(f"{city},Apartment,{price},10,Cash")
    return "\n".join(lines) + "\n"


class TempProject:
    """A CSV and an (optionally empty) card directory in a temporary directory."""

    def __init__(self, cards: dict[str, str] | None = None, csv_text: str = city_rows()) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        self.data = self.root / "data.csv"
        self.data.write_text(csv_text, encoding="utf-8")
        self.cards = self.root / "cards"
        self.cards.mkdir()
        # mine() reads the card directory, so there is always at least one card.
        # This one is about another table, so it covers nothing in this run.
        default = {
            "TS-000.md": CARD_TEMPLATE.format(
                id="TS-000", table="data/elsewhere.csv", filters="{}", dimensions="[]"
            )
        }
        for name, text in (cards if cards is not None else default).items():
            (self.cards / name).write_text(text, encoding="utf-8")

    def __enter__(self) -> "TempProject":
        return self

    def __exit__(self, *exc) -> None:
        self._dir.cleanup()

    def run(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mn.main(
                ["--data", str(self.data), "--cards-dir", str(self.cards), *argv]
            )
        return code, out.getvalue(), err.getvalue()

    def snapshot(self) -> list[tuple[str, int]]:
        return sorted(
            (path.relative_to(self.root).as_posix(), path.stat().st_size)
            for path in self.root.rglob("*")
            if path.is_file()
        )


def candidates_from(out: str) -> list[dict]:
    return json.loads(out)["candidates"]


def recompute(row: dict, rows: list[dict]) -> float:
    """The number a candidate claims, recomputed here without the tool's code."""
    def same(cell: str, wanted) -> bool:
        if cell == str(wanted):
            return True
        try:
            return float(cell) == float(wanted)
        except (TypeError, ValueError):
            return False

    chosen = [
        item
        for item in rows
        if all(same(item.get(column, ""), value) for column, value in (row["filters"] or {}).items())
    ]
    if row["agg"] == "share":
        base = [
            item
            for item in rows
            if all(
                same(item.get(column, ""), value)
                for column, value in (row["base_filters"] or {}).items()
            )
        ]
        hits = sum(1 for item in base if item in chosen)
        return 100.0 * hits / len(base)
    value = row["value"]
    numbers = []
    for item in chosen:
        parts = [part.strip() for part in value.replace("/", " / ").split()]
        total = float(item[parts[0]])
        for operator, column in zip(parts[1::2], parts[2::2]):
            other = float(item[column])
            total = total / other if operator == "/" else total * other
        numbers.append(total)
    if row["agg"] == "median":
        return statistics.median(numbers)
    if row["agg"] == "mean":
        return statistics.fmean(numbers)
    if row["agg"] == "sum":
        return sum(numbers)
    return float(len(numbers))


def read_rows(path: Path) -> list[dict]:
    import csv

    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class RowTests(unittest.TestCase):
    """Reading the CSV, and the errors a human can act on."""

    def test_a_missing_file_is_a_tool_error(self):
        with self.assertRaises(mn.ToolError):
            mn.load_rows(Path("/nope/not-here.csv"))

    def test_a_file_with_no_rows_is_a_tool_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.csv"
            path.write_text("City,Price\n", encoding="utf-8")
            with self.assertRaises(mn.ToolError):
                mn.load_rows(path)

    def test_rows_and_columns(self):
        with TempProject() as project:
            columns, rows = mn.load_rows(project.data)
        self.assertIn("City", columns)
        self.assertEqual(len(rows), 12)


class AggregateTests(unittest.TestCase):
    def test_the_five_aggregations(self):
        values = [100.0, 500.0, 800.0, 1000.0]
        self.assertEqual(mn.aggregate("median", values), 650.0)
        self.assertEqual(mn.aggregate("mean", values), 600.0)
        self.assertEqual(mn.aggregate("sum", values), 2400.0)
        self.assertEqual(mn.aggregate("count", values), 4.0)
        self.assertEqual(mn.aggregate("share", [1.0, 0.0, 0.0, 0.0]), 25.0)

    def test_figures_are_formatted_the_way_the_cards_write_them(self):
        money = mn.Metric("median_price_egp", "median", "Price", "money", "EGP", "median price",
                          None, [], frozenset())
        share = mn.Metric("unit_type_share_pct", "share", "Type", "share", "", "share",
                          "Apartment", [], frozenset())
        count = mn.Metric("listing_count", "count", "Price", "count", "listings",
                          "number of listings", None, [], frozenset())
        self.assertEqual(mn.figure(money, 1000.0, labelled=True), "1,000 EGP")
        self.assertEqual(mn.figure(money, 22580.65, labelled=True), "22,581 EGP")
        self.assertEqual(mn.figure(share, 31.96, labelled=True), "Apartment share 32.0%")
        self.assertEqual(mn.figure(count, 8794.0, labelled=True), "8,794 listings")


class ScoreTests(unittest.TestCase):
    """Which groups are worth proposing, and why."""

    def metric(self, values: list[float | None], agg: str = "median") -> mn.Metric:
        return mn.Metric("median_price_egp", agg, "Price", "money", "EGP", "median price",
                         None, values, frozenset({"Price"}))

    def test_small_groups_are_dropped(self):
        rows = [{"City": "A"}] * 2 + [{"City": "B"}] * 5
        groups = mn.group_rows(rows, "City")
        scores = mn.score_groups(self.metric([100.0, 100.0, 900.0, 900.0, 900.0, 900.0, 900.0]),
                                 "City", groups, 900.0, 3, "t.csv", [])
        self.assertEqual([s.group for s in scores], ["B"])

    def test_top_and_bottom_are_marked(self):
        rows = [{"City": city} for city in ("A", "A", "B", "B", "C", "C")]
        groups = mn.group_rows(rows, "City")
        scores = mn.score_groups(
            self.metric([100.0, 100.0, 500.0, 500.0, 1000.0, 1000.0]),
            "City", groups, 500.0, 2, "t.csv", [],
        )
        flags = {s.group: (s.is_top, s.is_bottom) for s in scores}
        self.assertEqual(flags, {"A": (False, True), "B": (False, False), "C": (True, False)})

    def test_a_count_is_compared_with_the_average_group_not_the_whole_table(self):
        rows = [{"City": city} for city in ("A", "A", "B", "B", "B", "B")]
        groups = mn.group_rows(rows, "City")
        scores = mn.score_groups(self.metric([1.0] * 6, agg="count"), "City", groups, 6.0, 2,
                                 "t.csv", [])
        # 2 and 4 listings against the whole table would be -67% and -33%; against
        # the average group (3) they are -33% and +33%.
        gaps = {s.group: round(s.gap, 2) for s in scores}
        self.assertEqual(gaps, {"A": -33.33, "B": 33.33})

    def test_keeps_honours_the_gap_or_the_extremes(self):
        def score(gap, top=False, bottom=False):
            metric = self.metric([1.0])
            return mn.GroupScore(metric, "City", "A", 3, 3, 1.0, 1.0, gap, top, bottom, 3, False)

        self.assertTrue(mn.keeps(score(20.0), 15.0))
        self.assertFalse(mn.keeps(score(5.0), 15.0))
        self.assertTrue(mn.keeps(score(5.0, top=True), 15.0))
        self.assertTrue(mn.keeps(score(5.0, bottom=True), 15.0))
        self.assertFalse(mn.keeps(score(None), 15.0))
        self.assertTrue(mn.keeps(score(None, top=True), 15.0))


class OutputPathTests(unittest.TestCase):
    """Where the miner may and may not write."""

    def test_a_file_inside_a_card_directory_must_start_with_an_underscore(self):
        with TempProject() as project:
            with self.assertRaises(mn.ToolError):
                mn.check_output_path(project.cards / "candidates.md", [project.cards])
            mn.check_output_path(project.cards / "_candidates.md", [project.cards])

    def test_it_refuses_to_overwrite_a_file_it_did_not_write(self):
        with TempProject() as project:
            target = project.root / "notes.md"
            target.write_text("# my notes\n", encoding="utf-8")
            with self.assertRaises(mn.ToolError):
                mn.check_output_path(target, [project.cards])
            target.write_text(f"# candidates <!-- {mn.MARKER} -->\n", encoding="utf-8")
            mn.check_output_path(target, [project.cards])

    def test_a_directory_is_refused(self):
        with TempProject() as project:
            with self.assertRaises(mn.ToolError):
                mn.check_output_path(project.root, [project.cards])


class RunTests(unittest.TestCase):
    """The whole run: thresholds, real numbers, and nothing written."""

    def test_the_thresholds_it_advertises_are_the_ones_it_applies(self):
        with TempProject() as project:
            code, out, _ = project.run("--min-rows", "2", "--limit", "50", "--json")
        self.assertEqual(code, 0)
        medians = {
            c["group"] for c in candidates_from(out)
            if c["metric"] == "median_price_egp" and c["dimension"] == "City"
        }
        self.assertEqual(medians, {"A", "B", "C", "D"})
        self.assertTrue(all(c["dimension"] == "City" for c in candidates_from(out)))

    def test_a_high_gap_threshold_leaves_only_the_extremes(self):
        with TempProject() as project:
            code, out, _ = project.run("--min-rows", "2", "--min-gap", "30", "--limit", "50", "--json")
        self.assertEqual(code, 0)
        groups = {
            c["group"] for c in candidates_from(out)
            if c["metric"] == "median_price_egp"
        }
        # A is the lowest and B the highest; C and D only qualified on their gap.
        self.assertEqual(groups, {"A", "B"})

    def test_a_high_row_threshold_leaves_nothing(self):
        with TempProject() as project:
            code, out, _ = project.run("--min-rows", "4", "--limit", "50")
        self.assertEqual(code, 0)
        self.assertIn("No combination met the thresholds.", out)

    def test_the_limit_caps_what_is_shown(self):
        with TempProject() as project:
            code, out, _ = project.run("--min-rows", "2", "--limit", "3", "--json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(len(payload["candidates"]), 3)
        self.assertGreater(payload["summary"]["kept"], 3)

    def test_the_numbers_match_a_direct_recomputation(self):
        with TempProject() as project:
            code, out, _ = project.run("--min-rows", "2", "--limit", "50", "--json")
            rows = read_rows(project.data)
        self.assertEqual(code, 0)
        candidates = candidates_from(out)
        self.assertTrue(candidates)
        for candidate in candidates:
            with self.subTest(candidate=candidate["question"]):
                # mine.py rounds the number it reports to four decimals so the JSON
                # is stable, so the comparison is to three places, not exact.
                self.assertAlmostEqual(
                    candidate["number"], recompute(candidate, rows), places=3
                )

    def test_the_headline_carries_the_same_number(self):
        with TempProject() as project:
            _, out, _ = project.run("--min-rows", "2", "--limit", "50", "--json")
        for candidate in candidates_from(out):
            with self.subTest(candidate=candidate["question"]):
                figure = mn.figure(
                    mn.Metric("median_price_egp", candidate["agg"], candidate["value"], "money",
                              "EGP", "median price", None, [], frozenset()),
                    candidate["number"], labelled=False,
                )
                self.assertIn(figure, candidate["headline"])

    def test_a_combination_a_card_covers_is_dropped(self):
        with TempProject() as project:
            _, without, _ = project.run("--min-rows", "2", "--limit", "50", "--json")
            card = CARD_TEMPLATE.format(
                id="TS-001", table=str(project.data), filters="{City: B}", dimensions="[]"
            )
            (project.cards / "TS-001.md").write_text(card, encoding="utf-8")
            _, with_card, _ = project.run("--min-rows", "2", "--limit", "50", "--json")
        before = candidates_from(without)
        after = candidates_from(with_card)
        self.assertIn(("median_price_egp", "B"), {(c["metric"], c["group"]) for c in before})
        self.assertNotIn(("median_price_egp", "B"), {(c["metric"], c["group"]) for c in after})
        self.assertEqual(len(after), len(before) - 1)
        self.assertEqual(json.loads(with_card)["summary"]["already_covered"], 1)

    def test_nothing_is_written_into_the_card_directory(self):
        with TempProject() as project:
            card = CARD_TEMPLATE.format(
                id="TS-001", table=str(project.data), filters="{City: B}", dimensions="[]"
            )
            (project.cards / "TS-001.md").write_text(card, encoding="utf-8")
            before = project.snapshot()
            code, out, _ = project.run("--min-rows", "2", "--limit", "5")
            after = project.snapshot()
            self.assertEqual(code, 0)
            self.assertEqual(before, after)
            self.assertEqual(
                sorted(p.name for p in project.cards.iterdir()), ["TS-000.md", "TS-001.md"]
            )
            self.assertIn("nothing was written to data/cards", out)

    def test_out_writes_a_candidates_file_and_leaves_the_cards_alone(self):
        with TempProject() as project:
            target = project.root / "review" / "candidates.md"
            before = project.snapshot()
            code, out, _ = project.run("--min-rows", "2", "--limit", "5", "--out", str(target))
            after = project.snapshot()
            written = target.read_text(encoding="utf-8") if target.exists() else ""
        self.assertEqual(code, 0)
        self.assertIn(f"wrote 5 candidates to {target}", out)
        self.assertIn(mn.MARKER, written)
        self.assertEqual(written.count("### Candidate"), 5)
        # Only the review file is new; the card directory is untouched.
        self.assertEqual(
            [path for path, _ in after if "cards/" in path],
            [path for path, _ in before if "cards/" in path],
        )

    def test_out_inside_the_card_directory_needs_an_underscore(self):
        with TempProject() as project:
            target = project.cards / "candidates.md"
            code, _, err = project.run("--min-rows", "2", "--out", str(target))
            self.assertEqual(code, 2)
            self.assertIn("must start with '_'", err)
            self.assertFalse(target.exists())

            allowed = project.cards / "_candidates.md"
            code, _, err = project.run("--min-rows", "2", "--out", str(allowed))
            self.assertEqual((code, err), (0, ""))
            self.assertTrue(allowed.exists())
            # load_cards skips it, so the card set is unchanged.
            self.assertEqual(len(load_cards(project.cards)), 1)

    def test_two_runs_print_the_same_thing(self):
        with TempProject() as project:
            _, first, _ = project.run("--min-rows", "2", "--limit", "50")
            _, second, _ = project.run("--min-rows", "2", "--limit", "50")
        self.assertEqual(first, second)

    def test_a_missing_data_file_is_a_usage_error(self):
        with TempProject() as project:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mn.main(["--data", str(project.root / "nope.csv"),
                                "--cards-dir", str(project.cards)])
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())


class RealFixtureTests(unittest.TestCase):
    """The fixture the other lanes use still mines, and its numbers still hold."""

    def test_the_sales_fixture_mines_and_its_numbers_recompute(self):
        fixture = ROOT / "fixtures" / "sales_fixture.csv"
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mn.main(["--data", str(fixture), "--cards-dir", str(ROOT / "data" / "cards"),
                            "--min-rows", "2", "--limit", "3", "--json"])
        self.assertEqual((code, err.getvalue()), (0, ""))
        payload = json.loads(out.getvalue())
        self.assertLessEqual(len(payload["candidates"]), 3)
        rows = read_rows(fixture)
        for candidate in payload["candidates"]:
            with self.subTest(candidate=candidate["question"]):
                # mine.py rounds the number it reports to four decimals so the JSON
                # is stable, so the comparison is to three places, not exact.
                self.assertAlmostEqual(
                    candidate["number"], recompute(candidate, rows), places=3
                )


if __name__ == "__main__":
    unittest.main()
