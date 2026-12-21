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
    frozenset({"سنه", "سنوات", "سنين"}),
    frozenset({"سنويا", "سنويه", "سنوي", "السنوي", "السنويه"}),
    frozenset({"افصل", "فصل", "انهاء"}),
    frozenset({"اتعاب", "مصاريف"}),
    # v0.8.0 Phase 2C / v0.9.1 A/B cleanup — semantic bridges plus groups
    # verified required by brief/unit-test suites; 6 inflectional duplicates
    # covered by arabic_stem.py (يستحق/تستحق/استحقاق، يجدد/تجديد، ماطل/مماطله،
    # تاجير/ايجار، اختصاص/تختص، ارجع/ارجاع) were removed.  `سماع/تسمع` is kept
    # because `arabic_stem.py` emits distinct stems (`سماع` vs `سمع`) and
    # `test_phase_c.py` locks limitation dominance on vague queries.
    frozenset({"سعي", "عموله"}),
    frozenset({"دعوي", "دعاوي", "قضيه", "قضايا"}),
    frozenset({"نهايه", "انتهاء", "انتهت"}),
    frozenset({"راتب", "رواتب", "اجر", "اجور"}),
    frozenset({"سماع", "تسمع"}),
    frozenset({"اخطار", "يخطر"}),
    frozenset({"رفع", "اقامه"}),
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
    "افصل": frozenset({"انهاء", "انتهاء", "انتهت"}),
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
    "تخفيض": frozenset({"تنقص", "نقص"}),
    "يتضرر": frozenset({"ضرر"}),
    "واتساب": frozenset({"رقمي", "الكتروني", "مراسلات"}),
    "ايميل": frozenset({"رقمي", "الكتروني", "بريد", "مراسلات"}),
    "رسائل": frozenset({"مراسلات"}),
    "قابليه": frozenset({"قابل"}),
    "اخترق": frozenset({"تسرب", "وصول"}),
    "اختراق": frozenset({"تسرب", "وصول"}),
    "هاكر": frozenset({"تسرب", "وصول", "اختراق"}),
    "تسربت": frozenset({"تسريب"}),
    "نشر": frozenset({"افصح", "افشاء"}),
    "عقوبه": frozenset({"غرامه"}),
    "ورقه": frozenset({"مكتوب", "محرر"}),
    "موقعه": frozenset({"مكتوب", "محرر", "موثق"}),
    "توثيق": frozenset({"مكتوب", "محرر", "موثق"}),
    # v0.9.0 Slice 4 — general statutory vs colloquial equivalences exposed
    # after consolidating Labor Law (HRSD M/44 PDF):
    "اقصي": frozenset({"يزيد", "تزيد"}),
    "انذار": frozenset({"اشعار"}),
    "فصل": frozenset({"فسخ", "انهاء"}),
    "تاخر": frozenset({"متاخر"}),
    # v0.9.2 — general verb/colloquial/broken-plural one-way bridges.
    "غاب": frozenset({"اجازه", "غياب"}),
    "تغيب": frozenset({"اجازه", "غياب"}),
    "يتغيب": frozenset({"اجازه", "غياب"}),
    "طرد": frozenset({"فصل", "انهاء"}),
    "شغل": frozenset({"عمل"}),
    "شهور": frozenset({"اشهر", "شهر"}),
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
    (
        # General Arabic statutory limitation phrasing: users ask «مدة عدم
        # سماع الدعوى» / «تقادم الدعوى» while Saudi statutes write «لا تسمع
        # الدعاوى بعد مضي ... سنوات من تاريخ نشوء الحق».
        frozenset({"سماع", "تسمع", "تقادم"}),
        frozenset({"عدم", "مده"}),
        ("مضي", "سنوات", "نشوء"),
    ),
    (
        # Colloquial «راحة سنوية» -> statutory «إجازة» without touching daily/weekly rest.
        frozenset({"راحه"}),
        frozenset({"سنوي", "سنويه", "سنويا"}),
        ("اجازه",),
    ),
    (
        # Probation period/extension/cap wording -> statutory duration/cap wording
        # (scoped to labor corpora; inhibited on repeat-probation and sale-on-trial).
        frozenset({"تجربه"}),
        frozenset({
            "فتره", "حد", "اقصي", "تمديد", "تمدد", "يمدد",
            "شهور", "اشهر", "ايام",
        }),
        ("مده", "مدتها", "مجموع", "يزيد", "تحديد"),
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
    ("مده", "مدتها", "مجموع", "يزيد", "تحديد"): frozenset({"عمل", "عمال", "عامل"}),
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
    ("مضي", "سنوات", "نشوء"): frozenset({
        "طلاق", "خلع", "حضانه", "نفقه", "جريمه", "جنائي", "جنائيه", "سرقه",
        "كهرباء", "ماء", "غاز", "انترنت", "بيتي", "منزلي",
    }),
    ("مده", "مدتها", "مجموع", "يزيد", "تحديد"): frozenset({
        "مره", "اخري", "ثانيه", "تكرار", "مكرر", "اعاده",
        "مشتري", "سلعه", "بيع", "مبيعه",
    }),
}

