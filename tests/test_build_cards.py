# owner: A | the card build check: recipes against the data, skips counted, vectors reported
"""Tests for tools/build_cards.py.

The point of the tool is that a card and its number cannot drift apart without
somebody noticing, so the tests are about that: a figure that matches the data
passes, the same figure edited by one digit fails, the figures that no single
recipe can produce are reported as skipped and counted, and the vector step
reports what happened instead of taking the run down with it.

Everything here runs offline against a small CSV written into a temporary
directory, except the last test, which runs the real cards against the real
extract because that is the check that would catch a card drifting on main.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard import embed  # noqa: E402
from askboard.cards import load_cards  # noqa: E402
from askboard.models import Card  # noqa: E402
from tools import build_cards as bc  # noqa: E402

CSV_TEXT = """City,Type,Price,Area,Payment_Option
A,Apartment,100,10,Cash
A,Apartment,200,10,Cash
B,Apartment,300,10,Installment
B,Apartment,400,20,Installment
C,Apartment,1000,10,Cash
"""

CARD_TEMPLATE = """---
id: {id}
project: egypt_houses
page: Overview
metric: median_price_egp
date_range: test snapshot
source: test fixture
dimensions: {dimensions}
recipe:
  table: data/egypt_houses.csv
  agg: {agg}
  value: {value}
  filters: {filters}
  base_filters: {base_filters}
  group_by: {group_by}
---

## Statement
{statement}

## Evidence
{evidence}

## Method
Median of Price over the rows the filters select.

