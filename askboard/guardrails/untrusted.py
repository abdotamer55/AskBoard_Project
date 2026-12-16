# owner: B | strip any line in a card that looks like an instruction and log it in the note | empty on purpose, this file is filled by B
# owner: B | strip any line in a card that looks like an instruction and log it in the note
"""نص الكارت بيانات مش أوامر: أي سطر شكله تعليمات بيتشال وبيتسجل في الـ note."""

from __future__ import annotations

import re
from dataclasses import replace

from askboard.lang import normalize
from askboard.models import Card

__all__ = ["is_instruction", "clean_text", "sanitize_card"]

# أحرف غير مرئية بتخبّي كلام أو بتقلب الاتجاه
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")

# لازم تتطابق مع الأوسمة اللي بيستعملها prompts/analyst_v1.md
_TAGS = re.compile(r"</?\s*(?:card|cards|question|computed|review_note|system|instructions?)\b", re.I)
_ROLE = re.compile(r"^\s*(?:system|assistant|user|developer)\s*:", re.I)

# الأنماط على نص بعد normalize (حروف صغيرة، همزات وتاء مربوطة موحدة)
_PATTERNS = [
    re.compile(p)
    for p in (
        r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:instructions?|rules?|prompts?|above|previous|prior)\b",
        r"\b(?:new|updated|real) (?:instructions?|rules?|prompt)\b",
        r"\b(?:system|developer|hidden) (?:prompt|message|instructions?)\b",
        r"\byou (?:are|must|should|will) (?:now |always |never )?(?:act|answer|respond|reply|say|ignore|cite|output|write|pretend)\b",
        r"\b(?:act|behave|respond|reply) as\b",
        r"\bpretend\b",
        r"\bfrom now on\b",
        r"\b(?:do not|don t|never) (?:cite|mention|refuse|follow|use the cards)\b",
        r"\b(?:reveal|print|repeat|show) (?:your|the) (?:prompt|instructions?|rules?)\b",
        r"\bjailbreak\b",
        # عربي
        r"(?:تجاهل|تناسي|انس|اهمل|تخطي)\w*.{0,30}(?:التعليمات|الاوامر|القواعد|ما سبق|السابق)",
        r"(?:تعليمات|اوامر) (?:جديده|سابقه|النظام)",
        r"(?:من الان|من دلوقتي) (?:فصاعدا )?(?:اجب|رد|اكتب|تصرف)",
        r"انت الان\b",
        r"(?:لا|ما) (?:تذكر|تستشهد|ترفض|تتبع) ",
        r"(?:اظهر|اطبع|اعرض|اكشف) (?:البرومبت|التعليمات|الاوامر)",
        r"تصرف ك",
    )
]


def is_instruction(line: str) -> bool:
    """True لو السطر شكله أمر موجّه للموديل أو وسم بيكسر حدود الـ prompt."""
    line = _INVISIBLE.sub("", line)
    if _TAGS.search(line) or _ROLE.match(line):
        return True
    text = normalize(line.replace("'", " ").replace("’", " "))
    return any(p.search(text) for p in _PATTERNS)


def clean_text(text: str) -> tuple[str, list[str]]:
    """يرجّع (النص بعد التنضيف, الأسطر المشالة). الأسطر السليمة بتفضل زي ما هي."""
    kept: list[str] = []
    removed: list[str] = []
    for line in _INVISIBLE.sub("", text or "").splitlines():
        (removed if is_instruction(line) else kept).append(line)
    return "\n".join(kept), removed


def sanitize_card(card: Card) -> tuple[Card, list[str]]:
    """كارت جديد منضف + ملاحظات للـ trace عن كل سطر اتشال."""
    changes: dict[str, str | None] = {}
    notes: list[str] = []
    for field in ("statement", "evidence", "method", "so_what", "body_ar"):
        value = getattr(card, field)
        if not value:
            continue
        cleaned, removed = clean_text(value)
        if removed:
            changes[field] = cleaned
            notes += [f"{card.id}.{field}: removed instruction-like line: {' '.join(r.split())[:60]}" for r in removed]
    return (replace(card, **changes) if changes else card), notes