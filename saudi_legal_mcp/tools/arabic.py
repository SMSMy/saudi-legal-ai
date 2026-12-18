"""
arabic.py — shared Arabic text normalization for retrieval and comparison.

This module is deliberately dependency-free.  The normalization rules are the
ones already used by the v0.4 retrieval engine:

  - diacritics / tanween / shadda are removed;
  - orthographic variants are folded (أ/إ/آ → ا, ى → ي, ة → ه);
  - Arabic function words are excluded from query tokenization;
  - a SMALL, documented synonym list is used at scoring time only.

Nothing here is a stemmer.  A real stemmer/BM25 belongs to a later wave and
must be evaluated before replacing this behavior.
"""
from __future__ import annotations

import re

# v0.4.9 — diacritics are not semantic for retrieval.
_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670]")

# v0.4.10 — orthographic normalization (safe, no true stemming).
_HAMZA_TABLE = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"})

# v0.4.12 / Phase 3 — minimal synonym groups for scoring-side expansion.
# Built ONLY from documented failure cases and verified against the strict
# golden evaluation suite.  Groups are in NORMALIZED form.
# Phase 3 fix (critique #6): split "سنة/سنوات/سنين" (noun: year/years) from
# "سنوي/سنوية/سنوياً" (adjective/adverb: annual/yearly) so they no longer
# cross-contaminate retrieval.
SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"الموظف", "العامل"}),
    frozenset({"السنه", "سنه", "سنوات", "سنين"}),
    frozenset({"سنويا", "سنويه", "سنوي", "السنوي", "السنويه"}),
    frozenset({"يستحق", "تستحق", "استحقاق"}),
    frozenset({"يجدد", "تجديد"}),
    frozenset({"افصل", "فصل", "انهاء"}),
    frozenset({"اتعاب", "مصاريف"}),
    frozenset({"ماطل", "مماطله"}),
    # v0.8.0 Phase 2C — measured gaps from strict/brief evaluation (A/B verified):
    # brokerage colloquial term سعي <-> statutory عمولة; lawsuit singular/plural;
    # end/termination verb forms for EOSB art-84; salary/wage; lease/rent.
    frozenset({"سعي", "عموله"}),
    frozenset({"دعوي", "دعاوي", "قضيه", "قضايا"}),
    frozenset({"نهايه", "انتهاء", "انتهت"}),
    frozenset({"راتب", "اجر"}),
    frozenset({"تاجير", "ايجار"}),
    frozenset({"سماع", "تسمع"}),
    # v0.8.3 — singular/plural company forms and jurisdiction verb/noun forms
    # measured on exact/brief evaluation failures (e.g. «الشركات» vs «الشركة»
    # in Companies Law Art 4; «اختصاص المحكمة» vs «تختص المحكمة» in Commercial
    # Courts Art 16).
    frozenset({"شركه", "شركات"}),
    frozenset({"اختصاص", "تختص"}),
    # v0.8.0 quality pass — measured governing-article misses in the frozen
    # dual brief suite (A/B checked against strict_eval_runner + brief runner):
    # notification verb/noun, filing a lawsuit, and return/returning variants.
    # Kept symmetric ONLY for true lexical/morphological equivalents.
    frozenset({"اخطار", "يخطر"}),
    frozenset({"رفع", "اقامه"}),
    frozenset({"ارجع", "ارجاع"}),
)

