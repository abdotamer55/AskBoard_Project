"""استخراج Spec من السؤال بقواعد ثابتة (من غير LLM)، فالنتيجة نفسها كل مرة."""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

# دالة داخلية في ملف Lane A؛ تتبدل أول ما يوفر دالة عامة لقراءة القاموس
from askboard.cards import _parse_yaml
from askboard.lang import detect_language, normalize
from askboard.models import Spec

__all__ = ["extract", "load_vocabulary"]

_DATA = Path(__file__).resolve().parents[1] / "data"

# لو السؤال طابق أكتر من ميتريك، الأخص يكسب
_PRIORITY = (
    "median_price_per_sqm_egp",
    "unit_type_share_pct",
    "listing_count",
    "mean_price_egp",
    "median_price_egp",
)

# صيغ عامية مش موجودة في القاموس
_EXTRA_METRICS = {"median_price_egp": ["بكام", "سعر", "اسعار"]}

# طلبات بره البيانات: الرفض أولى من أقرب تخمين
_UNSUPPORTED = [
    "ايجار", "للايجار", "rent", "rental", "عايد", "ربح", "ارباح", "roi", "profit",
    "مبيعات", "sales", "تمويل عقاري", "mortgage", "ضريبه", "tax",
]

# قيم الفلاتر: القاموس فيه أسماء الأبعاد بس مش قيمها
_VALUES = {
    "City": {
        "North Coast": ["الساحل الشمالي", "الساحل"],
        "New Cairo - El Tagamoa": ["new cairo", "tagamoa", "القاهرة الجديدة", "التجمع", "التجمع الخامس"],
        "Sheikh Zayed": ["الشيخ زايد", "زايد"],
        "6th of October": ["6 october", "october", "6 اكتوبر", "اكتوبر"],
        "Hadayek 6th of October": ["حدائق اكتوبر", "حدائق 6 اكتوبر"],
        "Ain Sukhna": ["العين السخنة", "السخنة"],
        "Madinaty": ["مدينتي"],
        "New Capital City": ["new capital", "العاصمة الإدارية", "العاصمة الإدارية الجديدة", "العاصمة"],
        "Shorouk City": ["shorouk", "الشروق"],
        "Rehab City": ["rehab", "الرحاب"],
        "Nasr City": ["مدينة نصر"],
        "Alamein": ["العلمين"],
        "Mokattam": ["المقطم"],
        "Obour City": ["العبور"],
        "Mostakbal City": ["مدينة المستقبل"],
        "Heliopolis": ["مصر الجديدة"],
        "Maadi": ["المعادي"],
        "Hurghada": ["الغردقة"],
    },
    "Type": {
        "Apartment": ["apartment", "apartments", "شقة", "شقق"],
        "Chalet": ["chalet", "chalets", "شاليه", "شاليهات"],
        "Stand Alone Villa": ["stand alone villa", "villa", "villas", "فيلا", "فيلل", "فيلا مستقلة"],
        "Town House": ["town house", "townhouse", "تاون هاوس"],
        "Twin House": ["twin house", "twinhouse", "توين هاوس"],
        "Duplex": ["duplex", "دوبلكس"],
        "Penthouse": ["penthouse", "بنتهاوس"],
        "Studio": ["studio", "ستوديو"],
    },
    "Payment_Option": {
        "Cash": ["cash", "كاش", "نقدا"],
        "Installment": ["installment", "installments", "instalment", "تقسيط", "قسط"],
    },
    "Furnished": {
        "Yes": ["furnished", "مفروش", "مفروشة"],
        "No": ["unfurnished", "not furnished", "غير مفروش", "غير مفروشة", "مش مفروش", "مش مفروشة"],
    },
    "Delivery_Term": {
        "Finished": ["finished", "متشطب", "متشطبة"],
        "Semi Finished": ["semi finished", "نص تشطيب", "نصف تشطيب"],
        "Not Finished": ["not finished", "على الطوب", "طوب أحمر", "مش متشطب", "مش متشطبة"],
        "Core & Shell": ["core and shell", "core & shell"],
    },
}

_PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال")

_ROOMS = {
    "Bedrooms": (r"غرف|غرفه|اوض|اوضه|bedrooms?|beds?|rooms?", r"غرفتين|اوضتين"),
    "Bathrooms": (r"حمام|حمامات|bathrooms?|baths?", r"حمامين"),
}


def _strip(token: str) -> str:
    """يشيل أداة التعريف وحروف الجر الملزوقة: بالتقسيط -> تقسيط."""
    for prefix in _PREFIXES:
        if token.startswith(prefix) and len(token) - len(prefix) >= 2:
            return token[len(prefix):]
    return token


def _canon(text: str) -> str:
    """نفس المعالجة للسؤال وللمرادفات، ومسافة على الطرفين للمطابقة بالكلمة الكاملة."""
    return " " + " ".join(_strip(t) for t in normalize(text).replace("-", " ").split()) + " "


@lru_cache(maxsize=1)
def load_vocabulary() -> dict:
    path = _DATA / "vocabulary.yaml"
    return _parse_yaml(path.read_text(encoding="utf-8-sig").splitlines(), str(path))


@lru_cache(maxsize=1)
def _value_aliases() -> tuple:
    """(alias, dimension, value) مرتبة من الأطول للأقصر."""
    table = {}
    with (_DATA / "egypt_houses.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):  # أسماء المدن الإنجليزية من البيانات نفسها
            city = row["City"].strip()
            if len(city) >= 3 and city != "Unknown":
                table[_canon(city)] = ("City", city)
    for dimension, values in _VALUES.items():
        for value, aliases in values.items():
            for alias in [value, *aliases]:
                table[_canon(alias)] = (dimension, value)
    return tuple(sorted(((a, *t) for a, t in table.items()), key=lambda x: -len(x[0])))


def _filters(text: str) -> dict[str, str]:
    found: dict[str, set[str]] = {}
    rest = text
    for alias, dimension, value in _value_aliases():
        if alias in rest:
            found.setdefault(dimension, set()).add(value)
            rest = rest.replace(alias, " | ")  # الأطول يستهلك النص فلا يتطابق الأقصر جواه
    for dimension, (words, dual) in _ROOMS.items():
        numbers = set(re.findall(rf" (\d+) (?:{words})(?= )", text))
        if re.search(rf" (?:{dual})(?= )", text):
            numbers.add("2")
        if numbers:
            found[dimension] = numbers
    # قيمتين لنفس البعد معناها مقارنة: منفلترش بواحدة منهم
    return {d: next(iter(v)) for d, v in found.items() if len(v) == 1}


def _has(text: str, phrases: list[str]) -> bool:
    return any(_canon(p) in text for p in phrases)


def extract(question: str) -> Spec:
    """metric مطلوب؛ لو ناقص والسؤال عن العقارات نسأل، ولو مش عن العقارات نرفض."""
    vocabulary = load_vocabulary()
    text = _canon(question)
    language = detect_language(question)
    filters = _filters(text)

    def result(metric=None, missing=(), unsupported=None) -> Spec:
        agg = vocabulary["metrics"][metric]["agg"] if metric else None
        return Spec(metric, agg, filters, language, list(missing), unsupported, question)

    for term in _UNSUPPORTED:
        if _canon(term) in text:
            return result(unsupported=term)

    for name in _PRIORITY:
        entry = vocabulary["metrics"][name]
        if _has(text, entry["ar"] + entry["en"] + _EXTRA_METRICS.get(name, [])):
            return result(metric=name)

    about_housing = bool(filters) or any(
        _has(text, d["ar"] + d["en"]) for d in vocabulary["dimensions"].values()
    )
    if about_housing:
        return result(missing=["metric"])
    return result(unsupported="unknown")  # سؤال بره الموضوع