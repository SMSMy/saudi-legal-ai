"""
test_v086_regressions.py — locks the v0.8.6 fixes from field-testing v0.8.5:

  1. Fail-closed practice-area guard polarity: any personal-status or criminal
     term keeps the guard active across arbitrary ordinary Arabic wording
     (يحق/يجوز/الزوج/الخصم/النظام...), disabled only by an explicit
     supported-domain anchor (شركة/تاجر/عقد عمل/عامل/بيانات شخصية/عقار/إفلاس/
     تحكيم/متجر...).  9B divorce-cost prompts abstain cleanly; bare «أحوال»
     stays legal prose while «أحوال شخصية» triggers the guard; generic
     «براءة»/«علامات» only anchor through paired IP phrases.
  2. Declarative (non-interrogative) Scenario 2 phrasing
     («قضية شحنة ...؛ شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة»)
     returns BOTH `commercial-courts/art-16` and
     `commercial-courts-exec-reg/art-164` for every source_id scope, while
     Scenario 5 (finality + fees only) stays solely on Art 164 and the classic
     two-clause shipment stays exactly on Art 16 + Art 164.
  3. `search_legal_provision` MCP tool defaults to `require_in_force=True`
     (fail-closed for deferred 2027 laws); direct reasoning callers get
     automatic fail-closed behavior from current-time cues
     (الآن/حاليًا/النافذة/السارية) while preserving backwards compatibility
     when no time cue is present.
  4. Labor Art 53 `answer_markdown` renders only the latest amendment (M/44,
     180 days) and never the older superseded M/46 («تسعين يوماً») segment,
     while the full raw history stays in `official_amendment_history` JSON.
  5. P2 polish: vague plural «مئات الريالات» is not an explicit amount, and
     unvocalized declarative verbs «حدد/وضح» no longer mark clauses as
     request-style questions.
  6. README current-state metrics match the strict release evidence.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

from saudi_legal_mcp import server
from saudi_legal_mcp.tools import _brief, arabic, fts
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    search_legal_provision,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

OUT_OF_SCOPE_QUERIES = (
    "مصاريف دعوى طلاق وحضانة بعد صدور الحكم النهائي",
    "هل يحق للزوجة المطالبة بمصاريف دعوى الطلاق والحضانة بعد صدور الحكم النهائي؟",
    "في دعوى أحوال شخصية للطلاق والحضانة، هل يجوز إلزام الزوج "
    "بمصاريف التقاضي بعد صدور الحكم النهائي؟",
    "نزاع طلاق وحضانة بين الزوجين؛ ما حكم مصاريف الدعوى على الخصم حسب النظام؟",
    "حكم قضائي في جريمة سرقة ومطالبة بالتعويض",
    "أحكام الحضانة والنفقة الزوجية في نظام الأحوال الشخصية",
    "أحكام الميراث والوصية والخلع",
    "بيانات الأطراف في دعوى أحوال شخصية",
)

SCENARIO2_DECLARATIVE_VARIANTS = (
    "قضية شحنة بين مؤسسة وشركة بمبلغ 5600 ريال؛ "
    "شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة",
    "قضية شحنة بين مؤسسة وشركة بمبلغ 5600 ريال، "
    "شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة",
    "قضية شحنة بين مؤسسة وشركة بمبلغ 5600 ريال "
    "وشروط اعتبارها تجارية والمطالبة بأتعاب المحاماة",
    "قضية شحنة بين مؤسسة وشركة بمبلغ 5600 ريال. "
    "شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة.",
    "شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة",
)

SCENARIO5_VARIANTS = (
    "عندي نزاع تجاري بين مؤسسة وشركة على 50 ألف ريال وصدر حكم ابتدائي؛ "
    "هل هو قطعي وهل تُضمَّن أتعاب المحاماة؟",
    "بخصوص نزاع تجاري بين مؤسسة وشركة على مبلغ 50000 ريال صدر فيه حكم ابتدائي؛ "
    "هل هو قطعي نهائي؟ وهل تُضمَّن مصاريف التقاضي وأتعاب المحاماة في الحكم؟",
    "في قضية تجارية صدر حكم من المحكمة التجارية حول نزاع مالي بمبلغ محدد "
    "25000 ريال ولا أعلم إذا كان الحكم نهائيًا أم ما زال قابلًا للاستئناف، "
    "وهل تشمل المطالبة التعويض عن أتعاب المحاماة؟",
)

CLASSIC_SHIPMENT = (
    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه القضية بين "
    "مؤسسة وشركة على شحنة أغراض كهربائية منزلية. وفازت المؤسسة على الشركة. "
    "السؤال: علماً أن المبلغ 5600 ريال. هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
)


def test_guard_polarity_blocks_personal_status_and_criminal_wording():
    personal_status = arabic.UNSUPPORTED_PRACTICE_AREAS[0]
    assert "احوال" not in personal_status
    assert {"زوج", "زوجه", "طليق", "طليقه"} <= personal_status

    for query in OUT_OF_SCOPE_QUERIES:
        terms = arabic.tokenize_query(query)
        assert arabic.find_unsupported_practice_area_terms(terms), query
        assert fts._practice_area_guard_terms(terms), query
        assert _brief._is_out_of_scope_practice_query(query) is True, query

        brief = build_legal_brief(query, domain="commercial-dispute")
        assert brief["insufficient_evidence"] is True, query
        assert brief["quotes"] == [], query
        assert brief["brief"] is None, query
        assert brief["abstention_reason"] == "out_of_scope_no_legal_relevance", query
        assert brief["clarification_needed"] is True, query

    for query in OUT_OF_SCOPE_QUERIES[:4] + ("أحكام الأحوال الشخصية",):
        res = search_legal_provision(query, "commercial-courts")
        assert res["insufficient_evidence"] is True, query
        assert res["quotes"] == [], query

    # Generic «أحوال» alone must not pass through ordinary commercial prose
    # («في الأحوال الآتية» / «الأحوال؛ ... الشخصية الاعتبارية»).
    assert fts._has_personal_status_collocation(
        "تختص محاكم احوال شخصيه بالنظر في جميع مسائل احوال شخصيه"
    ) is True
    assert fts._has_personal_status_collocation(
        "في جميع احوال لا توجه اليمين الي شخصيه اعتباريه"
    ) is False

    # Explicit supported-source queries still surface the jurisdiction article.
    pleadings = search_legal_provision("الطلاق والحضانة", "pleadings-law")
    assert pleadings["insufficient_evidence"] is False
    assert any(
        str(q.get("id") or "").startswith("pleadings-")
        for q in pleadings.get("quotes") or []
    )


def test_bare_ahwal_does_not_trip_guard_and_contracts_stay_searchable():
    for query in (
        "ما هي الأحوال التي يجوز فيها فسخ العقد؟",
        "ما أحوال بطلان العقد؟",
    ):
        terms = arabic.tokenize_query(query)
        assert arabic.find_unsupported_practice_area_terms(terms) == [], query
        assert arabic.has_supported_domain_anchor(terms) is False, query
        assert fts._practice_area_guard_terms(terms) == [], query
        assert _brief._is_out_of_scope_practice_query(query) is False, query

    for query in (
        "ما هي الأحوال التي يجوز فيها فسخ العقد؟",
        "ما أحوال بطلان العقد؟",
    ):
        res = search_legal_provision(query, "civil-transactions-law")
        assert res["insufficient_evidence"] is False, query
        assert res["quotes"], (query, res.get("quotes"))
        assert all(
            str(q.get("id") or "").startswith("civil-transactions-law/")
            for q in res["quotes"]
        ), query

    # The personal-status collocation still triggers the guard when both
    # words appear in the query itself.
    for query in ("أحكام الأحوال الشخصية", "بيانات الأطراف في دعوى أحوال شخصية"):
        assert _brief._is_out_of_scope_practice_query(query) is True, query
        assert fts._practice_area_guard_terms(arabic.tokenize_query(query)), query


def test_supported_domain_anchors_keep_mixed_queries_searchable():
    mixed = "شركة تبيع منتجات أطفال"
    terms = arabic.tokenize_query(mixed)
    assert arabic.find_unsupported_practice_area_terms(terms)
    assert arabic.has_supported_domain_anchor(terms) is True
    assert fts._practice_area_guard_terms(terms) == []
    assert _brief._is_out_of_scope_practice_query(mixed) is False

    aml = "ما عقوبة السجن والغرامة لجريمة غسل الأموال؟"
    aml_terms = arabic.tokenize_query(aml)
    assert arabic.find_unsupported_practice_area_terms(aml_terms)
    assert arabic.has_supported_domain_anchor(aml_terms) is True
    assert fts._practice_area_guard_terms(aml_terms) == []
    assert _brief._is_out_of_scope_practice_query(aml) is False

    # Bare «البراءة» / «علامات» are NOT IP anchors and must never disable the
    # criminal or personal-status guard.
    for guarded in (
        "شروط البراءة في جريمة القتل",
        "براءة المتهم من تهمة السرقة",
        "علامات البلوغ عند الأطفال",
    ):
        guarded_terms = arabic.tokenize_query(guarded)
        assert arabic.find_unsupported_practice_area_terms(guarded_terms), guarded
        assert arabic.has_supported_domain_anchor(guarded_terms) is False, guarded
        assert fts._practice_area_guard_terms(guarded_terms), guarded
        assert _brief._is_out_of_scope_practice_query(guarded) is True, guarded

    # Paired IP phrases remain valid supported anchors.
    for anchored in (
        "ما حماية العلامة التجارية المسجلة؟",
        "شروط براءة الاختراع في النظام؟",
        "تسجيل براءة نباتية جديدة",
    ):
        assert (
            arabic.has_supported_domain_anchor(arabic.tokenize_query(anchored))
            is True
        ), anchored

    labor = "فصلني من العمل دون إنذار"
    assert _brief._is_out_of_scope_practice_query(labor) is False
    labor_brief = build_legal_brief(labor, domain="commercial-dispute")
    assert labor_brief["insufficient_evidence"] is False
    assert labor_brief["quotes"], labor_brief


def test_declarative_scenario2_keeps_art16_and_art164_in_all_scopes():
    required_ids = {
        "commercial-courts/art-16",
        "commercial-courts-exec-reg/art-164",
    }
    for scenario in SCENARIO2_DECLARATIVE_VARIANTS:
        for source_id in (None, "commercial-courts", "commercial-courts-exec-reg"):
            res = build_legal_brief(
                scenario, domain="commercial-dispute", source_id=source_id
            )
            ids = {q.get("id") for q in res.get("quotes") or []}
            assert required_ids <= ids, (scenario, source_id, ids)
            assert res["insufficient_evidence"] is False, (scenario, source_id)
            assert len(res.get("clarifying_questions") or []) >= 1, (
                scenario,
                source_id,
                res.get("clarifying_questions"),
            )
            assert len(res.get("brief") or "") <= _brief._BRIEF_MAX_CHARS, (
                scenario,
                source_id,
                len(res.get("brief") or ""),
            )

    clauses = _brief._extract_scenario_clauses(SCENARIO2_DECLARATIVE_VARIANTS[0])
    assert len(clauses) == 2, clauses
    assert clauses[1].startswith("شروط"), clauses
    assert len(_brief._declarative_clause_axes(clauses[1])) >= 2, clauses
    assert _brief._scenario_has_multi_axis_clauses(
        SCENARIO2_DECLARATIVE_VARIANTS[0], clauses
    ) is True


def test_bare_shurut_does_not_inflate_single_axis_declarative_clauses():
    assert "شروط" not in _brief._DECLARATIVE_INTENT_AXES[0]
    assert "ضوابط" not in _brief._DECLARATIVE_INTENT_AXES[0]
    for single in (
        "شروط المطالبة بأتعاب المحاماة",
        "شروط استحقاق مكافأة نهاية الخدمة",
    ):
        assert _brief._is_declarative_intent_clause(single) is True, single
        assert _brief._clause_is_multi_axis(single) is False, single
        assert len(_brief._declarative_clause_axes(single)) == 1, single
    for multi in (
        "شروط اعتبارها تجارية والمطالبة بأتعاب المحاماة",
        "شروط تجارية والمطالبة بأتعاب المحاماة",
    ):
        assert _brief._is_declarative_intent_clause(multi) is True, multi
        assert _brief._clause_is_multi_axis(multi) is True, multi
        assert _brief._declarative_clause_axes(multi)[:2] == [0, 1], multi


def test_scenario5_and_classic_shipment_quote_selection_preserved():
    for scenario in SCENARIO5_VARIANTS:
        res = build_legal_brief(scenario, domain="commercial-dispute")
        ids = [q.get("id") for q in res.get("quotes") or []]
        assert ids == ["commercial-courts-exec-reg/art-164"], (scenario, ids)
        assert len(res.get("clarifying_questions") or []) == 1, scenario

    # Factual narration alone is not an intent clause.
    narration = (
        "عندي نزاع تجاري بين مؤسسة وشركة على 50 ألف ريال وصدر حكم ابتدائي"
    )
    assert _brief._is_declarative_intent_clause(narration) is False

    classic = build_legal_brief(CLASSIC_SHIPMENT, domain="commercial-dispute")
    classic_ids = {q.get("id") for q in classic.get("quotes") or []}
    assert classic_ids == {
        "commercial-courts/art-16",
        "commercial-courts-exec-reg/art-164",
    }, classic_ids
    assert classic["insufficient_evidence"] is False
    assert len(classic["clarifying_questions"]) == 2
    for question in classic["clarifying_questions"]:
        assert "قيمة المطالبة" not in question
        assert "صفة الأطراف" not in question


def test_require_in_force_is_fail_closed_by_default_and_by_time_cue():
    assert (
        inspect.signature(server.search_legal_provision)
        .parameters["require_in_force"]
        .default
        is True
    )
    assert (
        inspect.signature(search_legal_provision)
        .parameters["require_in_force"]
        .default
        is None
    )

    query = "ما مدة حماية شهادة التصميم؟"
    blocked = server.search_legal_provision(query, "designs-law")
    assert blocked["retrieval_scope"] == "not_yet_effective_blocked"
    assert blocked["insufficient_evidence"] is True
    assert blocked["quotes"] == []
    assert blocked["not_yet_effective"] is True

    upcoming = server.search_legal_provision(
        query, "designs-law", require_in_force=False
    )
    assert upcoming["retrieval_scope"] == "upcoming_not_yet_effective"
    assert upcoming["insufficient_evidence"] is False
    assert upcoming["not_yet_effective"] is True
    assert upcoming["quotes"]
    assert upcoming["quotes"][0]["is_operative"] is False

    # Direct reasoning callers: no time cue keeps backwards-compatible
    # upcoming behavior; explicit current-time cues fail closed automatically.
    no_cue = search_legal_provision(query, "designs-law", as_of="2026-12-15")
    assert no_cue["retrieval_scope"] == "upcoming_not_yet_effective"
    assert no_cue["quotes"]

    cue_query = "ما مدة حماية شهادة التصميم النافذة الآن في نظام التصاميم؟"
    cue_blocked = search_legal_provision(
        cue_query, "designs-law", as_of="2026-12-15"
    )
    assert cue_blocked["retrieval_scope"] == "not_yet_effective_blocked"
    assert cue_blocked["insufficient_evidence"] is True
    assert cue_blocked["quotes"] == []

    cue_explicit_false = search_legal_provision(
        cue_query, "designs-law", require_in_force=False, as_of="2026-12-15"
    )
    assert cue_explicit_false["retrieval_scope"] == "upcoming_not_yet_effective"
    assert cue_explicit_false["quotes"]

    # Sentence-final «حاليًا» (with or without tanween) must survive raw
    # tokenization even though `tokenize_query` strips it as trailing noise.
    trailing_cue = "ما مدة حماية التصميم الصناعي حاليًا؟"
    assert arabic.requests_current_in_force(trailing_cue) is True
    assert arabic.requests_current_in_force(
        "ما مدة حماية التصميم الصناعي حالياً؟"
    ) is True
    trailing_blocked = search_legal_provision(
        trailing_cue, "designs-law", as_of="2026-12-15"
    )
    assert trailing_blocked["retrieval_scope"] == "not_yet_effective_blocked"
    assert trailing_blocked["insufficient_evidence"] is True
    assert trailing_blocked["quotes"] == []

    for cue in (
        "النظام النافذ الآن",
        "القانون الساري حاليًا",
        "الشروط النافذة",
    ):
        assert arabic.requests_current_in_force(cue) is True, cue
    assert arabic.requests_current_in_force(query) is False


def test_labor_art53_markdown_renders_only_latest_amendment():
    res = search_legal_provision(
        "كم مدة فترة التجربة المسموح بها للموظف الجديد في عقد العمل؟",
        "labor-law",
    )
    notices = res.get("amendment_notices") or []
    n53 = next((n for n in notices if str(n.get("article")) == "53"), None)
    assert n53 is not None, [n.get("article") for n in notices]

    full_history = n53["official_amendment_history"]
    latest = n53["latest_history_excerpt"]
    assert len(full_history) > len(latest) > 0
    # Full raw history keeps both decrees in structured JSON only.
    assert re.search(r"م/\s*46", full_history), full_history
    assert re.search(r"م/\s*44", full_history), full_history
    assert "تسعين" in full_history
    assert "مائة وثمانين" in latest
    assert re.search(r"م/\s*44", latest)
    assert "تسعين" not in latest
    assert re.search(r"م/\s*46", latest) is None

    md = res.get("answer_markdown") or ""
    assert latest in md
    assert "التعديل الأحدث" in md
    assert "تسعين" not in md
    assert full_history[:120] not in md

    start = md.find("#### المادة الثالثة والخمسون")
    end = md.find("#### المادة الرابعة والخمسون")
    assert start != -1 and end > start
    art53_md = md[start:end]
    assert "التعديل الأحدث" in art53_md
    assert "مائة وثمانين" in art53_md
    assert "تسعين" not in art53_md
    assert re.search(r"م/\s*46", art53_md) is None


def test_p2_vague_plural_amount_and_declarative_verbs():
    for vague in ("مئات الريالات", "بمئات الريالات", "بآلاف الريالات"):
        assert _brief._scenario_has_explicit_amount(vague) is False, vague
    for explicit in ("مئتي ريال", "بمئتي ريال", "خمسمائة ريال"):
        assert _brief._scenario_has_explicit_amount(explicit) is True, explicit

    assert "حدد" not in _brief._QUESTION_REQUEST_LEADERS
    assert "وضح" not in _brief._QUESTION_REQUEST_LEADERS
    for declarative in ("حدد العقد شروط الدفع", "وضح الطرفان الاتفاق"):
        assert _brief._is_question_like_clause(declarative) is False, declarative
    for request in (
        "أريد معرفة شروط القضايا التجارية",
        "اشرح شروط القضية التجارية",
        "اذكر حكم المادة",
    ):
        assert _brief._is_question_like_clause(request) is True, request


def test_readme_current_metrics_match_strict_evidence():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "version-0.8.6-blue" in readme
    assert "100% (66/66)" in readme
    assert "83.3% Top-1 / 100% Top-3" in readme
    assert "92.9% / 100%" in readme
    assert "نحو 31ms" in readme and "نحو 20ms" in readme
    for stale in ("84.85", "79.2% Top-1", "85.7%"):
        assert stale not in readme, stale
