"""
_brief.py — Multi-source legal brief orchestrator (skill + provisions + risks).

Corpus-first & multi-instrument aware:
  - When `source_id` is omitted, automatically searches the operative verbatim
    instruments linked to `domain` in `catalog.json` (plus multi-clause
    question decomposition) so `get_legal_brief` surfaces the same official
    articles that `search_legal_provision` finds.
  - When `source_id` is supplied and returns operative verbatim quotes, also
    enriches the brief with strong operative matches from paired
    implementing regulations / parent statutes (e.g. `commercial-courts` <->
    `commercial-courts-exec-reg`) without ever bypassing primary abstention,
    placeholder, stale-amendment, or future-effective-date gates.
  - Attaches structured `quotes[]`, `sources_consulted[]`, `freshness_summary`,
    and unified `trust_signals` clearly distinguishing statutory text status
    from human legal-review status in one place.

Internal module — public callers should import `build_legal_brief` from
`saudi_legal_mcp.tools.reasoning`.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from typing import Callable, Optional

from saudi_legal_mcp.tools._notices import (
    _enrich_related_instruments,
    _render_context_guidance_markdown,
)
from saudi_legal_mcp.tools._summary_search import (
    _extract_relevant_skill_excerpt,
)
from saudi_legal_mcp.tools.arabic import (
    UNSUPPORTED_PRACTICE_AREAS,
    find_unsupported_practice_area_terms,
    has_supported_domain_anchor,
    normalize_arabic,
    tokenize_query,
)
from saudi_legal_mcp.tools.catalog import (
    allows_verbatim_quotes,
    domain_coverage,
    get_catalog_entry,
    paired_instruments,
    source_authority_type,
    temporal_routing_rules,
)
from saudi_legal_mcp.tools.corpus import (
    corpus_stats,
    has_corpus,
    search_articles,
    source_effective_status,
)
from saudi_legal_mcp.tools.fts import (
    _PROCLITIC_CHARS,
    _SAFE_PREFIXES,
    _is_non_substantive_query_term,
)
from saudi_legal_mcp.tools.arabic import STATUTORY_FRAME_ONLY_WORDS
from saudi_legal_mcp.tools.manifests import get_verification_status
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    PROVENANCE_LINKED_DOCUMENT,
    PROVENANCE_UNLINKED,
    TEXT_ORIGIN_HAND_WRITTEN,
    TEXT_ORIGIN_OFFICIAL,
    build_freshness_summary,
    build_status_banner,
    build_trust_signals,
    review_status_label_ar,
)
from saudi_legal_mcp.tools.schemas import LegalBriefResponse
from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD, find_risks
from saudi_legal_mcp.tools.skills import VALID_DOMAINS, read_skill

_BRIEF_MAX_CHARS = 4000
# Relevance-first brief budget: multi-question scenarios may keep up to four
# verbatim quotes, while single-axis briefs cap at two (paired statute/reg) or
# three (multi-instrument) focused quotes.  Secondary quotes below 60% of the
# top cross-source score are pruned unless their instrument clearly won an
# independent question clause.
_MAX_BRIEF_QUOTES = 4
_BRIEF_SECONDARY_PRUNE_RATIO = 0.60
_BRIEF_PAIR_KEEP_RATIO = 0.60
# A paired statute/regulation top quote is also kept when its raw BM25 is
# competitive with the top quote (dual-signal guard against generic-coverage
# inflation); independent clause winners bypass this check.
_BRIEF_PAIR_BM25_KEEP_RATIO = 0.65
_CLAUSE_SPLIT_WITH_DELIM_RE = re.compile(r"([.؟?!؛\n]+)")
# v0.8.4–v0.8.5 — also split punctuation-free multi-question prompts at
# interrogative conjunctions/markers (وهل/وما الاستفهامية/ومتى/وكيف/وكم، أو
# «، + أداة استفهام») after a direct question or request-for-info clause so
# each independent question clause can surface its governing instrument
# without relying on sentence punctuation.
_CLAUSE_TRIM_CHARS = " \t\r\n،,;؛:.-"
# Normalized forms after `normalize_arabic` (e.g. «متى» → «متي», «أين» → «اين»).
_INTERROGATIVE_CLAUSE_MARKERS = frozenset({
    "هل", "متي", "كيف", "كم", "اين", "لماذا", "اي", "ماذا", "وش",
})
_PAIRED_ENRICH_RELATIONS = frozenset({"implementing_regulation", "parent_statute"})
_COMPACT_DISTINCTION_NOTE_AR = (
    "توضيح: «نص رسمي نافذ» يصف مصدر النص المسحوب من البوابة الرسمية وتاريخه، "
    "بينما «المراجعة القانونية» تعكس مراجعة محامٍ مرخّص بشرياً؛ "
    "وتفاوت تواريخ السحب بين الصكوك لا يعني عدم نفاذ الأقدم."
)

# v0.8.0 — fixed unified clarifying template returned when abstaining for
# out-of-scope / no legal relevance (stored in `clarifying_questions[]`,
# entirely separate from the 4000-char brief body).
_OUT_OF_SCOPE_CLARIFYING_QUESTION = (
    "يرجى توضيح السؤال القانوني وتحديد الوقائع أو النظام السعودي ذي الصلة "
    "(مثل العقود التجارية، نظام العمل، حماية البيانات، العقارات) حتى يمكن "
    "استرجاع المواد النظامية النافذة ذات الصلة."
)

# v0.8.0 — practice areas explicitly outside the supported domain catalog
# (personal status / criminal law).  Shared with FTS via arabic.py; only used
# to stop queries dominated by an unsupported practice area while supported
# domain anchors (شركة/عقد عمل/بيانات/عقار...) keep mixed queries searchable.
_OUT_OF_SCOPE_PRACTICE_AREAS = UNSUPPORTED_PRACTICE_AREAS

# v0.8.0 Step 5 — fixed, bounded procedural clarifying-question registry.
# Exactly three domains: commercial-dispute, labor-law-analysis, data-privacy
# (the repo's runtime domain for PDPL/data-privacy is `compliance-check`,
# mapped below).
# Row structure: (domain, required_article_id, scenario_cue_terms, question_ar)
#
# HARD EVIDENCE RULES enforced by `_select_clarifying_questions`:
#   1. A template is emitted ONLY when `required_article_id` is present in the
#      current response's `quotes[]`.
#   2. No emitted question may mention an article number that is not present
#      in `quotes[]`.  For example, the art-164 template asks about judgment
#      finality and whether compensation/attorney fees were claimed in the
#      original action based ONLY on the quoted Article 164 — it never
#      mentions unquoted articles (e.g. 82/86).
_CLARIFYING_TEMPLATES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    # ── commercial-dispute ────────────────────────────────────────────────
    (
        "commercial-dispute",
        "commercial-courts/art-16",
        (
            "اختصاص", "اختصاصات", "تختص", "مختصة", "شخصية", "عامة",
            "شروط تجارية",
        ),
        "لتحديد اختصاص المحكمة التجارية وفق المادة 16 المقتبسة: يرجى توضيح "
        "صفة أطراف النزاع (تاجر أو منشأة تجارية أم مستهلك أو شخص طبيعي)، "
        "وطبيعة النشاط أو العقد (تجاري أصلي أو تبعي أم مدني/شخصي/عام)، "
        "وقيمة المطالبة الأصلية.",
    ),
    (
        "commercial-dispute",
        "commercial-courts-exec-reg/art-6",
        (
            "نصاب", "احتساب", "قيمة المطالبة", "المطالبة الأصلية",
            "صحيفة الدعوى",
        ),
        "لتحديد قيمة المطالبة الأصلية وفق المادة 6 المقتبسة: يرجى توضيح ما "
        "إذا كانت المطالبة في صحيفة الدعوى تتضمن مصاريف التقاضي أو أتعاب "
        "المحاماة، وما هو المبلغ الأصلي المطالب به دون احتساب تلك المصاريف.",
    ),
    (
        "commercial-dispute",
        "commercial-courts-exec-reg/art-164",
        (
            "حكم", "فاز", "فازت", "فوز", "المحكوم", "نهائي", "نهائية",
            "قطعي", "قطعية", "ابتدائي", "تعويض", "أتعاب", "محاماة",
            "مصاريف", "تقاضي",
        ),
        "بخصوص التعويض أو أتعاب المحاماة استنادًا إلى المادة 164 المقتبسة "
        "فقط: هل أصبح حكم الموضوع نهائيًا؟ وهل سبق أن قُدّم طلب التعويض عن "
        "الأضرار المادية والمعنوية أو أتعاب المحاماة ضمن الدعوى الأصلية؟",
    ),
    (
        "commercial-dispute",
        "commercial-courts/art-19",
        (
            "إخطار", "اخطار", "إنذار", "انذار", "دعوى", "رفع",
        ),
        "بخصوص الإخطار قبل رفع الدعوى وفق المادة 19 المقتبسة: هل أُرسل إخطار "
        "كتابي إلى المدعى عليه قبل إقامة الدعوى بمدة لا تقل عن 15 يومًا؟ وما "
        "تاريخ الإخطار وطريقته؟",
    ),
    (
        "commercial-dispute",
        "commercial-courts-exec-reg/art-70",
        (
            "إخطار", "اخطار", "بيانات", "موضوع", "طلبات", "مستند",
        ),
        "بخصوص بيانات الإخطار وفق المادة 70 المقتبسة: هل تضمّن الإخطار بيانات "
        "الأطراف وموضوع النزاع والطلبات ومستند المطالبة؟",
    ),
    (
        "commercial-dispute",
        "commercial-courts/art-24",
        (
            "تقادم", "سماع", "سنوات", "نشوء", "حق", "فاتورة", "دين",
        ),
        "بخصوص مدة عدم سماع الدعوى وفق المادة 24 المقتبسة: ما تاريخ نشوء الحق "
        "المدعى به؟ وهل صدر إقرار من المدعى عليه بالحق أو يوجد عذر تقبله "
        "المحكمة؟",
    ),
    (
        "commercial-dispute",
        "commercial-courts-exec-reg/art-31",
        (
            "نصاب", "اختصاص", "صحيفة الدعوى",
        ),
        "بخصوص نصاب اختصاص المحكمة التجارية وفق المادة 31 المقتبسة: ما قيمة "
        "المطالبة الأصلية في صحيفة الدعوى؟ وهل النزاع بين تاجرين أو على عقد "
        "تجاري؟",
    ),
    # ── labor-law-analysis ────────────────────────────────────────────────
    (
        "labor-law-analysis",
        "labor-law/art-84",
        (
            "مكافأة", "نهاية", "خدمة", "استقالة", "أجر", "راتب",
        ),
        "بخصوص مكافأة نهاية الخدمة وفق المادة 84 المقتبسة: يرجى توضيح مدة "
        "الخدمة، وآخر أجر أساسي، وسبب انتهاء العلاقة (استقالة أو إنهاء من "
        "صاحب العمل أو انتهاء العقد)، وهل توجد بدلات ثابتة؟",
    ),
    (
        "labor-law-analysis",
        "labor-law/art-84",
        (
            "فصل", "فصلني", "إنذار", "انذار", "تعسفي", "إنهاء", "انهاء",
        ),
        "بخصوص إنهاء علاقة العمل وفق المادة 84 المقتبسة: يرجى توضيح تاريخ "
        "الإنهاء، والسبب المكتوب الذي أُبلغ به العامل، وهل وُجّه إنذار كتابي "
        "قبل الإنهاء، وما هي مدة الخدمة وآخر أجر أساسي؟",
    ),
    (
        "labor-law-analysis",
        "labor-law/art-85",
        (
            "مكافأة", "نهاية", "خدمة", "استقالة", "سنوات",
        ),
        "بخصوص مكافأة نهاية الخدمة عند الاستقالة وفق المادة 85 المقتبسة: ما "
        "مدة الخدمة المتصلة؟ وهل قدّم العامل استقالة خطية وما تاريخها؟ وهل "
        "التزم بمدة الإشعار؟",
    ),
    (
        "labor-law-analysis",
        "labor-law/art-94",
        (
            "راتب", "أجر", "تأخر", "تاخر", "حسم", "خصم", "مستحقات", "شهرين",
        ),
        "بخصوص الأجر المتأخر أو الحسم وفق المادة 94 المقتبسة: كم مدة تأخر "
        "صاحب العمل عن سداد الأجر؟ وهل تم الحسم من الأجر دون موافقة كتابية؟ "
        "وما موعد استحقاق الأجر المتفق عليه؟",
    ),
    # ── data-privacy (mapped from runtime domain compliance-check) ───────
    (
        "data-privacy",
        "pdpl/art-20",
        (
            "اختراق", "تسرب", "تسريب", "وصول", "تلف", "بيانات", "حادثة",
        ),
        "بخصوص حادثة التسرب أو الوصول غير المشروع وفق المادة 20 المقتبسة: "
        "متى علمت جهة التحكم بالحادثة؟ وما نوع البيانات الشخصية المتأثرة "
        "وعدد أصحاب البيانات؟ وهل قد يترتب على الحادثة ضرر عليهم؟",
    ),
    (
        "data-privacy",
        "pdpl-exec-regulations/art-24",
        (
            "اختراق", "تسرب", "تسريب", "حادثة", "إشعار", "اشعار",
        ),
        "بخصوص الإشعار عن حادثة تسرب البيانات وفق المادة 24 المقتبسة: هل مضى "
        "أكثر من 72 ساعة من وقت العلم بالحادثة؟ وما وصف الحادثة والمخاطر "
        "المحتملة وعدد أصحاب البيانات المتأثرين؟",
    ),
    (
        "data-privacy",
        "pdpl/art-29",
        (
            "نقل", "خارج", "المملكة", "إفصاح", "افصاح", "تحويل", "استضافة",
        ),
        "بخصوص نقل البيانات خارج المملكة وفق المادة 29 المقتبسة: ما الجهة "
        "المستقبلة والدولة؟ وما الغرض من النقل أو الإفصاح؟ وما فئة البيانات "
        "المنقولة؟ وهل يوجد تقويم لمستوى الحماية أو ضمانات تعاقدية؟",
    ),
    (
        "data-privacy",
        "pdpl/art-18",
        (
            "إتلاف", "اتلاف", "احتفاظ", "حفظ", "انتهاء", "الغرض", "سجلات",
        ),
        "بخصوص الاحتفاظ بالبيانات وإتلافها وفق المادة 18 المقتبسة: ما الغرض "
        "من جمع البيانات وهل انتهى؟ وهل يوجد مسوغ نظامي أو نزاع قضائي يبرر "
        "استمرار الاحتفاظ؟ وما موعد الإتلاف أو إخفاء الهوية؟",
    ),
    (
        "data-privacy",
        "pdpl-exec-regulations/art-4",
        (
            "سياسة", "خصوصية", "إفصاح", "افصاح", "جمع", "إشعار", "اشعار",
        ),
        "بخصوص الإفصاح عند جمع البيانات وفق المادة 4 المقتبسة: هل تم إبلاغ "
        "صاحب البيانات بالمسوغ النظامي والغرض من المعالجة وجهات الإفصاح "
        "والنقل خارج المملكة ومدة الاحتفاظ قبل أو عند جمع بياناته؟",
    ),
)

# The repo exposes PDPL under the `compliance-check` skill domain; the
# registry keeps the plan's three canonical domains using `data-privacy`.
_CLARIFYING_DOMAIN_ALIASES = {"compliance-check": "data-privacy"}

_ARTICLE_MENTION_RE = re.compile(r"الماد(?:ة|ه)\s*\(?\s*([0-9]+|[٠-٩]+)\s*\)?")
_ARABIC_INDIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_ARABIC_WORD_RE = re.compile(r"[\u0621-\u064A]{2,}")


def _scenario_matches_cues(scenario: str, cues: tuple[str, ...]) -> bool:
    """Return True when at least one normalized cue matches the scenario."""
    norm_scenario = normalize_arabic((scenario or "").lower())
    if not norm_scenario:
        return False
    token_keys = {
        _normalized_token_key(tok)
        for tok in _ARABIC_WORD_RE.findall(norm_scenario)
    }
    token_keys.discard("")
    for cue in cues:
        cue_key = _normalized_token_key(cue)
        if not cue_key:
            continue
        if cue_key in token_keys:
            return True
        if len(cue_key) >= 4 and any(tok.startswith(cue_key) for tok in token_keys):
            return True
    return False


def _question_mentions_only_quoted_articles(
    question: str, quote_ids: set[str], required_article_id: str
) -> bool:
    """Hard-rule guard: every «المادة N» mention must bind to the full quoted
    article id in the same instrument as `required_article_id` (e.g.
    `commercial-courts-exec-reg/art-164`, not a bare number that could match
    another corpus)."""
    required_prefix = (
        required_article_id.rsplit("/art-", 1)[0]
        if "/art-" in required_article_id
        else ""
    )
    for match in _ARTICLE_MENTION_RE.finditer(question):
        num = match.group(1).translate(_ARABIC_INDIC_DIGITS)
        if required_prefix:
            if f"{required_prefix}/art-{num}" not in quote_ids:
                return False
        elif not any(
            qid.endswith(f"/art-{num}") or qid == f"art-{num}"
            for qid in quote_ids
        ):
            return False
    return True


def _select_clarifying_questions(
    domain: str,
    scenario: str,
    quotes: list[dict],
    *,
    is_multi_question: bool = False,
    quote_scores: Optional[dict[str, float]] = None,
) -> list[str]:
    """Select bounded, fact-aware procedural clarifying questions.

    Emits a question only when its `required_article_id` is in `quotes[]`,
    its compound intent cues match, no sub-question asks for a fact already
    stated (amount / commercial parties), and every «المادة N» binds to a
    quoted article in the same instrument.  Priority is bound to the top quote
    (single-axis briefs only consider quotes >= 0.75 of the top score); caps
    at 1 question for single-axis and 2 for multi-question scenarios.
    Independent JSON field — never consumes brief chars.
    """
    if not quotes:
        return []
    canonical_domain = _CLARIFYING_DOMAIN_ALIASES.get(domain, domain)
    quote_ids = {str(q.get("id") or "") for q in quotes if q.get("id")}
    norm_scenario = normalize_arabic((scenario or "").lower())
    token_keys = {
        _normalized_token_key(tok)
        for tok in _ARABIC_WORD_RE.findall(norm_scenario)
    }
    token_keys.discard("")
    has_amount = _scenario_has_explicit_amount(norm_scenario)
    has_parties = _scenario_mentions_commercial_parties(scenario)

    ordered_quotes = list(quotes)
    if quote_scores:
        ordered_quotes.sort(
            key=lambda q: -float(quote_scores.get(str(q.get("id") or ""), 0.0))
        )
    if quote_scores:
        top_score = max(
            (float(quote_scores.get(str(q.get("id") or ""), 0.0)) for q in quotes),
            default=0.0,
        )
        if is_multi_question:
            eligible_ids = set(quote_ids)
        elif top_score > 0:
            eligible_ids = {
                qid for qid in quote_ids
                if float(quote_scores.get(qid, 0.0)) >= top_score * 0.75
            }
        else:
            eligible_ids = {str(ordered_quotes[0].get("id") or "")}
    else:
        eligible_ids = set(quote_ids)

    max_questions = 2 if is_multi_question else 1
    selected: list[str] = []
    emitted_articles: set[str] = set()
    for qobj in ordered_quotes:
        if len(selected) >= max_questions:
            break
        qid = str(qobj.get("id") or "")
        if not qid or qid not in quote_ids or qid not in eligible_ids:
            continue
        if qid in emitted_articles:
            continue
        for tpl_domain, required_article_id, cues, question in _CLARIFYING_TEMPLATES:
            if tpl_domain != canonical_domain or required_article_id != qid:
                continue
            if not _clarifying_cues_match(
                required_article_id, scenario, norm_scenario, token_keys, cues
            ):
                continue
            adapted = _adapt_clarifying_question(
                required_article_id,
                question,
                has_amount=has_amount,
                has_parties=has_parties,
            )
            if not adapted:
                continue
            if not _question_mentions_only_quoted_articles(
                adapted, quote_ids, required_article_id
            ):
                continue
            if adapted not in selected:
                selected.append(adapted)
                emitted_articles.add(qid)
                break
    return selected


def _normalized_token_key(term: str) -> str:
    """Normalize an Arabic query term and strip safe/proclitic prefixes."""
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return ""
    for pref in _SAFE_PREFIXES:
        if norm.startswith(pref) and len(norm) > len(pref) + 1:
            norm = norm[len(pref):]
            break
    if len(norm) >= 4 and norm[0] in _PROCLITIC_CHARS:
        stem = norm[1:]
        for pref in _SAFE_PREFIXES:
            if stem.startswith(pref) and len(stem) > len(pref) + 1:
                stem = stem[len(pref):]
                break
        norm = stem
    return norm


# Explicit monetary amount detection for fact-presence suppression:
# supports thousands separators (5,600 / ٥٬٦٠٠), Arabic-Indic digits,
# currency variants (ريال / ر.س / SAR), numeric amounts with a scale word
# (5600 ريال / 5 آلاف ريال), explicit single-scale amounts (ألف ريال /
# ألفين ريال / مليون ريال), and counted word amounts (خمسة آلاف ريال /
# ثلاثة ملايين ريال).  Vague plural phrases with no numeral before the scale
# («بآلاف الريالات»، «بملايين الريالات») are deliberately not explicit amounts.
_AMOUNT_NUMBER_RE = r"[0-9٠-٩]+(?:[,\u066B\u066C][0-9٠-٩]{3})*(?:\.[0-9٠-٩]+)?"
_CURRENCY_TOKEN = r"(?:[وفبلك]?(?:ال)?(?:ريالات|ريالا|ريال)|ر\s*\.?\s*س|sar)"
_PLURAL_SCALE_TOKEN = r"(?:[وفبلك]?(?:ال)?(?:الاف|ملايين|مليارات))"
_SINGLE_SCALE_TOKEN = (
    r"(?:[وفبلك]?(?:ال)?"
    r"(?:الفين|الفان|الف|مليونين|مليونان|مليون|مليارين|ملياران|مليار))"
)
_NUMERAL_WORD_TOKEN = (
    r"[وفبلك]?(?:"
    r"واحد(?:ه)?|احد(?:ي)?|اثن(?:ان|ين|تان|تين)|"
    r"عشرون|عشرين|ثلاثون|ثلاثين|اربعون|اربعين|خمسون|خمسين|"
    r"ستون|ستين|سبعون|سبعين|ثمانون|ثمانين|تسعون|تسعين|"
    r"ثلاثمائه|اربعمائه|خمسمائه|ستمائه|سبعمائه|ثمانمائه|تسعمائه|"
    r"مائه|مئه|مايه|مئتان|مئتين|مائتان|مائتين|مئتي|مائتي|"
    r"ثلاثه|اربعه|خمسه|سته|سبعه|ثمانيه|تسعه|عشره|"
    r"ثلاث|اربع|خمس|ست|سبع|ثمان|تسع|عشر|"
    r"الفين|الفان|الف|مليونين|مليونان|مليون|مليارين|ملياران|مليار"
    r")"
)
_AMOUNT_RE = re.compile(
    rf"(?<![\u0621-\u064A0-9٠-٩])(?:"
    rf"{_AMOUNT_NUMBER_RE}\s*(?:{_CURRENCY_TOKEN}|{_PLURAL_SCALE_TOKEN}|{_SINGLE_SCALE_TOKEN})"
    rf"|{_SINGLE_SCALE_TOKEN}\s*{_CURRENCY_TOKEN}"
    rf"|{_NUMERAL_WORD_TOKEN}(?:\s+{_NUMERAL_WORD_TOKEN}){{0,2}}"
    rf"\s*{_PLURAL_SCALE_TOKEN}\s*{_CURRENCY_TOKEN}"
    rf"|{_NUMERAL_WORD_TOKEN}(?:\s+{_NUMERAL_WORD_TOKEN}){{0,2}}\s*{_CURRENCY_TOKEN}"
    rf"|{_CURRENCY_TOKEN}\s*{_AMOUNT_NUMBER_RE}"
    rf")(?![\u0621-\u064A0-9٠-٩])"
)


def _scenario_has_explicit_amount(norm_scenario: str) -> bool:
    """True when the scenario states an explicit monetary amount (e.g. «5600 ريال»,
    «5,600 ريال», «٥٦٠٠ ر.س», «5600 SAR», «خمسة آلاف ريال», «ألف ريال»)."""
    norm = normalize_arabic((norm_scenario or "").lower())
    return bool(_AMOUNT_RE.search(norm))


_CONSUMER_MARKERS = frozenset({
    "مستهلك", "مستهلكه", "مستهلكون", "مستهلكين",
    "زبون", "زبونه", "زبائن", "فرد", "افراد",
})


def _classify_commercial_party(key: str) -> tuple[str, bool]:
    """Classify a normalized token as a commercial-party noun.

    Returns `(kind, is_dual_or_plural_pair)`.  Dual forms (شركتين/مؤسستين/
    تاجرين) explicitly denote two commercial parties."""
    if key == "شركه" or key.startswith("شركت") or key in {"شركات", "شركاتين"}:
        return "company", key.endswith(("ين", "ان")) or key == "شركاتين"
    if key == "مؤسسه" or key.startswith("مؤسست") or key in {"مؤسسات", "مؤسساتين"}:
        return "institution", key.endswith(("ين", "ان")) or key == "مؤسساتين"
    if key == "تاجر" or key.startswith("تاجر") or key == "تجار":
        return "merchant", key != "تاجر" and (key.endswith(("ين", "ان")) or key == "تجارتين")
    if key in {"منشاه", "منشات", "منشاتين", "منشاتان"}:
        return "business", key in {"منشاتين", "منشاتان"}
    return "", False


def _scenario_mentions_commercial_parties(scenario: str) -> bool:
    """True when the scenario explicitly names commercial parties on both
    sides (e.g. «مؤسسة وشركة», «شركتين», «شركة ضد شركة», «تاجرين»).
    Consumer-side markers («أنا مستهلك اشتريت من شركة ومؤسسة») suppress this
    so the party-status clarification is not hidden."""
    norm = normalize_arabic((scenario or "").lower())
    tokens = _ARABIC_WORD_RE.findall(norm)
    keys = [_normalized_token_key(tok) for tok in tokens]
    key_set = {k for k in keys if k}
    if key_set & _CONSUMER_MARKERS:
        return False
    if "شخص" in key_set and bool(key_set & {"طبيعي", "طبيعيه"}):
        return False
    counts: dict[str, int] = {}
    for key in keys:
        if not key:
            continue
        kind, dual = _classify_commercial_party(key)
        if not kind:
            continue
        if dual:
            return True
        counts[kind] = counts.get(kind, 0) + 1
    if len(counts) >= 2:
        return True
    return sum(counts.values()) >= 2


def _clarifying_cues_match(
    required_article_id: str,
    scenario: str,
    norm_scenario: str,
    token_keys: set[str],
    cues: tuple[str, ...],
) -> bool:
    """Compound intent-cue matching for clarifying templates."""
    if required_article_id == "commercial-courts/art-16":
        if token_keys & {"اختصاص", "اختصاصات", "تختص", "مختصه"}:
            return True
        if {"شخصيه", "عامه"} <= token_keys:
            return True
        if (
            "شروط" in token_keys
            and "تجاريه" in token_keys
            and bool(token_keys & {"قضايا", "قضيه", "دعاوي", "دعوي"})
        ):
            return True
        return False
    if required_article_id == "commercial-courts-exec-reg/art-6":
        if token_keys & {"نصاب", "احتساب"}:
            return True
        if "صحيفه" in token_keys and bool(token_keys & {"دعوي", "دعاوي", "قضيه"}):
            return True
        if "مطالبه" in token_keys and bool(token_keys & {"قيمه", "اصليه"}):
            return True
        return False
    return _scenario_matches_cues(scenario, cues)


def _adapt_clarifying_question(
    required_article_id: str,
    question: str,
    *,
    has_amount: bool,
    has_parties: bool,
) -> Optional[str]:
    """Trim known-fact sub-questions; return None when nothing remains."""
    if required_article_id == "commercial-courts-exec-reg/art-6" and has_amount:
        return None
    adapted = question
    if required_article_id == "commercial-courts/art-16":
        if has_parties:
            adapted = adapted.replace(
                "يرجى توضيح صفة أطراف النزاع (تاجر أو منشأة تجارية أم مستهلك أو شخص طبيعي)، ",
                "يرجى توضيح ",
            ).replace("يرجى توضيح وطبيعة", "يرجى توضيح طبيعة")
        if has_amount:
            adapted = adapted.replace("، وقيمة المطالبة الأصلية.", ".")
            adapted = adapted.replace(" وقيمة المطالبة الأصلية.", ".")
    elif required_article_id == "commercial-courts-exec-reg/art-31":
        if has_parties and has_amount:
            return None
        if has_amount:
            adapted = adapted.replace(
                "ما قيمة المطالبة الأصلية في صحيفة الدعوى؟ ", ""
            ).replace("المقتبسة: وهل", "المقتبسة: هل")
        if has_parties:
            adapted = adapted.replace(
                " وهل النزاع بين تاجرين أو على عقد تجاري؟", ""
            )
    return adapted.strip() or None


_QUESTION_CLAUSE_TOKENS = frozenset({
    "هل", "وش", "ماذا", "كيف", "كم", "متي", "اين", "لماذا", "اي",
})
_QUESTION_PROCLITICS = ("و", "ف")
_MA_DETERMINERS = frozenset({
    "هو", "هي", "هما", "هم", "هن", "هذا", "هذه", "هذان", "هاتان",
    "ذلك", "تلك", "الذي", "التي", "الذين", "اللاتي", "اي", "متي",
    "كيف", "لماذا", "اين",
})
_MA_QUESTION_NOUN_CUES = frozenset({
    "حكم", "نصاب", "قيمه", "شروط", "مده", "عقوبه", "اجراء", "اجراءات",
    "حق", "حقوق", "تعويض", "راتب", "اجر", "مكافاه", "سن", "حد", "جزاء",
    "التزام", "التزامات", "تعريف", "موعد", "طريقه", "اثر", "فرق",
    "اختصاص", "اختصاصات", "قضيه", "دعوي", "مطالبه", "مبلغ",
})
_NEGATIVE_MA_FOLLOWERS = frozenset({
    "زال", "زالت", "يزال", "تزال", "اعرف", "اعلم", "نعرف", "نعلم",
    "دفع", "دفعت", "دفعنا", "دفعوا", "سدد", "سددت", "حصل", "حصلت",
    "حصلنا", "تم", "تتم", "يتم", "يوجد", "توجد", "في", "من",
    "عندي", "عندنا", "عندك", "عنده", "عندها", "لدي", "لدينا",
    "يمكن", "يستطيع", "نستطيع", "استطيع", "اقدر", "نقدر", "بقي",
    "بقيت", "كفى", "زاد", "نقص", "يشمل", "شمل", "يذكر", "ذكر",
    "يثبت", "ثبت", "ينطبق", "تنطبق", "يعد", "تعد", "يعتبر", "تعتبر",
})


def _strip_question_proclitic(token: str) -> str:
    if len(token) >= 3 and token[0] in _QUESTION_PROCLITICS:
        return token[1:]
    return token


def _is_interrogative_ma(tokens: list[str], next_idx: int) -> bool:
    """Disambiguate interrogative «ما» from negative «ما» (ما دفع / ما أعرف)
    and relative «ما» using the following token."""
    if next_idx >= len(tokens):
        return False
    nxt = tokens[next_idx]
    if nxt in _NEGATIVE_MA_FOLLOWERS:
        return False
    if nxt in _MA_DETERMINERS:
        return True
    if len(nxt) > 2 and nxt.startswith("ال"):
        return True
    if nxt in _MA_QUESTION_NOUN_CUES:
        return True
    return False


def _count_question_markers(text: str) -> int:
    """Count interrogative markers in `text`, including attached و/ف forms
    («وهل», «ومتى») and contextual interrogative «ما»."""
    normalized = normalize_arabic((text or "").lower())
    tokens = _ARABIC_WORD_RE.findall(normalized)
    count = 0
    for idx, tok in enumerate(tokens):
        base = _strip_question_proclitic(tok)
        if base == "ما":
            if _is_interrogative_ma(tokens, idx + 1):
                count += 1
            continue
        if base in _QUESTION_CLAUSE_TOKENS:
            count += 1
    return count


def _is_question_like_clause(clause: str) -> bool:
    """True for interrogative clauses and information-request clauses
    («أريد معرفة...»)، while excluding declarative sentences that merely embed
    an indirect question («لا أعرف هل...»)."""
    if _count_question_markers(clause) > 0:
        return True
    return (
        _has_question_request_clause(clause)
        and not _has_indirect_question_leader(clause)
    )


def _is_multi_question_scenario(clauses: list[str], scenario: str = "") -> bool:
    """True when the scenario carries >= 2 independent question markers.

    Scans the full scenario text so two questions in one sentence without
    punctuation («متى ... وهل ...؟») are counted, while negative «ما»
    («ما دفع المبلغ», «ما أعرف», «ما زال») is not treated as interrogative."""
    text = scenario if scenario else " ".join(clauses or [])
    if _count_question_markers(text) >= 2:
        return True
    if len(clauses) >= 2:
        question_like = sum(
            1 for clause in clauses if _is_question_like_clause(clause)
        )
        if question_like >= 2:
            return True
    return False


def _find_clause_winners(
    clauses: list[str],
    sids: list[str],
    *,
    top_score: float,
    as_of: Optional[str] = None,
) -> tuple[set[str], set[str]]:
    """Return `(clause_winning_sids, clause_winner_ids)` for independent
    question clauses and declarative legal-intent clauses; winners must clear
    the relevance floor and >= 25% of the brief's top score.

    v0.8.6: declarative clauses carrying distinct legal-issue intent (e.g.
    «شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة») are eligible, while
    mere factual narration («نزاع تجاري ... حكم ابتدائي») is excluded.  For
    multi-axis clauses (not embedded indirect questions), every paired source
    whose focused candidate clears the floor and >= 50% of the clause winner
    counts as a clause winner, neutralizing contextual-expansion BM25 bias."""
    if not clauses or not sids or top_score <= 0:
        return set(), set()
    question_clauses = [c for c in clauses if _is_question_like_clause(c)]
    declarative_clauses = [
        c for c in clauses if _is_declarative_intent_clause(c)
    ]
    eligible_clauses = question_clauses + [
        c for c in declarative_clauses if c not in question_clauses
    ]
    if not eligible_clauses:
        return set(), set()
    min_score = top_score * 0.25
    winning_sids: set[str] = set()
    winner_ids: set[str] = set()
    for clause in eligible_clauses:
        req_subs = _required_substantive_hits_for_query(clause)
        if req_subs >= 999:
            continue
        n_sub_q, n_frame_q = _query_term_profile(clause)
        multi_axis = _clause_is_multi_axis(clause)
        src_scores: list[tuple[float, str]] = []
        art_scores: list[tuple[float, str]] = []
        for sid in sids:
            arts = search_articles(clause, sid, limit=3, as_of=as_of)
            strong = [
                a for a in arts
                if _passes_cross_source_floor(
                    a,
                    min_substantive=req_subs,
                    n_substantive_query=n_sub_q,
                    n_frame_query=n_frame_q,
                )
            ]
            if not strong:
                continue
            best_art = max(strong, key=_cross_source_score)
            best_score = _cross_source_score(best_art)
            best_aid = str(best_art.get("id") or f"{sid}/art-{best_art.get('article')}")
            src_scores.append((best_score, sid))
            art_scores.append((best_score, best_aid))
        if multi_axis:
            if src_scores:
                src_scores.sort(key=lambda x: (-x[0], x[1]))
                clause_best_src = src_scores[0][0]
                if clause_best_src >= min_score:
                    for sc, sid in src_scores:
                        if (
                            sc >= min_score
                            and sc >= clause_best_src * _BRIEF_MULTI_AXIS_KEEP_RATIO
                        ):
                            winning_sids.add(sid)
            if art_scores:
                art_scores.sort(key=lambda x: (-x[0], x[1]))
                clause_best_art = art_scores[0][0]
                if clause_best_art >= min_score:
                    for sc, aid in art_scores:
                        if (
                            sc >= min_score
                            and sc >= clause_best_art * _BRIEF_MULTI_AXIS_KEEP_RATIO
                        ):
                            winner_ids.add(aid)
            continue
        if src_scores:
            src_scores.sort(key=lambda x: (-x[0], x[1]))
            best_src_score, best_sid = src_scores[0]
            second_src = src_scores[1][0] if len(src_scores) > 1 else 0.0
            if best_src_score >= min_score and best_src_score > second_src:
                winning_sids.add(best_sid)
        if art_scores:
            art_scores.sort(key=lambda x: (-x[0], x[1]))
            if art_scores[0][0] >= min_score:
                winner_ids.add(art_scores[0][1])
    return winning_sids, winner_ids


def _select_focused_brief_quotes(
    scored_quotes: list[tuple[float, int, dict]],
    *,
    primary_pair_sids: set[str],
    is_multi_question: bool,
    clause_winning_sids: set[str],
    clause_winner_ids: set[str],
    quote_bm25: Optional[dict[str, float]] = None,
    required_source_id: Optional[str] = None,
) -> list[tuple[float, int, dict]]:
    """Select focused verbatim quotes for a brief.

    - Global top quote is always kept.
    - Paired statute/exec-reg scope: each paired source's top quote is kept
      only when >= 60% of the top score OR its source won an independent
      clause; single-axis paired briefs cap at 2 quotes.
    - Non-paired multi-instrument briefs keep one top quote per distinct
      source (max 3 single-axis) so cross-code governing rules survive.
    - Genuine multi-question scenarios may add a distinct clause winner above
      the raised 60% secondary threshold (hard cap 4).
    """
    if not scored_quotes:
        return []
    scored_quotes = sorted(scored_quotes, key=lambda x: (-x[0], x[1]))
    top_score = scored_quotes[0][0]
    top_sid = str(scored_quotes[0][2].get("source_id") or "")
    paired_scope = len(primary_pair_sids) >= 2
    pair_keep_floor = top_score * _BRIEF_PAIR_KEEP_RATIO
    secondary_floor = top_score * _BRIEF_SECONDARY_PRUNE_RATIO

    top_per_source: dict[str, tuple[float, int, dict]] = {}
    for item in scored_quotes:
        sid = str(item[2].get("source_id") or "")
        if sid and sid not in top_per_source:
            top_per_source[sid] = item

    picked: list[tuple[float, int, dict]] = []
    picked_ids: set[str] = set()
    picked_sources: set[str] = set()

    def _add(item: tuple[float, int, dict]) -> None:
        qobj = item[2]
        qid = str(qobj.get("id") or "")
        if qid and qid in picked_ids:
            return
        picked.append(item)
        if qid:
            picked_ids.add(qid)
        picked_sources.add(str(qobj.get("source_id") or ""))

    _add(scored_quotes[0])
    if paired_scope:
        for sid in sorted(
            primary_pair_sids,
            key=lambda s: (0 if s == required_source_id else 1, s),
        ):
            if sid == top_sid:
                continue
            pair_item: Optional[tuple[float, int, dict]] = top_per_source.get(sid)
            if pair_item is None:
                continue
            pair_ok = pair_item[0] >= pair_keep_floor
            if pair_ok and quote_bm25:
                top_id = str(scored_quotes[0][2].get("id") or "")
                pair_id = str(pair_item[2].get("id") or "")
                top_bm25 = float(quote_bm25.get(top_id, 0.0))
                pair_bm25 = float(quote_bm25.get(pair_id, 0.0))
                if (
                    top_bm25 > 0.0
                    and pair_bm25 > 0.0
                    and pair_bm25 < top_bm25 * _BRIEF_PAIR_BM25_KEEP_RATIO
                ):
                    pair_ok = False
            if pair_ok or sid in clause_winning_sids or sid == required_source_id:
                _add(pair_item)
    else:
        max_by_source = _MAX_BRIEF_QUOTES if is_multi_question else 3
        for item in scored_quotes:
            if len(picked) >= max_by_source:
                break
            sid = str(item[2].get("source_id") or "")
            if sid and sid not in picked_sources:
                _add(item)
    if is_multi_question:
        for item in scored_quotes:
            if len(picked) >= _MAX_BRIEF_QUOTES:
                break
            qid = str(item[2].get("id") or "")
            if qid in picked_ids:
                continue
            if item[0] < secondary_floor:
                continue
            if qid not in clause_winner_ids:
                continue
            _add(item)
    if not is_multi_question and paired_scope:
        picked = picked[:2]
    return picked


def _is_out_of_scope_practice_query(scenario: str) -> bool:
    """True when the query contains an unsupported practice-area term
    (personal status or criminal law) with no explicit supported-domain anchor.

    v0.8.6 fail-closed polarity: ordinary Arabic words (يحق/يجوز/الزوج/أحوال/
    النهاية/النظام/...) never disable the guard; only explicit supported
    anchors (شركة/تاجر/عقد عمل/عامل/بيانات شخصية/عقار/إفلاس/تحكيم/متجر...)
    keep a mixed query searchable."""
    terms = tokenize_query(scenario)
    if not terms:
        return False
    if not find_unsupported_practice_area_terms(terms):
        return False
    return not has_supported_domain_anchor(terms)


def _required_substantive_hits_for_query(query: str) -> int:
    """Minimum substantive term hits required for a multi-source candidate.

    Requires at least 2 genuine substantive hits when the query has >= 2
    substantive terms; for a single-substantive-term query, 1 hit suffices.
    Pure frame/filler queries return an impossible threshold (reject all).
    """
    terms = tokenize_query(query)
    if not terms:
        return 999
    n_sub = sum(1 for t in terms if not _is_non_substantive_query_term(t))
    if n_sub <= 0:
        return 999
    return min(2, n_sub)


def _query_term_profile(query: str) -> tuple[int, int]:
    """Return `(n_substantive_terms, n_statutory_frame_terms)` for a query."""
    n_sub = 0
    n_frame = 0
    for t in tokenize_query(query):
        if _is_non_substantive_query_term(t):
            if _normalized_token_key(t) in STATUTORY_FRAME_ONLY_WORDS:
                n_frame += 1
            continue
        n_sub += 1
    return n_sub, n_frame


_INDIRECT_QUESTION_LEADERS = frozenset({
    "اعرف", "اعلم", "ادري", "نعرف", "نعلم", "تعرف", "تعلم",
    "يعرف", "يعلم", "يدري",
})
# Request-style clauses that ask for information without an interrogative
# marker («أريد معرفة...»، «أرجو توضيح...») can still be followed by a second
# interrogative clause («...، وهل...»).  v0.8.6: unvocalized past/present
# declarative verbs «حدد/وضح» are deliberately excluded because they also
# match declarative narration («حدد العقد شروط الدفع»، «وضح الطرفان الاتفاق»).
_QUESTION_REQUEST_LEADERS = frozenset({
    "اريد", "اود", "اطلب", "ارجو", "يرجي", "احتاج", "استفسار",
    "معرفه", "توضيح", "اشرح", "اذكر",
})

# v0.8.6 — declarative (non-interrogative) multi-intent clause support.
# Agents frequently paraphrase a scenario as a declarative sentence without
# question words (e.g. «قضية شحنة بين مؤسسة وشركة بمبلغ 5600 ريال؛ شروط
# اعتبارها تجارية والمطالبة بأتعاب المحاماة»).  Only clauses carrying an
# explicit legal-issue intent axis qualify — mere factual narration
# («نزاع تجاري بين مؤسسة وشركة ... حكم ابتدائي») never does.
_DECLARATIVE_SPLIT_STARTERS = frozenset({
    "شروط", "ضوابط", "اختصاص", "اختصاصات", "اعتبار", "اعتبارها",
    "معرفه", "مطالبه", "مطالبات", "اتعاب", "مصاريف", "تعويض",
    "تقاضي", "طلب", "طلبات",
})
_DECLARATIVE_INTENT_AXES: tuple[frozenset[str], ...] = (
    frozenset({
        "اعتبار", "اعتبارها", "اختصاص", "اختصاصات", "تختص",
        "مختصه", "نوعيه", "تعريف", "مفهوم", "اركان", "موانع",
    }),
    frozenset({
        "اتعاب", "مصاريف", "تقاضي", "تعويض", "محاماه", "محامي",
        "مطالبه", "مطالبات", "طلب", "طلبات",
    }),
    frozenset({
        "مكافاه", "اجر", "راتب", "رواتب", "انهاء", "فصل",
        "استقاله", "انذار", "اخطار", "احتساب", "استحقاق",
        "تضمين",
    }),
    frozenset({
        "بيانات", "تسرب", "تسريب", "اختراق", "افصاح", "اتلاف",
        "حفظ",
    }),
    frozenset({
        "تقادم", "سماع", "نصاب", "فسخ", "بطلان", "جزاء",
        "جزاءات", "عقوبه", "غرامه",
    }),
)
# Bare «شروط»/«ضوابط» is a generic question noun («شروط المطالبة بأتعاب
# المحاماة»، «شروط استحقاق مكافأة نهاية الخدمة») and must not by itself hit
# the classification axis; it counts toward axis 0 only when paired with
# commercial/case framing («شروط تجارية»، «شروط اعتبارها تجارية»، «شروط
# القضية التجارية»).
_DECLARATIVE_SCOPE_PREFIX_CUES = frozenset({"شروط", "ضوابط"})
_DECLARATIVE_SCOPE_QUALIFIERS = frozenset({"تجاريه", "تجاري", "قضيه", "دعوي"})
# Multi-axis declarative clauses allow every paired source whose focused
# candidate clears the floor and >= 50% of the clause winner to count as a
# clause winner (compensating for contextual-expansion BM25 asymmetry).
_BRIEF_MULTI_AXIS_KEEP_RATIO = 0.50


def _clause_token_keys(clause: str) -> set[str]:
    normalized = normalize_arabic((clause or "").lower())
    keys = {
        _normalized_token_key(tok)
        for tok in _ARABIC_WORD_RE.findall(normalized)
    }
    keys.discard("")
    return keys


def _declarative_clause_axes(clause: str) -> list[int]:
    keys = _clause_token_keys(clause)
    if not keys:
        return []
    axes = [
        idx
        for idx, cues in enumerate(_DECLARATIVE_INTENT_AXES)
        if keys & cues
    ]
    if (
        0 not in axes
        and keys & _DECLARATIVE_SCOPE_PREFIX_CUES
        and keys & _DECLARATIVE_SCOPE_QUALIFIERS
    ):
        axes.insert(0, 0)
    return axes


def _is_declarative_intent_clause(clause: str) -> bool:
    if not clause or not clause.strip():
        return False
    if _is_question_like_clause(clause):
        return False
    if _has_indirect_question_leader(clause):
        return False
    return bool(_declarative_clause_axes(clause))


def _clause_is_multi_axis(clause: str) -> bool:
    if not clause or _has_indirect_question_leader(clause):
        return False
    return len(_declarative_clause_axes(clause)) >= 2


def _scenario_has_multi_axis_clauses(scenario: str, clauses: list[str]) -> bool:
    candidates = list(clauses)
    if not candidates and _is_declarative_intent_clause(scenario):
        candidates = [scenario]
    return any(_clause_is_multi_axis(c) for c in candidates)


def _has_direct_question_marker(text: str) -> bool:
    """True when `text` contains a direct interrogative marker (not an
    indirect embedded question after «لا أعرف/أعلم» e.g. «لا أعرف هل الحكم
    قطعي نهائي»)."""
    normalized = normalize_arabic((text or "").lower())
    tokens = _ARABIC_WORD_RE.findall(normalized)
    for idx, tok in enumerate(tokens):
        base = _strip_question_proclitic(tok)
        if base == "ما":
            if _is_interrogative_ma(tokens, idx + 1):
                return True
            continue
        if base in _QUESTION_CLAUSE_TOKENS:
            if (
                base == "هل"
                and idx > 0
                and tokens[idx - 1] in _INDIRECT_QUESTION_LEADERS
            ):
                continue
            return True
    return False


def _has_indirect_question_leader(text: str) -> bool:
    """True when `text` embeds an indirect question («لا أعرف هل...»، «لا أعلم
    إذا...») that must stay attached to its surrounding clause."""
    normalized = normalize_arabic((text or "").lower())
    tokens = _ARABIC_WORD_RE.findall(normalized)
    return any(
        tok in _INDIRECT_QUESTION_LEADERS
        or _strip_question_proclitic(tok) in _INDIRECT_QUESTION_LEADERS
        for tok in tokens
    )


def _has_question_request_clause(text: str) -> bool:
    """True for information-seeking request clauses without an interrogative
    marker (e.g. «أريد معرفة شروط القضايا التجارية»)."""
    normalized = normalize_arabic((text or "").lower())
    tokens = _ARABIC_WORD_RE.findall(normalized)
    return any(
        tok in _QUESTION_REQUEST_LEADERS
        or _strip_question_proclitic(tok) in _QUESTION_REQUEST_LEADERS
        for tok in tokens
    )


def _can_split_after_prefix(prefix: str) -> bool:
    """Whether an interrogative marker after `prefix` begins an independent
    question clause.  Allowed after a direct question or a request-for-info
    clause; blocked after an indirect embedded question («لا أعرف هل...»)."""
    if _has_direct_question_marker(prefix):
        return True
    if _has_indirect_question_leader(prefix):
        return False
    return _has_question_request_clause(prefix)


def _interrogative_split_breaks(segment: str) -> list[tuple[int, int]]:
    """Return `(end_of_previous, start_of_next)` boundaries where a new
    question clause starts: attached interrogative conjunctions («وهل»،
    «وما» الاستفهامية، «ومتى»، «وكيف»، «وكم») or an interrogative marker
    following a comma/colon separator («، هل»، «، ما») after a direct
    question or request-for-info clause.  Embedded indirect questions
    («لا أعرف هل...») are deliberately not split."""
    tokens = list(_ARABIC_WORD_RE.finditer(segment))
    if not tokens:
        return []
    norm_tokens = [normalize_arabic(tok.group(0).lower()) for tok in tokens]
    breaks: list[tuple[int, int]] = []
    for idx, match in enumerate(tokens):
        token = norm_tokens[idx]
        gap_start = tokens[idx - 1].end() if idx > 0 else 0
        gap = segment[gap_start:match.start()]
        has_separator = any(sep in gap for sep in ("،", ",", ":"))
        can_split_from_prior = _can_split_after_prefix(segment[: match.start()])
        end_prev: Optional[int] = None
        start_next: Optional[int] = None
        if (
            len(token) >= 3
            and token[0] in ("و", "ف")
            and token[1:] in _INTERROGATIVE_CLAUSE_MARKERS
            and can_split_from_prior
        ):
            # Attached conjunction begins a new question clause only when the
            # preceding clause is itself a direct question or request-for-info
            # clause; drop the conjunction character so the clause starts cleanly.
            end_prev = match.start()
            start_next = match.start() + 1
        elif (
            token in _INTERROGATIVE_CLAUSE_MARKERS
            and has_separator
            and can_split_from_prior
        ):
            end_prev = match.start()
            start_next = match.start()
        elif (
            len(token) >= 3
            and token[0] in ("و", "ف")
            and token[1:] == "ما"
            and _is_interrogative_ma(norm_tokens, idx + 1)
            and can_split_from_prior
        ):
            end_prev = match.start()
            start_next = match.start() + 1
        elif (
            token == "ما"
            and has_separator
            and _is_interrogative_ma(norm_tokens, idx + 1)
            and can_split_from_prior
        ):
            end_prev = match.start()
            start_next = match.start()
        if end_prev is None or start_next is None or end_prev <= 0:
            continue
        if breaks and start_next <= breaks[-1][1]:
            continue
        breaks.append((end_prev, start_next))
    return breaks


def _declarative_split_breaks(segment: str) -> list[tuple[int, int]]:
    """Split a factual preamble from a following declarative legal-intent
    clause at a comma/colon/dash separator or attached conjunction (و/ف)
    immediately before an explicit intent starter.  Clauses already carrying
    an intent axis are never split further (so «شروط اعتبارها تجارية
    والمطالبة بأتعاب المحاماة» stays intact as one multi-axis clause)."""
    tokens = list(_ARABIC_WORD_RE.finditer(segment))
    if len(tokens) < 4:
        return []
    breaks: list[tuple[int, int]] = []
    for idx, match in enumerate(tokens):
        if idx == 0:
            continue
        raw_tok = match.group(0)
        token = normalize_arabic(raw_tok.lower())
        key = _normalized_token_key(raw_tok)
        if key not in _DECLARATIVE_SPLIT_STARTERS:
            continue
        gap_start = tokens[idx - 1].end()
        gap = segment[gap_start:match.start()]
        has_separator = any(sep in gap for sep in ("،", ",", ":", "—", "–"))
        attached_conj = len(token) >= 3 and token[0] in ("و", "ف")
        if not (attached_conj or has_separator):
            continue
        prefix = segment[:match.start()]
        if _has_indirect_question_leader(prefix):
            continue
        if _declarative_clause_axes(prefix):
            continue
        if len(_ARABIC_WORD_RE.findall(prefix)) < 3:
            continue
        end_prev = match.start()
        start_next = match.start() + 1 if attached_conj else match.start()
        if end_prev <= 0:
            continue
        if breaks and start_next <= breaks[-1][1]:
            continue
        breaks.append((end_prev, start_next))
    return breaks


def _split_segment_at_interrogatives(segment: str) -> list[str]:
    """Split one punctuation-delimited segment into independent question or
    declarative-intent clauses; trims punctuation separators."""
    breaks = _interrogative_split_breaks(segment)
    decl_breaks = _declarative_split_breaks(segment)
    if decl_breaks:
        merged: list[tuple[int, int]] = []
        for b in sorted(set(breaks) | set(decl_breaks), key=lambda x: (x[0], x[1])):
            if merged and b[0] < merged[-1][1]:
                continue
            merged.append(b)
        breaks = merged
    if not breaks:
        return [segment]
    out: list[str] = []
    prev = 0
    for end_prev, start_next in breaks:
        chunk = segment[prev:end_prev].strip(_CLAUSE_TRIM_CHARS)
        if chunk:
            out.append(chunk)
        prev = start_next
    tail = segment[prev:].strip(_CLAUSE_TRIM_CHARS)
    if tail:
        out.append(tail)
    return out


def _extract_scenario_clauses(scenario: str, max_clauses: int = 4) -> list[str]:
    """Split a multi-sentence/multi-question scenario into focused sub-clauses
    so distinct legal questions in one prompt each surface their governing
    article without letting tiny 2-3 word factual fragments inflate coverage.

    Splits on sentence punctuation AND interrogative conjunctions/markers
    («وهل»، «وما» الاستفهامية، «ومتى»، «وكيف»، «وكم»، «، + أداة استفهام»)
    so compact single-sentence, punctuation-free prompts still yield one
    question clause per legal axis."""
    full = (scenario or "").strip()
    if not full:
        return []
    parts = _CLAUSE_SPLIT_WITH_DELIM_RE.split(full)
    segments: list[tuple[str, str]] = []
    for i in range(0, len(parts), 2):
        text_part = parts[i]
        delim = parts[i + 1] if i + 1 < len(parts) else ""
        subparts = _split_segment_at_interrogatives(text_part)
        for j, sub in enumerate(subparts):
            segments.append((sub, delim if j == len(subparts) - 1 else ""))
    clauses: list[str] = []
    seen_norm: set[str] = {full}
    for raw_part, delim in segments:
        part = raw_part.strip()
        if not part or part in seen_norm:
            continue
        is_question = (
            ("؟" in delim)
            or ("?" in delim)
            or _is_question_like_clause(part)
        )
        tok_count = len(tokenize_query(part))
        # Require >= 4 content tokens for declarative clauses, or >= 3 for explicit questions.
        if tok_count >= 4 or (is_question and tok_count >= 3):
            seen_norm.add(part)
            clauses.append(part)
            if len(clauses) >= max_clauses:
                break
    return clauses


def _filter_operative_quotes(raw_quotes: list[dict], source_id: str) -> list[dict]:
    """Keep strictly operative, non-canceled, non-upcoming quotes and stamp
    each quote with its `source_id`, review label, and fetch date."""
    v_status = get_verification_status(source_id)
    review_label = review_status_label_ar(v_status)
    entry = get_catalog_entry(source_id) or {}
    title_ar = entry.get("title_ar") or source_id
    out: list[dict] = []
    for q in raw_quotes:
        if (
            q.get("status") != "canceled"
            and q.get("text_status", "operative") == "operative"
            and q.get("is_operative", True) is not False
            and not q.get("not_yet_effective")
        ):
            item = dict(q)
            item.setdefault("source_id", source_id)
            item.setdefault("source_title_ar", title_ar)
            item.setdefault("verification_status", v_status)
            item.setdefault("review_status_label_ar", review_label)
            fa = item.get("fetched_at")
            item.setdefault("fetched_date", (str(fa)[:10] if fa else None) or None)
            out.append(item)
    return out


_BM25_CROSS_SOURCE_CAP = 32.0


def _cross_source_score(article: dict) -> float:
    """Cross-source comparability score for ranking candidates from different
    corpora.

    BM25 is IDF-aware and length-normalized, so it is the primary signal
    (scaled by query-term coverage within the focused clause).  Raw
    substantive/base hit counts act only as a bounded secondary signal; this
    prevents long boilerplate articles that happen to repeat generic scenario
    words (e.g. الشركة / مؤسسة / عامة) from outranking a precise governing
    article with higher BM25 and clause coverage.
    """
    bm25 = min(float(article.get("_bm25_score", 0.0)), _BM25_CROSS_SOURCE_CAP)
    tcov = float(article.get("_term_coverage", 0.0))
    substantive = float(article.get("_substantive_hits", 0.0) or 0.0)
    base = float(article.get("_base_score", 0.0) or 0.0)
    return bm25 * (0.50 + 2.0 * tcov) + 1.0 * substantive + 0.5 * base


def _best_quote_cross_scores(
    quotes: list[dict],
    queries: list[str],
    *,
    as_of: Optional[str] = None,
    bm25_out: Optional[dict[str, float]] = None,
) -> dict[str, float]:
    """Map quote ids to their best cross-source relevance score across queries.

    Used by the explicit-`source_id` brief path (which gathers primary quotes,
    clause supplements, and paired-instrument quotes from separate search
    calls) so final selection can rank all candidates on one comparable scale
    and drop low-relevance procedural tail quotes.
    """
    scores: dict[str, float] = {}
    by_sid: dict[str, list[dict]] = {}
    for q in quotes:
        sid = str(q.get("source_id") or "")
        if sid:
            by_sid.setdefault(sid, []).append(q)
    for sid, sid_quotes in by_sid.items():
        wanted = {str(q.get("id") or "") for q in sid_quotes}
        for query in queries:
            if not query:
                continue
            for article in search_articles(query, sid, limit=10, as_of=as_of):
                aid = str(article.get("id") or f"{sid}/art-{article.get('article')}")
                if aid in wanted:
                    scores[aid] = max(
                        scores.get(aid, 0.0), _cross_source_score(article)
                    )
                    if bm25_out is not None:
                        bm25_out[aid] = max(
                            bm25_out.get(aid, 0.0),
                            float(article.get("_bm25_score", 0.0) or 0.0),
                        )
    return scores


def _passes_cross_source_floor(
    article: dict,
    *,
    min_substantive: int = 2,
    n_substantive_query: int = 0,
    n_frame_query: int = 0,
) -> bool:
    """Cross-source relevance floor controlling multiple testing across all
    instruments in a domain.

    In addition to BM25 / coverage floors, requires genuine substantive hits
    (excluding closed discourse-filler and statutory-frame vocabulary).  When
    a query is padded with >= 2 formal statutory-frame words (e.g. «شروط
    وأحكام ...»), the candidate must also cover at least 75% of the query's
    substantive terms; frame words themselves never penalize a candidate's
    base_score (they only add signal after substantive acceptance).
    """
    subs_raw = article.get("_substantive_hits")
    if subs_raw is not None:
        subs = int(subs_raw)
        if subs < min_substantive:
            return False
        if n_frame_query >= 2 and n_substantive_query > 0:
            if (subs / float(n_substantive_query)) < 0.75:
                return False
    bm25 = float(article.get("_bm25_score", 0.0))
    tcov = float(article.get("_term_coverage", 0.0))
    return bm25 >= 4.0 or (tcov >= 0.40 and bm25 >= 2.0)


def _discover_domain_candidates(
    scenario: str,
    clauses: list[str],
    domain: str,
    *,
    as_of: Optional[str] = None,
    max_sources: int = 3,
    metrics_out: Optional[dict[str, float]] = None,
) -> tuple[list[tuple[str, list[str], dict[str, float]]], set[str]]:
    """Rank operative verbatim instruments linked to `domain` across the full
    scenario AND its distinct question clauses.

    Returns `(candidates, primary_pair_sids)` where `candidates` is a list of
    `(source_id, ordered_queries, article_score_map)` tuples and
    `primary_pair_sids` holds the #1 instrument plus its directly paired
    statute/implementing-regulation (if matched).
    """
    cov = domain_coverage(domain).get("coverage") or {}
    verbatim_sids = [
        sid for sid in (cov.get("verbatim_instruments") or [])
        if has_corpus(sid)
        and allows_verbatim_quotes(sid)
        and not source_effective_status(sid, as_of=as_of).get("not_yet_effective")
    ]
    if not verbatim_sids:
        return [], set()

    queries = [scenario] + clauses
    per_source_best_score: dict[str, float] = {}
    per_source_queries: dict[str, list[tuple[float, str]]] = {}
    per_source_art_scores: dict[str, dict[str, float]] = {}
    per_query_winners: list[tuple[float, str, str]] = []

    for q in queries:
        req_subs = _required_substantive_hits_for_query(q)
        if req_subs >= 999:
            continue
        n_sub_q, n_frame_q = _query_term_profile(q)
        q_hits: list[tuple[float, str]] = []
        for sid in verbatim_sids:
            # Keep a wider score map (limit=8) so quotes surfaced later via
            # grounded hints/summary anchoring still carry a real cross-source
            # score instead of falling back to 1.0.
            arts = search_articles(q, sid, limit=8, as_of=as_of)
            strong = [
                a for a in arts
                if _passes_cross_source_floor(
                    a,
                    min_substantive=req_subs,
                    n_substantive_query=n_sub_q,
                    n_frame_query=n_frame_q,
                )
            ]
            if not strong:
                continue
            top_score = max(_cross_source_score(a) for a in strong)
            q_hits.append((top_score, sid))
            per_source_best_score[sid] = max(per_source_best_score.get(sid, 0.0), top_score)
            per_source_queries.setdefault(sid, []).append((top_score, q))
            art_map = per_source_art_scores.setdefault(sid, {})
            for a in strong:
                aid = str(a.get("id") or f"{sid}/art-{a.get('article')}")
                art_map[aid] = max(art_map.get(aid, 0.0), _cross_source_score(a))
                if metrics_out is not None:
                    metrics_out[aid] = max(
                        metrics_out.get(aid, 0.0),
                        float(a.get("_bm25_score", 0.0) or 0.0),
                    )
        if q_hits:
            q_hits.sort(reverse=True)
            for sc, sid in q_hits[:2]:
                per_query_winners.append((sc, sid, q))

    if not per_source_best_score:
        return [], set()

    selected: list[str] = []
    primary_pair_sids: set[str] = set()
    paired_scope_present = False
    # 1. Pick top overall instrument first.
    ranked_global = sorted(
        per_source_best_score.items(), key=lambda kv: (-kv[1], kv[0])
    )
    if ranked_global:
        top_sid = ranked_global[0][0]
        selected.append(top_sid)
        primary_pair_sids.add(top_sid)

    # 2. Pull in any operative paired statute/exec-reg of the #1 source that
    #    also had a strong hit (e.g. commercial-courts <-> commercial-courts-exec-reg).
    if selected:
        for pair in paired_instruments(selected[0]):
            if pair.get("relation") not in _PAIRED_ENRICH_RELATIONS:
                continue
            psid = str(pair.get("runtime_source_id") or pair.get("document_id") or "")
            if psid in verbatim_sids:
                paired_scope_present = True
            if psid in per_source_best_score and psid not in selected and len(selected) < max_sources:
                selected.append(psid)
                primary_pair_sids.add(psid)

    # 3. When the #1 instrument already has an operative paired statute/reg,
    #    that pair is the primary scope: do not pull in unrelated codes that
    #    only matched generic scenario words (e.g. الشركة / مؤسسة / تجاري)
    #    unless they score at least 55% of the primary instrument.
    if paired_scope_present:
        paired_extra_floor = (
            per_source_best_score.get(selected[0], 0.0) * 0.55
        )
        effective_max_sources = 2 if len(selected) >= 2 else max_sources
    else:
        paired_extra_floor = 0.0
        effective_max_sources = 2 if len(selected) >= 2 else max_sources
    for score, sid, _ in sorted(per_query_winners, key=lambda x: -x[0]):
        if paired_scope_present and score < paired_extra_floor:
            continue
        if sid not in selected and len(selected) < effective_max_sources:
            selected.append(sid)

    # 4. Fill any remaining slots by global score.
    for sid, score in ranked_global:
        if paired_scope_present and score < paired_extra_floor:
            continue
        if sid not in selected and len(selected) < effective_max_sources:
            selected.append(sid)

    out: list[tuple[str, list[str], dict[str, float]]] = []
    for sid in selected:
        q_pairs = sorted(per_source_queries.get(sid, []), key=lambda x: -x[0])
        ordered_qs: list[str] = []
        for _, q in q_pairs:
            if q not in ordered_qs:
                ordered_qs.append(q)
        out.append((sid, ordered_qs[:3], per_source_art_scores.get(sid, {})))
    return out, primary_pair_sids


def _source_meta_record(
    sid: str,
    *,
    quotes_count: int,
    text_origin: str,
    fetched_at: Optional[str],
    instrument_status: Optional[str],
    document_url: Optional[str],
) -> dict:
    entry = get_catalog_entry(sid) or {}
    v_status = get_verification_status(sid)
    stats = corpus_stats(sid) if (not fetched_at and has_corpus(sid)) else {}
    eff_fetched = fetched_at or stats.get("fetched_at")
    return {
        "source_id": sid,
        "title_ar": entry.get("title_ar") or sid,
        "text_origin": text_origin,
        "instrument_status": instrument_status or "in_force",
        "fetched_at": eff_fetched,
        "fetched_date": (str(eff_fetched)[:10] if eff_fetched else None) or None,
        "verification_status": v_status,
        "review_status_label_ar": review_status_label_ar(v_status),
        "quotes_count": quotes_count,
        "document_url": document_url,
    }


def _dedupe_related(items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for it in items:
        key = (str(it.get("document_id") or ""), str(it.get("relation") or ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _dedupe_temporal(items: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for it in items:
        rid = str(it.get("rule_id") or "")
        if rid and rid in seen:
            continue
        if rid:
            seen.add(rid)
        out.append(it)
    return out


def _collect_paired_quotes(
    *,
    primary_source_id: str,
    scenario: str,
    clauses: list[str],
    as_of: Optional[str],
    search_fn: Callable[..., dict],
    seen_quote_ids: set[str],
    max_paired_quotes: int = 2,
    require_in_force: Optional[bool] = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Supplement an already-successful primary verbatim brief with strong
    operative matches from paired implementing regulations / parent statutes."""
    extra_quotes: list[dict] = []
    extra_provisions: list[dict] = []
    extra_sources: list[dict] = []

    for pair in paired_instruments(primary_source_id):
        if pair.get("relation") not in _PAIRED_ENRICH_RELATIONS:
            continue
        psid = str(pair.get("runtime_source_id") or pair.get("document_id") or "").strip()
        if not psid or psid == primary_source_id:
            continue
        if not (has_corpus(psid) and allows_verbatim_quotes(psid)):
            continue
        p_eff = source_effective_status(psid, as_of=as_of)
        if p_eff.get("not_yet_effective"):
            continue

        # Check which query (full scenario or a distinct sub-clause) actually
        # clears the cross-source quality floor on the paired instrument.
        candidate_queries: list[tuple[float, str]] = []
        for q in [scenario] + clauses:
            req_subs = _required_substantive_hits_for_query(q)
            if req_subs >= 999:
                continue
            n_sub_q, n_frame_q = _query_term_profile(q)
            arts = search_articles(q, psid, limit=3, as_of=as_of)
            strong = [
                a for a in arts
                if _passes_cross_source_floor(
                    a,
                    min_substantive=req_subs,
                    n_substantive_query=n_sub_q,
                    n_frame_query=n_frame_q,
                )
            ]
            if strong:
                candidate_queries.append(
                    (max(_cross_source_score(a) for a in strong), q)
                )
        if not candidate_queries:
            continue

        candidate_queries.sort(reverse=True)
        chosen_qs: list[str] = []
        for _, q in candidate_queries:
            if q not in chosen_qs:
                chosen_qs.append(q)
            if len(chosen_qs) >= 2:
                break

        paired_added: list[dict] = []
        paired_fetched: Optional[str] = None
        paired_doc_url: Optional[str] = None
        for q in chosen_qs:
            if len(paired_added) >= max_paired_quotes:
                break
            pres = search_fn(
                q,
                psid,
                max_sections=2,
                apply_confidence_gate=False,
                prefer_corpus=True,
                as_of=as_of,
                require_in_force=require_in_force,
            )
            if pres.get("insufficient_evidence") or pres.get("not_yet_effective"):
                continue
            if pres.get("retrieval_scope") != "verbatim_corpus":
                continue
            p_quotes = _filter_operative_quotes(list(pres.get("quotes") or []), psid)
            for pq in p_quotes:
                qid = str(pq.get("id") or f"{psid}/art-{pq.get('article')}")
                if qid in seen_quote_ids:
                    continue
                seen_quote_ids.add(qid)
                paired_added.append(pq)
                if not paired_fetched:
                    paired_fetched = pq.get("fetched_at")
                if not paired_doc_url:
                    paired_doc_url = pq.get("document_url")
                if len(paired_added) >= max_paired_quotes:
                    break
            for ms in pres.get("matched_sections") or []:
                if ms.get("text_origin") == TEXT_ORIGIN_OFFICIAL:
                    extra_provisions.append(ms)

        if paired_added:
            extra_quotes.extend(paired_added)
            extra_sources.append(
                _source_meta_record(
                    psid,
                    quotes_count=len(paired_added),
                    text_origin=TEXT_ORIGIN_OFFICIAL,
                    fetched_at=paired_fetched,
                    instrument_status=p_eff.get("instrument_status"),
                    document_url=paired_doc_url,
                )
            )
    return extra_quotes, extra_provisions, extra_sources


