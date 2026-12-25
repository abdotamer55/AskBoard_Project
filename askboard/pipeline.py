# owner: C | the only place that joins the three: spec, clarification round, refusal gate, rounds, stale check
"""question -> PipelineResult. One of three outcomes: answer, refusal, clarification.

Order: spec -> (unsupported: refuse) -> (slot missing: ask one question) ->
retrieve -> (coverage too low: refuse, no model call) -> compute if no card
states the slice asked -> Analyst/Critic rounds under the budget.

BudgetExceeded is not caught here (contract 8). The API turns it into a refusal.
"""

from __future__ import annotations

import math
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

from askboard import config
from askboard.agents import analyst, critic, retriever
from askboard.guardrails import validate
from askboard.guardrails.budget import Budget
from askboard.llm import get_llm
from askboard.models import ComputeResult, Hit, PipelineResult, Spec
from askboard.spec import extract
from askboard.trace import Trace
from tools.compute import compute

__all__ = ["REFUSAL_REASONS", "run"]

# The closed list of refusal_reason values (the contracts name none, so it lives here).
REFUSAL_REASONS = (
    "metric_not_covered",    # the metric is not in data/vocabulary.yaml
    "low_coverage",          # coverage < MIN_COVERAGE
    "no_card_for_number",    # the slice asked has no card and compute could not produce it
    "not_covered",           # the model itself said the cards do not cover the question (rule 6)
    "number_not_in_card",    # the Critic kept finding numbers no cited card carries
    "critic_rejected",       # the Critic rejected every round
    "budget_exceeded",       # raised by Budget, mapped by the API
)

_QUESTIONS = {
    "en": {
        "metric": "Which measure do you want: median price, price per m2, listing count or unit-type share?",
        "city": "Which city do you mean?",
        "both": "Which measure (median price, price per m2, listing count, unit-type share) and which city?",
    },
    "ar": {
        "metric": "تقصد أنهي مؤشر: وسيط السعر، سعر المتر، عدد الوحدات ولا نسبة نوع الوحدة؟",
        "city": "تقصد أنهي مدينة؟",
        "both": "تقصد أنهي مؤشر (وسيط السعر، سعر المتر، عدد الوحدات، نسبة نوع الوحدة) وفي أنهي مدينة؟",
    },
}
_REFUSALS = {
    "en": "I can't answer that from the cards, so I won't guess.",
    "ar": "مش هقدر أجاوب على ده من الكروت، ومش هخمّن.",
}


