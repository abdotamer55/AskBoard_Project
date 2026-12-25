# owner: A (temporary, until B and C take these files over) | the model providers of contract 7 and the contract shapes they speak
"""Tests for askboard/llm.py and askboard/models.py.

The mock is the one that has to be trustworthy: if it invented a number, every
test built on it would pass for the wrong reason. So these tests check that the
number and the citation in a mock answer come out of the prompt, that it answers
in the language it was asked in, and that it runs with the network taken away.

The two real providers are checked on what they send, through a fake transport,
so nothing here needs a key or a connection.
"""

from __future__ import annotations

import dataclasses
import io
import os
import re
import socket
import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from askboard import cards, llm, models  # noqa: E402
from askboard.models import LLM, Card  # noqa: E402

SYSTEM = "You answer only from the cards below. Every number must come from a card, and you cite its id."

USER_EN = """Question: what is the median asking price in the extract?

[HS-001]
Statement: the median asking price is 2,750,000 EGP and the mean is 4,379,581 EGP.
Evidence:
- Median asking price, all listings: 2,750,000 EGP
- Listings in the extract: 25,111

[HS-004]
Evidence:
- Apartments: 8,026 listings, 32.0%
"""

USER_AR = """السؤال: إيه وسيط سعر الطلب؟

[HS-001]
الوسيط: 2,750,000 EGP على 25,111 وحدة

[HS-004]
- شقق: 8,026 وحدة، 32.0%
"""

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
CARD_ID = re.compile(r"\b[A-Z][A-Z0-9]{1,5}-\d{2,4}\b")
ARABIC = re.compile(r"[\u0600-\u06FF]")


def fake_transport(response):
    calls = []

    def transport(url, payload, headers, timeout):
        calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        return response

    return transport, calls


