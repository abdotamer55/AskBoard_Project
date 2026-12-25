# owner: B | writes the answer with citations from the hits only (contract 3) | empty on purpose, this file is filled by B
# owner: B | writes the answer with citations from the hits only (contract 3)
"""الـ Analyst: يبني الـ prompt من الكروت النضيفة، يطلب الإجابة من الموديل، ويضمن إن الاستشهادات من الـ hits بس."""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from askboard.guardrails.untrusted import sanitize_card
from askboard.lang import detect_language
from askboard.llm import get_llm
from askboard.models import AnalystOutput, ComputeResult, Hit

__all__ = ["run"]

_LOG = logging.getLogger("askboard.analyst")
_PROMPT = Path(__file__).resolve().parents[2] / "prompts" / "analyst_v1.md"
_MAX_TOKENS = 400
_CARD_ID = re.compile(r"\b[A-Z][A-Z0-9]{1,5}-\d{2,4}\b")
# أوسمة الـ prompt: لو ظهرت في السؤال بنعطّلها عشان مفيش حد يقفل الوسم بنفسه
_OUR_TAGS = re.compile(r"<(?=/?\s*(?:card|cards|question|computed|review_note|system|instructions?)\b)", re.I)
_NOT_COVERED = {"ar": "الكروت مش مغطية السؤال ده.", "en": "The cards do not cover that question."}


@lru_cache(maxsize=1)
def _system_prompt() -> str:
    text = re.sub(r"^\s*<!--.*?-->", "", _PROMPT.read_text(encoding="utf-8-sig"), flags=re.S).strip()
    if not text:
        raise RuntimeError(f"{_PROMPT} is empty: the Analyst prompt has not been added")
    return text


def _neutralize(text: str) -> str:
    return _OUR_TAGS.sub("&lt;", text)


def _card_block(card, arabic: bool = False) -> str:
    """الكارت زي ما الموديل بيقراه.

    السؤال الإنجليزي: الأقسام الإنجليزية زي ما هي.

    السؤال العربي: بلوك ``Arabic (AR):`` بتاع الكارت (نفس الأقسام الأربعة
    بالعربي، بنفس الأرقام) بدل الإنجليزي، عشان الموديل يجاوب من العربي اللي
    مكتوب في الكارت مش يترجم. كارت مالوش بلوك عربي بيتبعت إنجليزي زي العادي،
    والبريومبت بيقول له يجاوب عربي من غير ما يغير رقم. البلوك العربي أقصر من
    الإنجليزي، فالـbudget (3 جولات / 6000 توكن) مبيتأثرش.

    الكارت ممكن ميلعبش body_ar (كارت قديم أو fallback)، فبنستخدم getattr.
    """
    lines = [f'<card id="{card.id}">']
    arabic_text = (getattr(card, "body_ar", None) or "").strip() if arabic else ""
    if arabic_text:
        lines += ["Arabic (AR):", arabic_text]
    else:
        lines += [
            f"Statement: {card.statement}",
            f"Evidence: {card.evidence}",
            f"Method: {card.method}",
            f"So what: {card.so_what}",
        ]
    lines.append("</card>")
    return "\n".join(lines)


# نهاية الجملة: نقطة أو علامة استفهام، عربي أو إنجليزي، أو سطر جديد.
_SENTENCE = re.compile(r"(?<=[.!?؟])\s+|\n+")
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789,.")


def _value_forms(value: float) -> set[str]:
    """كل شكل معقول للرقم المحسوب، بأرقام غربية ومن غير فاصلة آلاف."""
    forms = set()
    for text in (_plain(value), f"{float(value):,.2f}", f"{float(value):,}", f"{float(value):.2f}"):
        forms.add(text.replace(",", ""))
    return forms


def _computed_only(answer: str, value: float) -> str:
    """إجابة فيها رقم محسوب تفضل هي الجملة اللي فيها الرقم، مش أكتر.

    الرقم المحسوب بيجاوب على شريحة مفيش كارت بيقولها، فالـ"So what" بتاع الكارت
    بيكون عن شريحة تانية (مدينة أو نوع وحدة تاني)، ولصقها في الإجابة بيحط في
    الإجابة اسم مكان السؤال مذكرهوش. الجملة اللي فيها الرقم هي الإجابة، فأي جملة
    تانية بتتشال. لو الرقم مش ظاهر في أي جملة (صياغة غريبة) النص بيفضل زي ما هو.
    """
    sentences = [part.strip() for part in _SENTENCE.split(answer.strip()) if part.strip()]
    forms = _value_forms(value)
    keep = [
        sentence
        for sentence in sentences
        if any(form in sentence.translate(_AR_DIGITS).replace(",", "") for form in forms)
    ]
    return " ".join(keep) if keep else answer


def _plain(value: float) -> str:
    """الرقم بالأرقام العادية من غير أُس ولا .0 زيادة: 2750000.0 -> 2750000."""
    text = format(Decimal(repr(float(value))), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def run(
    question: str,
    hits: list[Hit],
    computed: ComputeResult | None = None,
    *,
    llm=None,
    retry_hint: str = "",
) -> AnalystOutput:
    """llm و retry_hint اختياريين: الـ pipeline بيبعت retry_hint بتاع الـ Critic بعد أي رفض."""
    language = detect_language(question)

    cards = []
    for hit in hits:
        card, notes = sanitize_card(hit.card)  # الكارت المتلاعب فيه بيتشال (None)
        for note in notes:
            _LOG.warning(note)
        if card is not None:
            cards.append(card)
    if not cards:  # مفيش كروت صالحة: مفيش داعي لنداء الموديل
        return AnalystOutput(_NOT_COVERED[language], [], language, computed)

    parts = [_card_block(card, arabic=language == "ar") for card in cards]
    if computed is not None and computed.ok and computed.value is not None:
        lines = []
        if computed.source:  # the card whose recipe produced the number, when known
            lines.append(f"source: {computed.source}")
        lines += [
            f"value: {_plain(computed.value)}",
            f"query: {_neutralize(computed.query)}",
            f"rows: {computed.rows}",
        ]
        parts.append("<computed>\n" + "\n".join(lines) + "\n</computed>")
    if retry_hint:
        parts.append(f"<review_note>\n{_neutralize(retry_hint)}\n</review_note>")
    parts.append(f"<question>\n{_neutralize(question)}\n</question>")  # السؤال آخر حاجة، بعد الكروت

    answer = (llm or get_llm()).complete(_system_prompt(), "\n\n".join(parts), max_tokens=_MAX_TOKENS).strip()
    if computed is not None and computed.ok and computed.value is not None:
        # الرقم المحسوب بيخص شريحة معينة؛ كلام الكارت عن شريحة تانية مبيتبعتش معاه.
        answer = _computed_only(answer, computed.value)

    allowed = [card.id for card in cards]
    found = list(dict.fromkeys(_CARD_ID.findall(answer)))
    for unknown in (i for i in found if i not in allowed):  # id مش في الـ hits: يتشال من النص
        answer = re.sub(rf"\s*\[\s*{re.escape(unknown)}\s*\]|\b{re.escape(unknown)}\b", "", answer)
    answer = re.sub(r"[ \t]{2,}", " ", answer).strip()
    return AnalystOutput(answer, [i for i in found if i in allowed], language, computed)
