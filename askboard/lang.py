# owner: B | Arabic normalization: hamza, taa marbuta, Arabic digits, diacritics, language detection
"""تطبيع النص وكشف لغة السؤال. طبّق normalize على السؤال وعلى مرادفات القاموس معًا."""

from __future__ import annotations

import re
import unicodedata

__all__ = ["normalize", "detect_language"]

# التشكيل وعلامات القرآن والتطويل
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")

# توحيد الحروف والأرقام
_TABLE = str.maketrans(
    {
        "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",  # همزات الألف
        "ؤ": "و", "ئ": "ي",                      # الهمزة على واو وياء
        "ة": "ه",                                # التاء المربوطة
        "ى": "ي",                                # الألف المقصورة
        "٫": ".", "٬": ",",                      # الفاصلة العشرية وفاصلة الآلاف
        **{d: str(i) for i, d in enumerate("٠١٢٣٤٥٦٧٨٩")},
        **{d: str(i) for i, d in enumerate("۰۱۲۳۴۵۶۷۸۹")},
    }
)

_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")        # 1,000,000 -> 1000000
_PUNCT = re.compile(r"[؟?،,؛;!:\"'()\[\]{}«»“”/\\]")       # ترقيم يتحول لمسافة
_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")                    # أي نقطة غير العشرية
_ARABIC = re.compile(r"[\u0621-\u064A\u0671-\u06D3]")
_LATIN = re.compile(r"[A-Za-z]")


def normalize(text: str) -> str:
    """يرجّع نسخة موحدة من النص للمطابقة فقط، وليست للعرض على المستخدم."""
    text = unicodedata.normalize("NFKC", text)  # مثال: m² -> m2
    text = _DIACRITICS.sub("", text)
    text = text.translate(_TABLE).lower()
    text = _THOUSANDS.sub("", text)
    text = _PUNCT.sub(" ", text)
    text = _DOT.sub(" ", text)
    return " ".join(text.split())


def detect_language(text: str) -> str:
    """'en' لو النص لاتيني بالكامل، وغير ذلك 'ar' (السؤال المختلط يعتبر عربي)."""
    text = unicodedata.normalize("NFKC", text)
    if _LATIN.search(text) and not _ARABIC.search(text):
        return "en"
    return "ar"