# v0.9.1 — query-scoped contextual term aliases: maps a colloquial term to its
# statutory equivalent ONLY when co-occurring with an independent intent cue,
# avoiding global expansion on unrelated queries (e.g. «فترة الغياب»).
CONTEXTUAL_TERM_ALIASES: tuple[
    tuple[str, frozenset[str], frozenset[str]], ...
] = (
    (
        "فتره",
        frozenset({"تجربه", "اشعار", "انذار", "حد", "اقصي", "مده", "تمديد"}),
        frozenset({"مده"}),
    ),
)

# v0.8.6 — fail-closed unsupported practice-area guard shared by brief
# assembly and FTS retrieval.  Any personal-status or criminal-law term keeps
# the guard active by default across arbitrary Arabic wording; it is disabled
# ONLY when the query carries an explicit supported-domain anchor (شركة/تاجر/
# عقد عمل/عامل/بيانات شخصية/عقار/إفلاس/تحكيم/متجر...).  Neutral procedural and
# relief vocabulary can never disable the guard.
# «أحوال» is NOT a standalone area term (ordinary legal prose: «الأحوال التي
# يجوز فيها فسخ العقد» / «أحوال بطلان العقد»); it activates the guard only as
# the query collocation «أحوال شخصية/شخصي».
UNSUPPORTED_PRACTICE_AREAS: tuple[frozenset[str], ...] = (
    frozenset({
        "طلاق", "خلع", "حضانه", "نفقه", "زواج", "نكاح", "رجعه", "ميراث",
        "وصيه", "نسب", "رضاع", "عده", "زوجيه", "اطفال", "طفل", "ارث",
        "تركه", "ولايه", "وصايه", "قاصر", "حجر", "خطبه", "مهر",
        "زوج", "زوجه", "زوجته", "زوجتي", "زوجين", "زوجان", "زوجات",
        "ازواج", "طليق", "طليقه", "طليقته", "طليقتي",
    }),
    frozenset({
        "قتل", "عمد", "قصاص", "ديه", "سرقه", "حرابه", "رده", "تعزير",
        "اغتصاب", "اعدام", "قتله", "ذبح", "جريمه", "جرائم", "جنائي",
        "جنائيه",
    }),
    # v0.9.2 — traffic, cybercrime/defamation/extortion, nationality/naturalization
    # (unambiguous single tokens only; ambiguous words like «مرور»/«إشارة»/«فحص»
    # /«معلوماتية» are guarded strictly via UNSUPPORTED_PRACTICE_COLLOCATIONS).
    frozenset({
        "مروري", "مروريه", "مروريات", "استماره", "استمارات", "ساهر", "تفحيط",
    }),
    frozenset({
        "سب", "قذف", "تشهير", "ابتزاز", "مبتز",
    }),
    frozenset({
        "جنسيه", "تجنس", "متجنس", "متجنسين", "تجنيس",
    }),
    # v0.9.4 — medical malpractice/hospitals, municipal/sanitation, tourism/hotels/flights
    # («ولاده» stays strictly in UNSUPPORTED_PRACTICE_COLLOCATIONS so labor-law maternity leave passes.)
    frozenset({
        "مستشفي", "مستشفيات", "طبيب", "اطباء", "طبيبه", "مريض", "مريضه",
        "جراحه", "جراحي", "جراحيه", "تخدير", "صيدليه", "صيدلي",
        "عياده", "عيادات",
    }),
    frozenset({
        "بلديه", "بلديات", "مطعم", "مطاعم", "مقهي", "مقاهي", "نظافه",
    }),
    frozenset({
        "فندق", "فنادق", "فندقي", "فندقيه", "طيران", "تذكره", "تذاكر",
        "رحله", "رحلات", "سياحي", "سياحيه", "سياحه", "مطار", "مطارات",
    }),
)
# Kept for backwards-compatible imports; the guard no longer relies on
# enumerating neutral Arabic words (polarity reversed in v0.8.6).
PRACTICE_AREA_NEUTRAL_LEGAL_TERMS: frozenset[str] = frozenset({
    "حكم", "احكام", "حكمه", "دعوي", "دعاوي", "قضيه", "قضايا",
    "قضائي", "قضائيه", "محكمه", "محاكم", "محامي", "محاماه",
    "اتعاب", "مصاريف", "تقاضي", "تعويض", "اضرار", "مطالبه",
    "مطالبات", "حق", "حقوق", "نهائي", "نهائيه", "قطعي", "قطعيه",
    "ابتدائي", "ابتدائيه", "صدور", "صدر", "مبلغ", "قيمه", "طلب",
    "طلبات", "دفع", "استرداد",
})