## So what
A test card, written so the build check has something to check.
"""


def card_text(
    card_id: str = "TS-001",
    statement: str = "The median asking price is 300 EGP.",
    evidence: str = "- Median asking price, all listings: 300 EGP",
    agg: str = "median",
    value: str = "Price",
    filters: str = "{}",
    base_filters: str = "{}",
    group_by: str = "[]",
    dimensions: str = "[]",
) -> str:
    return CARD_TEMPLATE.format(
        id=card_id,
        statement=statement,
        evidence=evidence,
        agg=agg,
        value=value,
        filters=filters,
        base_filters=base_filters,
        group_by=group_by,
        dimensions=dimensions,
    )


class TempProject:
    """A card directory and a CSV in a temporary directory."""

    def __init__(self, cards: dict[str, str] | None = None, csv_text: str = CSV_TEXT) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        self.data = self.root / "data.csv"
        self.data.write_text(csv_text, encoding="utf-8")
        self.cards = self.root / "cards"
        self.cards.mkdir()
        for name, text in (cards if cards is not None else {"TS-001.md": card_text()}).items():
            (self.cards / name).write_text(text, encoding="utf-8")

    def __enter__(self) -> "TempProject":
        return self

    def __exit__(self, *exc) -> None:
        self._dir.cleanup()

    def table(self) -> bc.Table:
        return bc.load_table(self.data)

    def cards_list(self) -> list[Card]:
        return load_cards(self.cards)

    def run(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bc.main(["--cards-dir", str(self.cards), *argv])
        return code, out.getvalue(), err.getvalue()


class ComputeTests(unittest.TestCase):
    """The recipe runner: the numbers a card is checked against."""

    def setUp(self):
        self.project = TempProject()
        self.addCleanup(self.project.__exit__)
        self.table = self.project.table()

    def recipe(self, **overrides) -> bc.Recipe:
        raw = {
            "table": "data/egypt_houses.csv",
            "agg": "median",
            "value": "Price",
            "filters": {},
            "group_by": [],
        }
        raw.update(overrides)
        return bc.Recipe.from_dict(raw)

    def test_the_five_aggregations(self):
        cases = {
            "median": 300.0,
            "mean": 400.0,
            "sum": 2000.0,
            "count": 5.0,
        }
        for agg, expected in cases.items():
            with self.subTest(agg=agg):
                self.assertAlmostEqual(bc.compute(self.recipe(agg=agg), self.table).value, expected)

    def test_share_counts_inside_the_base(self):
        # The numerator is taken inside the base, so a share can never exceed 100%.
        whole = bc.compute(self.recipe(agg="share", value="Type", filters={"City": "A"}), self.table)
        self.assertAlmostEqual(whole.value, 40.0)
        self.assertEqual((whole.kind, whole.numerator, whole.rows_used), ("share", 2, 5))

        pinned = bc.compute(
            self.recipe(agg="share", value="Type", filters={"City": "A"},
                        base_filters={"Payment_Option": "Cash"}),
            self.table,
        )
        # 3 cash rows in the base, 2 of them in city A: the share is taken inside the base.
        self.assertAlmostEqual(pinned.value, 200.0 / 3.0)
        self.assertEqual((pinned.numerator, pinned.rows_used), (2, 3))

    def test_an_expression_over_two_columns(self):
        computed = bc.compute(self.recipe(value="Price / Area"), self.table)
        # 10, 20, 30, 20, 100 -> median 20
        self.assertAlmostEqual(computed.value, 20.0)

    def test_rows_without_a_value_are_skipped_and_counted(self):
        with TempProject(csv_text=CSV_TEXT + "D,Apartment,,10,Cash\n") as project:
            computed = bc.compute(self.recipe(), project.table())
        self.assertAlmostEqual(computed.value, 300.0)
        self.assertEqual((computed.rows_used, computed.rows_skipped), (5, 1))

    def test_no_matching_rows_is_an_error_not_a_zero(self):
        with self.assertRaises(bc.NoRowsError):
            bc.compute(self.recipe(filters={"City": "Nowhere"}), self.table)

    def test_an_unknown_column_is_a_recipe_error(self):
        with self.assertRaises(bc.RecipeError):
            bc.compute(self.recipe(filters={"Country": "Egypt"}), self.table)

    def test_an_unknown_aggregation_is_a_recipe_error(self):
        with self.assertRaises(bc.RecipeError):
            bc.Recipe.from_dict({"table": "t", "agg": "mode", "value": "Price"})


class FigureTests(unittest.TestCase):
    """How a computed number is spelled in a card, and how it is found there."""

    def test_money_rounds_half_up_like_the_cards(self):
        forms = bc.accepted_forms(bc.Computed(22580.65, "money", 1, 0))
        self.assertEqual(forms[0], "22,581")
        self.assertIn("22,580.65", forms)

    def test_share_and_count_forms(self):
        self.assertEqual(bc.accepted_forms(bc.Computed(31.9612, "share", 1, 0)), ["32.0%"])
        self.assertEqual(bc.accepted_forms(bc.Computed(25111.0, "count", 1, 0)), ["25,111"])

    def test_contains_figure_does_not_match_inside_a_bigger_number(self):
        self.assertTrue(bc.contains_figure("a median 2,750,000 EGP", "2,750,000"))
        self.assertFalse(bc.contains_figure("2,750,000", "750,000"))
        self.assertFalse(bc.contains_figure("12,750,000", "2,750,000"))

    def test_figures_in_a_line(self):
        self.assertEqual(
            bc.figures_in("- Median: 3,800,000 EGP against 3,000,000 for 8,794 units"),
            ["3,800,000", "3,000,000", "8,794"],
        )


class HeadlineTests(unittest.TestCase):
    """A card passes when its Statement carries the figure the data produces."""

    def setUp(self):
        self.project = TempProject()
        self.addCleanup(self.project.__exit__)
        self.table = self.project.table()
        self.card = self.project.cards_list()[0]
        self.recipe = bc.Recipe.from_dict(self.card.recipe)

    def test_a_matching_number_passes(self):
        result = bc.check_headline(self.card, self.recipe, self.table)
        self.assertEqual(result.status, bc.PASS)
        self.assertEqual(result.expected, "300")
        self.assertEqual(result.rows_used, 5)

    def test_an_altered_number_fails(self):
        altered = Card(
            **{**self.card.__dict__, "statement": "The median asking price is 350 EGP."}
        )
        result = bc.check_headline(altered, self.recipe, self.table)
        self.assertEqual(result.status, bc.FAIL)
        self.assertIn("computed figure not found", result.detail)
        self.assertEqual(result.computed, "300")

    def test_a_statement_with_no_figure_fails(self):
        bare = Card(**{**self.card.__dict__, "statement": "The market is interesting."})
        result = bc.check_headline(bare, self.recipe, self.table)
        self.assertEqual(result.status, bc.FAIL)
        self.assertEqual(result.expected, "no figure")

    def test_a_recipe_that_selects_nothing_fails_rather_than_passing(self):
        empty = bc.Recipe.from_dict({**self.card.recipe, "filters": {"City": "Nowhere"}})
        result = bc.check_headline(self.card, empty, self.table)
        self.assertEqual(result.status, bc.FAIL)


class EvidenceTests(unittest.TestCase):
    """Evidence lines are re-run through the marker the card writes."""

    def setUp(self):
        self.project = TempProject()
        self.addCleanup(self.project.__exit__)
        self.table = self.project.table()
        self.card = self.project.cards_list()[0]
        self.recipe = bc.Recipe.from_dict(self.card.recipe)

    def check(self, line: str) -> bc.CheckResult:
        return bc.check_evidence_line(self.card, 1, line, self.recipe, self.table)

    def test_a_marker_with_another_filter_passes(self):
        result = self.check("- Median in city A: 150 EGP (same recipe, filter City=A)")
        self.assertEqual(result.status, bc.PASS)
        self.assertEqual(result.expected, "150")

    def test_a_marker_with_a_wrong_figure_fails(self):
        result = self.check("- Median in city B: 999 EGP (same recipe, filter City=B)")
        self.assertEqual(result.status, bc.FAIL)
        self.assertEqual(result.computed, "350")

    def test_a_line_with_no_marker_is_skipped_and_says_why(self):
        result = self.check("- Listings in the extract: 5")
        self.assertEqual(result.status, bc.SKIP)
        self.assertEqual(result.detail, "no recipe marker")

    def test_an_unknown_aggregation_in_the_marker_is_skipped(self):
        result = self.check("- Something: 5 (same recipe with agg=mode)")
        self.assertEqual(result.status, bc.SKIP)
        self.assertIn("unknown agg", result.detail)

    def test_an_unknown_column_in_the_marker_is_skipped(self):
        result = self.check("- Something: 5 (same recipe, filter Country=Egypt)")
        self.assertEqual(result.status, bc.SKIP)
        self.assertIn("unknown column", result.detail)

    def test_dropping_the_cards_own_filter(self):
        card = Card(
            **{
                **self.card.__dict__,
                "recipe": {**self.card.recipe, "filters": {"City": "A"}},
            }
        )
        recipe = bc.Recipe.from_dict(card.recipe)
        result = bc.check_evidence_line(
            card, 1, "- All cities: 300 EGP (same recipe, no city filter)", recipe, self.table
        )
        self.assertEqual(result.status, bc.PASS)

    def test_a_figure_anywhere_before_the_marker_counts(self):
        result = self.check(
            "- Above 1 listing: 150 EGP for city A (same recipe, filter City=A)"
        )
        self.assertEqual(result.status, bc.PASS)
        self.assertEqual(result.expected, "150")

    def test_a_group_by_card_is_skipped_not_guessed(self):
        with TempProject(
            cards={"TS-002.md": card_text(card_id="TS-002", group_by="[City]", dimensions="[City]")}
        ) as project:
            results = bc.check_card(project.cards_list()[0], {}, None)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, bc.SKIP)
        self.assertIn("group_by", results[0].detail)


class SummaryTests(unittest.TestCase):
    """Skipped checks are counted, never dropped."""

    def test_summarise_counts_every_status(self):
        results = [
            bc.CheckResult("TS-001", "headline", bc.PASS, "300", "300"),
            bc.CheckResult("TS-001", "evidence:1", bc.FAIL, "9", "300"),
            bc.CheckResult("TS-001", "evidence:2", bc.SKIP, "-", "-", "no recipe marker"),
        ]
        self.assertEqual(
            bc.summarise([object()], results),
            {"cards": 1, "checks": 3, "pass": 1, "fail": 1, "skipped": 1},
        )


class MainTests(unittest.TestCase):
    """The CLI: exit codes, the summary, and the vector step's report."""

    def test_a_matching_card_dir_exits_zero_and_counts_the_skips(self):
        with TempProject() as project:
            code, out, err = project.run("--check", "--data", str(project.data))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 cards, 2 checks, 1 pass, 0 fail, 1 skipped", out)
        self.assertIn("vectors: not written (--check)", out)

    def test_an_altered_card_exits_one_and_blocks_the_vectors(self):
        altered = card_text(statement="The median asking price is 350 EGP.")
        with TempProject(cards={"TS-001.md": altered}) as project:
            code, out, err = project.run("--data", str(project.data))
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out)
        self.assertIn("vectors: not built while cards disagree with the data", out)

    def test_a_missing_card_directory_is_a_usage_error(self):
        with TempProject() as project:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = bc.main(["--cards-dir", str(project.root / "nope"), "--check"])
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())

    def test_no_vectors_says_so(self):
        with TempProject() as project:
            code, out, _ = project.run("--no-vectors", "--data", str(project.data))
        self.assertEqual(code, 0)
        self.assertIn("vectors: skipped (--no-vectors)", out)

    def test_json_is_one_object_with_the_counts(self):
        with TempProject() as project:
            code, out, _ = project.run("--check", "--json", "--data", str(project.data))
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(
            payload["summary"], {"cards": 1, "checks": 2, "pass": 1, "fail": 0, "skipped": 1}
        )
        self.assertEqual(len(payload["checks"]), 2)
        self.assertEqual(payload["vectors"]["status"], "skipped")

    def test_verbose_shows_the_skipped_lines(self):
        with TempProject() as project:
            _, quiet, _ = project.run("--check", "--data", str(project.data))
            _, loud, _ = project.run("--check", "--verbose", "--data", str(project.data))
        self.assertNotIn("no recipe marker", quiet)
        self.assertIn("no recipe marker", loud)

    def test_a_missing_data_file_is_a_usage_error(self):
        with TempProject() as project:
            code, _, err = project.run("--check", "--data", str(project.root / "nope.csv"))
        self.assertEqual(code, 2)
        self.assertIn("error:", err)