def _format_quote_block(q: dict, *, max_text_chars: int = 340) -> str:
    """Format one verbatim official quote compactly with source, date, review
    status, and concise link (full citation labels are rendered in the footer)."""
    art_label = q.get("article_label") or f"المادة {q.get('article')}"
    src_title = q.get("source_title_ar") or q.get("source_id") or ""
    status = q.get("status", "in_force")
    fetched_date = q.get("fetched_date") or (str(q.get("fetched_at") or "")[:10])
    review_label = q.get("review_status_label_ar") or ""
    cits = [c for c in (q.get("citations") or []) if c.get("url")]
    link_md = ""
    if cits:
        best_c = cits[0]
        short_lbl = "رابط المادة" if best_c.get("is_deep_link") else "وثيقة النظام"
        link_md = f" — [{short_lbl}]({best_c['url']})"
    meta = " | ".join(
        part for part in [
            f"الحالة: {status}",
            f"السحب: {fetched_date}" if fetched_date else "",
            f"المراجعة: {review_label}" if review_label else "",
        ]
        if part
    )
    raw_text = (q.get("text") or "").strip()
    if len(raw_text) > max_text_chars:
        raw_text = raw_text[:max_text_chars].rstrip() + "…"
    body_lines = "\n".join(f"> {line}" for line in raw_text.splitlines()[:8])
    title_part = f" ({src_title})" if src_title else ""
    return (
        f"\n> **{art_label}**{title_part} — اقتباس رسمي حرفي.\n"
        f"> ({meta}){link_md}\n"
        f"{body_lines}\n"
    )


