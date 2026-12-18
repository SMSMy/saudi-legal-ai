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
    frozenset({"دعوي", "دعاوي"}),
    frozenset({"نهايه", "انتهاء", "انتهت"}),
    frozenset({"راتب", "اجر"}),
    frozenset({"تاجير", "ايجار"}),
    frozenset({"سماع", "تسمع"}),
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
        ("تقاضي", "تعويض"),
    ),
)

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


def tokenize_query(query: str) -> list[str]:
    """Extract meaningful tokens from a query.

    Arabic letters only (punctuation/diacritics are not glued to tokens),
    function words excluded.  Latin tokens remain >= 3 characters.
    """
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
