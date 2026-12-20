# owner: C | contracts 1 and 6: Card, Hit, Spec, AnalystOutput, Verdict, ComputeResult, PipelineResult, the LLM protocol
"""The shapes every lane talks through, exactly as docs/CONTRACTS.md writes them.

Nothing in this file has behaviour. It is the vocabulary of the project: the
Retriever returns `Hit`, the Analyst returns `AnalystOutput`, the Critic returns
`Verdict`, the API returns `PipelineResult`, and the model sits behind `LLM`.
One definition each, so a field name means the same thing in every lane.

Two closed lists from the contracts live here too (contract 4's rejection
reasons and contract 5's trace step names). A closed list that is copied into
three files stops being closed, and the Critic and the tests both need to read
the same one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

__all__ = [
    "AnalystOutput",
    "Card",
    "ComputeResult",
    "Hit",
    "LLM",
    "PipelineResult",
    "REJECTION_REASONS",
    "Spec",
    "TRACE_STEPS",
    "Verdict",
]


# ---------------------------------------------------------------------------
# 1. Card
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Card:
    """One insight card, read from data/cards/<ID>.md.

    The id is unique, and every number that appears in an answer has to appear
    in the `evidence` of a cited card. A KPI card has the same shape with
    `dimensions` empty.
    """

    id: str
    project: str
    page: str
    metric: str
    date_range: str
    source: str
    statement: str
    evidence: str
    method: str
    so_what: str
    recipe: dict  # the query: table, columns, filter
    dimensions: list[str]  # empty on KPI cards
    body_ar: str | None = None


# ---------------------------------------------------------------------------
# 2. Retrieval
# ---------------------------------------------------------------------------


@dataclass
class Hit:
    """One card the Retriever matched, with its score and its coverage."""

    card: Card
    score: float
    coverage: float


# ---------------------------------------------------------------------------
# 3. Analyst
# ---------------------------------------------------------------------------


@dataclass
class AnalystOutput:
    """What the Analyst returns: the answer, the ids it cites, the language.

    `citations` must be a subset of the ids in the hits it was given, and when
    it used the compute tool, `computed` is the number that tool returned,
    unchanged.
    """

    answer: str
    citations: list[str]
    language: str
    computed: ComputeResult | None


# ---------------------------------------------------------------------------
# 4. Critic
# ---------------------------------------------------------------------------

# The only reasons a Verdict may carry. A new reason is a contract change.
REJECTION_REASONS = (
    "no_citation",
    "unknown_card",
    "number_not_in_card",
    "stale_card",
    "missing_so_what",
    "off_question",
    "empty_answer",
)


@dataclass
class Verdict:
    """The Critic's decision on one answer."""

    accepted: bool
    reasons: list[str]
    retry_hint: str


# ---------------------------------------------------------------------------
# 5. Trace
# ---------------------------------------------------------------------------

# The only step names a trace may carry. The frontend, the eval and the tests
# read from here only.
TRACE_STEPS = ("spec", "retrieve", "compute", "analyze", "critique", "finalize")


# ---------------------------------------------------------------------------
# 6. PipelineResult
# ---------------------------------------------------------------------------


@dataclass
class PipelineResult:
    """The JSON the API returns, in snake_case so the frontend maps nothing.

    A clarification reply travels in the same `answer` field with
    `needs_clarification` set.
    """

    answer: str
    citations: list[str]
    refused: bool
    refusal_reason: str | None
    needs_clarification: bool
    rounds: int
    tokens_used: int
    trace: list[dict]


# ---------------------------------------------------------------------------
# 7. Model interface
# ---------------------------------------------------------------------------


@runtime_checkable
class LLM(Protocol):
    """One signature for all providers, plus one for embeddings.

    The key comes from the environment only, and the mocks must work offline so
    CI runs without a network.
    """

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


# ---------------------------------------------------------------------------
# 9. Spec
# ---------------------------------------------------------------------------


@dataclass
class Spec:
    """The extractor's output.

    Empty `missing` means carry on, non-empty means ask one question. A
    non-empty `unsupported` means the metric is not covered.
    """

    metric: str | None
    agg: str | None
    filters: dict[str, str]
    language: str
    missing: list[str]  # required slots that are absent
    unsupported: str | None  # metric that is not in the vocabulary
    raw: str


# ---------------------------------------------------------------------------
# 10. Compute tool
# ---------------------------------------------------------------------------


@dataclass
class ComputeResult:
    """The compute tool's answer. A failure comes back as `ok=False`.

    `source` is the card whose recipe produced the number, so the Analyst can put
    the id in the `<computed>` block and the answer can cite the card it came from.
    The tool itself does not know the card; the pipeline fills this in.
    """

    value: float | None
    query: str
    rows: int
    ok: bool
    error: str | None
    source: str | None = None
