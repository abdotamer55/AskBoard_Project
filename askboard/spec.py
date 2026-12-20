# owner: B | extract a Spec from the question using the vocabulary (contract 9)
"""استخراج Spec من السؤال بقواعد ثابتة (من غير LLM)، فالنتيجة نفسها كل مرة."""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

from askboard.cards import parse_yaml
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

# مفاتيح محتملة داخل vocabulary.yaml لتعريف المدن ومرادفاتها
_VOCAB_CITY_KEYS = ("cities", "city_aliases", "locations", "regions", "areas")

# مؤشرات وجود ذكر لمكان/منطقة في السؤال
_LOCATION_CUES = (
    "مدينة", "مدينه", "محافظة", "محافظه", "منطقة", "منطقه", "حي", "كمبوند",
    "في", "بـ", "بالـ", "city", "area", "district", "compound", "in",
)

# "which city" / "في أي مدينة": سؤال ترتيب عن كل المدن، مش اسم مدينة ناقص
_ASKING_ABOUT_ALL = re.compile(
    r" (?:(?:in|across|among) )?(?:which|any|every|each|all) (?:city|cities|area|areas|district|districts|compound|compounds) "
    r"| (?:في |ب)?(?:اي|كل) (?:مدينه|مدن|مناطق|منطقه|محافظه|محافظات|حي|احياء|كمبوند|كمبوندات) "
)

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
    return parse_yaml(path.read_text(encoding="utf-8-sig").splitlines(), str(path))


def _collect_aliases(node: object, table: dict[str, tuple[str, str]]) -> None:
    if isinstance(node, dict):
        for canonical, raw_aliases in node.items():
            if not isinstance(canonical, str):
                continue
            canon_val = canonical.strip()
            if not canon_val or canon_val == "Unknown":
                continue
            aliases: list[str] = [canon_val]
            if isinstance(raw_aliases, dict):
                for sub_key in ("ar", "en", "aliases"):
                    sub_val = raw_aliases.get(sub_key)
                    if isinstance(sub_val, list):
                        aliases.extend(str(a) for a in sub_val if isinstance(a, (str, int, float)))
            elif isinstance(raw_aliases, list):
                aliases.extend(str(a) for a in raw_aliases if isinstance(a, (str, int, float)))
            elif isinstance(raw_aliases, str):
                aliases.append(raw_aliases)
            for alias in aliases:
                key = _canon(alias)
                if len(key.strip()) >= 2:
                    table[key] = ("City", canon_val)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, str) and item.strip() and item.strip() != "Unknown":
                key = _canon(item)
                if len(key.strip()) >= 2:
                    table[key] = ("City", item.strip())


@lru_cache(maxsize=1)
def _value_aliases() -> tuple:
    """(alias, dimension, value) مرتبة من الأطول للأقصر."""
    table: dict[str, tuple[str, str]] = {}
    vocabulary = load_vocabulary()

    for key in _VOCAB_CITY_KEYS:
        if key in vocabulary:
            _collect_aliases(vocabulary[key], table)

    dimensions = vocabulary.get("dimensions")
    if isinstance(dimensions, dict):
        for key in _VOCAB_CITY_KEYS:
            if key in dimensions:
                _collect_aliases(dimensions[key], table)

    with (_DATA / "egypt_houses.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            city = (row.get("City") or "").strip()
            if len(city) >= 3 and city != "Unknown":
                table.setdefault(_canon(city), ("City", city))

    for dimension, values in _VALUES.items():
        for value, aliases in values.items():
            for alias in [value, *aliases]:
                key = _canon(alias)
                if dimension == "City":
                    table.setdefault(key, (dimension, value))
                else:
                    table[key] = (dimension, value)

    return tuple(sorted(((a, *t) for a, t in table.items()), key=lambda x: -len(x[0])))


def _filters(text: str) -> tuple[dict[str, str], bool]:
    found: dict[str, set[str]] = {}
    rest = text
    matched_city_token = False

    for alias, dimension, value in _value_aliases():
        if alias in rest:
            found.setdefault(dimension, set()).add(value)
            if dimension == "City":
                matched_city_token = True
            rest = rest.replace(alias, " | ")

    for dimension, (words, dual) in _ROOMS.items():
        numbers = set(re.findall(rf" (\d+) (?:{words})(?= )", text))
        if re.search(rf" (?:{dual})(?= )", text):
            numbers.add("2")
        if numbers:
            found[dimension] = numbers

    filters = {d: next(iter(v)) for d, v in found.items() if len(v) == 1}
    cue_text = _ASKING_ABOUT_ALL.sub(" ", text)
    has_unmatched_city = ("City" not in filters) and (
        matched_city_token or any(f" {_strip(normalize(cue))} " in cue_text for cue in _LOCATION_CUES)
    )
    return filters, has_unmatched_city


def _has(text: str, phrases: list[str]) -> bool:
    return any(_canon(p) in text for p in phrases)


def extract(question: str) -> Spec:
    """metric مطلوب؛ لو ناقص والسؤال عن العقارات نسأل، ولو مش عن العقارات نرفض."""
    vocabulary = load_vocabulary()
    text = _canon(question)
    language = detect_language(question)
    filters, has_unmatched_city = _filters(text)

    def result(metric=None, missing=(), unsupported=None) -> Spec:
        agg = vocabulary["metrics"][metric]["agg"] if metric else None
        return Spec(metric, agg, filters, language, list(missing), unsupported, question)

    for term in _UNSUPPORTED:
        if _canon(term) in text:
            return result(unsupported=term)

    missing_fields: list[str] = []
    if has_unmatched_city:
        missing_fields.append("city")

    for name in _PRIORITY:
        entry = vocabulary["metrics"][name]
        if _has(text, entry["ar"] + entry["en"] + _EXTRA_METRICS.get(name, [])):
            return result(metric=name, missing=missing_fields)

    about_housing = bool(filters) or has_unmatched_city or any(
        _has(text, d["ar"] + d["en"]) for d in vocabulary["dimensions"].values()
    )
    if about_housing:
        return result(missing=["metric", *missing_fields])
    return result(unsupported="unknown")