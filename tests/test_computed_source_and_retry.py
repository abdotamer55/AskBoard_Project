# owner: B | the computed block names the card its number came from, and a 429 is retried
"""Two changes from the same request.

1. A computed number belongs to a card's recipe, so `ComputeResult` carries that
   card as `source`, the Analyst puts it in the `<computed>` block, and an answer
   that states the value can cite the card instead of quoting a figure that
   belongs to no card at all.

2. A 429 or a 5xx from a model provider is the provider asking to be called
   again, not a bad request. `_post_json` retries those a couple of times with a
   short backoff, honouring a short `Retry-After`, so a transient error does not
   become a 500 from `/api/ask`.
"""

import io
import re
import unittest
import urllib.error

from askboard import llm, pipeline
from askboard.agents import analyst, retriever
from askboard.cards import load_cards
from askboard.llm import MockLLM
from askboard.models import ComputeResult, Hit
from askboard.spec import extract
from askboard.trace import Trace

CARDS = {card.id: card for card in load_cards()}
SLICE_QUESTION = "What is the median price per m2 in Maadi?"


class _RuleFollower:
    """A model that follows the Analyst rules: quote the computed value, cite its source."""

    name = "rule-follower"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self.calls.append({"system": system, "user": user})
        value = re.search(r"value: (\S+)", user)
        source = re.search(r"source: (\S+)", user)
        if value and source:
            return f"The median price per square metre there is {value.group(1)} EGP [{source.group(1)}]"
        return "The cards do not cover that question."

    def embed(self, texts):
        return [[0.0] for _ in texts]


class ComputedSourceTests(unittest.TestCase):
    def test_the_pipeline_names_the_card_the_recipe_came_from(self):
        spec = extract(SLICE_QUESTION)
        found = retriever.run(SLICE_QUESTION)
        computed, blocked = pipeline._compute_if_needed(spec, found.hits, Trace())
        self.assertFalse(blocked)
        self.assertIsNotNone(computed)
        self.assertTrue(computed.ok, computed.error)
        self.assertEqual(computed.source, "HS-002")  # the price-per-m2 card's recipe

    def test_the_analyst_puts_the_source_in_the_computed_block(self):
        fake = MockLLM()
        computed = ComputeResult(9403.0, "median(Price / Area) filters={'City': 'Maadi'}", 104, True, None, "HS-002")
        analyst.run(SLICE_QUESTION, [Hit(CARDS["HS-002"], 1.0, 1.0)], computed, llm=fake)
        prompt = fake.calls[0]["user"]
        self.assertIn("<computed>", prompt)
        self.assertIn("source: HS-002", prompt)
        self.assertIn("value: 9403", prompt)

    def test_a_computed_result_without_a_source_has_no_source_line(self):
        fake = MockLLM()
        computed = ComputeResult(9403.0, "median(Price / Area)", 104, True, None)
        analyst.run(SLICE_QUESTION, [Hit(CARDS["HS-002"], 1.0, 1.0)], computed, llm=fake)
        self.assertNotIn("source:", fake.calls[0]["user"])

    def test_a_computed_answer_that_cites_its_source_card_is_accepted(self):
        # The whole computed path: the pipeline computes, the block names the card,
        # the model states the value and cites that card, the Critic accepts.
        model = _RuleFollower()
        result = pipeline.run(SLICE_QUESTION, llm=model)
        self.assertFalse(result.refused, result.refusal_reason)
        self.assertEqual(result.citations, ["HS-002"])
        self.assertEqual(result.rounds, 1)  # accepted on the first round
        computed_value = re.search(r"value: (\S+)", model.calls[0]["user"]).group(1)
        self.assertIn(computed_value, result.answer)


    def test_a_computed_answer_keeps_only_the_sentence_that_states_the_value(self):
        # A computed value answers a slice no card states, so the card's So what is
        # about another slice; it must not ride along with the number.
        class _TwoSentences:
            name = "fake"

            def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
                return (
                    "وسيط سعر المتر في المعادي هو 9,403 EGP للمتر بناءً على الحساب من البيانات [HS-002]. "
                    "الساحل بيتسعّر زي القاهرة الكبيرة: 22,581 EGP للمتر [HS-002]."
                )

            def embed(self, texts):
                return [[1.0] for _ in texts]

        computed = ComputeResult(
            9403.0, "median(Price / Area) filters={'City': 'Maadi'}", 104, True, None, "HS-002"
        )
        out = analyst.run(SLICE_QUESTION, [Hit(CARDS["HS-002"], 1.0, 1.0)], computed, llm=_TwoSentences())
        self.assertIn("9,403", out.answer)
        self.assertNotIn("22,581", out.answer)
        self.assertNotIn("الساحل", out.answer)

    def test_a_computed_answer_that_never_names_the_value_is_left_as_it_is(self):
        class _NoNumber:
            name = "fake"

            def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
                return "The cards do not cover that question."

            def embed(self, texts):
                return [[1.0] for _ in texts]

        computed = ComputeResult(
            9403.0, "median(Price / Area) filters={'City': 'Maadi'}", 104, True, None, "HS-002"
        )
        out = analyst.run(SLICE_QUESTION, [Hit(CARDS["HS-002"], 1.0, 1.0)], computed, llm=_NoNumber())
        self.assertEqual(out.answer, "The cards do not cover that question.")