# v0.8.6 — explicit supported-domain anchors that disable the practice-area
# guard for legitimate mixed queries (e.g. «شركة تبيع منتجات أطفال»).
SUPPORTED_DOMAIN_ANCHORS: frozenset[str] = frozenset({
    # Commercial / corporate / e-commerce / finance
    "شركه", "شركات", "شركتين", "شركتان", "تاجر", "تجار", "تجارين",
    "تاجرين", "تاجران", "مؤسسه", "مؤسسات", "مؤسستين", "منشاه",
    "منشات", "منشاتين", "متجر", "متاجر", "تجاره", "فاتوره",
    "فواتير", "شيك", "شيكات", "سند", "سندات", "كمبياله", "بضاعه",
    "بضائع", "شحنه", "شحنات", "امتياز", "منافسه", "احتكار",
    "بوليصه", "بنك", "بنوك", "مصرف", "مصارف", "تمويل", "قرض",
    "قروض", "استثمار", "سوق", "اسواق", "ضريبه", "ضرائب", "جمارك",
    "تاجير",
    # Labor
    "عامل", "عمال", "موظف", "موظفه", "موظفين", "موظفون", "راتب",
    "رواتب", "مكافاه", "استقاله", "تامينات", "سعوده", "توطين",
    # Real estate / construction
    "عقار", "عقارات", "عقاري", "عقاريه", "ايجار", "مستاجر",
    "مؤجر", "رهن", "رهون", "شقه", "فيلا", "ارض", "اراضي",
    "مقاوله", "مقاول", "مقاولات",
    # Intellectual property (generic «علامة»/«براءة» are NOT anchors by
    # themselves: «شروط البراءة في جريمة القتل» and «علامات البلوغ» must never
    # disable the criminal/personal-status guard; trademark/patent protection
    # requires the paired phrases below).
    "اختراع", "تصميم", "تصاميم", "مؤلف", "مصنف", "مصنفات", "ملكيه",
    # Arbitration / bankruptcy
    "تحكيم", "تحكيمي", "محتكم", "افلاس", "مفلس", "مفلسون",
})

