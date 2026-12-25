# owner: C | the full shape, rounds at most 3, tokens at most 6000, and a refusal when coverage is low (contracts 5, 6, 8)
import dataclasses
import unittest
from unittest import mock

from askboard import config, pipeline
from askboard.guardrails.budget import Budget, BudgetExceeded
from askboard.llm import MockLLM
from askboard.models import TRACE_STEPS, PipelineResult

GOOD_Q = "What is the median asking price across the market?"


class WrongNumberLLM:
    """Always answers with a number no card carries."""
    name = "wrong"

    def __init__(self):
        self.calls = 0

    def complete(self, system, user, max_tokens=800):
        self.calls += 1
        return "HS-001 says the median asking price is 1,234 EGP [HS-001]"

    def embed(self, texts):
        return MockLLM().embed(texts)


class FixesItselfLLM(WrongNumberLLM):
    """Wrong first, right once the Critic's note is in the prompt."""

    def complete(self, system, user, max_tokens=800):
        self.calls += 1
        if "<review_note>" in user:
            return "HS-001: the median asking price is 2,750,000 EGP [HS-001]"
        return "HS-001 says the median asking price is 1,234 EGP [HS-001]"


class PipelineContractTests(unittest.TestCase):
    def assert_shape(self, result):
        self.assertIsInstance(result, PipelineResult)
        self.assertLessEqual(result.rounds, config.MAX_ROUNDS)
        self.assertLessEqual(result.tokens_used, config.MAX_TOKENS)
        self.assertTrue(result.trace)
        for event in result.trace:
            self.assertEqual(set(event), {"step", "round", "ok", "note"})
            self.assertIn(event["step"], TRACE_STEPS)

    def test_an_answer(self):
        llm = MockLLM()
        r = pipeline.run(GOOD_Q, llm=llm)
        self.assert_shape(r)
        self.assertFalse(r.refused)
        self.assertFalse(r.needs_clarification)
        self.assertEqual(r.citations, ["HS-001"])
        self.assertEqual(r.rounds, 1)
        self.assertEqual([e["step"] for e in r.trace], ["spec", "retrieve", "analyze", "critique", "finalize"])

    def test_arabic_in_arabic_out(self):
        r = pipeline.run("إيه وسيط سعر المتر للشقق؟", llm=MockLLM())
        self.assert_shape(r)
        self.assertEqual(r.citations, ["HS-006"])

    def test_low_coverage_refuses_and_spends_no_model_call(self):
        llm = MockLLM()
        with mock.patch.object(config, "MIN_COVERAGE", 1.01):
            r = pipeline.run(GOOD_Q, llm=llm)
        self.assert_shape(r)
        self.assertTrue(r.refused)
        self.assertEqual(r.refusal_reason, "low_coverage")
        self.assertEqual((r.rounds, r.tokens_used, llm.calls), (0, 0, []))

    def test_unsupported_metric_is_refused_without_a_model_call(self):
        llm = MockLLM()
        for q in ("Who is the best player?", "What is the rental yield in Cairo?", "مين أحسن لاعب؟"):
            r = pipeline.run(q, llm=llm)
            self.assert_shape(r)
            self.assertEqual((r.refused, r.refusal_reason, r.citations), (True, "metric_not_covered", []))
        self.assertEqual(llm.calls, [])

    def test_a_missing_slot_gets_one_question_back(self):
        llm = MockLLM()
        r = pipeline.run("إيه الوضع في السوق؟", llm=llm)
        self.assert_shape(r)
        self.assertTrue(r.needs_clarification)
        self.assertFalse(r.refused)
        self.assertTrue(r.answer.endswith("؟"))
        self.assertEqual(llm.calls, [])

    def test_rejected_every_round_ends_in_a_refusal_after_three_rounds(self):
        llm = WrongNumberLLM()
        r = pipeline.run(GOOD_Q, llm=llm)
        self.assert_shape(r)
        self.assertTrue(r.refused)
        self.assertEqual(r.refusal_reason, "number_not_in_card")
        self.assertEqual((r.rounds, llm.calls), (3, 3))
        self.assertEqual(r.citations, [])

    def test_the_critics_hint_reaches_the_next_round(self):
        llm = FixesItselfLLM()
        r = pipeline.run(GOOD_Q, llm=llm)
        self.assertFalse(r.refused)
        self.assertEqual(r.rounds, 2)
        self.assertIn("2,750,000", r.answer)

    def test_passing_the_token_cap_raises_and_is_not_swallowed(self):
        with mock.patch.object(config, "MAX_TOKENS", 500):
            with self.assertRaises(BudgetExceeded):
                pipeline.run(GOOD_Q, llm=MockLLM())

    def test_a_slice_no_card_states_is_computed_then_refused_if_never_stated(self):
        # The offline mock cannot state the computed value: it declines first, then
        # quotes a whole card line, so the Critic refuses rather than let North Coast's
        # number answer for Maadi. The cap is raised because the mock quotes a full
        # card line, which is far longer than a real answer (see test_computed_decline).
        r = pipeline.run("What is the median price per m2 in Maadi?", llm=MockLLM(),
                         budget=Budget(max_rounds=2, max_tokens=20000))
        self.assert_shape(r)
        self.assertIn("compute", [e["step"] for e in r.trace])
        self.assertTrue(r.refused)

    def test_a_slice_compute_cannot_produce_is_refused_before_the_model(self):
        from askboard.models import ComputeResult
        llm = MockLLM()
        failed = ComputeResult(None, "q", 0, False, "no rows")
        with mock.patch.object(pipeline, "compute", return_value=failed):
            r = pipeline.run("What is the median price per m2 in Maadi?", llm=llm)
        self.assert_shape(r)
        self.assertEqual((r.refused, r.refusal_reason), (True, "no_card_for_number"))
        self.assertEqual(llm.calls, [])

    def test_the_computed_value_is_rounded_before_it_reaches_the_prompt(self):
        import re

        class Recorder(WrongNumberLLM):
            prompts = []

            def complete(self, system, user, max_tokens=800):
                self.prompts.append(user)
                card_id = re.search(r'<card id="([^"]+)"', user).group(1)
                return f"The median in Maadi is 9,403 EGP per m2, computed [{card_id}]"

        llm = Recorder()
        r = pipeline.run("What is the median price per m2 in Maadi?", llm=llm)
        self.assertFalse(r.refused, r.trace)
        self.assertIn("value: 9403\n", llm.prompts[0])
        self.assertNotIn("9402.77", llm.prompts[0])
        self.assertTrue(any("recipe" in e["note"] and e["step"] == "compute" for e in r.trace))

    def test_a_model_that_says_not_covered_is_a_refusal_not_three_rounds(self):
        class Declines(WrongNumberLLM):
            def complete(self, system, user, max_tokens=800):
                self.calls += 1
                return "The cards do not cover that question."

        llm = Declines()
        r = pipeline.run(GOOD_Q, llm=llm)
        self.assert_shape(r)
        self.assertEqual((r.refused, r.refusal_reason, r.rounds, llm.calls), (True, "not_covered", 1, 1))

    def test_a_question_that_is_not_about_the_data_is_refused_not_asked_back(self):
        llm = MockLLM()
        r = pipeline.run("What is the weather in Cairo today?", llm=llm)
        self.assert_shape(r)
        self.assertEqual((r.refused, r.refusal_reason, r.needs_clarification), (True, "low_coverage", False))
        self.assertEqual(llm.calls, [])

    def test_a_smaller_budget_ends_in_a_refusal_not_an_exception(self):
        from askboard.guardrails.budget import Budget
        llm = WrongNumberLLM()
        r = pipeline.run(GOOD_Q, llm=llm, budget=Budget(max_rounds=1))
        self.assertEqual((r.refused, r.rounds, llm.calls), (True, 1, 1))

    def test_result_is_json_ready(self):
        import json
        json.dumps(dataclasses.asdict(pipeline.run(GOOD_Q, llm=MockLLM())), ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