# v0.8.0 quality pass — one-way (query-side only) expansions for colloquial ->
# statutory wording.  Kept separate from SYNONYM_GROUPS so high-frequency
# statutory words never expand backwards and pollute unrelated queries:
#   - اسبوع -> سبعه  (matches «الأيام السبعة»; «سبعة» never expands to «أيام»/«أسبوع»)
#   - ارجع/ارجاع -> فسخ  (consumer return vs statutory rescission; «فسخ» never
#     expands to colloquial «أرجع»)
#   - نصاب -> قيمه/مطالبه and مطالبه -> قيمه  (commercial-court threshold wording;
#     high-frequency «قيمة» never expands to «نصاب»/«مطالبة»)
QUERY_TERM_EXPANSIONS: dict[str, frozenset[str]] = {
    "اسبوع": frozenset({"سبعه"}),
    "ارجع": frozenset({"فسخ"}),
    "ارجاع": frozenset({"فسخ"}),
    "نصاب": frozenset({"قيمه", "مطالبه"}),
    "مطالبه": frozenset({"قيمه"}),
    # v0.8.3 — colloquial -> statutory lexical bridges measured across the
    # strict golden paraphrase suite (all one-way query-side only):
    #   - illness/absence/pay: مرض -> مرضية/مريض, غياب -> إجازة, يصرف -> أجر/راتب
    #   - penalty clause: شرط جزائي -> تعويض اتفاقي/متفق (Civil Art 179)
    #   - penalty reduction/harm: تخفيضه -> تنقص, يتضرر -> ضرر (Civil Art 179)
    #   - digital evidence: واتساب/إيميل -> رقمي/إلكتروني/بريد/مراسلات (Evidence Arts 53-55)
    #   - cyber breach: اخترق/هاكر/تسربت/تسريب -> تسرب/وصول (PDPL Art 20)
    #   - unsigned paper: ورقة/موقعة/توثيقه -> مكتوب/محرر/موثق (Arbitration Art 9)
    "مرض": frozenset({"مرضيه", "مريض"}),
    "غياب": frozenset({"اجازه"}),
    "يصرف": frozenset({"اجر", "راتب"}),
    "جزائي": frozenset({"اتفاقي", "متفق", "تعويض"}),
    "جزائيا": frozenset({"اتفاقي", "متفق", "تعويض"}),
    "جزائيه": frozenset({"اتفاقي", "متفق", "تعويض"}),
    "تخفيض": frozenset({"تنقص", "نقص"}),
    "يتضرر": frozenset({"ضرر"}),
    "واتساب": frozenset({"رقمي", "الكتروني", "مراسلات"}),
    "ايميل": frozenset({"رقمي", "الكتروني", "بريد", "مراسلات"}),
    "ايميلات": frozenset({"رقمي", "الكتروني", "بريد", "مراسلات"}),
    "رسائل": frozenset({"مراسلات"}),
    "قابليه": frozenset({"قابل"}),
    "تاسيس": frozenset({"تؤسس", "توسس"}),
    "وفق": frozenset({"وفقا"}),
    "اخترق": frozenset({"تسرب", "وصول", "اختراق"}),
    "اختراق": frozenset({"تسرب", "وصول", "اخترق"}),
    "هاكر": frozenset({"تسرب", "وصول", "اختراق"}),
    "تسربت": frozenset({"تسرب", "تسريب"}),
    "تسريب": frozenset({"تسرب"}),
    "نشر": frozenset({"افصح", "افشاء", "نشرها"}),
    "هويات": frozenset({"هويه", "حساسه"}),
    "عقوبه": frozenset({"يعاقب", "غرامه"}),
    "ورقه": frozenset({"مكتوب", "محرر"}),
    "موقعه": frozenset({"مكتوب", "محرر", "موثق"}),
    "توثيق": frozenset({"مكتوب", "محرر", "موثق"}),
}

