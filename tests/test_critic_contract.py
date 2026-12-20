# owner: C | a number outside the card is rejected; the card's own numbers are accepted (contract 4)
import dataclasses
import unittest

from askboard.agents import critic
from askboard.cards import load_cards
from askboard.models import REJECTION_REASONS, AnalystOutput, ComputeResult, Hit

CARDS = {c.id: c for c in load_cards()}
HITS = [Hit(c, 1.0, 1.0) for c in CARDS.values()]
Q = "What is the median asking price across the market?"


def bc_figures(text):
    from tools.build_cards import figures_in
    return figures_in(text)


def verdict(answer, citations=("HS-001",), question=Q, hits=HITS, computed=None):
    return critic.run(question, AnalystOutput(answer, list(citations), "en", computed), hits)


class CriticContractTests(unittest.TestCase):
    def test_the_cards_own_numbers_are_accepted(self):
        v = verdict("The median asking price is 2,750,000 EGP [HS-001]")
        self.assertTrue(v.accepted, v.reasons)
        self.assertEqual(v.reasons, [])

    def test_a_number_outside_the_card_is_rejected(self):
        v = verdict("The median asking price is 2,750,001 EGP [HS-001]")
        self.assertFalse(v.accepted)
        self.assertEqual(v.reasons, ["number_not_in_card"])
        self.assertTrue(v.retry_hint)

    def test_arabic_digits_are_read_as_the_same_number(self):
        self.assertTrue(verdict("الوسيط ٢٬٧٥٠٬٠٠٠ EGP [HS-001]").accepted)

    def test_the_card_id_is_not_a_number(self):
        self.assertTrue(verdict("2,750,000 [HS-001]").accepted)

    def test_no_citation(self):
        self.assertEqual(verdict("The median is 2,750,000 EGP", citations=()).reasons, ["no_citation"])

    def test_unknown_card(self):
        v = verdict("The median is 2,750,000 EGP [HS-999]", citations=("HS-999",))
        self.assertIn("unknown_card", v.reasons)

    def test_card_not_in_the_hits_is_unknown(self):
        only_005 = [Hit(CARDS["HS-005"], 1.0, 1.0)]
        self.assertIn("unknown_card", verdict("2,750,000 [HS-001]", hits=only_005).reasons)

    def test_empty_answer(self):
        self.assertEqual(verdict("   ", citations=()).reasons, ["empty_answer"])

    def test_off_question_when_the_card_is_about_another_metric(self):
        v = verdict("Apartments are 32.0% of the 25,111 listings [HS-004]", citations=("HS-004",))
        self.assertEqual(v.reasons, ["off_question"])

    def test_stale_card(self):
        card = CARDS["HS-001"]
        stale = dataclasses.replace(card, statement=card.statement.replace("2,750,000", "2,999,999"))
        v = verdict("The median is 2,999,999 EGP [HS-001]", hits=[Hit(stale, 1.0, 1.0)])
        self.assertEqual(v.reasons, ["stale_card"])

    def test_missing_so_what(self):
        bare = dataclasses.replace(CARDS["HS-001"], so_what="  ")
        v = verdict("The median is 2,750,000 EGP [HS-001]", hits=[Hit(bare, 1.0, 1.0)])
        self.assertEqual(v.reasons, ["missing_so_what"])

    def test_the_computed_value_is_accepted_and_must_be_stated(self):
        computed = ComputeResult(9402.77, "q", 104, True, None)
        q = "What is the median price per m2 in Maadi?"
        hits = [Hit(CARDS["HS-002"], 1.0, 1.0)]
        good = verdict("The median in Maadi is 9,403 EGP per m2 [HS-002]", ("HS-002",), q, hits, computed)
        self.assertTrue(good.accepted, good.reasons)
        silent = verdict("North Coast is 22,581 EGP per m2 [HS-002]", ("HS-002",), q, hits, computed)
        self.assertEqual(silent.reasons, ["off_question"])

    def test_figures_from_the_so_what_and_method_are_accepted(self):
        # Rule 5 ends the answer with the card's So what, which carries its own figures.
        card = CARDS["HS-001"]
        figure = next(f for f in bc_figures(card.so_what) if f not in bc_figures(card.evidence + card.statement))
        v = verdict(f"The median is 2,750,000 EGP [HS-001]. {figure} matters. ")
        self.assertTrue(v.accepted, (v.reasons, figure))

    def test_a_computed_answer_may_cite_a_card_of_another_metric(self):
        # "median asking price in Sheikh Zayed": computed from HS-001's recipe, the model cites HS-002.
        computed = ComputeResult(3100000.0, "q", 400, True, None)
        q = "What is the median asking price in Sheikh Zayed?"
        hits = [Hit(CARDS["HS-002"], 1.0, 1.0)]
        ok = verdict("The median in Sheikh Zayed is 3,100,000 EGP, computed [HS-002]", ("HS-002",), q, hits, computed)
        self.assertTrue(ok.accepted, ok.reasons)
        silent = verdict("North Coast is 22,581 EGP per m2 [HS-002]", ("HS-002",), q, hits, computed)
        self.assertEqual(silent.reasons, ["off_question"])

    def test_a_decline_with_no_citation_is_recognised(self):
        from askboard.guardrails.validate import is_decline
        for text in ("The cards do not cover that question.", "الكروت مش مغطية السؤال ده."):
            self.assertTrue(is_decline(AnalystOutput(text, [], "en", None)), text)
        for text in ("The median is 2,750,000 EGP [HS-001]", "The market looks high", ""):
            self.assertFalse(is_decline(AnalystOutput(text, [], "en", None)), text)

    def test_missing_data_does_not_make_every_card_stale(self):
        from askboard.guardrails.validate import is_stale
        lost = dataclasses.replace(CARDS["HS-001"], recipe={**CARDS["HS-001"].recipe, "table": "data/not_here.csv"})
        self.assertFalse(is_stale(lost))

    def test_reasons_come_only_from_the_closed_list(self):
        for answer in ("", "x 1 [HS-999]", "1 [HS-004]", "2,750,001 [HS-001]"):
            v = verdict(answer, citations=())
            self.assertTrue(set(v.reasons) <= set(REJECTION_REASONS))


if __name__ == "__main__":
    unittest.main()
