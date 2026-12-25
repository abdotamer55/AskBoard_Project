# owner: C | a rule-6 decline is retried once when a value was computed, and only then
"""The live demo's failure, as a test.

`What is the median price per m2 in Maadi?` has no card that states Maadi, so the
pipeline computes the slice from the CSV with the price-per-m2 card's recipe. The
model then read rule 2 ("every number you write must appear in a card you cite")
as forbidding the computed value, and answered rule 6 ("the cards do not cover
that"), which the pipeline turned straight into a refusal.

The fix is narrow on purpose:

* with a computed value the question *is* covered, so the model is asked once
  more with the value and its source card named in a `<review_note>`;
* a second decline still refuses (`not_covered`), so nothing is forced through;
* without a computed value a decline is still final on the first round, because
  there the model is refusing on the cards, not misreading a rule.

No guardrail moves: the number is still the compute tool's, and the Critic still
checks every figure in the answer against the cards and the computed value.
"""

import re
import unittest

from askboard import pipeline
from askboard.guardrails.budget import Budget

SLICE_QUESTION = "What is the median price per m2 in Maadi?"   # no card states Maadi: compute runs
COVERED_QUESTION = "إيه وسيط سعر المتر للشقق؟"                    # HS-006 states it: no compute


class _DeclinesThenAnswers:
    """A model that says "not covered" once, then answers when told the value."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self.prompts.append(user)
        if len(self.prompts) == 1:
            return "The cards do not cover that question."
        value = re.search(r"value: (\S+)", user)
        source = re.search(r"source: (\S+)", user)
        return f"The median price per square metre in Maadi is {value.group(1)} EGP, computed from the data [{source.group(1)}]"

    def embed(self, texts):
        return [[0.0] for _ in texts]


class _AlwaysDeclines:
    name = "always-declines"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self.prompts.append(user)
        return "The cards do not cover that question."

    def embed(self, texts):
        return [[0.0] for _ in texts]


class ComputedDeclineTests(unittest.TestCase):
    def test_a_decline_with_a_computed_value_is_asked_once_more(self):
        model = _DeclinesThenAnswers()
        result = pipeline.run(SLICE_QUESTION, llm=model)
        self.assertFalse(result.refused, result.refusal_reason)
        self.assertEqual(result.citations, ["HS-002"])
        self.assertEqual(result.rounds, 2)          # the second round is the retry
        self.assertEqual(len(model.prompts), 2)
        self.assertNotIn("<review_note>", model.prompts[0])
        self.assertIn("<review_note>", model.prompts[1])
        self.assertIn("computed from the data: 9403", model.prompts[1])
        self.assertIn("cite [HS-002]", model.prompts[1])
        self.assertIn("9403", result.answer)

    def test_a_second_decline_is_still_a_refusal(self):
        model = _AlwaysDeclines()
        result = pipeline.run(SLICE_QUESTION, llm=model)
        self.assertTrue(result.refused)
        self.assertEqual(result.refusal_reason, "not_covered")
        self.assertEqual(result.citations, [])
        self.assertEqual(result.rounds, 2)
        self.assertEqual(len(model.prompts), 2)     # one retry, never a third round

    def test_a_decline_without_a_computed_value_is_not_retried(self):
        model = _AlwaysDeclines()
        result = pipeline.run(COVERED_QUESTION, llm=model)
        self.assertTrue(result.refused)
        self.assertEqual(result.refusal_reason, "not_covered")
        self.assertEqual(len(model.prompts), 1)

    def test_the_retry_still_refuses_an_invented_number(self):
        """The retry asks for the computed value; it does not license any number."""

        class Invents(_AlwaysDeclines):
            def complete(self, system, user, max_tokens=800):
                self.prompts.append(user)
                return "The median price per square metre in Maadi is 1 EGP [HS-002]"

        # One round, so the reason is the invented figure and not the budget.
        result = pipeline.run(SLICE_QUESTION, llm=Invents(), budget=Budget(max_rounds=1, max_tokens=20000))
        self.assertTrue(result.refused)
        self.assertEqual(result.refusal_reason, "number_not_in_card")
        self.assertEqual(result.citations, [])


if __name__ == "__main__":
    unittest.main()