# Light morphological-root matching for anchors (kept narrowly scoped so
# generic court words like المحكمة / القاضي / الخصم / تجاري never match).
SUPPORTED_DOMAIN_ANCHOR_ROOTS: tuple[str, ...] = (
    "شركت", "مؤسست", "تاجر", "متجر", "عقار", "موظف", "عامل",
    "تصميم", "تحكيم", "مقاول", "مستاجر", "ايجار",
)

# Multi-token anchors (both terms must appear within a 2-token window).
SUPPORTED_DOMAIN_ANCHOR_PHRASES: tuple[frozenset[str], ...] = (
    frozenset({"عقد", "عمل"}),
    frozenset({"صاحب", "عمل"}),
    frozenset({"حقوق", "مؤلف"}),
    frozenset({"ملكيه", "فكريه"}),
    frozenset({"غسل", "اموال"}),
    frozenset({"تجاره", "الكترونيه"}),
    frozenset({"براءه", "اختراع"}),
    frozenset({"براءه", "نباتيه"}),
    frozenset({"علامه", "تجاريه"}),
    frozenset({"علامات", "تجاريه"}),
    frozenset({"وكاله", "تجاريه"}),
    frozenset({"وكالات", "تجاريه"}),
    frozenset({"وكيل", "تجاري"}),
    frozenset({"اصابه", "عمل"}),
    frozenset({"اصابات", "عمل"}),
)

_ARABIC_SAFE_PRACTICE_PREFIXES = ("لل", "وال", "بال", "كال", "فال", "ال")
_ARABIC_PRACTICE_PROCLITICS = ("و", "ف", "ب", "ل", "ك")
_ARABIC_PRACTICE_PRONOUNS = ("ها", "هم", "هن", "كم", "نا", "ك")

_PDPL_PARTNER_PREFIXES = ("شخصي", "عميل", "عملاء", "عملائ", "هوي", "سجلات", "حساب")


def _practice_token_keys(term: str) -> set[str]:
    """Return normalized prefix/proclitic lookup keys for guard & anchor checks."""
    raw = strip_diacritics((term or "").strip().lower())
    norm = normalize_arabic(raw)
    if not norm:
        return set()
    keys: set[str] = {norm}
    stripped_definite = False
    for pref in _ARABIC_SAFE_PRACTICE_PREFIXES:
        if norm.startswith(pref) and len(norm) > len(pref) + 1:
            keys.add(norm[len(pref):])
            stripped_definite = True
            break
    # Single-letter proclitics (و/ف/ب/ل/ك) can only precede the original token
    # (never after a definite prefix like ال/وال/بال), and 4-char lexical roots
    # ending in «ديه» («لديه», «وديه», «بديه») must never erode into «ديه».
    if (
        not stripped_definite
        and len(norm) >= 4
        and norm[0] in _ARABIC_PRACTICE_PROCLITICS
    ):
        stem = norm[1:]
        if len(stem) >= 3 and not (len(norm) == 4 and stem == "ديه"):
            keys.add(stem)
            for pref in _ARABIC_SAFE_PRACTICE_PREFIXES:
                if stem.startswith(pref) and len(stem) > len(pref) + 1:
                    keys.add(stem[len(pref):])
                    break
    for base in list(keys):
        for suf in _ARABIC_PRACTICE_PRONOUNS:
            if base.endswith(suf) and len(base) - len(suf) >= 3:
                keys.add(base[: -len(suf)])
        # Strip pronoun ه only when the raw word did not end in ta-marbuta
        # (so «نسبة» -> «نسبه» never folds into the personal-status term «نسب»).
        if base.endswith("ه") and len(base) >= 4 and not raw.endswith("ة"):
            keys.add(base[:-1])
    return {k for k in keys if len(k) >= 2}


def _collocation_head_matches(keys: set[str], head: str) -> bool:
    if head == "معلوماتي":
        return any(k.startswith(head) for k in keys)
    return head in keys


