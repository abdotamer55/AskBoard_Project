# owner: A | a share is a share of its slice, and a zero-round budget refuses instead of crashing
"""The two fixes that came out of the lane sweep.

1. A share divides by the slice it is asked about, not by the whole table:
   "share of apartments in Maadi" is a share of Maadi's listings. Before this,
   `compute` used `base_filters` alone as the denominator, so a city filter
   narrowed the numerator only and the answer was apartments-in-Maadi over the
   25,111 rows of the market (0.4%) instead of 89.4%.

2. `pipeline.run` with a budget of zero rounds refused before producing a
   verdict and then read `verdict.reasons` on None, which raised
   AttributeError. It now refuses with `budget_exceeded`.
"""

import unittest
from pathlib import Path

from askboard import pipeline
from askboard.cards import load_cards
from askboard.guardrails.budget import Budget
from tools import build_cards as bc
from tools import compute as compute_tool

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "egypt_houses.csv"

# Three of Maadi's four listings are apartments; two of the six are chalets.
ROWS = [
    {"City": "Maadi", "Type": "Apartment"},
    {"City": "Maadi", "Type": "Apartment"},
    {"City": "Maadi", "Type": "Apartment"},
    {"City": "Maadi", "Type": "Chalet"},
    {"City": "North Coast", "Type": "Chalet"},
    {"City": "North Coast", "Type": "Chalet"},
]
TABLE = bc.Table(columns=["City", "Type"], rows=ROWS)


def share_recipe(value="Type", filters=None, base_filters=None) -> bc.Recipe:
    return bc.Recipe.from_dict(
        {
            "table": "data/egypt_houses.csv",
            "agg": "share",
            "value": value,
            "filters": filters or {},
            "base_filters": base_filters or {},
            "group_by": [],
        }
    )


class ShareDenominatorTests(unittest.TestCase):
    def test_a_city_filter_narrows_the_denominator(self):
        recipe = share_recipe(filters={"Type": "Apartment"})
        result = bc.compute(recipe, TABLE, overrides={"City": "Maadi"})
        self.assertEqual(result.rows_used, 4)  # Maadi's listings, not all six
        self.assertEqual(result.numerator, 3)
        self.assertEqual(result.value, 75.0)

    def test_with_no_other_filter_the_denominator_is_the_whole_table(self):
        recipe = share_recipe(filters={"Type": "Apartment"})
        result = bc.compute(recipe, TABLE)
        self.assertEqual(result.rows_used, 6)
        self.assertEqual(result.value, 50.0)

    def test_replacing_the_measured_value_keeps_the_whole_table(self):
        # The measured column is the numerator's condition, never a slice:
        # "share of chalets" is still a share of the whole table.
        recipe = share_recipe(value="Type", filters={"Type": "Apartment"})
        result = bc.compute(recipe, TABLE, overrides={"Type": "Chalet"})
        self.assertEqual(result.rows_used, 6)
        self.assertEqual(result.value, 50.0)

    def test_a_card_that_names_its_own_denominator_keeps_it(self):
        recipe = share_recipe(filters={"Type": "Chalet"}, base_filters={"City": "North Coast"})
        result = bc.compute(recipe, TABLE)
        self.assertEqual(result.rows_used, 2)  # the card's own denominator, not the table
        self.assertEqual(result.value, 100.0)

    def test_share_base_keeps_the_slice_and_drops_the_measured_column(self):
        recipe = share_recipe(value="Type", filters={"Type": "Apartment"})
        self.assertEqual(bc.share_base(recipe, {"City": "Maadi"}), {"City": "Maadi"})
        self.assertEqual(bc.share_base(recipe), {})

    def test_a_denominator_with_no_rows_is_a_clean_error(self):
        recipe = share_recipe(filters={"Type": "Apartment"})
        with self.assertRaises(bc.NoRowsError):
            bc.compute(recipe, TABLE, overrides={"City": "Nowhere"})


@unittest.skipUnless(DATA.is_file(), "the data extract is not on this machine")
class ShareOnTheRealDataTests(unittest.TestCase):
    """The case that was reported: HS-004's share asked about one city."""

    @classmethod
    def setUpClass(cls):
        cls.cards = {card.id: card for card in load_cards()}

    def test_the_reported_case_now_divides_by_the_city(self):
        result = compute_tool.compute(self.cards["HS-004"].recipe, {"City": "Maadi"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.rows, 104)  # Maadi's listings
        self.assertAlmostEqual(result.value, 89.4, places=1)

    def test_the_market_wide_share_is_unchanged(self):
        result = compute_tool.compute(self.cards["HS-004"].recipe, {})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.rows, 25111)
        self.assertAlmostEqual(result.value, 32.0, places=1)

    def test_the_query_the_model_sees_names_the_denominator(self):
        result = compute_tool.compute(self.cards["HS-004"].recipe, {"City": "Maadi"})
        self.assertIn("share(Type)", result.query)
        self.assertIn("City': 'Maadi'}", result.query)
        self.assertIn(" of ", result.query)


class ZeroRoundBudgetTests(unittest.TestCase):
    QUESTION = "What is the median asking price across the market?"

    def test_a_budget_of_no_rounds_refuses_instead_of_crashing(self):
        result = pipeline.run(self.QUESTION, budget=Budget(max_rounds=0))
        self.assertTrue(result.refused)
        self.assertEqual(result.refusal_reason, "budget_exceeded")
        self.assertEqual(result.rounds, 0)
        self.assertFalse(result.needs_clarification)

    def test_the_same_question_answers_with_the_normal_budget(self):
        result = pipeline.run(self.QUESTION)
        self.assertFalse(result.refused, result.refusal_reason)
        self.assertEqual(result.rounds, 1)


class EmptyGoldenSetTests(unittest.TestCase):
    def test_an_empty_golden_set_fails_loudly(self):
        import contextlib
        import importlib
        import io
        import tempfile

        run_eval = importlib.import_module("eval.run_eval")
        with tempfile.TemporaryDirectory() as directory:
            empty = Path(directory) / "golden.jsonl"
            empty.write_text("# no cases yet\n", encoding="utf-8")
            self.assertEqual(run_eval.load_cases(empty), [])
            original = run_eval.load_cases
            run_eval.load_cases = lambda path=None: []
            printed = io.StringIO()
            try:
                with contextlib.redirect_stdout(printed):
                    self.assertEqual(run_eval.main([]), 1)
            finally:
                run_eval.load_cases = original
        self.assertIn("no cases", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
