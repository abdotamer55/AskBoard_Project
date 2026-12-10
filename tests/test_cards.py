# owner: A | the fixture card is read; a card with a missing or duplicate id is rejected
"""Tests for the card reader (contract 1).

The real cards in ``data/cards`` are the main case: the fixture and the six
shipped cards both have to come out with every field, and every way of breaking
a card has to raise instead of returning something half-read.
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from askboard import cards  # noqa: E402
from askboard.cards import Card, CardError  # noqa: E402

CARDS_DIR = REPO_ROOT / "data" / "cards"
FIXTURE = REPO_ROOT / "fixtures" / "cards_fixture.md"
VOCABULARY = REPO_ROOT / "data" / "vocabulary.yaml"

# Contract 1, field for field.
CONTRACT_ONE_FIELDS = [
    "id",
    "project",
    "page",
    "metric",
    "date_range",
    "source",
    "statement",
    "evidence",
    "method",
    "so_what",
    "recipe",
    "dimensions",
    "body_ar",
]


def fixture_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def fixture_blocks() -> list[str]:
    """The card blocks of the fixture, without the header comment."""
    return [
        block
        for block in fixture_text().split(cards.CARD_MARKER)
        if block.lstrip().startswith(cards.FRONTMATTER_FENCE)
    ]


def first_card_block() -> str:
    return fixture_blocks()[0]


class FixtureCardsTest(unittest.TestCase):
    def test_fixture_holds_three_cards(self):
        parsed = cards.load_card_file(FIXTURE)
        self.assertEqual([card.id for card in parsed], ["HS-001", "HS-004", "HS-005"])

    def test_fixture_card_is_read_field_by_field(self):
        card = cards.parse_card(first_card_block(), origin="fixture")
        self.assertEqual(card.id, "HS-001")
        self.assertEqual(card.project, "egypt_houses")
        self.assertEqual(card.page, "Overview")
        self.assertEqual(card.metric, "median_price_egp")
        self.assertEqual(card.dimensions, [])
        self.assertIn("2,750,000 EGP", card.statement)
        self.assertIn("- Median asking price, all listings: 2,750,000 EGP", card.evidence)
        self.assertTrue(card.method.startswith("Median and mean of Price"))
        self.assertIn("Quote the median", card.so_what)

    def test_fixture_card_recipe_is_a_mapping_with_the_five_keys(self):
        card = cards.parse_card(first_card_block(), origin="fixture")
        self.assertIsInstance(card.recipe, dict)
        self.assertEqual(
            sorted(card.recipe),
            ["agg", "filters", "group_by", "table", "value"],
        )
        self.assertEqual(card.recipe["table"], "data/egypt_houses.csv")
        self.assertEqual(card.recipe["agg"], "median")
        self.assertEqual(card.recipe["value"], "Price")
        self.assertEqual(card.recipe["filters"], {})
        self.assertEqual(card.recipe["group_by"], [])

    def test_fixture_card_keeps_its_arabic_block(self):
        card = cards.parse_card(first_card_block(), origin="fixture")
        self.assertIsNotNone(card.body_ar)
        self.assertIn("وسيط سعر الطلب", card.body_ar)
        self.assertIn("2,750,000 EGP", card.body_ar)

    def test_share_recipe_and_filters_are_read(self):
        card = cards.load_card_file(FIXTURE)[1]
        self.assertEqual(card.id, "HS-004")
        self.assertEqual(card.recipe["agg"], "share")
        self.assertEqual(card.recipe["value"], "Type")
        self.assertEqual(card.recipe["filters"], {"Type": "Apartment"})
        self.assertEqual(card.recipe["base_filters"], {})
        self.assertEqual(card.dimensions, ["Type"])
        self.assertIn("32.0%", card.statement)


class RealCardsTest(unittest.TestCase):
    def test_all_six_cards_load_in_id_order(self):
        loaded = cards.load_cards()
        self.assertEqual(
            [card.id for card in loaded],
            ["HS-001", "HS-002", "HS-003", "HS-004", "HS-005", "HS-006"],
        )
        for card in loaded:
            self.assertEqual(card.project, "egypt_houses")

    def test_every_real_card_has_every_contract_one_field(self):
        for card in cards.load_cards():
            for field in CONTRACT_ONE_FIELDS:
                value = getattr(card, field)
                if field == "body_ar":
                    continue
                self.assertIsNotNone(value, f"{card.id}: {field} is None")
                if isinstance(value, str):
                    self.assertTrue(value.strip(), f"{card.id}: {field} is empty")

    def test_every_real_card_has_its_arabic_block(self):
        for card in cards.load_cards():
            self.assertIsNotNone(card.body_ar, f"{card.id}: no Arabic block")
            self.assertGreater(len(card.body_ar), 40, f"{card.id}: Arabic block is too short")

    def test_expression_recipe_survives_the_reader(self):
        by_id = {card.id: card for card in cards.load_cards()}
        hs_002 = by_id["HS-002"]
        self.assertEqual(hs_002.recipe["value"], "Price / Area")
        self.assertEqual(hs_002.recipe["filters"], {"City": "North Coast"})
        self.assertEqual(hs_002.dimensions, ["City"])
        self.assertEqual(hs_002.metric, "median_price_per_sqm_egp")

    def test_dimensions_are_read_from_an_inline_list(self):
        by_id = {card.id: card for card in cards.load_cards()}
        self.assertEqual(by_id["HS-006"].dimensions, ["Type"])
        self.assertEqual(by_id["HS-005"].dimensions, ["Payment_Option"])
        self.assertEqual(by_id["HS-001"].dimensions, [])

    def test_the_readme_is_not_read_as_a_card(self):
        readme = (CARDS_DIR / "README.md").read_text(encoding="utf-8")
        self.assertEqual(cards.parse_cards(readme, origin="README"), [])

    def test_the_arabic_sections_are_available_one_by_one(self):
        sections = cards.read_sections((CARDS_DIR / "HS-002.md").read_text(encoding="utf-8"))
        self.assertIn("statement (ar)", sections)
        self.assertIn("evidence (ar)", sections)
        self.assertIn("so what (ar)", sections)
        self.assertIn("22,581", sections["statement (ar)"])

    def test_every_metric_and_dimension_is_in_the_vocabulary(self):
        self.assertTrue(cards.validate_against_vocabulary(cards.load_cards(), VOCABULARY))

    def test_a_metric_outside_the_vocabulary_is_reported(self):
        text = first_card_block().replace("metric: median_price_egp", "metric: median_rent_egp", 1)
        card = cards.parse_card(text, origin="unknown metric")
        with self.assertRaises(CardError) as caught:
            cards.validate_against_vocabulary([card], VOCABULARY)
        self.assertIn("median_rent_egp", str(caught.exception))


class RejectedCardTest(unittest.TestCase):
    def test_a_card_without_an_id_is_rejected(self):
        broken = first_card_block().replace("id: HS-001\n", "", 1)
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="no id")
        self.assertIn("id", str(caught.exception))

    def test_an_empty_id_is_rejected(self):
        broken = first_card_block().replace("id: HS-001", "id:", 1)
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="empty id")
        self.assertIn("empty", str(caught.exception))

    def test_a_duplicate_id_in_one_text_is_rejected(self):
        block = first_card_block()
        with self.assertRaises(CardError) as caught:
            cards.parse_cards(block + cards.CARD_MARKER + block, origin="twice")
        self.assertIn("duplicate", str(caught.exception).lower())
        self.assertIn("HS-001", str(caught.exception))

    def test_a_duplicate_id_differing_only_in_case_is_rejected(self):
        block = first_card_block()
        lower = block.replace("id: HS-001", "id: hs-001", 1)
        with self.assertRaises(CardError) as caught:
            cards.parse_cards(block + cards.CARD_MARKER + lower, origin="case")
        self.assertIn("duplicate", str(caught.exception).lower())

    def test_a_duplicate_id_across_two_files_is_rejected(self):
        block = first_card_block()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "one.md").write_text(block, encoding="utf-8")
            (root / "two.md").write_text(block, encoding="utf-8")
            (root / "README.md").write_text("# cards\n\nnot a card\n", encoding="utf-8")
            with self.assertRaises(CardError) as caught:
                cards.load_cards(root)
        self.assertIn("duplicate", str(caught.exception).lower())

    def test_a_missing_section_is_rejected(self):
        block = first_card_block()
        start = block.index("## Method")
        end = block.index("## So what")
        broken = block[:start] + block[end:]
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="no method")
        self.assertIn("Method", str(caught.exception))

    def test_an_empty_section_is_rejected(self):
        block = first_card_block()
        start = block.index("## Statement\n") + len("## Statement\n")
        end = block.index("## Evidence")
        broken = block[:start] + "\n" + block[end:]
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="empty statement")
        self.assertIn("Statement", str(caught.exception))

    def test_a_recipe_missing_a_key_is_rejected(self):
        broken = first_card_block().replace("  group_by: []\n", "", 1)
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="no group_by")
        self.assertIn("group_by", str(caught.exception))

    def test_an_unknown_aggregation_is_rejected(self):
        broken = first_card_block().replace("  agg: median", "  agg: p90", 1)
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="bad agg")
        self.assertIn("p90", str(caught.exception))

    def test_dimensions_that_are_not_a_list_are_rejected(self):
        broken = first_card_block().replace("dimensions: []", "dimensions: City", 1)
        with self.assertRaises(CardError) as caught:
            cards.parse_card(broken, origin="bad dimensions")
        self.assertIn("dimensions", str(caught.exception))

    def test_a_file_without_frontmatter_in_the_card_folder_is_rejected(self):
        block = first_card_block()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "HS-001.md").write_text(block, encoding="utf-8")
            (root / "notes.md").write_text("# notes\n\nno card here\n", encoding="utf-8")
            with self.assertRaises(CardError) as caught:
                cards.load_cards(root)
        self.assertIn("notes.md", str(caught.exception))

    def test_a_missing_card_directory_is_rejected(self):
        with self.assertRaises(CardError):
            cards.load_cards(REPO_ROOT / "data" / "cards-that-are-not-there")

    def test_two_cards_where_one_is_expected_is_rejected(self):
        with self.assertRaises(CardError):
            cards.parse_card(fixture_text(), origin="whole fixture")

    def test_plain_text_is_not_a_card(self):
        self.assertEqual(cards.parse_cards("", origin="empty"), [])
        self.assertEqual(cards.parse_cards("# just a heading\n\nand a line\n"), [])


class ContractTest(unittest.TestCase):
    def test_the_card_class_carries_the_contract_one_fields(self):
        names = [field.name for field in dataclasses.fields(Card)]
        self.assertEqual(names, CONTRACT_ONE_FIELDS)
        self.assertIsNone(Card.__dataclass_fields__["body_ar"].default)
        self.assertTrue(
            Card.__dataclass_params__.frozen,  # type: ignore[attr-defined]
            "contract 1 says Card is a frozen dataclass",
        )

    def test_a_parsed_card_is_immutable(self):
        card = cards.parse_card(first_card_block(), origin="fixture")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            card.id = "HS-999"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
