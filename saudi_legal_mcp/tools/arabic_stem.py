"""
arabic_stem.py — Conservative, deterministic, pure-stdlib Arabic light stemmer.

Designed for symmetric indexing and querying inside SQLite FTS5's dual-channel
(`exact` + `stem`) retrieval engine.  All transformations preserve a minimum
stem length of 3 Arabic characters and inspect raw orthographic cues (tanween
fath, initial hamza above alif, trailing ta marbuta) BEFORE folding.

Invariants:
  - Pure stdlib (no third-party packages, no network).
  - Strictly deterministic across PYTHONHASHSEED values.
  - Symmetric: `light_stem_arabic(w)` produces the exact same stem at index
    time and query time.
  - `light_stem_arabic` never strips bare single-letter proclitics (`و/ف/ب/ل/ك`)
    so radical letters (`وجود`, `فصل`, `بيانات`, `لائحة`, `كفالة`) are never
    eroded; callers that want proclitic variants use `proclitic_stem_variants`.
"""
from __future__ import annotations

import re
from functools import lru_cache

_DIACRITICS_TATWEEL_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_FOLD_TABLE = str.maketrans({
    "أ": "ا",
    "إ": "ا",
    "آ": "ا",
    "ى": "ي",
    "ة": "ه",
    "ؤ": "و",
})
_WORD_TOKEN_RE = re.compile(r"[\u0621-\u064A]{2,}|\d+\.\d+|[a-zA-Z0-9]{2,}")

# Compound definite prefixes (longest first). Bare single-letter proclitics
# are intentionally excluded here and exposed via `proclitic_stem_variants`.
_COMPOUND_PREFIXES: tuple[str, ...] = ("وال", "بال", "كال", "فال", "لل", "ال")
_SINGLE_PROCLITICS: tuple[str, ...] = ("و", "ف", "ب", "ل", "ك")

# Plural/oblique construct pronouns stripped first when followed by a bound
# pronoun (e.g. «دائنيهم» -> «دائن», «موظفيكم» -> «موظف»).
_CONSTRUCT_PLURAL_PRONOUNS: tuple[str, ...] = (
    "يهما", "يهم", "يهن", "يكم", "يها", "ينا",
)

# Attached pronoun suffixes stripped BEFORE `ة -> ه` folding (longest first).
_PRONOUN_SUFFIXES: tuple[str, ...] = (
    "تها", "تهم", "تهن", "تكم", "تنا",
    "هما", "ها", "هم", "هن", "كم", "نا",
    "ته", "تك", "ني",
)

# Non-tanween words >= 4 chars ending in bare `ا` that must not lose their final alif.
_TANWEEN_ALIF_GUARDS: frozenset[str] = frozenset({
    "انما", "إنما", "كلما", "طالما", "بينما", "مثلما", "اينما", "أينما",
    "حيثما", "حسبما", "كيما", "لئلا", "كيلا", "هكذا", "لماذا", "ماذا",
    "اذا", "إذا", "الها", "إلها",
})

# Guards for regular nominal suffixes (`ين`, `ون`, `ان`) — tens numerals,
# common singular statutory nouns, and `تفعيل`-like `ت...ين` verbal nouns.
_IN_UN_GUARDS: frozenset[str] = frozenset({
    # Tens numerals
    "عشرين", "ثلاثين", "اربعين", "أربعين", "خمسين", "ستين", "سبعين",
    "ثمانين", "تسعين", "عشرون", "ثلاثون", "اربعون", "أربعون", "خمسون",
    "ستون", "سبعون", "ثمانون", "تسعون",
    # Common singular / broken-plural statutory words ending in ون/ين
    "قانون", "مليون", "مضمون", "مديون", "ماذون", "مأذون", "مرهون",
    "مسجون", "مكنون", "متون", "ديون", "فنون", "شؤون", "شئون", "قرون",
    "سنون", "ظنون", "منون", "تعاون", "توازن", "تمون", "سجون", "حصون",
    "تعيين", "تمكين", "تامين", "تأمين", "تحسين", "تدوين", "تبين", "تبيين",
    "تضمين", "تخزين", "توطين", "تكوين", "تحصين", "تخمين", "تموين", "تلوين",
    "تزيين", "تلقين", "تمتين", "تعين", "توهين", "تسكين", "تمحين", "تكفين",
    "يمين", "امين", "أمين", "رهين", "متين", "معين", "حين", "بين", "دين",
    "عين", "قرين", "كمين", "حنين", "جنين", "ضمين", "مبين", "مكين", "ركين",
})

