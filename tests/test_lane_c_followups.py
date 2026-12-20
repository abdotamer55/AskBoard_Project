# owner: C | the follow-ups from the review: half-up rounding, card ids are not figures, wider decline wording
import unittest

from askboard.cards import load_cards
from askboard.guardrails import validate
from askboard.models import AnalystOutput, Card, ComputeResult

CARDS = {c.id: c for c in load_cards()}


def card_with_method(method):
    return Card(**{**CARDS["HS-003"].__dict__, "method": method})


class RoundingTests(unittest.TestCase):
    def test_a_half_rounds_up_like_the_cards_do(self):
        # round() is banker's rounding and would give 22580; the cards round half up.
        from askboard.pipeline import _tidy
        tidy = _tidy(ComputeResult(22580.5, "q", 10, True, None), "median_price_egp")
        self.assertEqual(tidy.value, 22581.0)

    def test_a_share_keeps_one_decimal(self):
        from askboard.pipeline import _tidy
        tidy = _tidy(ComputeResult(0.35, "q", 10, True, None), "unit_type_share_pct")
        self.assertEqual(tidy.value, 0.4)

    def test_a_failed_result_is_left_alone(self):
        from askboard.pipeline import _tidy
        failed = ComputeResult(None, "q", 0, False, "boom")
        self.assertIs(_tidy(failed, "median_price_egp"), failed)


class CardIdTests(unittest.TestCase):
    def test_a_card_id_is_not_an_allowed_number(self):
        # "the same recipe as HS-002" used to allow a bare "2" in the answer.
        allowed = validate.accepted_numbers([card_with_method("Same recipe as HS-002, filtered to the city.")])
        self.assertNotIn(2, allowed)

    def test_a_real_number_in_the_method_is_still_allowed(self):
        allowed = validate.accepted_numbers([card_with_method("Median over 12 months of listings.")])
        self.assertIn(12, allowed)


class DeclineWordingTests(unittest.TestCase):
    def test_the_common_phrasings_are_read_as_a_decline(self):
        for text in (
            "I don't have information about that in the cards.",
            "That isn't covered by the insight cards.",
            "This question is not covered by the cards.",
            "The cards do not answer this question.",
            "معلش، مفيش بيانات عن كده في الكروت.",
            "الكروت مش مغطية السؤال ده.",
        ):
            self.assertTrue(validate.is_decline(AnalystOutput(text, [], "en", None)), text)

    def test_an_answer_is_not_a_decline(self):
        for text in ("The median asking price is 2,750,000 EGP [HS-001]", "The market looks high", ""):
            self.assertFalse(validate.is_decline(AnalystOutput(text, [], "en", None)), text)


if __name__ == "__main__":
    unittest.main()