class MockLLMGroundingTest(unittest.TestCase):
    def setUp(self):
        self.mock = llm.MockLLM()

    def test_it_cites_the_top_card(self):
        answer = self.mock.complete(SYSTEM, USER_EN)
        self.assertIn("HS-001", answer)
        self.assertNotIn("HS-004", answer)

    def test_every_number_it_answers_with_is_in_the_prompt(self):
        prompt = SYSTEM + "\n" + USER_EN
        answer = self.mock.complete(SYSTEM, USER_EN)
        numbers = NUMBER.findall(answer)
        self.assertTrue(numbers, "the answer quotes no number at all")
        for number in numbers:
            self.assertIn(number, prompt, f"{number!r} in the answer is not in the prompt")

    def test_it_quotes_a_line_from_the_cited_card_not_from_another(self):
        answer = self.mock.complete(SYSTEM, USER_EN)
        self.assertIn("2,750,000 EGP", answer)
        self.assertNotIn("32.0%", answer)

    def test_it_answers_in_english_when_asked_in_english(self):
        answer = self.mock.complete(SYSTEM, USER_EN)
        self.assertFalse(ARABIC.search(answer))
        self.assertIn("says", answer)

    def test_it_answers_in_arabic_when_asked_in_arabic(self):
        answer = self.mock.complete(SYSTEM, USER_AR)
        self.assertTrue(ARABIC.search(answer))
        self.assertIn("HS-001", answer)

    def test_the_arabic_answer_still_quotes_the_prompt(self):
        prompt = SYSTEM + "\n" + USER_AR
        answer = self.mock.complete(SYSTEM, USER_AR)
        for number in NUMBER.findall(answer):
            self.assertIn(number, prompt)

    def test_it_is_deterministic(self):
        first = self.mock.complete(SYSTEM, USER_EN)
        second = llm.MockLLM().complete(SYSTEM, USER_EN)
        self.assertEqual(first, second)

    def test_it_cites_nothing_when_the_prompt_holds_no_card(self):
        answer = self.mock.complete("Be helpful.", "What is the meaning of life?")
        self.assertIsNone(CARD_ID.search(answer), f"invented a citation: {answer!r}")

    def test_it_says_so_in_arabic_too(self):
        answer = self.mock.complete("ساعد.", "إيه معنى الحياة؟")
        self.assertTrue(ARABIC.search(answer))
        self.assertIsNone(CARD_ID.search(answer))

    def test_an_arabic_question_quotes_the_arabic_block(self):
        user = (
            "<question>\nإيه وسيط سعر المتر للشقق؟\n</question>\n\n"
            '<card id="HS-006">\n'
            "Statement: Apartments trade at a median 10,580 EGP per square metre.\n"
            "Arabic (AR):\nوسيط سعر المتر للشقق 10,580 EGP، والتوأم 21,818 EGP للمتر.\n"
            "</card>"
        )
        answer = self.mock.complete(SYSTEM, user)
        self.assertIn("وسيط سعر المتر للشقق", answer)
        self.assertNotIn("Apartments trade", answer)
        self.assertIn("HS-006", answer)

    def test_an_english_question_still_quotes_the_english_line(self):
        # الكارت فيه عربي، بس السؤال إنجليزي: الإجابة تفضل إنجليزي
        user = (
            "<question>\nWhat is the median price per m2?\n</question>\n\n"
            '<card id="HS-006">\n'
            "Statement: Apartments trade at a median 10,580 EGP per square metre.\n"
            "Arabic (AR):\nوسيط سعر المتر للشقق 10,580 EGP.\n"
            "</card>"
        )
        answer = self.mock.complete(SYSTEM, user)
        self.assertIn("Apartments trade", answer)
        self.assertFalse(ARABIC.search(answer), f"إنجليزي بقى عربي: {answer!r}")

    def test_it_respects_max_tokens(self):
        answer = self.mock.complete(SYSTEM, USER_EN, max_tokens=5)
        self.assertLessEqual(len(answer), 20)

    def test_it_records_what_it_was_asked(self):
        self.mock.complete(SYSTEM, USER_EN, max_tokens=123)
        self.assertEqual(self.mock.calls[-1]["max_tokens"], 123)
        self.assertEqual(self.mock.calls[-1]["user"], USER_EN)

    def test_it_works_with_the_network_taken_away(self):
        with mock.patch.object(socket, "socket", side_effect=RuntimeError("no network in CI")):
            answer = self.mock.complete(SYSTEM, USER_EN)
            vectors = self.mock.embed(["median asking price", "وسيط السعر"])
        self.assertIn("HS-001", answer)
        self.assertEqual(len(vectors), 2)


class MockLLMEmbeddingTest(unittest.TestCase):
    def setUp(self):
        self.mock = llm.MockLLM()

    def test_it_returns_one_vector_per_text_with_a_fixed_width(self):
        vectors = self.mock.embed(["median asking price", "unit type mix", ""])
        self.assertEqual(len(vectors), 3)
        for vector in vectors:
            self.assertEqual(len(vector), self.mock.dim)
            self.assertTrue(all(isinstance(value, float) for value in vector))

    def test_vectors_are_normalised(self):
        for vector in self.mock.embed(["median asking price in the north coast"]):
            length = sum(value * value for value in vector) ** 0.5
            self.assertAlmostEqual(length, 1.0, places=9)

    def test_the_same_text_gives_the_same_vector_in_a_new_object(self):
        first = self.mock.embed(["cash versus installment"])[0]
        second = llm.MockLLM().embed(["cash versus installment"])[0]
        self.assertEqual(first, second)

    def test_different_text_gives_a_different_vector(self):
        first, second = self.mock.embed(["median asking price", "unit type mix"])
        self.assertNotEqual(first, second)

    def test_similar_text_scores_higher_than_unrelated_text(self):
        question, close, far = self.mock.embed(
            [
                "median asking price",
                "the median asking price is 2,750,000 EGP",
                "chalets in the north coast",
            ]
        )

        def dot(a, b):
            return sum(x * y for x, y in zip(a, b))

        self.assertGreater(dot(question, close), dot(question, far))

    def test_no_texts_is_no_vectors(self):
        self.assertEqual(self.mock.embed([]), [])