_AN_GUARDS: frozenset[str] = frozenset({
    "انسان", "إنسان", "مكان", "زمان", "بيان", "ضمان", "اعلان", "إعلان",
    "عنوان", "ميدان", "كيان", "بنيان", "ايمان", "إيمان", "ديوان", "سلطان",
    "رمضان", "شعبان", "امكان", "إمكان", "حرمان", "برهان", "نسيان", "احسان",
    "إحسان", "اتقان", "إتقان", "خسران", "غفران", "وجدان", "امان", "أمان",
    "لسان", "سريان", "بطلان", "كتمان", "عصيان", "ايذان", "إيذان", "فقدان",
    "اتيان", "إتيان", "عدوان", "طغيان", "قران", "قرآن", "جثمان", "رهان",
    "اوان", "أوان", "ثوان", "اركان", "أركان", "اذعان", "إذعان", "ايمان",
    "اطمئنان", "امتنان", "استبيان", "هذيان", "طيران", "دوران", "ثوران",
    "غليان", "فيضان", "سيان", "شأن", "بيان", "اقتران", "ائتمان", "إئتمان",
})

# Past-feminine `ت` guard for words >= 4 chars whose final `ت` is radical.
_FINAL_TA_GUARDS: frozenset[str] = frozenset({
    "ثابت", "مؤقت", "موقت", "انترنت", "إنترنت", "تثبت", "صامت", "ملفت",
    "مبيت", "كبت", "نبت", "تفاوت", "تشتت", "تعنت", "تشبث",
})

# Present-tense `ي` prefix guards (`len >= 4`).
_YA_VERB_GUARDS: frozenset[str] = frozenset({
    "يومي", "يومين", "يوميا", "يوميه", "يمين", "يسار", "يابان", "يسير",
    "يقين", "يعقوب", "يوسف", "ياسر", "يابس", "يافع", "يتيم", "يمني",
})

# Present-tense `أ` (1st-person verb) guard — only stripped when len == 4.
_HAMZA_VERB_GUARDS: frozenset[str] = frozenset({
    "أفضل", "أكبر", "أكثر", "أعلى", "أدنى", "أوسع", "أقرب", "أبعد",
    "أسبق", "أقدم", "أحدث", "أصغر", "أسوأ", "أحسن", "أول", "أصل",
    "أيام", "أربع", "أشهر", "أوجه", "أصول", "أعوام", "أمام", "أخرى",
    "آخر", "أخرى", "أدلة", "أنواع", "أثناء", "أجل", "أحد", "أمس",
})

# Present-tense `ت`/`ن` verb guards.
_TA_VERB_GUARDS: frozenset[str] = frozenset({
    "تنظيم", "تنفيذ", "تنبيه", "تنسيق", "تنصيص", "تنوع", "تناسب", "تنازل",
    "تنافس", "تنازع", "تناول", "تناه", "تتبع", "تتابع",
})
_TA_PRESENT_VERBS: frozenset[str] = frozenset({
    "تختص", "تسمع", "تقدر", "تحسب", "تخضع", "تسقط",
    "تفرض", "تفصل", "تدفع", "تمنع", "تبطل", "تعقد",
    "تلزم", "تشمل", "تصدر", "تنشا", "تنشأ",
})
_NA_VERB_GUARDS: frozenset[str] = frozenset({
    "نتائج", "نتيجه", "نتيجة", "نطاق", "نظام",
})


def _fold_orthography(word: str) -> str:
    return word.translate(_FOLD_TABLE)


def _strip_compound_prefix(word: str) -> tuple[str, bool]:
    """Strip at most one compound/definite prefix while preserving stem >= 3."""
    if word.startswith(("الكتر", "إلكتر")):
        return word, False
    for pref in _COMPOUND_PREFIXES:
        if word.startswith(pref) and len(word) - len(pref) >= 3:
            return word[len(pref):], True
    return word, False


