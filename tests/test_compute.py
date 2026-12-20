# owner: C | read-only, allowed columns, never raises (contract 10)
import unittest
from pathlib import Path

from askboard.cards import load_cards
from tools.compute import ALLOWED_COLUMNS, compute

CARDS = {c.id: c for c in load_cards()}


class ComputeTests(unittest.TestCase):
    def test_reproduces_a_cards_headline(self):
        result = compute(CARDS["HS-002"].recipe, {})
        self.assertTrue(result.ok)
        self.assertEqual(round(result.value), 22581)
        self.assertEqual(result.rows, 5744)

    def test_params_replace_the_filter(self):
        recipe = {**CARDS["HS-002"].recipe, "filters": {}}
        result = compute(recipe, {"City": "Maadi"})
        self.assertTrue(result.ok)
        self.assertGreater(result.rows, 0)

    def test_column_outside_the_allowed_list_fails_cleanly(self):
        result = compute(CARDS["HS-002"].recipe, {"Secret": "x"})
        self.assertFalse(result.ok)
        self.assertIsNone(result.value)
        self.assertIn("not allowed", result.error)

    def test_table_outside_data_is_refused(self):
        result = compute({"table": "pyproject.toml", "agg": "count"}, {})
        self.assertFalse(result.ok)

    def test_garbage_never_raises(self):
        for recipe in ({}, {"agg": "nope", "table": "data/egypt_houses.csv"}, None, "x"):
            self.assertFalse(compute(recipe, {}).ok)

    def test_no_matching_rows_is_ok_false(self):
        recipe = {**CARDS["HS-002"].recipe, "filters": {}}
        self.assertFalse(compute(recipe, {"City": "Atlantis"}).ok)

    def test_allowed_columns_are_the_csv_header(self):
        csv_path = Path(__file__).resolve().parents[1] / "data" / "egypt_houses.csv"
        with csv_path.open(encoding="utf-8") as handle:
            header = handle.readline().strip().split(",")
        self.assertEqual(set(header), set(ALLOWED_COLUMNS))


if __name__ == "__main__":
    unittest.main()