# v0.8.0 quality pass — contextual legal-intent expansions (query-side only).
# Unlike single-word synonyms, a rule fires only when independent cues co-occur
# and appends the statutory vocabulary of the recognized legal issue without
# replacing or equating the original query terms:
#   - an elapsed-years duration + a monetary claim cue (invoice/debt/claim/
#     payment) implies a limitation-period question -> adds «تسمع» / «دعاوى»
#     (e.g. «لا تسمع الدعاوى بعد مضي خمس سنوات»).
#   - a litigation-cost/fee cue (مصاريف/أتعاب/المحاماة/تقاضي) + a judgment or
#     claim cue (حكم/دعوى/قضية/مطالبة/نهائي/قطعي/تعويض) implies a request to
#     include compensation / litigation expenses in the judgment -> adds
#     «تقاضي» / «تعويض» (e.g. Commercial Courts Exec Reg Art 164).
# General contract/rent/wage words («عقد», «أجرة») are deliberately NOT cues
# so ordinary contract-duration questions never trigger limitation expansion.
# `additions` is an ordered tuple (never a frozenset) so expansion ordering is
# deterministic across PYTHONHASHSEED values.
CONTEXTUAL_QUERY_EXPANSION_RULES: tuple[
    tuple[frozenset[str], frozenset[str], tuple[str, ...]], ...
] = (
    (
        frozenset({"سنوات", "سنه", "سنين", "اعوام", "عام"}),
        frozenset({
            "فاتوره",
            "دين",
            "مطالبه",
            "دفع",
            "حق",
            "مستحقات",
            "قرض",
            "شيك",
        }),
        ("تسمع", "دعاوى"),
    ),
    (
        frozenset({"مصاريف", "اتعاب", "محاماه", "محامي", "تقاضي"}),
        frozenset({
            "حكم",
            "احكام",
            "دعوي",
            "دعاوي",
            "قضيه",
            "قضايا",
            "مطالبه",
            "محكوم",
            "نهائي",
            "نهائيه",
            "قطعي",
            "قطعيه",
            "ابتدائي",
            "ابتدائيه",
            "تعويض",
        }),
        ("تقاضي", "تعويض", "اضرار"),
    ),
    (
        # v0.8.3 — data-breach / cyber-incident intent: hacking or data leakage
        # of personal/customer data implies PDPL notification duties toward the
        # competent authority and data subject -> adds controller/notification
        # statutory vocabulary.  Cues use general lemmas (inflected forms such as
        # «عملائها»/«هوياتهم» are matched via suffix folding in FTS); penalty
        # intent inhibits this rule (see INHIBITORS) and corpus scoping limits it
        # to PDPL instruments (see SCOPES).
        frozenset({"اخترق", "اختراق", "هاكر", "تسرب", "تسربت", "تسريب"}),
        frozenset({
            "بيانات",
            "شخصيه",
            "عملاء",
            "عميل",
            "هويات",
            "هويه",
            "ارقام",
            "رقم",
            "شركه",
            "قاعده",
            "سجلات",
            "معلومات",
            "ملفات",
        }),
        ("تشعر", "جهه", "تحكم", "بيانات", "شخصيه"),
    ),
    (
        # v0.8.3 — generic court-jurisdiction intent (Commercial Courts Law
        # Art 16 scope vocabulary).  Corpus-scoped and inhibited for specific
        # jurisdiction types (spatial/international/appellate/cassation) so it
        # never hijacks Art 15/17/88 queries.
        frozenset({"اختصاص", "اختصاصات", "تختص"}),
        frozenset({"محكمه", "محاكم", "تجاري", "تجاريه"}),
        ("منازعات", "تاجر", "عقود", "افلاس"),
    ),
)

# v0.8.3 — optional corpus-scope gates and intent inhibitors for contextual
# rules.  Keyed by the rule's `additions` tuple so the public 3-tuple rule
# structure stays backward compatible.
#   - SCOPES: when the retrieval engine supplies corpus title keys, a scoped
#     rule only fires for corpora whose title/scope matches (e.g. commercial
#     court regulations vs legal-profession-law).
#   - INHIBITORS: if any inhibitor cue appears in the query, the rule is
#     skipped (e.g. penalty queries must not be pushed to breach-notification
#     rules; spatial/international/appellate jurisdiction queries must not be
#     pushed to generic jurisdiction enumeration).
CONTEXTUAL_QUERY_EXPANSION_SCOPES: dict[tuple[str, ...], frozenset[str]] = {
    ("تقاضي", "تعويض", "اضرار"): frozenset({"محاكم", "محكمه", "تجاريه", "تجاري"}),
    ("تشعر", "جهه", "تحكم", "بيانات", "شخصيه"): frozenset({"بيانات", "شخصيه"}),
    ("منازعات", "تاجر", "عقود", "افلاس"): frozenset({"محاكم", "محكمه", "تجاريه", "تجاري"}),
}

CONTEXTUAL_QUERY_EXPANSION_INHIBITORS: dict[tuple[str, ...], frozenset[str]] = {
    ("تسمع", "دعاوى"): frozenset({
        "كهرباء", "ماء", "غاز", "هاتف", "جوال", "انترنت",
        "بيتي", "منزلي", "اشتراك",
    }),
    ("تقاضي", "تعويض", "اضرار"): frozenset({
        "طلاق", "خلع", "حضانه", "نفقه", "جريمه", "جنائي", "جنائيه", "سرقه",
    }),
    ("تشعر", "جهه", "تحكم", "بيانات", "شخصيه"): frozenset({
        "عقوبه", "عقوبات", "يعاقب", "غرامه", "غرامات", "جزاء", "جزاءات",
        "جريمه", "جنائي", "جنائيه", "سجن", "حبس",
    }),
    ("منازعات", "تاجر", "عقود", "افلاس"): frozenset({
        "المكاني", "المكانيه", "مكاني", "مكانيه",
        "الدولي", "الدوليه", "دولي", "دوليه",
        "الاستئناف", "استئناف", "الاستئنافيه",
        "النوعي", "النوعيه", "نوعي", "نوعيه",
        "العليا", "عليا", "التمييز", "تمييز", "النقض", "نقض",
        "التحكيم", "تحكيم", "الزماني", "الزمانيه",
    }),
}