def _strip_tanween_alif(word: str, *, has_tanween_fath: bool) -> str:
    if len(word) < 4 or not word.endswith("ا"):
        return word
    if has_tanween_fath:
        return word[:-1]
    if word in _TANWEEN_ALIF_GUARDS or word.endswith(("ها", "نا", "وا", "ايا")):
        return word
    if word.endswith("يا") and len(word) >= 5:
        return word[:-1]
    if word.endswith(("قا", "لا", "را", "دا", "با", "عا", "فا", "كا", "سا", "تا", "جا", "حا", "خا", "ذا", "زا", "شا", "صا", "ضا", "طا", "ظا", "غا", "ما")):
        return word[:-1]
    return word


def _strip_attached_pronouns(word: str, *, raw_ends_ta_marbuta: bool) -> str:
    """Strip attached pronouns before `ة -> ه` folding, preserving stem >= 3."""
    if len(word) < 4:
        return word
    # Plural oblique construct + pronoun: e.g. «دائنيهم» -> «دائن».
    for suf in _CONSTRUCT_PLURAL_PRONOUNS:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            stem = word[: -len(suf)]
            return stem[:-1] + "ء" if stem.endswith("ائ") else stem
    # Preserve feminine plural «ات» before bound pronouns (e.g. «بياناتهم» ->
    # «بيانات» -> «بيان», «التزاماتهم» -> «التزامات» -> «التزام»).
    is_fem_plural_bound = word.endswith(
        ("اتها", "اتهم", "اتهن", "اتكم", "اتنا", "اته", "اتك")
    )
    for suf in _PRONOUN_SUFFIXES:
        if is_fem_plural_bound and suf.startswith("ت"):
            continue
        if suf == "ني" and (
            word.endswith("وني")
            or word in (
                "مدني", "مهني", "وطني", "زمني", "بدني", "تقني",
                "ذهني", "سني", "ضمني", "علني", "فني", "معني", "مبني",
                "عيني", "ديني", "يمني",
            )
        ):
            continue
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            stem = word[: -len(suf)]
            if stem.endswith("ائ") and len(stem) >= 3:
                return stem[:-1] + "ء"
            return stem
    # Single trailing «ه» only when the raw token did NOT end with ta marbuta.
    if word.endswith("ه") and not raw_ends_ta_marbuta and len(word) >= 4:
        stem = word[:-1]
        if stem.endswith("ائ") and len(stem) >= 3:
            return stem[:-1] + "ء"
        return stem
    # Single trailing «ك» only when len >= 5 so roots like «بنك»/«ملك» stay safe.
    if word.endswith("ك") and len(word) >= 5:
        return word[:-1]
    if word.endswith("ائ") and len(word) >= 4:
        return word[:-1] + "ء"
    return word


def _strip_nominal_suffixes(word: str, *, raw_ends_ta_marbuta: bool) -> str:
    """Strip regular nominal/plural/feminine suffixes while keeping stem >= 3."""
    if len(word) < 4:
        return word
    if word.endswith("ات") and len(word) - 2 >= 3:
        return word[:-2]
    if word.endswith("تان") and len(word) - 3 >= 3:
        return word[:-3]
    if word.endswith(("ون", "ين")) and len(word) - 2 >= 3:
        if word not in _IN_UN_GUARDS and not (len(word) == 5 and word.startswith("ت")):
            return word[:-2]
    if word.endswith("ان") and len(word) - 2 >= 3:
        if word not in _AN_GUARDS:
            return word[:-2]
    if raw_ends_ta_marbuta and word.endswith("ة") and len(word) >= 4:
        return word[:-1]
    if (
        word.endswith("ت")
        and len(word) >= 4
        and not word.endswith("ات")
        and word not in _FINAL_TA_GUARDS
    ):
        return word[:-1]
    return word


def _strip_verb_prefix(
    word: str,
    *,
    had_compound_prefix: bool,
    raw_starts_hamza_above: bool,
) -> str:
    """Conservative present-tense / Form-X prefix stripping (`min_stem >= 3`)."""
    if len(word) < 4 or had_compound_prefix:
        return word
    # Form X present-tense verbs unify symmetrically with «است...» without
    # eroding «الاستحقاق»/«للاستحقاق» vs «لاستحقاق»/«استحقاق».
    if word.startswith(("يست", "تست", "نست")) and len(word) >= 5:
        return "است" + word[3:]
    if word.startswith("ي") and word not in _YA_VERB_GUARDS and len(word) >= 4:
        return word[1:]
    if word.startswith("ت") and word not in _TA_VERB_GUARDS:
        if word.startswith(("تت", "تست")) and len(word) >= 4:
            return word[1:]
        if word.startswith("تن") and len(word) >= 4 and word[3] != "ي":
            return word[1:]
        if word.startswith("تؤ") and len(word) >= 4:
            return word[1:]
        if word in _TA_PRESENT_VERBS:
            return word[1:]
    if (
        raw_starts_hamza_above
        and word.startswith("أ")
        and len(word) == 4
        and word not in _HAMZA_VERB_GUARDS
    ):
        return word[1:]
    if word.startswith(("نست", "نت")) and len(word) >= 4 and word not in _NA_VERB_GUARDS:
        return word[1:]
    return word