class _Response:
    """The small part of an HTTP response `_post_json` reads."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _http_error(code: int, headers: dict | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.example/v1/chat/completions",
        code,
        "error",
        headers or {},
        io.BytesIO(b'{"error": "nope"}'),
    )


class _Opener:
    """An urlopen stand-in that replays a script of errors and responses."""

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class RetryTests(unittest.TestCase):
    def post(self, script: list):
        opener = _Opener(script)
        slept: list[float] = []
        result = llm._post_json(
            "https://api.example/v1/chat/completions",
            {"model": "m"},
            {"Authorization": "Bearer k"},
            30.0,
            opener=opener,
            sleep=slept.append,
        )
        return result, opener, slept

    def test_a_429_is_retried_and_the_next_call_succeeds(self):
        result, opener, slept = self.post([_http_error(429), _Response(b'{"ok": true}')])
        self.assertEqual(result, {"ok": True})
        self.assertEqual(opener.calls, 2)
        self.assertEqual(slept, [llm.BACKOFF_SECONDS])

    def test_two_5xx_responses_back_off_further_before_succeeding(self):
        result, opener, slept = self.post(
            [_http_error(500), _http_error(503), _Response(b'{"ok": true}')]
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(opener.calls, 3)
        self.assertEqual(slept, [llm.BACKOFF_SECONDS, llm.BACKOFF_SECONDS * 2])

    def test_a_400_calls_the_provider_once(self):
        opener = _Opener([_http_error(400)])
        slept: list[float] = []
        with self.assertRaises(RuntimeError):
            llm._post_json(
                "https://api.example/v1/chat/completions", {}, {}, 30.0,
                opener=opener, sleep=slept.append,
            )
        self.assertEqual(opener.calls, 1)
        self.assertEqual(slept, [])

    def test_giving_up_names_the_status(self):
        opener = _Opener([_http_error(503), _http_error(503), _http_error(503)])
        slept: list[float] = []
        with self.assertRaises(RuntimeError) as caught:
            llm._post_json(
                "https://api.example/v1/chat/completions", {}, {}, 30.0,
                opener=opener, sleep=slept.append,
            )
        self.assertIn("503", str(caught.exception))
        self.assertEqual(opener.calls, llm.MAX_ATTEMPTS)
        self.assertEqual(len(slept), llm.MAX_ATTEMPTS - 1)

    def test_a_short_retry_after_is_honoured(self):
        _, _, slept = self.post(
            [_http_error(429, {"Retry-After": "2"}), _Response(b'{"ok": true}')]
        )
        self.assertEqual(slept, [2.0])

    def test_a_long_retry_after_is_capped(self):
        _, _, slept = self.post(
            [_http_error(429, {"Retry-After": "120"}), _Response(b'{"ok": true}')]
        )
        self.assertEqual(slept, [llm.MAX_RETRY_AFTER])

    def test_a_connection_error_is_not_retried(self):
        opener = _Opener([urllib.error.URLError("refused")])
        with self.assertRaises(RuntimeError) as caught:
            llm._post_json("https://api.example/v1/x", {}, {}, 30.0, opener=opener, sleep=lambda _: None)
        self.assertIn("could not reach", str(caught.exception))
        self.assertEqual(opener.calls, 1)

    def test_the_providers_post_through_the_retrying_transport(self):
        self.assertIs(llm.OpenAICompatibleLLM(api_key="k", model="m")._transport, llm._post_json)
        self.assertIs(llm.GeminiLLM(api_key="k", model="m")._transport, llm._post_json)


if __name__ == "__main__":
    unittest.main()