class _Metered:
    """Counts tokens through the model interface (about 4 characters a token)."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.tokens = 0

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        out = self.inner.complete(system, user, max_tokens=max_tokens)
        self.tokens += sum(math.ceil(len(text) / 4) for text in (system, user, out))
        return out

    def embed(self, texts):
        return self.inner.embed(texts)


def _note(spec: Spec) -> str:
    filters = ",".join(f"{k}:{v}" for k, v in spec.filters.items())
    return f"metric={spec.metric} agg={spec.agg} filters={{{filters}}}"


def _clarifying_question(spec: Spec) -> str:
    texts = _QUESTIONS.get(spec.language, _QUESTIONS["en"])
    need_metric, need_city = "metric" in spec.missing, "city" in spec.missing
    return texts["both"] if need_metric and need_city else texts["metric"] if need_metric else texts["city"]


def _result(trace: Trace, budget: Budget, answer: str = "", citations: list[str] | None = None, *,
            refused: bool = False, reason: str | None = None, clarify: bool = False) -> PipelineResult:
    return PipelineResult(answer, citations or [], refused, reason, clarify, budget.rounds, budget.tokens, trace.events())


def _refuse(trace: Trace, budget: Budget, spec: Spec, reason: str) -> PipelineResult:
    trace.add("finalize", False, f"refused: {reason}")
    return _result(trace, budget, _REFUSALS.get(spec.language, _REFUSALS["en"]), refused=True, reason=reason)


def _tidy(result: ComputeResult, metric: str | None) -> ComputeResult:
    """Round the computed value the way the cards write it, before it reaches the prompt.

    Rule 3 makes the model quote the value unchanged, so an unrounded 9402.772021918314
    would reach the user. Money and counts are whole numbers, shares have one decimal.
    The rounding is half up, the same rule `tools/build_cards.py` uses for the cards, so
    a computed number and a card headline never disagree on a .5 case.
    """
    if not result.ok or result.value is None:
        return result
    places = Decimal("0.1") if validate.value_kind(metric) == "share" else Decimal("1")
    value = Decimal(repr(float(result.value))).quantize(places, rounding=ROUND_HALF_UP)
    return replace(result, value=float(value))


def _computed_decline_hint(result: ComputeResult) -> str:
    """The review note for a decline that a computed value contradicts.

    The model is told, once, that the slice asked was computed from the data, with
    the value and the card whose recipe produced it. Nothing new is allowed: the
    number is the compute tool's, and the Critic still checks it.
    """
    cite = f" and cite [{result.source}]" if result.source else ""
    return (
        f"A value for exactly the slice asked was computed from the data: {result.value:g}. "
        f"State that value, say it was computed{cite}. "
        "The question is covered, so do not answer that the cards do not cover it."
    )


def _compute_if_needed(spec: Spec, hits: list[Hit], trace: Trace) -> tuple[ComputeResult | None, bool]:
    """Run the compute tool only when no card states the slice the spec asks for.

    Returns (computed, blocked). `blocked` means a slice was asked for, no card
    states it and compute could not produce it: answering from the top card
    would answer a different question.
    """
    if not (spec.metric and spec.filters):
        return None, False
    same_metric = [h for h in hits if h.card.metric == spec.metric]
    if not same_metric:
        return None, False
    stated = lambda card: all(v.lower() in f"{card.statement} {card.evidence}".lower() for v in spec.filters.values())  # noqa: E731
    if any(stated(h.card) for h in same_metric):
        return None, False
    recipe = {**same_metric[0].card.recipe, "filters": {}}  # the spec's filters replace the card's
    source = same_metric[0].card.id
    # The number comes from this card's recipe, so the card travels with it and the
    # answer can cite the card instead of quoting a figure that belongs to none.
    result = replace(_tidy(compute(recipe, dict(spec.filters)), spec.metric), source=source)
    trace.add("compute", result.ok, f"{source} recipe: {result.query}" if result.ok else f"failed: {result.error}")
    return result, not result.ok


def run(question: str, *, llm=None, store=None, budget: Budget | None = None) -> PipelineResult:
    trace, budget = Trace(), budget or Budget()

    spec = extract(question)
    trace.add("spec", spec.unsupported is None, _note(spec) + (f" unsupported={spec.unsupported}" if spec.unsupported else ""))
    if spec.unsupported:
        return _refuse(trace, budget, spec, "metric_not_covered")
    found = None
    if spec.missing and "metric" in spec.missing:
        # No metric at all. If the cards barely touch the question it is not about this data,
        # so refusing beats asking "which measure?". Retrieval is local: no model call.
        found = retriever.run(question, store=store)
        trace.add("retrieve", bool(found.hits), retriever.trace_note(found))
        if not found.hits or found.coverage < config.MIN_COVERAGE:
            return _refuse(trace, budget, spec, "low_coverage")
    if spec.missing:
        trace.add("finalize", True, f"clarification: missing={','.join(spec.missing)}")
        return _result(trace, budget, _clarifying_question(spec), clarify=True)

    if found is None:
        found = retriever.run(question, store=store)
        trace.add("retrieve", bool(found.hits), retriever.trace_note(found))
    if not found.hits or found.coverage < config.MIN_COVERAGE:  # the free gate: no model call spent
        return _refuse(trace, budget, spec, "low_coverage")

    computed, blocked = _compute_if_needed(spec, found.hits, trace)
    if blocked:
        return _refuse(trace, budget, spec, "no_card_for_number")

    metered = _Metered(llm or get_llm())
    hint, verdict = "", None
    has_computed = computed is not None and computed.ok and computed.value is not None
    declined_once = False
    for round_no in range(1, budget.max_rounds + 1):  # rounds running out is a refusal; tokens raise
        budget.start_round()
        before = metered.tokens
        output = analyst.run(question, found.hits, computed, llm=metered, retry_hint=hint)
        budget.charge(metered.tokens - before)  # raises BudgetExceeded past the cap
        trace.add("analyze", bool(output.answer.strip()), f"citations={','.join(output.citations) or '-'}", round_no)

        if validate.is_decline(output):  # rule 6: "the cards do not cover that", no citation
            if has_computed and not declined_once:
                # A value for the exact slice was computed from the data, so the question
                # is covered and this decline is a misreading of rule 2 ("every number is
                # in a card you cite"), not an honest refusal. Ask once more with the value
                # and its card named. Without a computed value the decline stands at once.
                declined_once = True
                hint = _computed_decline_hint(computed)
                trace.add("analyze", False, "declined; asked again with the computed value", round_no)
                continue
            trace.add("critique", True, "model declined: the cards do not cover the question", round_no)
            return _refuse(trace, budget, spec, "not_covered")

        verdict = critic.run(question, output, found.hits)
        trace.add("critique", verdict.accepted, "accepted" if verdict.accepted else f"rejected: {','.join(verdict.reasons)}", round_no)
        if verdict.accepted:
            trace.add("finalize", True, f"answer rounds={budget.rounds} tokens={budget.tokens}")
            return _result(trace, budget, output.answer, output.citations)
        hint = verdict.retry_hint

    if verdict is None:  # a budget of zero rounds: no answer was ever produced
        return _refuse(trace, budget, spec, "budget_exceeded")
    reason = "number_not_in_card" if "number_not_in_card" in verdict.reasons else "critic_rejected"
    return _refuse(trace, budget, spec, reason)