class ProtocolTest(unittest.TestCase):
    def test_the_mock_satisfies_contract_seven(self):
        self.assertIsInstance(llm.MockLLM(), LLM)
        self.assertIsInstance(llm.OpenAICompatibleLLM(api_key="k", model="m"), LLM)
        self.assertIsInstance(llm.GeminiLLM(api_key="k", model="m"), LLM)

    def test_complete_keeps_the_contract_default(self):
        signature = llm.MockLLM.complete
        self.assertEqual(signature.__defaults__, (800,))


class OpenAITest(unittest.TestCase):
    def test_complete_sends_the_contract_shape(self):
        transport, calls = fake_transport(
            {"choices": [{"message": {"content": "  HS-001 says 2,750,000 EGP.  "}}]}
        )
        provider = llm.OpenAICompatibleLLM(
            api_key="test-key", model="some-model", base_url="https://example.test/v1/", transport=transport
        )
        answer = provider.complete(SYSTEM, USER_EN, max_tokens=200)
        self.assertEqual(answer, "HS-001 says 2,750,000 EGP.")
        call = calls[0]
        self.assertEqual(call["url"], "https://example.test/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(call["payload"]["model"], "some-model")
        self.assertEqual(call["payload"]["max_tokens"], 200)
        self.assertEqual(call["payload"]["messages"][0]["role"], "system")
        self.assertEqual(call["payload"]["messages"][1]["content"], USER_EN)

    def test_embed_sends_every_text_and_reads_every_vector(self):
        transport, calls = fake_transport({"data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3, 0.4]}]})
        provider = llm.OpenAICompatibleLLM(api_key="test-key", model="m", transport=transport)
        vectors = provider.embed(["a", "b"])
        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])
        self.assertEqual(calls[0]["url"].endswith("/embeddings"), True)
        self.assertEqual(calls[0]["payload"]["input"], ["a", "b"])

    def test_no_texts_makes_no_request(self):
        transport, calls = fake_transport({"data": []})
        provider = llm.OpenAICompatibleLLM(api_key="test-key", model="m", transport=transport)
        self.assertEqual(provider.embed([]), [])
        self.assertEqual(calls, [])

    def test_a_missing_key_is_a_clear_error_not_a_request(self):
        transport, calls = fake_transport({})
        with mock.patch.dict(os.environ, {}, clear=True):
            provider = llm.OpenAICompatibleLLM(model="m", transport=transport)
        with self.assertRaises(RuntimeError) as caught:
            provider.complete(SYSTEM, USER_EN)
        self.assertIn("OPENAI_API_KEY", str(caught.exception))
        self.assertEqual(calls, [])

    def test_the_model_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k", "OPENAI_MODEL": "env-model"}):
            provider = llm.OpenAICompatibleLLM()
        self.assertEqual(provider.model, "env-model")
        self.assertEqual(provider.api_key, "k")

    def test_a_missing_model_name_is_a_clear_error(self):
        transport, calls = fake_transport({})
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k"}, clear=True):
            provider = llm.OpenAICompatibleLLM(transport=transport)
        with self.assertRaises(RuntimeError) as caught:
            provider.complete(SYSTEM, USER_EN)
        self.assertIn("OPENAI_MODEL", str(caught.exception))
        self.assertEqual(calls, [])

    def test_no_key_is_hardcoded_in_the_module(self):
        source = Path(llm.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"sk-[A-Za-z0-9]{10,}")
        self.assertNotRegex(source, r"AIza[A-Za-z0-9_-]{20,}")


class GeminiTest(unittest.TestCase):
    def test_complete_sends_the_contract_shape(self):
        transport, calls = fake_transport(
            {"candidates": [{"content": {"parts": [{"text": "HS-001 says 2,750,000 EGP."}]}}]}
        )
        provider = llm.GeminiLLM(
            api_key="test-key", model="gemini-test", base_url="https://example.test/v1beta", transport=transport
        )
        answer = provider.complete(SYSTEM, USER_EN, max_tokens=256)
        self.assertEqual(answer, "HS-001 says 2,750,000 EGP.")
        call = calls[0]
        self.assertEqual(call["url"], "https://example.test/v1beta/models/gemini-test:generateContent")
        self.assertNotIn("test-key", call["url"], "the key must not travel in the URL")
        self.assertEqual(call["headers"]["x-goog-api-key"], "test-key")
        self.assertEqual(call["payload"]["systemInstruction"]["parts"][0]["text"], SYSTEM)
        self.assertEqual(call["payload"]["contents"][0]["parts"][0]["text"], USER_EN)
        self.assertEqual(call["payload"]["generationConfig"]["maxOutputTokens"], 256)

    def test_embed_uses_batch_embed_contents(self):
        transport, calls = fake_transport({"embeddings": [{"values": [0.5, 0.6]}, {"values": [0.7, 0.8]}]})
        provider = llm.GeminiLLM(api_key="test-key", embed_model="embed-test", transport=transport)
        self.assertEqual(provider.embed(["a", "b"]), [[0.5, 0.6], [0.7, 0.8]])
        self.assertTrue(calls[0]["url"].endswith("/models/embed-test:batchEmbedContents"))
        self.assertEqual(len(calls[0]["payload"]["requests"]), 2)

    def test_the_key_falls_back_to_google_api_key(self):
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "google-key"}, clear=True):
            provider = llm.GeminiLLM(model="m")
        self.assertEqual(provider.api_key, "google-key")

    def test_a_missing_key_is_a_clear_error(self):
        transport, calls = fake_transport({})
        with mock.patch.dict(os.environ, {}, clear=True):
            provider = llm.GeminiLLM(model="m", transport=transport)
        with self.assertRaises(RuntimeError) as caught:
            provider.complete(SYSTEM, USER_EN)
        self.assertIn("GEMINI_API_KEY", str(caught.exception))
        self.assertEqual(calls, [])