def find_unsupported_practice_collocations(terms: list[str]) -> list[tuple[str, str]]:
    """Return declarative `(head, modifier_prefix)` collocations occurring within
    a 2-token window in `terms`."""
    token_keys = [_practice_token_keys(t) for t in terms]
    matched: list[tuple[str, str]] = []
    for head, mod_prefix in UNSUPPORTED_PRACTICE_COLLOCATIONS:
        found_pair = False
        for i, keys in enumerate(token_keys):
            if not _collocation_head_matches(keys, head):
                continue
            for j in range(max(0, i - 2), min(len(terms), i + 3)):
                if j == i:
                    continue
                if any(k.startswith(mod_prefix) for k in token_keys[j]):
                    found_pair = True
                    break
            if found_pair:
                break
        if found_pair:
            matched.append((head, mod_prefix))
    return matched


def find_unsupported_practice_area_terms(terms: list[str]) -> list[str]:
    """Return query terms matching an unsupported practice area (personal
    status, criminal law, traffic, cybercrime/defamation, or nationality),
    preserving order and original spelling.

    Ambiguous nouns («أحوال», «مرور», «إشارة», «قيادة», «فحص», «معلوماتية»)
    activate the guard only via explicit 2-token collocations in the query."""
    found: list[str] = []
    for term in terms:
        keys = _practice_token_keys(term)
        if keys and any(keys & area for area in UNSUPPORTED_PRACTICE_AREAS):
            if term not in found:
                found.append(term)
    collocations = find_unsupported_practice_collocations(terms)
    if collocations:
        active_heads = {head for head, _ in collocations}
        for term in terms:
            keys = _practice_token_keys(term)
            if any(_collocation_head_matches(keys, head) for head in active_heads) and term not in found:
                found.append(term)
    return found


# Generic ambiguous area tokens that appear in ordinary legal prose (e.g. «في
# الأحوال الآتية», «بمرور الزمن», «فحص دوري للعامل») and signal an unsupported
# practice area only inside `UNSUPPORTED_PRACTICE_COLLOCATIONS`.
_GENERIC_AMBIGUOUS_AREA_TERMS: frozenset[str] = frozenset({
    "احوال", "مرور", "اشاره", "اشارات", "قياده", "فحص", "معلوماتيه", "معلوماتي",
    "خطا", "اخطاء", "عمليه", "مضاعفات", "مخالفه", "مخالفات", "اشتراطات", "حجز", "هيئه",
})
_PERSONAL_STATUS_HEAD = "احوال"
_PERSONAL_STATUS_MODIFIER_PREFIX = "شخصي"
UNSUPPORTED_PRACTICE_COLLOCATIONS: tuple[tuple[str, str], ...] = (
    (_PERSONAL_STATUS_HEAD, _PERSONAL_STATUS_MODIFIER_PREFIX),
    # Traffic law
    ("مرور", "نظام"),
    ("مرور", "قانون"),
    ("مرور", "مخالف"),
    ("مرور", "اشار"),
    ("مرور", "حادث"),
    ("مرور", "حوادث"),
    ("مرور", "ادار"),
    ("مرور", "رجل"),
    ("مرور", "لائح"),
    ("مرور", "لوائح"),
    ("اشاره", "حمراء"),
    ("اشارات", "حمراء"),
    ("اشاره", "قطع"),
    ("اشارات", "قطع"),
    ("قياده", "رخص"),
    ("قياده", "بدون"),
    ("قياده", "سحب"),
    ("فحص", "دوري"),
    # Cybercrime law
    ("معلوماتي", "جريم"),
    ("معلوماتي", "جرائم"),
    ("معلوماتي", "مكافح"),
    ("معلوماتي", "نظام"),
    # Medical malpractice / hospitals
    ("خطا", "طبي"),
    ("اخطاء", "طبي"),
    ("خطا", "جراح"),
    ("عمليه", "جراح"),
    ("عمليه", "ولاد"),
    ("مضاعفات", "ولاد"),
    ("مضاعفات", "جراح"),
    ("هيئه", "صحي"),
    # Municipal / sanitation violations
    ("مخالفه", "بلدي"),
    ("مخالفات", "بلدي"),
    ("مخالفه", "صحي"),
    ("مخالفات", "صحي"),
    ("اشتراطات", "صحي"),
    ("اشتراطات", "بلدي"),
    ("اشتراطات", "نظاف"),
    # Travel / hotel bookings
    ("حجز", "فندق"),
    ("حجز", "طيران"),
    ("حجز", "تذكر"),
    ("حجز", "تذاكر"),
    ("حجز", "رحل"),
    ("حجز", "سياح"),
)


