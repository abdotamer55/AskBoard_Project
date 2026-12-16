# owner: A | drives search and coverage and returns ranked hits
"""The Retriever: contract 2's two functions behind one call.

Nothing in ``docs/CONTRACTS.md`` defines this file, so this module defines it.
The pipeline calls :func:`run` and reads the result:

    def run(question: str, k: int | None = None, *,
            store: CardStore | None = None, embedder: Any | None = None) -> RetrieverResult

    RetrieverResult.question   the question as it was asked
    RetrieverResult.hits       the ranked cards, best first, at most k (what
                               askboard.retrieval.search returns)
    RetrieverResult.coverage   the set-level coverage of those hits, 0.0 to 1.0,
                               the number the pipeline's refusal gate compares
                               with MIN_COVERAGE
    RetrieverResult.k          the k that was used, after the default was applied

``k`` left out means :func:`askboard.retrieval.k_default` (5, or ``config.k``
when lane C defines it). ``store`` and ``embedder`` are for tests: a small card
set, or a fake embedder. The real ones are the card directory and the embedder
the environment asks for.

Deliberately *not* in the signature: the ``Spec``. Contract 2's
``search(question, k)`` takes the question and nothing else, so filtering on the
spec's metric and filters here would be a contract change, and a contract change
needs all three lanes to approve it. If that is agreed later, the parameter goes
here and the filtering goes in ``search``; the pipeline still passes nothing but
the question until then.

:func:`trace_note` writes the ``retrieve`` trace line in the shape contract 5
uses (``key=value`` pairs, one step, one note), so the pipeline does not have to
invent a format of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from askboard.models import Hit
from askboard.retrieval import CardStore, default_store, k_default, search

__all__ = ["RetrieverResult", "run", "trace_note"]


@dataclass
class RetrieverResult:
    """What the Retriever hands to the pipeline."""

    question: str
    hits: list[Hit]
    coverage: float
    k: int


def run(
    question: str,
    k: int | None = None,
    *,
    store: CardStore | None = None,
    embedder: Any | None = None,
) -> RetrieverResult:
    """Search the cards for the question and report the set coverage with them."""
    limit = k_default() if k is None else int(k)
    store = store if store is not None else default_store()
    hits = search(question, limit, store=store, embedder=embedder)
    shared = hits[0].coverage if hits else 0.0
    return RetrieverResult(question=question, hits=hits, coverage=shared, k=limit)


def trace_note(result: RetrieverResult) -> str:
    """The note for the pipeline's ``retrieve`` trace entry (contract 5)."""
    top = result.hits[0].card.id if result.hits else "-"
    return f"k={result.k} hits={len(result.hits)} top={top} coverage={result.coverage:.2f}"