@lru_cache(maxsize=8192)
def _light_stem_clean(raw_token: str) -> str:
    """Internal stemmer core operating on one non-empty token."""
    raw = (raw_token or "").strip()
    if not raw:
        return ""
    if raw.isascii():
        return raw.lower()

    has_tanween_fath = "\u064b" in raw
    clean = _DIACRITICS_TATWEEL_RE.sub("", raw)
    if not clean:
        return ""
    raw_starts_hamza_above = clean.startswith("أ")
    raw_ends_ta_marbuta = clean.endswith("ة")

    w, had_compound = _strip_compound_prefix(clean)
    if has_tanween_fath and w.endswith("ا") and len(w) >= 4:
        w = w[:-1]
    w = _strip_attached_pronouns(w, raw_ends_ta_marbuta=raw_ends_ta_marbuta)
    if not has_tanween_fath:
        w = _strip_tanween_alif(w, has_tanween_fath=False)
    w = _strip_nominal_suffixes(w, raw_ends_ta_marbuta=raw_ends_ta_marbuta)
    w = _strip_verb_prefix(
        w,
        had_compound_prefix=had_compound,
        raw_starts_hamza_above=raw_starts_hamza_above,
    )
    return _fold_orthography(w.lower())


def light_stem_arabic(token: str) -> str:
    """Return a conservative, symmetric Arabic light stem (`min_stem >= 3`).

    Non-Arabic ASCII tokens are lowercased unchanged.  Diacritics and tatweel
    are stripped while preserving raw tanween-fath, initial `أ`, and trailing
    `ة` cues until after suffix/prefix processing.
    """
    return _light_stem_clean(token)


@lru_cache(maxsize=8192)
def proclitic_stem_variants(token: str) -> tuple[str, ...]:
    """Return `(stem,)` plus an optional proclitic-stripped stem variant.

    Bare single-letter proclitics (`و/ف/ب/ل/ك`) are only stripped when the
    cleaned token is >= 5 chars (or starts with `و/ف/ك` before `لل`, e.g.
    `وللموظف` -> `للموظف` -> `موظف`) so radical-initial nouns are never
    replaced at index time.  Ordered deterministically with no duplicates.
    """
    raw = (token or "").strip()
    if not raw:
        return ()
    base_stem = _light_stem_clean(raw)
    if not base_stem:
        return ()
    if raw.isascii():
        return (base_stem,)

    clean = _DIACRITICS_TATWEEL_RE.sub("", raw)
    variants: list[str] = [base_stem]
    # Skip if already started with a compound prefix (e.g. «وال/بال/كال/فال/لل/ال»).
    already_compound = any(
        clean.startswith(pref) and len(clean) - len(pref) >= 3
        for pref in _COMPOUND_PREFIXES
    )
    if not already_compound and len(clean) >= 5 and clean[0] in _SINGLE_PROCLITICS:
        alt = _light_stem_clean(clean[1:])
        if alt and len(alt) >= 3 and alt != base_stem:
            variants.append(alt)
    elif (
        len(clean) >= 6
        and clean[0] in ("و", "ف", "ك")
        and clean.startswith(("ولل", "فلل", "كلل"))
    ):
        alt = _light_stem_clean(clean[1:])
        if alt and len(alt) >= 3 and alt not in variants:
            variants.append(alt)
    return tuple(variants)


def normalize_for_fts_stem(text: str) -> str:
    """Return space-joined `light_stem_arabic` tokens (1 token per word) for
    the FTS5 `*_stem` channel and stemmed bigram/DF tables."""
    if not text:
        return ""
    out: list[str] = []
    for tok in _WORD_TOKEN_RE.findall(text):
        stem = _light_stem_clean(tok)
        if stem:
            out.append(stem)
    return " ".join(out)