def _has_personal_status_collocation_terms(terms: list[str]) -> bool:
    """True when the query contains «أحوال» paired within 2 tokens with
    «شخصية»/«شخصي»."""
    token_keys = [_practice_token_keys(t) for t in terms]
    for i, keys in enumerate(token_keys):
        if _PERSONAL_STATUS_HEAD not in keys:
            continue
        for j in range(max(0, i - 2), min(len(terms), i + 3)):
            if j == i:
                continue
            if any(
                k.startswith(_PERSONAL_STATUS_MODIFIER_PREFIX)
                for k in token_keys[j]
            ):
                return True
    return False


def is_generic_practice_area_term(term: str) -> bool:
    """True when `term` is the generic ambiguous token «أحوال» (counted only
    after the query-level personal-status collocation activated the guard)."""
    return bool(_practice_token_keys(term) & _GENERIC_AMBIGUOUS_AREA_TERMS)


def has_supported_domain_anchor(terms: list[str]) -> bool:
    """True when the query carries an explicit supported-domain anchor that
    keeps a mixed query searchable despite an incidental area term."""
    if not terms:
        return False
    token_keys = [_practice_token_keys(t) for t in terms]
    for keys in token_keys:
        if not keys:
            continue
        if keys & SUPPORTED_DOMAIN_ANCHORS:
            return True
        if any(k.startswith(root) for k in keys for root in SUPPORTED_DOMAIN_ANCHOR_ROOTS):
            return True
    for phrase in SUPPORTED_DOMAIN_ANCHOR_PHRASES:
        for i in range(len(token_keys)):
            keys_i = token_keys[i]
            if not keys_i:
                continue
            for j in range(i + 1, min(len(token_keys), i + 3)):
                if phrase <= (keys_i | token_keys[j]):
                    return True
    # PDPL phrase anchor: بيانات within 2 tokens of شخصية/عميل/هوية/سجلات/حساب
    for i, keys_i in enumerate(token_keys):
        if not any(k.startswith("بيانات") for k in keys_i):
            continue
        for j in range(max(0, i - 2), min(len(token_keys), i + 3)):
            if j == i:
                continue
            between_lo, between_hi = (i + 1, j) if i < j else (j + 1, i)
            if any(
                (token_keys[k] & {"احوال", "شخص"})
                for k in range(between_lo, between_hi)
            ):
                continue
            if any(
                k.startswith(p)
                for k in token_keys[j]
                for p in _PDPL_PARTNER_PREFIXES
            ):
                return True
    return False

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
    "يبي", "تبي", "لي", "له", "وبعد", "لأن", "بسبب", "وش", "أبي", "بس", "اللي",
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


_STOPWORD_PRONOUN_SUFFIXES: tuple[str, ...] = (
    "هما", "ها", "هم", "هن", "كم", "نا", "ني", "ي", "ه", "ك",
)
_ATTACHABLE_STOPWORD_STEMS: frozenset[str] = frozenset({
    "عند", "لدي", "علي", "الي", "من", "عن", "في", "مع", "بين", "بعد", "قبل",
    "دون", "نحو", "حول", "مثل", "بعض", "كل", "غير", "ان", "لان", "كان",
    "يبي", "تبي", "ابي",
})
_NON_STOPWORD_PROCLITIC_EXCLUDES: frozenset[str] = frozenset({
    "فهم", "وكل", "ولي",
})