# v0.8.3 — unsupported practice-area guard shared by brief assembly and FTS
# retrieval.  Queries dominated by personal-status or criminal-law terms are
# refused unless a genuine supported-domain anchor exists; neutral procedural
# and relief vocabulary (حكم/دعوى/قضائي/مطالبة/تعويض/مصاريف...) is ignored
# when deciding dominance so mixing «جريمة سرقة» with «مطالبة بالتعويض» still
# trips the guard, while a supported anchor (شركة/عقد عمل/بيانات...) does not.
UNSUPPORTED_PRACTICE_AREAS: tuple[frozenset[str], ...] = (
    frozenset({
        "طلاق", "خلع", "حضانه", "نفقه", "زواج", "نكاح", "رجعه", "ميراث",
        "وصيه", "نسب", "رضاع", "عده", "زوجيه", "اطفال", "طفل", "ارث",
        "تركه", "ولايه", "وصايه", "قاصر", "حجر", "خطبه", "مهر",
    }),
    frozenset({
        "قتل", "عمد", "قصاص", "ديه", "سرقه", "حرابه", "رده", "تعزير",
        "اغتصاب", "اعدام", "قتله", "ذبح", "جريمه", "جرائم", "جنائي",
        "جنائيه",
    }),
)
PRACTICE_AREA_NEUTRAL_LEGAL_TERMS: frozenset[str] = frozenset({
    "حكم", "احكام", "حكمه", "دعوي", "دعاوي", "قضيه", "قضايا",
    "قضائي", "قضائيه", "محكمه", "محاكم", "محامي", "محاماه",
    "اتعاب", "مصاريف", "تقاضي", "تعويض", "اضرار", "مطالبه",
    "مطالبات", "حق", "حقوق", "نهائي", "نهائيه", "قطعي", "قطعيه",
    "ابتدائي", "ابتدائيه", "صدور", "صدر", "مبلغ", "قيمه", "طلب",
    "طلبات", "دفع", "استرداد",
})

# v0.4.9 / Phase 3 — Arabic function words & grammatical particles excluded
# from query tokenization (compared in normalized form so hamza-less variants
# like "اذا", "او", "الى", "ان" are also excluded).
ARABIC_STOPWORDS = frozenset({
    "كم", "في", "من", "إلى", "على", "عن", "هل", "ما", "هذا", "هذه",
    "ذلك", "تلك", "الذي", "التي", "الذين", "أن", "إن", "هو", "هي",
    "هم", "لم", "لن", "لا", "قد", "كان", "كانت", "كل", "بعض", "أي",
    "غير", "حيث", "إذا", "ثم", "أو", "حتى", "مع", "بين", "بعد", "قبل",
    "عند", "لدى", "نحو", "حول", "مثل", "دون", "كيف", "متى", "أين",
    "لماذا", "ماذا",
    "لو", "أم", "ألا", "إلا", "إنما", "وفي", "ومن", "وعلى", "وإلى",
    "ولا", "وما", "فيه", "فيها", "به", "بها", "عليه", "عليها", "إليه",
    "منه", "منها", "لها",
    "يبي", "تبي", "لي", "له", "وبعد", "لأن", "وش", "أبي", "بس", "اللي",
})

_NORMALIZED_STOPWORDS = frozenset(
    _DIACRITICS_RE.sub("", w).translate(_HAMZA_TABLE) for w in ARABIC_STOPWORDS
)