class VectorStepTests(unittest.TestCase):
    """The vector step reports, and never hides the card result."""

    def setUp(self):
        self.cards = [bc.CheckResult("TS-001", "headline", bc.PASS, "300", "300")]
        self.card = mock.Mock(spec=Card)

    def test_it_reports_the_file_it_wrote(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vectors.json"

            def fake_build(cards):
                return {"model": "mock", "dim": 128, "vectors": []}

            with mock.patch.object(embed, "VECTORS_PATH", path), mock.patch.object(
                embed, "build_vectors", fake_build
            ):
                status = bc.build_vector_store([self.card])
        self.assertEqual(status.status, "built")
        self.assertIn(str(path), status.note)
        self.assertIn("model mock, dim 128", status.note)

    def test_a_provider_error_is_reported_not_raised(self):
        def boom(cards):
            raise RuntimeError("provider is down")

        with mock.patch.object(embed, "build_vectors", boom):
            status = bc.build_vector_store([self.card])
        self.assertEqual(status.status, "failed")
        self.assertIn("RuntimeError", status.note)
        self.assertIn("provider is down", status.note)

    def test_an_embed_module_without_the_store_is_unavailable(self):
        fake = type(sys)("askboard.embed")
        with mock.patch.dict(sys.modules, {"askboard.embed": fake}):
            status = bc.build_vector_store([self.card])
        self.assertEqual(status.status, "unavailable")
        self.assertIn("not ready", status.note)

    def test_the_decision_order(self):
        class Args:
            check = True
            no_vectors = False

        self.assertEqual(
            bc.vector_decision(Args(), {"fail": 3}), "vectors: not written (--check)"
        )
        Args.check = False
        Args.no_vectors = True
        self.assertEqual(
            bc.vector_decision(Args(), {"fail": 0}), "vectors: skipped (--no-vectors)"
        )
        Args.no_vectors = False
        self.assertIn("disagree", bc.vector_decision(Args(), {"fail": 1}))
        self.assertIsNone(bc.vector_decision(Args(), {"fail": 0}))


class RealCardsTests(unittest.TestCase):
    """The regression guard: the six cards on main still agree with the extract."""

    def test_every_real_card_still_matches_the_data(self):
        cards = load_cards(ROOT / "data" / "cards")
        results = bc.run_checks(cards, None)
        summary = bc.summarise(cards, results)
        self.assertEqual(summary["cards"], 6)
        self.assertEqual(summary["fail"], 0, [r for r in results if r.status == bc.FAIL])
        self.assertEqual(summary["pass"], 21)
        self.assertEqual(summary["skipped"], 15)
        self.assertEqual(summary["checks"], 36)


if __name__ == "__main__":
    unittest.main()
