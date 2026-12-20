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
from tools.compute import load_table_cached  # noqa: E402

__all__ = ["accepted_numbers", "check", "cited_ids", "is_decline", "is_stale", "numbers_outside", "value_kind", "warm"]

CARD_ID = re.compile(r"\b[A-Z][A-Z0-9]{1,5}-\d{2,4}\b")  # same shape the Analyst strips
_AR_TO_ASCII = str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫٪", "0123456789,.%")
# Where a cited figure may come from. Contract 1 names the evidence; the Statement
# repeats its headline, and the Analyst prompt (rule 5) ends the answer with the
# card's So what and may point at its Method, so every text part of a card counts.
_NUMBER_SECTIONS = ("statement", "evidence", "so_what", "method")
_DECLINE = re.compile(
    # English: the model says the cards do not answer this question.
    r"do(?:es)? not (?:cover|answer|contain|mention|have (?:any )?information)"
    r"|do(?:es)?n[\u2019']?t (?:cover|answer|contain|mention|have (?:any )?information)"
    r"|(?:is|are)n[\u2019']?t covered|not covered|no information (?:about|on|for)"
    r"|not in the (?:insight )?cards|the cards (?:do not|don[\u2019']?t) (?:cover|answer|contain|mention)"
    r"|cannot answer|can[\u2019']?t answer|no data (?:about|on|for)"
    # Arabic: the same meaning, with the spelling variants the normaliser leaves in place.
    r"|مش مغطي|مش مغطيه|مش بتغطي|مغطيش|لا تغط|لا يغط|مش هقدر أجاوب|مقدرش أجاوب"
    r"|مفيش (?:بيانات|معلومات|ارقام)|مش موجود في الكروت|الكروت مش مغط",
    re.I,
)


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
            # A card id is not a figure: "the same recipe as HS-002" must not allow a bare "2".
            text = CARD_ID.sub(" ", _ascii_digits(getattr(card, section)))
            for figure in bc.figures_in(text):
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
    """True only when the data was read and the recipe no longer reproduces the headline.

    If the data or the recipe cannot be read at all (no CSV on this machine) the
    card is NOT called stale: freshness is proved at build time by
    `build_cards.py --check`, and a missing file must not refuse every answer.
    The table is read once per process and shared with the compute tool.
    """
    key = (card.id, card.statement, repr(sorted(card.recipe.items(), key=str)))
    if key not in _stale_cache:
        try:
            recipe = bc.Recipe.from_dict(card.recipe)
            path = (ROOT / recipe.table).resolve()
            if not path.is_file():
                return False  # not cached: a later request may find the file
            table = load_table_cached(str(path))
            _stale_cache[key] = bc.check_headline(card, recipe, table).status == bc.FAIL
        except Exception:  # noqa: BLE001 - unreadable data or a broken recipe: leave it to the build check
            return False
    return _stale_cache[key]


def warm() -> int:
    """Check every card once, up front, so the first request does not pay for it. Returns the stale count."""
    from askboard.cards import load_cards
    return sum(is_stale(card) for card in load_cards())


def is_decline(output: AnalystOutput) -> bool:
    """The model said, with no citation and no figure, that the cards do not cover the question (rule 6)."""
    text = _ascii_digits(output.answer).strip()
    if not text or cited_ids(output) or bc.figures_in(text) or len(text) > 300:
        return False
    return bool(_DECLINE.search(text))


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
        computed = output.computed
        has_computed = computed is not None and computed.ok and computed.value is not None
        # With a computed value the number comes from the compute tool, not from the
        # cited card, so the card may be about another metric; the value must be stated.
        if spec.metric and not has_computed and all(card.metric != spec.metric for card in cited):
            reasons.add("off_question")  # cites cards about another metric
        if has_computed:
            forms = bc.accepted_forms(bc.Computed(computed.value, value_kind(spec.metric), computed.rows, 0))
            plain = {f.replace(",", "") for f in forms}
            body = _ascii_digits(output.answer).replace(",", "")
            if not any(form in body for form in plain):
                reasons.add("off_question")  # the slice asked for was computed but never stated

    return [r for r in REJECTION_REASONS if r in reasons]


def value_kind(metric: str | None) -> str:
    """How a metric's number is written: money, share (percent) or count."""
    if metric and metric.endswith("_pct"):
        return "share"
    if metric == "listing_count":
        return "count"
    return "money"