# v0.8.0 — closed discourse-filler vocabulary (18 normalized words) used ONLY
# to exclude non-substantive query terms from `substantive_hits` in the
# acceptance gate.  These words are NEVER stripped from queries and NEVER alter
# BM25 weights.  Explicitly excluded: شروط، أحكام، حالة، حالات، خاصة، عامة،
# عملية، وقت، بناء (statutory frame / legitimate legal vocabulary).
DISCOURSE_FILLER_TERMS: frozenset[str] = frozenset({
    # Preference / comparison discourse words (5)
    "افضل", "اسوا", "اسرع", "اهم", "احسن",
    # Question / request framing (6)
    "طريقه", "طرق", "كيفيه", "سؤال", "اجابه", "استفسار",
    # Generic explanation / help vocabulary (7)
    "مشكله", "نصيحه", "نصائح", "شرح", "ملخص", "توضيح", "مساعده",
})

# v0.8.0 — closed statutory-frame-only vocabulary (5 normalized words).
# Retained in FTS queries and BM25 scoring (raise base_score naturally) and
# excluded ONLY when computing `substantive_hits` for the acceptance gate.
STATUTORY_FRAME_ONLY_WORDS: frozenset[str] = frozenset({
    "شروط", "شرط", "احكام", "حاله", "حالات",
})

NON_SUBSTANTIVE_TERMS: frozenset[str] = DISCOURSE_FILLER_TERMS | STATUTORY_FRAME_ONLY_WORDS

_ARABIC_PREFIXES = ("لل", "وال", "بال", "كال", "فال", "ال")


def strip_diacritics(s: str) -> str:
    """Remove Arabic diacritics only."""
    return _DIACRITICS_RE.sub("", s)


def normalize_arabic(s: str) -> str:
    """Diacritics removal + orthographic normalization for matching."""
    return strip_diacritics(s).translate(_HAMZA_TABLE)


def synonym_variants(term_normalized: str) -> frozenset[str]:
    """Return the synonym group containing the normalized term, or the term."""
    for group in SYNONYM_GROUPS:
        if term_normalized in group:
            return group
    return frozenset({term_normalized})


# v0.8.3 — trailing jurisdiction/time boilerplate appended to an otherwise
# complete question («في السعودية»، «حسب النظام السعودي»، «حاليًا») is trimmed
# before query tokenization so noise suffixes do not dilute coverage/ranking.
_TRAILING_QUERY_NOISE_RE = re.compile(
    r"(?:(?<![\u0621-\u064A])(?:"
    r"في\s+(?:السعودية|السعوديه|المملكة(?:\s+العربية)?|المملكه(?:\s+العربيه)?)"
    r"|حسب\s+النظام\s+السعود[يى]"
    r"|حالي[\u064B-\u0652]*ا?"
    r")[\s،,.;؛؟?!]*)+$"
)


def _strip_trailing_query_noise(query: str) -> str:
    """Trim trailing jurisdiction/time noise phrases from a query while
    keeping the original text when nothing substantive would remain."""
    text = query or ""
    while True:
        match = _TRAILING_QUERY_NOISE_RE.search(text)
        if not match:
            return text
        candidate = text[: match.start()].rstrip()
        if not re.search(r"[\u0621-\u064A]{2,}", candidate):
            return text
        text = candidate


def tokenize_query(query: str) -> list[str]:
    """Extract meaningful tokens from a query.

    Arabic letters only (punctuation/diacritics are not glued to tokens),
    function words excluded.  Latin tokens remain >= 3 characters.
    Trailing generic jurisdiction/time noise is trimmed first.
    """
    query = _strip_trailing_query_noise(query)
    tokens = re.findall(r"[\u0621-\u064A]{2,}|[a-zA-Z]{3,}", query)
    seen: set[str] = set()
    unique: list[str] = []
    for t in tokens:
        t_lower = t.lower()
        if t_lower in ARABIC_STOPWORDS or normalize_arabic(t_lower) in _NORMALIZED_STOPWORDS:
            continue
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


def normalize_phrase(s: str) -> str:
    """Normalize Arabic text for equivalence comparison.

    Diacritics + orthographic normalization, then per-word stripping of
    leading prefixes (لل/وال/بال/كال/فال/ال).  Symmetric on both sides.
    """
    normalized = normalize_arabic(s)
    out_words = []
    for w in normalized.split():
        for pref in _ARABIC_PREFIXES:
            if w.startswith(pref) and len(w) > len(pref) + 1:
                w = w[len(pref):]
                break
        out_words.append(w)
    return " ".join(out_words)


def strip_placeholders(text: str) -> str:
    """Remove [يحتاج تحقق ...] placeholder markers from text."""
    return re.sub(r"\[يحتاج تحقق[^\]]*\]", "", text)
