# owner: A | the fixture question returns the right card first; coverage is between 0 and 1; a strange question returns []
"""Contract 2's three promises, plus the parts of retrieval the pipeline leans on.

Every test here runs offline: the card set is the real ``data/cards`` or a toy
store built from it, and the embedder is either the mock or a fake written in
this file. No vectors file is needed, and the tests that do need one write it to
a temporary directory.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from askboard import embed
from askboard.agents.retriever import RetrieverResult, run as retrieve, trace_note
from askboard.cards import load_cards
from askboard.llm import MockLLM
from askboard.models import Hit
from askboard.retrieval import (
    BM25_WEIGHT,
    CardStore,
    VECTOR_WEIGHT,
    coverage,
    default_store,
    k_default,
    load_store,
    search,
    tokens,
)


class FakeEmbedder:
    """A model that puts any text carrying one of its markers on one axis.

    ``zzz`` is in the toy card, ``qqq`` is not in any card: a question with
    ``qqq`` in it has no lexical overlap with anything, so only the vectors half
    can find the card. ``name`` is not ``mock``, so retrieval treats this as a
    real embedder and will use a vectors file built by it.
    """

    name = "fake"

    def __init__(self, markers=("zzz", "qqq")) -> None:
        self.markers = tuple(markers)

    def embed(self, texts):
        vectors = []
        for text in texts:
            lowered = (text or "").lower()
            has_marker = any(marker in lowered for marker in self.markers)
            vectors.append([1.0, 0.0, 0.0] if has_marker else [0.0, 1.0, 0.0])
        return vectors


def toy_store() -> CardStore:
    """HS-001 and HS-004, the first with a marker word no other card has."""
    cards = {card.id: card for card in load_cards()}
    marked = replace(cards["HS-001"], statement=cards["HS-001"].statement + " zzz")
    return CardStore([marked, cards["HS-004"]])


class SearchContractTests(unittest.TestCase):
    """Contract 2: what search returns, and what it refuses to do."""

    def setUp(self):
        self.store = default_store()

    def test_empty_question_returns_empty(self):
        self.assertEqual(search(""), [])
        self.assertEqual(search("   \n\t "), [])
        self.assertEqual(search(None), [])

    def test_empty_store_returns_empty(self):
        self.assertEqual(search("What is the median asking price?", store=CardStore([])), [])

    def test_a_strange_question_returns_empty(self):
        for question in ("مين أحسن لاعب في مصر؟", "who won the world cup", "!!!", "؟؟؟"):
            self.assertEqual(search(question, store=self.store), [], question)

    def test_hits_are_sorted_by_descending_score(self):
        hits = search("median asking price per square metre in a city", store=self.store)
        self.assertTrue(hits)
        scores = [hit.score for hit in hits]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all(0.0 < hit.score for hit in hits))

    def test_same_question_same_order_twice(self):
        question = "سعر المتر في مدينة"
        first = [hit.card.id for hit in search(question, store=self.store)]
        second = [hit.card.id for hit in search(question, store=self.store)]
        self.assertEqual(first, second)

    def test_k_is_respected(self):
        question = "median asking price"
        self.assertEqual(len(search(question, 1, store=self.store)), 1)
        self.assertEqual(len(search(question, 2, store=self.store)), 2)
        self.assertEqual(search(question, 0, store=self.store), [])
        self.assertEqual(search(question, -3, store=self.store), [])
        everything = len(search(question, 99, store=self.store))
        self.assertLessEqual(everything, len(self.store))

    def test_k_defaults_to_five(self):
        self.assertEqual(k_default(), 5)
        self.assertEqual(len(search("سعر", store=self.store)), min(5, len(self.store)))

    def test_the_fixture_questions_return_the_right_card_first(self):
        expected = {
            "What is the median asking price?": "HS-001",
            "وسيط سعر الطلب كام؟": "HS-001",
            "Which city has the highest price per square metre?": "HS-002",
            "أعلى سعر للمتر في أي مدينة؟": "HS-002",
            "إيه أرخص مدينة في سعر المتر؟": "HS-003",
            "What share of the listings are apartments?": "HS-004",
            "نسبة الشقق كام؟": "HS-004",
            "Is cash more expensive than installment?": "HS-005",
            "price per m2 for twin houses": "HS-006",
        }
        for question, card_id in expected.items():
            hits = search(question, store=self.store)
            self.assertTrue(hits, question)
            self.assertEqual(hits[0].card.id, card_id, question)

    def test_a_missing_card_directory_is_an_empty_store(self):
        with tempfile.TemporaryDirectory() as directory:
            store = load_store(Path(directory) / "not-here")
        self.assertFalse(store)
        self.assertEqual(search("median price", store=store), [])


class CoverageTests(unittest.TestCase):
    """Coverage is set-level, 0..1, and it drops when the cards miss the question."""

    def setUp(self):
        self.store = default_store()

    def test_coverage_is_between_zero_and_one(self):
        questions = (
            "What is the median asking price?",
            "وسيط سعر الطلب كام؟",
            "سعر المتر في الشيخ زايد",
            "unit type mix",
            "مين أحسن لاعب؟",
            "",
        )
        for question in questions:
            value = coverage(question, search(question, store=self.store))
            self.assertGreaterEqual(value, 0.0, question)
            self.assertLessEqual(value, 1.0, question)

    def test_no_hits_is_zero(self):
        self.assertEqual(coverage("مين أحسن لاعب؟", []), 0.0)
        self.assertEqual(coverage("", [Hit(self.store.cards[0], 1.0, 0.0)]), 0.0)

    def test_every_hit_carries_the_set_coverage(self):
        hits = search("median asking price", store=self.store)
        self.assertTrue(hits)
        values = {hit.coverage for hit in hits}
        self.assertEqual(len(values), 1)
        self.assertEqual(values.pop(), coverage("median asking price", hits))

    def test_a_covered_question_scores_one(self):
        question = "What is the median asking price?"
        self.assertEqual(coverage(question, search(question, store=self.store)), 1.0)

    def test_a_city_no_card_covers_scores_lower(self):
        covered = "وسيط سعر الطلب"
        uncovered = "وسيط سعر الطلب في الغردقة"
        self.assertLess(
            coverage(uncovered, search(uncovered, store=self.store)),
            coverage(covered, search(covered, store=self.store)),
        )

    def test_an_arabic_synonym_counts_as_the_metric(self):
        """«سعر المتر» is a vocabulary synonym, so it is a concept, not two words."""
        hits = search("سعر المتر", store=self.store)
        self.assertTrue(hits)
        self.assertEqual(coverage("سعر المتر", hits), 1.0)

    def test_stopwords_are_not_concepts(self):
        self.assertNotIn("كام", tokens("وسيط سعر الطلب كام؟"))
        self.assertNotIn("the", tokens("what is the median price"))
        self.assertIn("median", tokens("what is the median price"))

    def test_arabic_article_is_stripped(self):
        self.assertEqual(tokens("المتر"), tokens("متر"))
        self.assertEqual(tokens("بالكاش"), tokens("كاش"))


class HybridTests(unittest.TestCase):
    """The vectors half runs when it can, and gets out of the way when it cannot."""

    def test_without_a_vectors_file_the_score_is_bm25_alone(self):
        store = default_store()
        question = "median asking price"
        with mock.patch.object(embed, "VECTORS_PATH", Path(tempfile.mkdtemp()) / "none.json"):
            hits = search(question, store=store, embedder=FakeEmbedder())
        self.assertTrue(hits)
        self.assertEqual(hits[0].card.id, "HS-001")

    def test_the_mock_embedder_never_uses_vectors(self):
        store = toy_store()
        self.assertIsNone(embed.scores_for("zzz", store.cards, embedder=MockLLM()))

    def test_a_vector_match_without_lexical_overlap_is_found(self):
        store = toy_store()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vectors.json"
            embed.build_vectors(store.cards, FakeEmbedder(), path)
            with mock.patch.object(embed, "VECTORS_PATH", path):
                hits = search("qqq", store=store, embedder=FakeEmbedder())
            with mock.patch.object(embed, "VECTORS_PATH", path):
                without = search("qqq", store=store, embedder=None)
        self.assertEqual([hit.card.id for hit in hits], ["HS-001"])
        self.assertEqual(without, [])
        self.assertAlmostEqual(hits[0].score, VECTOR_WEIGHT, places=6)

    def test_a_stale_file_is_ignored(self):
        store = toy_store()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vectors.json"
            embed.build_vectors(store.cards, FakeEmbedder(), path)
            edited = CardStore([replace(store.cards[0], so_what="changed"), store.cards[1]])
            with mock.patch.object(embed, "VECTORS_PATH", path):
                self.assertIsNone(embed.scores_for("zzz", edited.cards, embedder=FakeEmbedder()))
                stale = search("zzz", store=edited, embedder=FakeEmbedder())
            with mock.patch.object(embed, "VECTORS_PATH", Path(directory) / "none.json"):
                alone = search("zzz", store=edited, embedder=FakeEmbedder())
        self.assertEqual([hit.card.id for hit in stale], [hit.card.id for hit in alone])
        self.assertEqual([hit.score for hit in stale], [hit.score for hit in alone])

    def test_a_file_from_another_model_is_ignored(self):
        store = toy_store()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vectors.json"
            payload = embed.build_vectors(store.cards, FakeEmbedder(), path)
            self.assertTrue(embed.vectors_are_current(payload, store.cards, "fake"))
            self.assertFalse(embed.vectors_are_current(payload, store.cards, "gemini"))

    def test_a_broken_file_is_no_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vectors.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertIsNone(embed.load_vectors(path))
            path.write_text(json.dumps({"format": 99, "vectors": []}), encoding="utf-8")
            self.assertIsNone(embed.load_vectors(path))

    def test_build_vectors_records_what_it_needs_to_be_checked(self):
        store = toy_store()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vectors.json"
            payload = embed.build_vectors(store.cards, FakeEmbedder(), path)
            written = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(written["format"], embed.FORMAT)
        self.assertEqual(written["model"], "fake")
        self.assertEqual(written["dim"], 3)
        self.assertEqual(written["cards"], 2)
        self.assertEqual(
            [item["id"] for item in written["vectors"]], [card.id for card in store.cards]
        )
        self.assertEqual(written["fingerprint"], embed.fingerprint(store.cards))
        self.assertEqual(payload["fingerprint"], embed.fingerprint(store.cards))

    def test_hybrid_weights_add_up(self):
        self.assertAlmostEqual(BM25_WEIGHT + VECTOR_WEIGHT, 1.0)


class RetrieverTests(unittest.TestCase):
    """The signature this file defines, since no contract defines it."""

    def test_run_returns_hits_and_the_set_coverage(self):
        result = retrieve("What is the median asking price?")
        self.assertIsInstance(result, RetrieverResult)
        self.assertEqual(result.question, "What is the median asking price?")
        self.assertEqual(result.k, 5)
        self.assertTrue(result.hits)
        self.assertEqual(result.coverage, result.hits[0].coverage)
        self.assertEqual(result.coverage, 1.0)

    def test_run_passes_k_through(self):
        self.assertEqual(len(retrieve("median asking price", 2).hits), 2)

    def test_run_on_nothing_is_empty_not_an_error(self):
        for question in ("", "   ", "مين أحسن لاعب؟"):
            result = retrieve(question)
            self.assertEqual(result.hits, [], question)
            self.assertEqual(result.coverage, 0.0, question)

    def test_trace_note_names_the_top_card_and_the_coverage(self):
        note = trace_note(retrieve("What is the median asking price?"))
        self.assertIn("top=HS-001", note)
        self.assertIn("coverage=1.00", note)
        self.assertIn("k=5", note)
        self.assertEqual(trace_note(retrieve("")), "k=5 hits=0 top=- coverage=0.00")

    def test_run_accepts_a_small_store(self):
        result = retrieve("zzz", store=toy_store(), embedder=FakeEmbedder())
        self.assertEqual([hit.card.id for hit in result.hits], ["HS-001"])


if __name__ == "__main__":
    unittest.main()
