# owner: C | the checks: citation present, citation resolves, numbers in cards, not stale, on question, no injected payload
"""The checks behind the Critic. Each one returns facts; the Critic turns them
into reasons from the closed list (contract 4)."""

from __future__ import annotations

import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.models import AnalystOutput, Card, ComputeResult, Hit, REJECTION_REASONS  # noqa: E402
from askboard.spec import extract  # noqa: E402
from tools import build_cards as bc  # noqa: E402

__all__ = ["accepted_numbers", "check", "cited_ids", "is_stale", "numbers_outside"]

CARD_ID = re.compile(r"\b[A-Z][A-Z0-9]{1,5}-\d{2,4}\b")  # same shape the Analyst strips
_AR_TO_ASCII = str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫٪", "0123456789,.%")
# Where a cited figure may come from. Contract 1: the card's evidence; the
# Statement repeats the headline of that evidence, so both count.
_NUMBER_SECTIONS = ("statement", "evidence")


def _ascii_digits(text: str) -> str:
    return text.translate(_AR_TO_ASCII)


def _to_decimal(figure: str) -> Decimal | None:
    try:
        return Decimal(figure.replace(",", "").rstrip("%"))
    except InvalidOperation:
        return None


def cited_ids(output: AnalystOutput) -> list[str]:
    """Ids the Analyst declared plus any id written in the text, in order, once each."""
    found = list(output.citations) + CARD_ID.findall(output.answer)
    return list(dict.fromkeys(found))


def accepted_numbers(cards: list[Card], computed: ComputeResult | None = None) -> set[Decimal]:
    """Every figure an answer may carry: the cited cards' text, plus the compute result."""
    allowed: set[Decimal] = set()
    for card in cards:
        for section in _NUMBER_SECTIONS:
            for figure in bc.figures_in(_ascii_digits(getattr(card, section))):
                value = _to_decimal(figure)
                if value is not None:
                    allowed.add(value)
    if computed is not None and computed.ok and computed.value is not None:
        raw = Decimal(repr(float(computed.value)))
        allowed |= {raw, raw.quantize(Decimal("1")), raw.quantize(Decimal("0.01")), raw.quantize(Decimal("0.1"))}
    return allowed


def numbers_outside(answer: str, cards: list[Card], computed: ComputeResult | None = None) -> list[str]:
    """Figures in `answer` that no cited card (or compute result) carries."""
    allowed = accepted_numbers(cards, computed)
    text = CARD_ID.sub(" ", _ascii_digits(answer))  # "HS-002" is not a figure
    outside = []
    for figure in bc.figures_in(text):
        value = _to_decimal(figure)
        if value is not None and value not in allowed:
            outside.append(figure)
    return outside


_stale_cache: dict[tuple, bool] = {}


def is_stale(card: Card) -> bool:
    """True when the card's recipe no longer reproduces the card's headline number.

    A card whose data cannot be read is treated as stale: an unverifiable
    number is not one to answer from.
    """
    key = (card.id, card.statement, repr(sorted(card.recipe.items(), key=str)))
    if key not in _stale_cache:
        try:
            recipe = bc.Recipe.from_dict(card.recipe)
            table = bc.load_table((ROOT / recipe.table).resolve())
            _stale_cache[key] = bc.check_headline(card, recipe, table).status == bc.FAIL
        except Exception:  # noqa: BLE001 - unreadable data or a broken recipe
            _stale_cache[key] = True
    return _stale_cache[key]


def check(question: str, output: AnalystOutput, hits: list[Hit]) -> list[str]:
    """Every rejection reason that applies, in the order of REJECTION_REASONS."""
    if not output.answer.strip():
        return ["empty_answer"]

    reasons: set[str] = set()
    by_id = {hit.card.id: hit.card for hit in hits}
    ids = cited_ids(output)

    if not ids:
        reasons.add("no_citation")
    if any(i not in by_id for i in ids):
        reasons.add("unknown_card")

    cited = [by_id[i] for i in ids if i in by_id]
    if cited:
        if numbers_outside(output.answer, cited, output.computed):
            reasons.add("number_not_in_card")
        if any(is_stale(card) for card in cited):
            reasons.add("stale_card")
        if any(not card.so_what.strip() for card in cited):
            reasons.add("missing_so_what")  # a card with no "so what" is not one to answer from

        spec = extract(question)
        if spec.metric and all(card.metric != spec.metric for card in cited):
            reasons.add("off_question")  # cites cards about another metric
        computed = output.computed
        if computed is not None and computed.ok and computed.value is not None:
            forms = bc.accepted_forms(bc.Computed(computed.value, _kind(spec.metric), computed.rows, 0))
            plain = {f.replace(",", "") for f in forms}
            body = _ascii_digits(output.answer).replace(",", "")
            if not any(form in body for form in plain):
                reasons.add("off_question")  # the slice asked for was computed but never stated

    return [r for r in REJECTION_REASONS if r in reasons]


def _kind(metric: str | None) -> str:
    if metric and metric.endswith("_pct"):
        return "share"
    if metric == "listing_count":
        return "count"
    return "money"