class _ScriptedTransport:
    """A transport that answers from a list: a dict is returned, an Exception raised."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, url, payload, headers, timeout):
        self.calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        item = self.script.pop(0) if self.script else RuntimeError("the script ran out")
        if isinstance(item, Exception):
            raise item
        return item


def answer(text):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def asked(transport):
    """The model ids a scripted transport was asked for, in order."""
    return [call["url"].split("/models/")[1].split(":")[0] for call in transport.calls]


class GeminiFallbackTest(unittest.TestCase):
    """A busy or slow model must not hold the answer: the next one is tried at once."""

    def provider(self, transport, **kwargs):
        kwargs.setdefault("api_key", "test-key")
        kwargs.setdefault("fallbacks", ["second", "third"])
        return llm.GeminiLLM(
            model="primary",
            base_url="https://example.test/v1beta",
            transport=transport,
            **kwargs,
        )

    def test_the_next_model_answers_when_the_first_is_busy(self):
        transport = _ScriptedTransport(
            [RuntimeError("HTTP 503: high demand"), answer("HS-001 says 2,750,000 EGP.")]
        )
        provider = self.provider(transport)
        self.assertEqual(provider.complete(SYSTEM, USER_EN), "HS-001 says 2,750,000 EGP.")
        self.assertEqual(asked(transport), ["primary", "second"])

    def test_a_retired_model_id_falls_through_too(self):
        transport = _ScriptedTransport([RuntimeError("HTTP 404: model not found"), answer("ok")])
        provider = self.provider(transport)
        self.assertEqual(provider.complete(SYSTEM, USER_EN), "ok")
        self.assertEqual(asked(transport), ["primary", "second"])

    def test_a_timeout_moves_to_the_next_model_with_a_short_timeout(self):
        transport = _ScriptedTransport(
            [TimeoutError("timed out"), TimeoutError("timed out"), answer("third answered")]
        )
        provider = self.provider(transport, attempt_timeout=0.5)
        self.assertEqual(provider.complete(SYSTEM, USER_EN), "third answered")
        self.assertEqual(asked(transport), ["primary", "second", "third"])
        for call in transport.calls:
            self.assertLessEqual(call["timeout"], 0.5)

    def test_the_busy_model_is_not_asked_twice(self):
        transport = _ScriptedTransport([RuntimeError("HTTP 503"), RuntimeError("HTTP 503"), answer("ok")])
        provider = self.provider(transport)
        provider.complete(SYSTEM, USER_EN)
        self.assertEqual(asked(transport), ["primary", "second", "third"])

    def test_the_whole_chain_failing_is_one_readable_arabic_error(self):
        transport = _ScriptedTransport([RuntimeError("HTTP 503"), RuntimeError("timed out")])
        provider = self.provider(transport)
        with self.assertRaises(llm.ModelUnavailable) as caught:
            provider.complete(SYSTEM, USER_EN)
        self.assertEqual(str(caught.exception), llm.MODEL_UNAVAILABLE_AR)
        self.assertTrue(ARABIC.search(str(caught.exception)))
        self.assertEqual(asked(transport), ["primary", "second", "third"])

    def test_the_budget_stops_the_chain_instead_of_stalling(self):
        class Slow:
            def __init__(self):
                self.calls = 0

            def __call__(self, url, payload, headers, timeout):
                self.calls += 1
                time.sleep(0.06)  # longer than the whole budget
                raise TimeoutError("timed out")

        slow = Slow()
        provider = self.provider(slow, total_budget=0.05)
        with self.assertRaises(llm.ModelUnavailable):
            provider.complete(SYSTEM, USER_EN)
        self.assertEqual(slow.calls, 1, "the budget was gone, so the second model was not tried")

    def test_the_fallback_list_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "a-flash, b-flash-lite"}):
            provider = llm.GeminiLLM(api_key="k", model="primary")
        self.assertEqual(provider.model_chain(), ["primary", "a-flash", "b-flash-lite"])
        with mock.patch.dict(os.environ, {"GEMINI_FALLBACK_MODELS": "none"}):
            provider = llm.GeminiLLM(api_key="k", model="primary")
        self.assertEqual(provider.model_chain(), ["primary"])

    def test_the_default_chain_is_the_documented_flash_list(self):
        # The ids were checked against https://ai.google.dev/gemini-api/docs/models
        # on 2026-12-25; this guards against a typo, not against Google retiring one.
        with mock.patch.dict(os.environ, {}, clear=True):
            provider = llm.GeminiLLM(api_key="k", model="gemini-3.8-flash")
        chain = provider.model_chain()
        self.assertEqual(chain[0], "gemini-3.8-flash")
        self.assertGreaterEqual(len(chain), 2)
        for model in chain[1:]:
            self.assertRegex(model, r"^gemini-3\.\d+-flash(-lite)?$")

    def test_the_key_never_reaches_the_error_or_the_log(self):
        secret = "AIzaSyD-EXAMPLE-KEY-1234567890"
        transport = _ScriptedTransport(
            [
                RuntimeError(f"400 bad request: key={secret}"),
                RuntimeError(f"HTTP 503 for x-goog-api-key: {secret}"),
                RuntimeError(secret),
            ]
        )
        provider = self.provider(transport, api_key=secret)
        with self.assertLogs("askboard.llm", level="WARNING") as logs:
            with self.assertRaises(llm.ModelUnavailable) as caught:
                provider.complete(SYSTEM, USER_EN)
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn(secret, "\n".join(logs.output))
        self.assertIn("***", "\n".join(logs.output))

    def test_the_default_transport_asks_each_model_once(self):
        """The real transport must not spend the budget retrying the busy model."""

        def busy(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 503, "high demand", {}, io.BytesIO(b'{"error": "high demand"}')
            )

        provider = llm.GeminiLLM(api_key="k", model="primary", fallbacks=["second"])
        with mock.patch("urllib.request.urlopen", side_effect=busy) as opener:
            with self.assertRaises(llm.ModelUnavailable):
                provider.complete(SYSTEM, USER_EN)
        self.assertEqual(opener.call_count, 2)

    def test_redact_takes_the_key_and_the_common_shapes_out(self):
        secret = "AIzaSyD-EXAMPLE-KEY-1234567890"
        text = f"failed key={secret} api_key: abc123 token=zzz authorization: Bearer {secret}"
        out = llm.redact(text, secret)
        for gone in (secret, "abc123", "zzz"):
            self.assertNotIn(gone, out)
        self.assertIn("***", out)


class FactoryTest(unittest.TestCase):
    def test_the_default_is_the_offline_mock(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsInstance(llm.get_llm(), llm.MockLLM)

    def test_the_environment_picks_the_provider(self):
        with mock.patch.dict(os.environ, {"ASKBOARD_LLM": "gemini", "GEMINI_API_KEY": "k", "GEMINI_MODEL": "m"}):
            self.assertIsInstance(llm.get_llm(), llm.GeminiLLM)
        with mock.patch.dict(os.environ, {"ASKBOARD_LLM": "openai", "OPENAI_API_KEY": "k", "OPENAI_MODEL": "m"}):
            self.assertIsInstance(llm.get_llm(), llm.OpenAICompatibleLLM)

    def test_an_unknown_name_is_refused(self):
        with self.assertRaises(ValueError):
            llm.get_llm("gpt-4-but-a-string")


class ModelsContractTest(unittest.TestCase):
    """Every shape in docs/CONTRACTS.md, field for field."""

    def test_card_is_contract_one(self):
        names = [field.name for field in dataclasses.fields(Card)]
        self.assertEqual(
            names,
            [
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
            ],
        )
        self.assertIsNone(Card.__dataclass_fields__["body_ar"].default)
        self.assertTrue(Card.__dataclass_params__.frozen)

    def test_the_other_shapes_are_contract_two_to_ten(self):
        expected = {
            "Hit": ["card", "score", "coverage"],
            "Spec": ["metric", "agg", "filters", "language", "missing", "unsupported", "raw"],
            "AnalystOutput": ["answer", "citations", "language", "computed"],
            "Verdict": ["accepted", "reasons", "retry_hint"],
            # contract 10, plus the card whose recipe produced the number
            "ComputeResult": ["value", "query", "rows", "ok", "error", "source"],
            "PipelineResult": [
                "answer",
                "citations",
                "refused",
                "refusal_reason",
                "needs_clarification",
                "rounds",
                "tokens_used",
                "trace",
            ],
        }
        for name, fields in expected.items():
            with self.subTest(shape=name):
                shape = getattr(models, name)
                self.assertEqual([field.name for field in dataclasses.fields(shape)], fields)

    def test_the_closed_lists_are_the_contract_lists(self):
        self.assertEqual(
            models.REJECTION_REASONS,
            (
                "no_citation",
                "unknown_card",
                "number_not_in_card",
                "stale_card",
                "missing_so_what",
                "off_question",
                "empty_answer",
            ),
        )
        self.assertEqual(
            models.TRACE_STEPS,
            ("spec", "retrieve", "compute", "analyze", "critique", "finalize"),
        )

    def test_a_pipeline_result_can_be_built_in_the_contract_order(self):
        result = models.PipelineResult("answer", ["HS-001"], False, None, False, 1, 42, [])
        self.assertEqual(result.tokens_used, 42)
        self.assertIsNone(result.refusal_reason)

    def test_the_card_reader_now_uses_the_contract_card(self):
        self.assertIs(cards.Card, models.Card)
        self.assertEqual([card.id for card in cards.load_cards()][0], "HS-001")


if __name__ == "__main__":
    unittest.main()
