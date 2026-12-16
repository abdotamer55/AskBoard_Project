# owner: A | the card vector store behind the LLM protocol (contract 7)
"""The card vector store: build it, load it, and say when it is stale.

Contract 7 puts ``embed()`` on the ``LLM`` protocol, and ``askboard/llm.py``
(lane B) implements it for every provider, the offline mock included. The note
at the end of ``docs/CONTRACTS.md`` gives this file the other half: the *store*
of card vectors. Nothing here re-implements ``embed()``; this module calls it.

* :func:`card_text` - the one text of a card that both halves of retrieval read.
* :func:`build_vectors` - embed every card once and write ``data/vectors.json``.
* :func:`load_vectors` / :func:`vectors_are_current` - read it back, and decide
  whether it still matches the cards and the embedder that produced it.
* :func:`scores_for` - the question against the stored card vectors, or ``None``
  when there is no usable file, so retrieval falls back to BM25 alone.
* :func:`cosine` - the similarity those scores are built from.

``data/vectors.json`` is gitignored (CONTRIBUTING), so CI and a fresh clone have
no file at all, and the offline embedder is ``MockLLM``: a hashed bag of words
whose similarities mean nothing beyond shared tokens. So :func:`scores_for`
returns ``None`` when the file is missing, stale, built by another model, or
when the embedder is the mock. ``None`` is the normal offline path, not a
failure: retrieval has to be right without this file, and it is.

The file, format 1::

    {"format": 1, "model": "gemini", "dim": 3072, "cards": 6,
     "fingerprint": "<sha256 over the id and text hash of every card>",
     "vectors": [{"id": "HS-001", "text_sha": "<sha256 of card_text>",
                  "vector": [0.01, ...]}]}

The fingerprint covers the ids and the text, so editing a card or adding one
makes the file stale instead of silently answering from an old vector.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Sequence

from askboard.models import Card

__all__ = [
    "FORMAT",
    "VECTORS_PATH",
    "build_vectors",
    "card_text",
    "cosine",
    "default_embedder",
    "fingerprint",
    "load_vectors",
    "scores_for",
    "text_sha",
    "vectors_are_current",
]

FORMAT = 1
VECTORS_PATH = Path(__file__).resolve().parents[1] / "data" / "vectors.json"

# The fields of a card that retrieval may match on.
_CARD_FIELDS = ("metric", "page", "statement", "evidence", "method", "so_what", "body_ar")


def card_text(card: Card) -> str:
    """Every field of a card that retrieval may match on, as one text.

    The Arabic block is in here on purpose: it is the only place an Arabic
    question can meet a card, since the English fields carry English city and
    unit names. The id is left out, so ``HS-001`` in a question cannot score.
    """
    parts = [getattr(card, field) or "" for field in _CARD_FIELDS]
    parts.append(" ".join(card.dimensions or []))
    return "\n".join(part for part in parts if part)


def text_sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def fingerprint(cards: Sequence[Card]) -> str:
    """A digest of which cards exist and what they say, order-independent."""
    digest = hashlib.sha256()
    for card_id, text in sorted((card.id, card_text(card)) for card in cards):
        digest.update(card_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(text_sha(text).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def default_embedder() -> Any:
    """The embedder the environment asks for: the offline mock unless a key is set."""
    from askboard.llm import get_llm

    return get_llm()


def _embedder_name(embedder: Any) -> str:
    name = getattr(embedder, "name", None)
    if isinstance(name, str) and name.strip():
        return name.strip().lower()
    return type(embedder).__name__.lower()


def _dimension(payload: dict) -> int:
    vectors = payload.get("vectors") or []
    if not vectors:
        return 0
    return len(vectors[0].get("vector") or [])


def build_vectors(
    cards: Sequence[Card],
    embedder: Any | None = None,
    path: str | Path | None = None,
) -> dict:
    """Embed every card and write the store. Returns the payload it wrote.

    One call for all cards, so a real provider pays for one request. The file is
    written through a temporary name and moved into place, so a half-written
    store is never left behind for the next reader.
    """
    cards = list(cards)
    if not cards:
        raise ValueError("build_vectors needs at least one card")
    embedder = embedder if embedder is not None else default_embedder()
    texts = [card_text(card) for card in cards]
    vectors = embedder.embed(texts)
    if len(vectors) != len(cards):
        raise RuntimeError(f"embedder returned {len(vectors)} vectors for {len(cards)} cards")
    dim = len(vectors[0]) if vectors else 0
    if dim == 0:
        raise RuntimeError("embedder returned empty vectors")

    payload = {
        "format": FORMAT,
        "model": _embedder_name(embedder),
        "dim": dim,
        "cards": len(cards),
        "fingerprint": fingerprint(cards),
        "vectors": [
            {"id": card.id, "text_sha": text_sha(text), "vector": [float(x) for x in vector]}
            for card, text, vector in zip(cards, texts, vectors)
        ],
    }

    target = Path(path) if path is not None else VECTORS_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, target)
    return payload


def load_vectors(path: str | Path | None = None) -> dict | None:
    """Read the store back, or ``None`` when there is nothing usable to read.

    Missing, unreadable, malformed, or a format this code does not know: all
    ``None``. A store that cannot be read is the same as no store, and that is
    a case retrieval already handles.
    """
    target = Path(path) if path is not None else VECTORS_PATH
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        return None
    vectors = payload.get("vectors")
    if not isinstance(vectors, list) or not vectors:
        return None
    for item in vectors:
        if not isinstance(item, dict) or not isinstance(item.get("vector"), list):
            return None
    return payload


def vectors_are_current(
    payload: dict | None, cards: Sequence[Card], model: str | None = None
) -> bool:
    """Does this store still describe these cards, made by this embedder?"""
    if not payload:
        return False
    cards = list(cards)
    if payload.get("fingerprint") != fingerprint(cards):
        return False
    if payload.get("dim") != _dimension(payload):
        return False
    if model is not None and str(payload.get("model") or "").lower() != model.lower():
        return False
    return True


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity, 0.0 when either side is empty or all zeros."""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def scores_for(
    question: str,
    cards: Sequence[Card],
    embedder: Any | None = None,
    path: str | Path | None = None,
) -> dict[str, float] | None:
    """Similarity per card id, or ``None`` when there are no usable vectors.

    ``None`` for: an empty question, no cards, a missing or stale file, a file
    built by a different model than the one running now, and the offline mock
    (its vectors are a hash of the tokens, and ranking on them would only add
    noise to BM25). The caller treats ``None`` as "BM25 alone".
    """
    if not isinstance(question, str) or not question.strip():
        return None
    cards = list(cards)
    if not cards:
        return None
    embedder = embedder if embedder is not None else default_embedder()
    model = _embedder_name(embedder)
    if model == "mock":
        return None
    payload = load_vectors(path)
    if not vectors_are_current(payload, cards, model):
        return None

    stored = {item["id"]: item["vector"] for item in payload["vectors"]}
    missing = [card.id for card in cards if card.id not in stored]
    if missing:
        return None
    try:
        question_vector = embedder.embed([question])[0]
    except Exception:  # a provider that is down must not break retrieval
        return None
    return {card.id: cosine(question_vector, stored[card.id]) for card in cards}