def _render_compact_freshness_footer(freshness: dict) -> str:
    """Render a compact, scannable freshness + legal-review block tailored for
    the 4000-char Markdown brief (full prose stays in JSON `freshness_summary`)."""
    per_source = freshness.get("per_source") or []
    if not per_source:
        return ""
    lines: list[str] = ["### حداثة المصادر والمراجعة القانونية"]
    for s in per_source:
        d_txt = s.get("fetched_date") or "غير مؤرخ"
        lines.append(
            f"- **{s['title_ar']}** (`{s['source_id']}`): السحب {d_txt} | "
            f"المراجعة: {s['review_status_label_ar']}"
        )
    lines.append(f"*{_COMPACT_DISTINCTION_NOTE_AR}*")
    return "\n".join(lines) + "\n"


def _assemble_bounded_brief_markdown(
    *,
    banner_md: str,
    scenario: str,
    sections_text: str,
    quotes: list[dict],
    upcoming_text: str,
    notice_text: str,
    freshness: dict,
    guidance_block: str,
    domain: str,
    skill_text: str,
    risks_text: str,
    sources_block: str,
    evidence_count: int,
    max_chars: int = _BRIEF_MAX_CHARS,
) -> str:
    """Build the final Markdown brief within `max_chars` WITHOUT truncating
    mandatory trust/freshness metadata or the `### المصادر والروابط` footer."""
    header = (
        f"{banner_md}\n\n"
        f"## مذكرة قانونية مختصرة\n"
        f"**السيناريو:** {scenario}\n\n"
    )
    footer_parts: list[str] = []
    compact_freshness = _render_compact_freshness_footer(freshness)
    if compact_freshness:
        footer_parts.append(compact_freshness)
    if sources_block:
        footer_parts.append(sources_block.strip() + "\n")
    footer_parts.append(f"*الأدلة المستخدمة: {evidence_count} مصدر(اً)*")
    footer = "\n" + "\n".join(footer_parts)

    remaining = max_chars - len(header) - len(footer)
    if remaining < 300:
        fallback = header + footer
        return fallback[:max_chars]

    body_chunks: list[str] = []
    if quotes:
        # Allocate generous space for verbatim official quotes so all selected
        # articles (jurisdiction + fees/remedies across paired statutes) fit.
        quote_budget = max(1200, int(remaining * 0.88))
        q_slice = quotes[:_MAX_BRIEF_QUOTES]
        # Target dynamic per-quote text budget so every selected quote gets room.
        est_overhead = 210
        dyn_text = max(210, min(440, (quote_budget // max(len(q_slice), 1)) - est_overhead))
        q_blocks: list[str] = ["### النصوص النظامية الرسمية ذات الصلة"]
        used = len(q_blocks[0])
        for q in q_slice:
            blk = _format_quote_block(q, max_text_chars=dyn_text)
            if used + len(blk) > quote_budget and len(q_blocks) > 1:
                blk_short = _format_quote_block(q, max_text_chars=165)
                if used + len(blk_short) <= quote_budget:
                    q_blocks.append(blk_short)
                    used += len(blk_short)
                continue
            q_blocks.append(blk)
            used += len(blk)
        body_chunks.append("".join(q_blocks))
    elif sections_text or upcoming_text or notice_text:
        body_chunks.append(
            f"### النصوص النظامية ذات الصلة\n{sections_text}{upcoming_text}{notice_text}"
        )

    if guidance_block:
        body_chunks.append(guidance_block.strip())
    if risks_text:
        body_chunks.append(f"### المخاطر التعاقدية\n{risks_text.strip()}")
    if skill_text:
        body_chunks.append(f"### السياق المجالي ({domain})\n{skill_text[:280]}")

    assembled_body = ""
    for chunk in body_chunks:
        piece = (chunk.strip() + "\n\n") if chunk.strip() else ""
        if not piece:
            continue
        if len(assembled_body) + len(piece) <= remaining:
            assembled_body += piece
        else:
            avail = remaining - len(assembled_body)
            if avail >= 120:
                assembled_body += piece[: avail - 2].rstrip() + "…\n"
            break

    result = f"{header}{assembled_body.rstrip()}\n{footer}"
    return result[:max_chars]


def assemble_legal_brief(
    scenario: str,
    domain: str,
    contract_type: Optional[str] = None,
    source_id: Optional[str] = None,
    *,
    as_of: Optional[str] = None,
    require_in_force: Optional[bool] = None,
    search_fn: Callable[..., dict],
    score_section_fn: Optional[Callable[[dict, list[str]], int]] = None,
) -> dict:
    """Orchestrate a corpus-first brief from skill + provisions + risks.

    When `source_id` is omitted, searches the operative verbatim corpora mapped
    to `domain` in `catalog.json`. When `source_id` is supplied and yields
    operative verbatim quotes, also enriches with strong operative matches from
    paired implementing regulations / parent statutes.
    """
    evidence_parts: list[str] = []
    clauses = _extract_scenario_clauses(scenario)
    winning_clauses = clauses
    if not winning_clauses and _is_declarative_intent_clause(scenario):
        winning_clauses = [scenario]
    is_multi_question_brief = _is_multi_question_scenario(
        clauses, scenario=scenario
    ) or _scenario_has_multi_axis_clauses(scenario, clauses)
    final_quote_scores: dict[str, float] = {}
    quote_bm25: dict[str, float] = {}

    # Early practice-area guard applies ONLY to implicit multi-source
    # discovery inside supported domains (source_id=None).  An explicit
    # source_id (e.g. pleadings-law jurisdiction queries) must always be
    # respected and never silently blocked here.
    if (
        source_id is None
        and domain in VALID_DOMAINS
        and _is_out_of_scope_practice_query(scenario)
    ):
        return {
            "scenario": scenario,
            "domain": domain,
            "contract_type": contract_type,
            "source_id": source_id,
            "evidence_count": 0,
            "insufficient_evidence": True,
            "brief": None,
            "quotes": [],
            "sources_consulted": [],
            "abstention_reason": "out_of_scope_no_legal_relevance",
            "clarification_needed": True,
            "clarifying_questions": [_OUT_OF_SCOPE_CLARIFYING_QUESTION],
            "status_banner": build_status_banner(code="insufficient_evidence"),
            "disclaimer": "لا يوجد دليل كافٍ لإصدار مذكرة قانونية. يرجى الاستعانة بمحامٍ مرخّص.",
        }

    skill_result = read_skill(domain, include_content=True)
    skill_summary: str = ""
    skill_excerpt: str = ""
    if isinstance(skill_result, dict) and not skill_result.get("error"):
        full_skill = skill_result.get("content") or ""
        # Plan 4.1: relevant section, not the first 800 chars of header.
        skill_excerpt = _extract_relevant_skill_excerpt(
            full_skill, scenario, budget=400, score_section_fn=score_section_fn
        )
        skill_summary = full_skill[:800]
        if skill_excerpt or skill_summary:
            evidence_parts.append(f"[skill:{domain}]")

    provisions: list[dict] = []
    quotes: list[dict] = []
    upcoming_quotes: list[dict] = []
    amendment_notices: list[dict] = []
    sources_consulted: list[dict] = []
    prov_placeholder_warning: Optional[str] = None
    prov_placeholder_dominated: bool = False
    prov_raw_count: int = 0
    prov_insufficient: bool = False
    prov_not_yet_effective: bool = False
    prov_instrument_status: Optional[str] = None
    prov_effective_on_iso: Optional[str] = None
    prov_effective_note: Optional[str] = None
    prov_retrieval_scope: str = ""
    related_instruments: list[dict] = (
        _enrich_related_instruments(paired_instruments(source_id))
        if source_id
        else []
    )
    temporal_routing: list[dict] = temporal_routing_rules(source_id) if source_id else []
    auto_domain_searched = False

    if source_id:
        prov_result = search_fn(
            scenario,
            source_id,
            apply_confidence_gate=False,
            prefer_corpus=True,
            as_of=as_of,
            require_in_force=require_in_force,
        )
        prov_not_yet_effective = bool(prov_result.get("not_yet_effective"))
        prov_instrument_status = prov_result.get("instrument_status")
        prov_effective_on_iso = prov_result.get("effective_on_iso")
        prov_effective_note = prov_result.get("effective_note")
        prov_retrieval_scope = str(prov_result.get("retrieval_scope") or "")
        if prov_result.get("insufficient_evidence"):
            prov_insufficient = True
        amendment_notices = list(prov_result.get("amendment_notices", []))
        if not prov_result.get("insufficient_evidence"):
            raw_sections = prov_result.get("matched_sections", [])
            prov_raw_count = len(raw_sections)
            provisions = list(raw_sections)
            raw_quotes = list(prov_result.get("quotes", []))
            quotes = _filter_operative_quotes(raw_quotes, source_id)
            upcoming_quotes = [q for q in raw_quotes if q.get("not_yet_effective")]
            prov_placeholder_warning = prov_result.get("placeholder_warning")
            prov_placeholder_dominated = prov_result.get("placeholder_dominated", False)
            for p in provisions:
                evidence_parts.append(f"[provision:{source_id}:{p.get('heading','')}]")

        doc_ref = prov_result.get("source_document") or {}
        sources_consulted.append(
            _source_meta_record(
                source_id,
                quotes_count=len(quotes) or len(upcoming_quotes),
                text_origin=prov_result.get("text_origin") or (
                    TEXT_ORIGIN_OFFICIAL if (quotes or upcoming_quotes) else TEXT_ORIGIN_HAND_WRITTEN
                ),
                fetched_at=prov_result.get("fetched_at"),
                instrument_status=prov_instrument_status,
                document_url=doc_ref.get("url") or (quotes[0].get("document_url") if quotes else None),
            )
        )

        # ONLY enrich with sub-clauses & operative paired instruments when the
        # primary source_id already succeeded with operative verbatim quotes.
        # Never bypass primary abstention, placeholder, upcoming, or stale gates.
        if (
            quotes
            and prov_retrieval_scope == "verbatim_corpus"
            and not prov_not_yet_effective
            and not prov_placeholder_dominated
        ):
            seen_ids = {
                str(q.get("id") or f"{source_id}/art-{q.get('article')}")
                for q in quotes
            }
            # Multi-clause supplement within the primary source_id.
            for clause in clauses:
                if len(quotes) >= 3:
                    break
                cres = search_fn(
                    clause,
                    source_id,
                    max_sections=2,
                    apply_confidence_gate=False,
                    prefer_corpus=True,
                    as_of=as_of,
                    require_in_force=require_in_force,
                )
                if cres.get("retrieval_scope") != "verbatim_corpus" or cres.get("insufficient_evidence"):
                    continue
                for cq in _filter_operative_quotes(list(cres.get("quotes") or []), source_id):
                    qid = str(cq.get("id") or f"{source_id}/art-{cq.get('article')}")
                    if qid not in seen_ids:
                        seen_ids.add(qid)
                        quotes.append(cq)
                        evidence_parts.append(f"[provision:{source_id}:art-{cq.get('article')}]")
                        if len(quotes) >= 3:
                            break
                for ms in cres.get("matched_sections") or []:
                    if ms.get("text_origin") == TEXT_ORIGIN_OFFICIAL:
                        provisions.append(ms)

            # Operative paired statute / implementing-regulation enrichment.
            paired_quotes, paired_provs, paired_srcs = _collect_paired_quotes(
                primary_source_id=source_id,
                scenario=scenario,
                clauses=clauses,
                as_of=as_of,
                search_fn=search_fn,
                seen_quote_ids=seen_ids,
                max_paired_quotes=2,
                require_in_force=require_in_force,
            )
            if paired_quotes:
                quotes.extend(paired_quotes)
                provisions.extend(paired_provs)
                sources_consulted.extend(paired_srcs)
                for pq in paired_quotes:
                    evidence_parts.append(
                        f"[provision:{pq.get('source_id')}:art-{pq.get('article')}]"
                    )
                sources_consulted[0]["quotes_count"] = sum(
                    1 for q in quotes if q.get("source_id") == source_id
                )
    else:
        # Auto-discover relevant operative verbatim instruments across `domain`.
        domain_cov = domain_coverage(domain).get("coverage") or {}
        if domain_cov.get("verbatim_instruments"):
            auto_domain_searched = True
            candidates, primary_pair_sids = _discover_domain_candidates(
                scenario,
                clauses,
                domain,
                as_of=as_of,
                max_sources=3,
                metrics_out=quote_bm25,
            )
            seen_quote_ids: set[str] = set()
            collected_related: list[dict] = []
            collected_temporal: list[dict] = []
            scored_quotes: list[tuple[float, int, dict]] = []
            order_idx = 0

            for cand_sid, cand_queries, art_scores in candidates:
                sid_quotes: list[dict] = []
                sid_fetched: Optional[str] = None
                sid_doc_url: Optional[str] = None
                sid_inst_status: Optional[str] = None

                for q_text in cand_queries:
                    res = search_fn(
                        q_text,
                        cand_sid,
                        max_sections=2,
                        apply_confidence_gate=False,
                        prefer_corpus=True,
                        as_of=as_of,
                        require_in_force=require_in_force,
                    )
                    if res.get("not_yet_effective"):
                        continue
                    if not sid_inst_status:
                        sid_inst_status = res.get("instrument_status")
                    if res.get("amendment_notices"):
                        amendment_notices.extend(res["amendment_notices"])
                    if res.get("insufficient_evidence"):
                        continue
                    if res.get("retrieval_scope") != "verbatim_corpus":
                        continue

                    op_qs = _filter_operative_quotes(list(res.get("quotes") or []), cand_sid)
                    for oq in op_qs:
                        qid = str(oq.get("id") or f"{cand_sid}/art-{oq.get('article')}")
                        if qid in seen_quote_ids:
                            continue
                        seen_quote_ids.add(qid)
                        sid_quotes.append(oq)
                        sc = art_scores.get(qid, 1.0)
                        scored_quotes.append((sc, order_idx, oq))
                        order_idx += 1
                        if not sid_fetched:
                            sid_fetched = oq.get("fetched_at")
                        if not sid_doc_url:
                            sid_doc_url = oq.get("document_url")
                    for ms in res.get("matched_sections") or []:
                        if ms.get("text_origin") == TEXT_ORIGIN_OFFICIAL:
                            provisions.append(ms)
                    collected_related.extend(res.get("related_instruments") or [])
                    collected_temporal.extend(res.get("temporal_routing") or [])

                if sid_quotes:
                    sources_consulted.append(
                        _source_meta_record(
                            cand_sid,
                            quotes_count=len(sid_quotes),
                            text_origin=TEXT_ORIGIN_OFFICIAL,
                            fetched_at=sid_fetched,
                            instrument_status=sid_inst_status,
                            document_url=sid_doc_url,
                        )
                    )
                    for sq in sid_quotes:
                        evidence_parts.append(f"[provision:{cand_sid}:art-{sq.get('article')}]")

            if scored_quotes:
                # v0.8.3 relevance-first selection: dynamic cap (2 paired
                # single-axis / 3 multi-instrument / 4 multi-question), paired
                # second source only >= 60% of top or clause winner, raised
                # 60% threshold for secondary clause-winner quotes.
                top_quote_score = max(item[0] for item in scored_quotes)
                candidate_sids = sorted({
                    str(q.get("source_id") or "")
                    for _, _, q in scored_quotes
                    if q.get("source_id")
                })
                clause_winning_sids, clause_winner_ids = _find_clause_winners(
                    winning_clauses,
                    candidate_sids,
                    top_score=top_quote_score,
                    as_of=as_of,
                )
                picked_items = _select_focused_brief_quotes(
                    list(scored_quotes),
                    primary_pair_sids=primary_pair_sids,
                    is_multi_question=is_multi_question_brief,
                    clause_winning_sids=clause_winning_sids,
                    clause_winner_ids=clause_winner_ids,
                    quote_bm25=quote_bm25,
                )
                quotes = [item[2] for item in picked_items]
                final_quote_scores = {
                    str(item[2].get("id") or ""): item[0]
                    for item in picked_items
                }
                prov_raw_count = len(quotes)
                prov_retrieval_scope = "verbatim_corpus"
                prov_instrument_status = "in_force"
                # Recompute per-source counts to match final `quotes`.
                for sc_rec in sources_consulted:
                    sc_rec["quotes_count"] = sum(
                        1 for q in quotes if q.get("source_id") == sc_rec["source_id"]
                    )
                sources_consulted = [s for s in sources_consulted if s["quotes_count"] > 0]
                related_instruments = _enrich_related_instruments(_dedupe_related(collected_related))
                temporal_routing = _dedupe_temporal(collected_temporal)
            else:
                prov_insufficient = True

    if source_id and len(quotes) > 1:
        quote_scores = _best_quote_cross_scores(
            quotes, [scenario] + clauses, as_of=as_of, bm25_out=quote_bm25
        )
        scored = [
            (quote_scores.get(str(q.get("id") or ""), 0.0), idx, q)
            for idx, q in enumerate(quotes)
        ]
        top_score_for_winners = max((s[0] for s in scored), default=0.0)
        quote_sids = sorted({
            str(q.get("source_id") or "") for q in quotes if q.get("source_id")
        })
        paired_sids = {
            str(pair.get("runtime_source_id") or pair.get("document_id") or "")
            for pair in paired_instruments(source_id)
            if pair.get("relation") in _PAIRED_ENRICH_RELATIONS
        }
        primary_pair_sids = {source_id} | (set(quote_sids) & paired_sids)
        clause_winning_sids, clause_winner_ids = _find_clause_winners(
            winning_clauses,
            quote_sids,
            top_score=top_score_for_winners,
            as_of=as_of,
        )
        picked = _select_focused_brief_quotes(
            scored,
            primary_pair_sids=primary_pair_sids,
            is_multi_question=is_multi_question_brief,
            clause_winning_sids=clause_winning_sids,
            clause_winner_ids=clause_winner_ids,
            quote_bm25=quote_bm25,
            required_source_id=source_id,
        )
        quotes = [item[2] for item in picked]
        final_quote_scores = {
            str(item[2].get("id") or ""): item[0] for item in picked
        }
        for sc_rec in sources_consulted:
            sc_rec["quotes_count"] = sum(
                1 for q in quotes if q.get("source_id") == sc_rec["source_id"]
            )
        sources_consulted = [
            s for s in sources_consulted if s["quotes_count"] > 0
        ]
    elif quotes:
        final_quote_scores = {
            str(q.get("id") or ""): 1.0 for q in quotes if q.get("id")
        }

    quotes = quotes[:_MAX_BRIEF_QUOTES]

    risks: list[dict] = []
    if contract_type:
        risk_result = find_risks(contract_type=contract_type)
        raw_risks = risk_result.get("risks", [])
        resp_confidence = risk_result.get("match_confidence")
        confidence_ok = (
            resp_confidence is None
            or resp_confidence >= MATCH_CONFIDENCE_THRESHOLD
        )
        if confidence_ok:
            for r in raw_risks[:3]:
                reg = r.get("related_regulation", "")
                if reg:
                    evidence_parts.append(f"[risk:{contract_type}]")
            risks = raw_risks[:3]

    if not evidence_parts:
        return {
            "scenario": scenario,
            "domain": domain,
            "contract_type": contract_type,
            "source_id": source_id,
            "evidence_count": 0,
            "insufficient_evidence": True,
            "brief": None,
            "quotes": [],
            "sources_consulted": [],
            "abstention_reason": "out_of_scope_no_legal_relevance",
            "clarification_needed": True,
            "clarifying_questions": [_OUT_OF_SCOPE_CLARIFYING_QUESTION],
            "status_banner": build_status_banner(code="insufficient_evidence"),
            "disclaimer": "لا يوجد دليل كافٍ لإصدار مذكرة قانونية. يرجى الاستعانة بمحامٍ مرخّص.",
        }

    has_data = prov_raw_count > 0 or bool(risks)
    data_all_placeholder = (
        prov_raw_count > 0
        and prov_placeholder_dominated
        and not bool(risks)
    )
    if has_data and data_all_placeholder:
        return {
            "scenario": scenario,
            "domain": domain,
            "contract_type": contract_type,
            "source_id": source_id,
            "insufficient_evidence": True,
            "brief": None,
            "quotes": [],
            "sources_consulted": sources_consulted,
            "abstention_reason": "placeholder_dominated",
            "clarification_needed": False,
            "clarifying_questions": [],
            "status_banner": build_status_banner(
                code="insufficient_evidence",
                verification_status=get_verification_status(source_id) if source_id else None,
            ),
            "placeholder_warning": prov_placeholder_warning,
            "disclaimer": (
                "جميع النصوص النظامية المسترجعة تحتوي على علامات [يحتاج تحقق] "
                "تشير إلى معلومات غير مكتملة. لا يمكن إصدار مذكرة قانونية بهذا "
                "الدليل. يرجى الاستعانة بمحامٍ مرخّص."
            ),
        }

    # Plan 4.2 abstention gate: a skill alone never cancels a statutory
    # insufficient_evidence (whether `source_id` was explicit or domain-searched).
    if (
        (source_id or auto_domain_searched)
        and (prov_insufficient or (prov_raw_count > 0 and not quotes and not provisions))
        and not risks
    ):
        if prov_insufficient or not provisions:
            abstain_code = (
                "not_yet_effective"
                if prov_not_yet_effective
                else (
                    "canceled_article"
                    if prov_retrieval_scope == "canceled_article_notice"
                    else (
                        "amended_base_not_operative"
                        if amendment_notices
                        else "insufficient_evidence"
                    )
                )
            )
            abstain_v = get_verification_status(source_id) if source_id else None
            abstain_resp = {
                "scenario": scenario,
                "domain": domain,
                "contract_type": contract_type,
                "source_id": source_id,
                "insufficient_evidence": True,
                "brief": None,
                "quotes": [],
                "sources_consulted": sources_consulted,
                "abstention_reason": (
                    "out_of_scope_no_legal_relevance"
                    if abstain_code == "insufficient_evidence"
                    else abstain_code
                ),
                "clarification_needed": abstain_code == "insufficient_evidence",
                "clarifying_questions": (
                    [_OUT_OF_SCOPE_CLARIFYING_QUESTION]
                    if abstain_code == "insufficient_evidence"
                    else []
                ),
                "instrument_status": prov_instrument_status or "in_force",
                "not_yet_effective": prov_not_yet_effective,
                "effective_on_iso": prov_effective_on_iso,
                "status_banner": build_status_banner(
                    code=abstain_code,
                    effective_on_iso=prov_effective_on_iso,
                    verification_status=abstain_v,
                ),
                "placeholder_warning": prov_placeholder_warning,
                "disclaimer": (
                    "لا يوجد دليل نظامي كافٍ للحكم المطلوب في المصادر المحددة — "
                    "وجود دليل استرشادي عام (مهارة) لا يغني عن النص النظامي. "
                    "يرجى الاستعانة بمحامٍ مرخّص."
                ),
            }
            if amendment_notices:
                abstain_resp["amendment_notices"] = amendment_notices
            if related_instruments:
                abstain_resp["related_instruments"] = related_instruments
            if temporal_routing:
                abstain_resp["temporal_routing"] = temporal_routing
            return abstain_resp

    sections_text = ""
    if not quotes and not upcoming_quotes:
        for p in provisions[:3]:
            clean_heading = p.get("heading", "").lstrip("#").strip()
            sections_text += f"\n**{clean_heading}**\n{p.get('body','')[:400]}\n"

    upcoming_text = ""
    if upcoming_quotes and not quotes:
        eff_suffix = f" (ينفذ في {prov_effective_on_iso})" if prov_effective_on_iso else ""
        upcoming_text += (
            f"\n**تنبيه نفاذ مؤجّل{eff_suffix}:** هذا النظام منشور رسميًا لكنه لم يدخل "
            f"حيّز النفاذ بعد — لا يُستشهد بنصوصه كحكم نافذ حاليًا.\n"
        )
        if prov_effective_note:
            upcoming_text += f"{prov_effective_note}\n"
        for q in upcoming_quotes[:2]:
            upcoming_text += (
                f"\n> **{q.get('article_label') or 'المادة ' + str(q.get('article'))}** "
                f"(نص منشور غير نافذ بعد{eff_suffix}):\n"
                + "\n".join(f"> {line}" for line in (q.get("text") or "").splitlines()[:8])
                + "\n"
            )

    risks_text = ""
    for r in risks:
        risks_text += f"- [{r.get('risk_level','').upper()}] {r.get('risk_reason','')[:200]}\n"

    notice_text = ""
    if amendment_notices and not quotes:
        for n in amendment_notices[:2]:
            instruments = ", ".join(
                f"{i.get('instrument')} ({i.get('date')})"
                for i in n.get("instruments", [])
            )
            operation = n.get("operation") or ""
            effective = n.get("effective_on_iso") or n.get("effective_on_hijri") or ""
            candidate = n.get("quoted_amendment_candidate") or ""
            hist_text = (
                n.get("latest_history_excerpt")
                or n.get("official_amendment_history")
                or ""
            )
            notice_text += (
                f"\n**تنبيه تعديل — المادة {n.get('article')} "
                f"({n.get('article_label') or ''}) — سجل تعديل رسمي (ليس نصًا موحّدًا):**\n"
                f"{n.get('warning', '')}\n"
                + (f"العملية الأخيرة: {operation}\n" if operation else "")
                + (f"النفاذ: {effective}\n" if effective else "")
                + (f"الأدوات: {instruments}\n" if instruments else "")
                + (
                    f"نص التعديل المرشّح (غير موحّد):\n> {candidate[:600]}\n"
                    if candidate
                    else (f"> {hist_text[:600]}\n" if hist_text else "")
                )
            )

    sources_text = ""
    seen_sources: set[str] = set()
    if quotes:
        for q in quotes:
            for c in q.get("citations", []):
                url = c.get("url", "")
                if url and url not in seen_sources:
                    seen_sources.add(url)
                    label = c.get("label") or url
                    sources_text += f"- [{label}]({url})\n"
    else:
        for p in provisions:
            for c in p.get("citations", []):
                url = c.get("url", "")
                if url and url not in seen_sources:
                    seen_sources.add(url)
                    label = c.get("label") or url
                    sources_text += f"- [{label}]({url})\n"
    if not sources_text:
        for r in risks[:3]:
            reg = r.get("related_regulation", "")
            if reg and reg not in seen_sources:
                seen_sources.add(reg)
                sources_text += f"- {reg}\n"

    sources_block = f"### المصادر والروابط\n{sources_text}" if sources_text else ""

    guidance_block = ""
    if related_instruments or temporal_routing:
        guidance_md = _render_context_guidance_markdown(related_instruments, temporal_routing)
        if guidance_md:
            guidance_block = f"\n{guidance_md}\n"

    brief_auth_type = source_authority_type(source_id) if source_id else None
    if prov_not_yet_effective:
        brief_banner_code = "not_yet_effective"
    elif prov_retrieval_scope == "canceled_article_notice":
        brief_banner_code = "canceled_article"
    elif amendment_notices and not quotes:
        brief_banner_code = "amended_base_not_operative"
    elif brief_auth_type in ("private_rulebook", "institutional_rules"):
        brief_banner_code = "private_rulebook"
    elif quotes:
        brief_banner_code = "official_operative"
    else:
        brief_banner_code = "summary_only"

    freshness = build_freshness_summary(sources_consulted)
    # Determine aggregate human legal-review status for the banner:
    # 'verified' ONLY when all consulted sources are verified; otherwise reflect
    # primary source (or most conservative status across consulted sources).
    if sources_consulted:
        if freshness["all_legally_reviewed"]:
            agg_v_status = "verified"
        elif any(s["verification_status"] == "unverified" for s in sources_consulted):
            agg_v_status = "unverified"
        else:
            agg_v_status = sources_consulted[0]["verification_status"]
    elif source_id:
        agg_v_status = get_verification_status(source_id)
    else:
        agg_v_status = "unverified"

    brief_fetched = (
        quotes[0].get("fetched_at")
        if quotes
        else (upcoming_quotes[0].get("fetched_at") if upcoming_quotes else None)
    )
    banner_note: Optional[str] = None
    if (
        brief_banner_code == "official_operative"
        and freshness["oldest_fetched_date"]
        and freshness["newest_fetched_date"]
        and not freshness["dates_uniform"]
    ):
        banner_note = (
            f"اقتباس حرفي رسمي من النصوص النافذة "
            f"(تواريخ السحب: {freshness['oldest_fetched_date']} إلى {freshness['newest_fetched_date']})"
        )

    brief_banner = build_status_banner(
        code=brief_banner_code,
        effective_on_iso=prov_effective_on_iso,
        fetched_at=brief_fetched,
        note_ar=banner_note,
        verification_status=agg_v_status,
    )

    brief_text_origin = (
        TEXT_ORIGIN_OFFICIAL
        if (quotes or upcoming_quotes)
        else TEXT_ORIGIN_HAND_WRITTEN
    )
    trust = build_trust_signals(
        statutory_status_code=brief_banner["code"],
        statutory_status_label_ar=brief_banner["label_ar"],
        text_origin=brief_text_origin,
        verification_status=agg_v_status,
        fetched_at=brief_fetched,
        effective_on_iso=prov_effective_on_iso,
        instrument_status=prov_instrument_status or "in_force",
        source_id=source_id or (sources_consulted[0]["source_id"] if sources_consulted else None),
    )

    brief = _assemble_bounded_brief_markdown(
        banner_md=brief_banner["markdown"],
        scenario=scenario,
        sections_text=sections_text,
        quotes=quotes,
        upcoming_text=upcoming_text,
        notice_text=notice_text,
        freshness=freshness,
        guidance_block=guidance_block,
        domain=domain,
        skill_text=skill_excerpt or skill_summary,
        risks_text=risks_text,
        sources_block=sources_block,
        evidence_count=len(evidence_parts),
        max_chars=_BRIEF_MAX_CHARS,
    )

    clarifying_questions = _select_clarifying_questions(
        domain,
        scenario,
        quotes,
        is_multi_question=is_multi_question_brief,
        quote_scores=final_quote_scores or None,
    )
    response = asdict(LegalBriefResponse(
        scenario=scenario,
        domain=domain,
        contract_type=contract_type,
        source_id=source_id,
        evidence_count=len(evidence_parts),
        brief=brief,
        insufficient_evidence=False,
        quotes=quotes,
        sources_consulted=sources_consulted,
        freshness_summary=freshness,
        trust_signals=trust,
        abstention_reason=None,
        clarification_needed=bool(clarifying_questions),
        clarifying_questions=clarifying_questions,
    ))
    response["status_banner"] = brief_banner
    response["verification_status"] = agg_v_status
    response["review_status_label_ar"] = review_status_label_ar(agg_v_status)
    if source_id or sources_consulted:
        response["instrument_status"] = prov_instrument_status or "in_force"
        response["not_yet_effective"] = prov_not_yet_effective
        response["effective_on_iso"] = prov_effective_on_iso
        response["related_instruments"] = related_instruments
        response["temporal_routing"] = temporal_routing
    if prov_placeholder_warning:
        response["placeholder_warning"] = prov_placeholder_warning
    if amendment_notices:
        response["amendment_notices"] = amendment_notices
    if quotes:
        response["text_origin"] = TEXT_ORIGIN_OFFICIAL
        response["provenance_level"] = quotes[0].get("provenance_level")
        response["fetched_at"] = quotes[0].get("fetched_at")
    elif upcoming_quotes:
        response["text_origin"] = TEXT_ORIGIN_OFFICIAL
        response["provenance_level"] = upcoming_quotes[0].get("provenance_level")
        response["fetched_at"] = upcoming_quotes[0].get("fetched_at")
    else:
        response["text_origin"] = TEXT_ORIGIN_HAND_WRITTEN
        response["provenance_level"] = PROVENANCE_LINKED_DOCUMENT if any(
            p.get("citations") for p in provisions
        ) else PROVENANCE_UNLINKED
        response["fetched_at"] = None
    response["disclaimer"] = DISCLAIMER
    return response