def _is_stopword_token(raw_token: str) -> bool:
    """True when `raw_token` is a stopword directly or after stripping a
    leading `و/ف` conjunction or an attached pronoun suffix on an explicit
    closed set of attachable stopword stems (excluding colloquial noise like
    «ويبي», «عندي», «لديهم», «عليهم», «منهم», «وهل», «ومتى» while preserving
    lexical words like «معنى», «كلي», «فهم», «ولي»)."""
    t_lower = raw_token.lower()
    if t_lower in ARABIC_STOPWORDS:
        return True
    norm = normalize_arabic(t_lower)
    if norm in _NORMALIZED_STOPWORDS:
        return True
    raw_clean = strip_diacritics(t_lower)
    raw_ends_ta_marbuta = raw_clean.endswith("ة")
    raw_ends_alif_maqsura = raw_clean.endswith("ى")
    bases = [norm]
    if (
        len(norm) >= 3
        and norm[0] in ("و", "ف")
        and norm not in _NON_STOPWORD_PROCLITIC_EXCLUDES
    ):
        stripped = norm[1:]
        if stripped in _NORMALIZED_STOPWORDS and stripped not in {"هم", "لي", "كل"}:
            return True
        if stripped not in {"هم", "لي", "كل"}:
            bases.append(stripped)
    for base in bases:
        for suf in _STOPWORD_PRONOUN_SUFFIXES:
            if suf == "ه" and raw_ends_ta_marbuta:
                continue
            if suf == "ني" and raw_ends_alif_maqsura:
                continue
            if base.endswith(suf) and len(base) - len(suf) >= 2:
                stem = base[: -len(suf)]
                if suf == "ي" and stem == "كل":
                    continue
                if stem in _ATTACHABLE_STOPWORD_STEMS:
                    return True
    return False


def tokenize_query(query: str) -> list[str]:
    """Extract meaningful tokens from a query.

    Arabic letters only (punctuation/diacritics are not glued to tokens),
    function words excluded (including proclitic `و/ف` and attached-pronoun
    variants).  Latin tokens remain >= 3 characters.
    Trailing generic jurisdiction/time noise is trimmed first.
    """
    query = strip_diacritics(_strip_trailing_query_noise(query))
    tokens = re.findall(r"[\u0621-\u064A]{2,}|[a-zA-Z]{3,}|\d+\.\d+", query)
    seen: set[str] = set()
    unique: list[str] = []
    for t in tokens:
        if _is_stopword_token(t):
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


_CURRENT_IN_FORCE_CUES = frozenset({
    "الان", "حاليا", "نافذ", "نافذه", "ساري", "ساريه",
})


def requests_current_in_force(query: str) -> bool:
    """True when the query explicitly references the current in-force regime
    («الآن»، «حاليًا»، «النافذة»، «السارية») so deferred future laws are
    refused automatically even when `require_in_force` is not passed.

    Tokenizes the raw query text directly (never `tokenize_query`) so trailing
    query-noise stripping cannot discard a sentence-final «حاليًا»."""
    raw_text = strip_diacritics(query or "")
    for tok in re.findall(r"[\u0621-\u064A]{2,}", raw_text):
        norm = normalize_arabic(tok.lower())
        candidates: set[str] = {norm}
        for pref in ("وال", "بال", "فال", "لل", "ال"):
            if norm.startswith(pref) and len(norm) > len(pref) + 1:
                candidates.add(norm[len(pref):])
                break
        for base in list(candidates):
            if len(base) >= 4 and base[0] in ("و", "ف", "ب", "ل"):
                stem = base[1:]
                candidates.add(stem)
                for pref in ("وال", "بال", "فال", "لل", "ال"):
                    if stem.startswith(pref) and len(stem) > len(pref) + 1:
                        candidates.add(stem[len(pref):])
                        break
        if candidates & _CURRENT_IN_FORCE_CUES:
            return True
    return False
