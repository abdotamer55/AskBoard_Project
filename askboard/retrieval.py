# owner: A | BM25 and hybrid search plus coverage (contract 2)
"""Retrieval over the card store: contract 2.

``search(question, k=5)`` returns the cards that match, best first, and
``coverage(question, hits)`` says how much of the question those cards actually
answer. Both are what the pipeline's refusal gate reads, so both are documented
here rather than left to the caller to guess.

How a card is scored
    BM25 over :func:`askboard.embed.card_text` (the card's own words, Arabic
    block included), with the standard k1=1.5, b=0.75. BM25 is the half that
    always runs: it needs no key, no file and no network.

    When ``data/vectors.json`` is present, current, and built by the embedder
    that is running now, each card also gets a cosine similarity from
    :func:`askboard.embed.scores_for`, and the two are mixed 0.6 BM25 / 0.4
    vectors. When there is no usable store - the normal offline and CI case -
    the mix is BM25 alone at full weight. The scores are comparable either way,
    because each half is divided by its own maximum first.

How coverage is measured
    ``coverage`` is the share of the question's *concepts* that the retrieved
    cards actually mention, 0.0 to 1.0. A concept is either a metric or a
    dimension from ``data/vocabulary.yaml`` (found through any of its Arabic or
    English synonyms, longest alias first) or a leftover content word. A
    concept counts as covered when any of its forms appears in the text of the
    hits. So a question naming a city no card talks about scores below one that
    a card covers, which is exactly what the refusal gate needs to see.

    The number is set-level: it describes the hits as a group, not one card.
    ``Hit.coverage`` carries the same number on every hit in the list; nothing
    downstream should read it per-card.

What never raises
    Contract 2: an empty question, an empty store and a question that matches
    nothing all return ``[]``. :func:`askboard.cards.load_cards` raises
    ``CardError`` on a missing or empty directory, so the store load is wrapped
    here: contract 2's promise wins over that behaviour.

    python -m askboard.retrieval "متوسط سعر المتر في الساحل الشمالي"
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Sequence

from askboard import embed
from askboard.cards import DEFAULT_CARDS_DIR, CardError, load_cards, parse_yaml
from askboard.lang import normalize
from askboard.models import Card, Hit

__all__ = [
    "BM25_B",
    "BM25_K1",
    "BM25_WEIGHT",
    "CardStore",
    "STOPWORDS",
    "VECTOR_WEIGHT",
    "coverage",
    "default_store",
    "k_default",
    "load_store",
    "search",
    "tokens",
]

BM25_K1 = 1.5
BM25_B = 0.75
BM25_WEIGHT = 0.6
VECTOR_WEIGHT = 0.4

# كلمات وظيفية بتتشال من السؤال. مفيش كلمة هنا موجودة في قاموس المرادفات،
# عشان مرادف زي "الوحدة بكام" ميتقسمش قبل ما يتطابق.
STOPWORDS = frozenset(
    """
    في من على عن الى الي هو هي هل ما ماذا ايه ايش يا ثم او و لكن ان لا لم لن قد
    كل بعض عند لدي مع هذا هذه ذلك تلك التي الذي اللي كده كدا بتاع بتاعت
    لو ازاي امتى فين اكون كان كانت يكون تكون كام بكام
    the a an is are was were be been being of in on at to for from by with and
    or but not no do does did what which who whom whose how when where why it
    its this that these those there here i you he she we they me my your our
    their as if then than so such can could should would will just about into
    over under again also very only own same too now s t don much many
    """.split()
)

_WORD = re.compile(r"[\w\u0600-\u06FF]+")
_DIMENSION_KEYS = ("metrics", "dimensions")

# أداة التعريف وحروف الجر الملزوقة: المتر -> متر، بالتقسيط -> تقسيط.
# نفس فكرة spec.py (lane B) بس محلية هنا، عشان البحث يتطابق مع نص الكارت.
_PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال")


def _strip_prefix(word: str) -> str:
    for prefix in _PREFIXES:
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            return word[len(prefix):]
    return word


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


def _split(text: str) -> list[str]:
    """الكلمات بعد التطبيع: الـ ``_`` بتتفصل وأداة التعريف بتتشال.

    ``median_price_egp`` تبقى ثلاث كلمات، و``المتر`` تبقى ``متر``، فالسؤال
    العربي يتطابق مع نص الكارت العربي من غير ما ندوّر على كل صيغة.
    """
    normalized = normalize(text or "").replace("_", " ")
    return [_strip_prefix(word) for word in _WORD.findall(normalized)]


def tokens(text: str) -> list[str]:
    """The content words of a text: normalized, lowercased, stopwords dropped."""
    return [
        word
        for word in _split(text)
        if len(word) > 1 and word not in STOPWORDS
    ]


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


class CardStore:
    """A card set with its BM25 index, built once and reused."""

    def __init__(self, cards: Iterable[Card]) -> None:
        self.cards: list[Card] = list(cards)
        self.docs: list[list[str]] = [tokens(embed.card_text(card)) for card in self.cards]
        self.df: dict[str, int] = {}
        for doc in self.docs:
            for word in set(doc):
                self.df[word] = self.df.get(word, 0) + 1
        self.avgdl = (
            sum(len(doc) for doc in self.docs) / len(self.docs) if self.docs else 0.0
        )

    def __len__(self) -> int:
        return len(self.cards)

    def __bool__(self) -> bool:
        return bool(self.cards)

    def __repr__(self) -> str:  # pragma: no cover - for the CLI and debugging
        return f"CardStore({len(self.cards)} cards)"


def load_store(directory: str | Path | None = None) -> CardStore:
    """Read a card directory into a store; an unreadable one is an empty store."""
    try:
        cards = load_cards(directory)
    except CardError:
        return CardStore([])
    return CardStore(cards)


@lru_cache(maxsize=4)
def _cached_store(directory: str | None) -> CardStore:
    return load_store(directory)


def default_store(directory: str | Path | None = None) -> CardStore:
    """The store retrieval uses when the caller does not pass one."""
    return _cached_store(str(directory) if directory is not None else None)


def k_default() -> int:
    """5, or ``config.k`` once lane C's ``askboard/config.py`` defines it."""
    try:
        from askboard import config
    except Exception:  # config.py is a stub today, and a broken one must not break search
        return 5
    value = getattr(config, "k", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 5


# ---------------------------------------------------------------------------
# BM25 and the hybrid mix
# ---------------------------------------------------------------------------


def _bm25(store: CardStore, query: Sequence[str]) -> list[float]:
    """BM25 per card, in card order."""
    total = len(store.cards)
    scores = [0.0] * total
    if not total:
        return scores
    for term in query:
        df = store.df.get(term, 0)
        if not df:
            continue
        idf = math.log(1.0 + (total - df + 0.5) / (df + 0.5))
        for index, doc in enumerate(store.docs):
            tf = doc.count(term)
            if not tf:
                continue
            length = len(doc) or 1
            denominator = tf + BM25_K1 * (1.0 - BM25_B + BM25_B * length / (store.avgdl or 1.0))
            scores[index] += idf * tf * (BM25_K1 + 1.0) / denominator
    return scores


def _normalise(values: Sequence[float]) -> list[float]:
    top = max(values) if values else 0.0
    if top <= 0.0:
        return [0.0 for _ in values]
    return [max(0.0, value) / top for value in values]


def _combine(
    store: CardStore, query: Sequence[str], vector_scores: dict[str, float] | None
) -> list[float]:
    """The hybrid score per card. No vectors means BM25 at full weight."""
    bm25 = _normalise(_bm25(store, query))
    if vector_scores is None:
        return bm25
    vectors = _normalise([vector_scores.get(card.id, 0.0) for card in store.cards])
    return [
        BM25_WEIGHT * lexical + VECTOR_WEIGHT * dense
        for lexical, dense in zip(bm25, vectors)
    ]


# ---------------------------------------------------------------------------
# Contract 2
# ---------------------------------------------------------------------------


def search(
    question: str,
    k: int | None = None,
    *,
    store: CardStore | None = None,
    embedder: Any | None = None,
) -> list[Hit]:
    """The cards that match, best first, at most ``k`` of them.

    ``k`` defaults to :func:`k_default`. ``store`` and ``embedder`` exist so a
    test can hand over a small card set or a fake embedder; left out, the real
    card directory and the embedder the environment asks for are used. Sorted by
    descending score, ties broken by card id so the order is the same every run.
    """
    if not isinstance(question, str) or not question.strip():
        return []
    store = store if store is not None else default_store()
    if not store or not store.cards:
        return []
    limit = k_default() if k is None else int(k)
    if limit <= 0:
        return []

    query = tokens(question)
    if not query:
        return []

    vector_scores = embed.scores_for(question, store.cards, embedder=embedder)
    scores = _combine(store, query, vector_scores)
    order = sorted(
        range(len(store.cards)), key=lambda index: (-scores[index], store.cards[index].id)
    )
    chosen = [index for index in order if scores[index] > 0.0][:limit]
    hits = [Hit(store.cards[index], scores[index], 0.0) for index in chosen]
    shared = coverage(question, hits)
    return [replace(hit, coverage=shared) for hit in hits]


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Concept:
    """One thing the question asks about, and the forms that would cover it."""

    key: str
    forms: tuple[str, ...]


@lru_cache(maxsize=1)
def _alias_table() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """(alias, concept key, all forms of that concept), longest alias first."""
    path = DEFAULT_CARDS_DIR.parent / "vocabulary.yaml"
    try:
        vocabulary = parse_yaml(path.read_text(encoding="utf-8-sig").splitlines(), str(path))
    except (OSError, CardError):
        return ()
    if not isinstance(vocabulary, dict):
        return ()

    rows: list[tuple[str, str, tuple[str, ...]]] = []
    for section in _DIMENSION_KEYS:
        entries = vocabulary.get(section)
        if not isinstance(entries, dict):
            continue
        for name, entry in entries.items():
            if not isinstance(name, str):
                continue
            key = f"{section[:-1]}:{name}"
            forms = [name.replace("_", " ")]
            if isinstance(entry, dict):
                for field in ("ar", "en"):
                    values = entry.get(field)
                    if isinstance(values, list):
                        forms.extend(str(value) for value in values)
            normalized_forms = tuple(
                dict.fromkeys(
                    " ".join(_split(text)) for text in forms if " ".join(_split(text))
                )
            )
            for form in normalized_forms:
                rows.append((form, key, normalized_forms))
    rows.sort(key=lambda row: -len(row[0].split()))
    return tuple(rows)


def _concepts(question: str) -> list[_Concept]:
    """The question as concepts: vocabulary entries first, then content words."""
    if not isinstance(question, str) or not question.strip():
        return []
    padded = " " + " ".join(_split(question)) + " "
    found: list[_Concept] = []
    for alias, key, forms in _alias_table():
        if f" {alias} " in padded:
            found.append(_Concept(key, forms))
            padded = padded.replace(f" {alias} ", " | ")

    seen = {concept.key for concept in found}
    for word in padded.replace("|", " ").split():
        if len(word) < 2 or word in STOPWORDS:
            continue
        key = f"word:{word}"
        if key in seen:
            continue
        seen.add(key)
        found.append(_Concept(key, (word,)))
    return found


def coverage(question: str, hits: Sequence[Hit]) -> float:
    """How much of the question the hits actually mention, 0.0 to 1.0.

    Set-level, as documented at the top of this module: the share of the
    question's concepts that appear in the text of the hits, 0.0 when there are
    no hits or the question has no concepts.
    """
    concepts = _concepts(question)
    if not concepts or not hits:
        return 0.0
    text = " " + " ".join(" ".join(_split(embed.card_text(hit.card))) for hit in hits) + " "
    covered = sum(
        1 for concept in concepts if any(f" {form} " in text for form in concept.forms)
    )
    return covered / len(concepts)


# ---------------------------------------------------------------------------
# Quick look from the command line
# ---------------------------------------------------------------------------


def _main(argv: list[str]) -> int:  # pragma: no cover - hand check only
    question = " ".join(argv[1:]).strip() or "What is the median asking price?"
    hits = search(question)
    print(f"question: {question}")
    if not hits:
        print("no hits, coverage 0.0")
        return 0
    for hit in hits:
        print(f"  {hit.card.id}  score={hit.score:.4f}  {hit.card.metric}")
    print(f"coverage: {hits[0].coverage:.2f} over {len(hits)} hits")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys

    raise SystemExit(_main(sys.argv))
