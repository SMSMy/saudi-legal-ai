"""
test_v083_guardrails.py — v0.8.3 anti-overfitting, scoped contextual rules,
relative dominance pruning, brief fact helpers, and Layer-3 adversarial traps.

Locks the pre-release audit fixes:
  1. Contextual rules are scoped/inhibited and use lemma-level cues (no literal
     «عملائها»/«هوياتهم» or «ماديه/معنويه» overfitting); «كـ» proclitic and
     short conjunction stems are handled generally in FTS.
  2. Relative dominance pruning tolerates extra noise words.
  3. Anti-hijack queries keep their governing articles (spatial/international
     jurisdiction, Supreme Court circuit, PDPL penalty vs breach notification,
     legal-profession fees).
  4. Brief fact helpers cover amount formats, dual/repeated commercial parties,
     consumer suppression, one-sentence multi-question detection, and negative
     «ما» disambiguation.
  5. Out-of-scope practice-area traps abstain (personal status + fees cues,
     household utility bill + years cue, criminal theft + compensation).
  6. Explicit-`source_id` briefs filter zero-quote paired sources from
     `sources_consulted`.
"""
from __future__ import annotations

from saudi_legal_mcp.tools import _brief
from saudi_legal_mcp.tools.arabic import (
    CONTEXTUAL_QUERY_EXPANSION_INHIBITORS,
    CONTEXTUAL_QUERY_EXPANSION_SCOPES,
    QUERY_TERM_EXPANSIONS,
    UNSUPPORTED_PRACTICE_AREAS,
)
from saudi_legal_mcp.tools.fts import (
    _apply_contextual_query_expansions,
    _context_term_variants,
    expand_query_term,
    tokenize_query,
)
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

COMMERCIAL_SCOPE = frozenset({"محاكم", "محكمه", "تجاريه", "تجاري"})
PDPL_SCOPE = frozenset({"بيانات", "شخصيه"})
LEGAL_PROF_SCOPE = frozenset({"نظام", "محاماه"})
COURT_COSTS_SCOPE = frozenset({"نظام", "تكاليف", "قضائيه"})

SHIPMENT_SCENARIO = (
    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
    "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية. "
    "وفازت المؤسسة على الشركة. "
    "السؤال: علماً أن المبلغ 5600 ريال. "
    "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
)


def _extras(query: str, scope: frozenset[str]) -> list[str]:
    terms = tokenize_query(query)
    expanded = _apply_contextual_query_expansions(
        list(terms), corpus_scope_keys=scope
    )
    return expanded[len(terms):]


def test_contextual_rules_are_scoped_and_inhibited():
    cost_query = "مصاريف الدعوى وأتعاب المحاماة بعد الحكم النهائي"
    commercial_adds = _extras(cost_query, COMMERCIAL_SCOPE)
    assert commercial_adds == ["تقاضي", "تعويض", "اضرار"]
    # Other instruments must not receive commercial-court fee vocabulary.
    assert _extras(cost_query, LEGAL_PROF_SCOPE) == []
    assert _extras(cost_query, COURT_COSTS_SCOPE) == []
    # Family/criminal intent inhibits the commercial fee rule even in-scope.
    assert _extras(cost_query + " طلاق وحضانة", COMMERCIAL_SCOPE) == []
    assert _extras(cost_query + " جريمة سرقة", COMMERCIAL_SCOPE) == []

    breach_query = "اخترق هاكر قاعدة عملائها وتسربت أرقام هوياتهم"
    assert _extras(breach_query, PDPL_SCOPE) == [
        "تشعر", "جهه", "تحكم", "بيانات", "شخصيه",
    ]
    assert _extras(breach_query, COMMERCIAL_SCOPE) == []
    # Penalty intent inhibits breach-notification expansion.
    assert _extras(
        "ما عقوبة اختراق قاعدة بيانات عملاء شركة ونشر سجلاتهم الصحية أو الائتمانية بقصد الإضرار؟",
        PDPL_SCOPE,
    ) == []
    # Identity numbers are personal data, not sensitive data (PDPL Art 1).
    assert "حساسه" not in QUERY_TERM_EXPANSIONS.get("هويات", frozenset())
    assert "حساسه" not in expand_query_term("هويات")

    jurisdiction_query = "اختصاص المحكمة التجارية"
    assert _extras(jurisdiction_query, COMMERCIAL_SCOPE) == [
        "منازعات", "تاجر", "عقود", "افلاس",
    ]
    assert _extras(jurisdiction_query, PDPL_SCOPE) == []
    for qualifier in ("المكاني", "الدولي", "الاستئناف", "النوعي", "العليا"):
        assert _extras(f"{jurisdiction_query} {qualifier}", COMMERCIAL_SCOPE) == []

    # Lemma-level cue matching handles attached pronouns (no literal overfit).
    assert "عملاء" in _context_term_variants("عملائها")
    assert "هويات" in _context_term_variants("هوياتهم")
    assert "اضرار" not in _extras(
        "مصاريف دعوى طلاق وحضانة بعد صدور الحكم النهائي", COMMERCIAL_SCOPE
    )
    # Every contextual addition must be an ordered tuple (hash-seed stable).
    for additions in CONTEXTUAL_QUERY_EXPANSION_INHIBITORS:
        assert isinstance(additions, tuple)
    for additions in CONTEXTUAL_QUERY_EXPANSION_SCOPES:
        assert isinstance(additions, tuple)


def test_proclitic_kaf_and_short_conjunction_stem_expansions():
    from saudi_legal_mcp.tools.fts import _apply_contextual_query_expansions

    assert "كاثبات" not in QUERY_TERM_EXPANSIONS
    assert "اثبات" in expand_query_term("كاثبات")
    assert "نشر" in expand_query_term("ونشر")
    assert "افصح" in expand_query_term("ونشر")
    assert "تسريب" in expand_query_term("وتسربت")
    # Rule metadata and unsupported areas stay always-on tuple/frozenset types.
    assert isinstance(UNSUPPORTED_PRACTICE_AREAS, tuple)
    assert all(isinstance(a, frozenset) for a in UNSUPPORTED_PRACTICE_AREAS)
    assert callable(_apply_contextual_query_expansions)


def test_relative_dominance_pruning_with_noise_words():
    base = search_legal_provision("اختصاص المحكمة التجارية", "commercial-courts")
    assert [q["id"] for q in base["quotes"]] == ["commercial-courts/art-16"]

    for noisy in (
        "اختصاص المحكمة التجارية في السعودية حاليًا",
        "اختصاص المحاكم التجارية حاليًا",
    ):
        res = search_legal_provision(noisy, "commercial-courts")
        ids = [q["id"] for q in res["quotes"]]
        assert ids == ["commercial-courts/art-16"], (noisy, ids)
        dropped = res.get("dropped_unanchored_quotes") or []
        assert "15" in dropped and "3" in dropped, (noisy, dropped)


def test_anti_hijack_queries_keep_governing_articles():
    spatial = search_legal_provision(
        "الاختصاص المكاني للمحكمة التجارية", "commercial-courts"
    )
    assert spatial["quotes"][0]["id"] == "commercial-courts/art-17"

    intl = search_legal_provision(
        "الاختصاص الدولي للمحاكم التجارية", "commercial-courts"
    )
    assert intl["quotes"][0]["id"] == "commercial-courts/art-15"

    supreme = search_legal_provision(
        "ما اختصاص الدائرة التجارية في المحكمة العليا بالنظر في الاعتراضات؟",
        "commercial-courts",
    )
    assert supreme["quotes"][0]["id"] == "commercial-courts/art-88"

    appeal = search_legal_provision(
        "اختصاص الاستئناف التجاري", "commercial-courts"
    )
    assert appeal["quotes"] and appeal["quotes"][0]["id"] != "commercial-courts/art-16"

    penalty = search_legal_provision(
        "ما عقوبة اختراق قاعدة بيانات عملاء شركة ونشر سجلاتهم الصحية أو الائتمانية بقصد الإضرار؟",
        "pdpl",
    )
    assert penalty["quotes"][0]["id"] == "pdpl/art-35"

    fees = search_legal_provision(
        "كيف تقدر أتعاب المحاماة إذا اختلف المحامي وموكله بعد صدور الحكم؟",
        "legal-profession-law",
    )
    assert fees["quotes"][0]["id"] == "legal-profession-law/art-26"
    assert all(
        q["id"].startswith("legal-profession-law/") for q in fees["quotes"]
    )


def test_brief_fact_helpers_amount_parties_and_multi_question():
    for text in (
        "المبلغ 5,600 ريال",
        "المبلغ ٥٬٦٠٠ ريال",
        "المبلغ ٥٦٠٠ ر.س",
        "المبلغ 5600 SAR",
        "خمسة آلاف ريال",
        "المبلغ ألف ريال",
        "المبلغ ألفين ريال",
        "ثلاثة ملايين ريال",
    ):
        assert _brief._scenario_has_explicit_amount(text) is True, text
    for text in (
        "المبلغ 5600",
        "المبلغ ما دفعه المدين",
        "تأخر الراتب 6 سنوات",
        "نظام الشركات",
        "بآلاف الريالات",
        "بملايين الريالات",
        "بمليارات الريالات",
        "آلاف الريالات",
    ):
        assert _brief._scenario_has_explicit_amount(text) is False, text

    for text in (
        "القضية بين مؤسسة وشركة",
        "القضية بين منشأة وشركة",
        "نزاع بين منشأتين",
        "بين شركتين على عقد توريد",
        "شركة ضد شركة",
        "نزاع بين تاجرين",
        SHIPMENT_SCENARIO,
    ):
        assert _brief._scenario_mentions_commercial_parties(text) is True, text
    for text in (
        "أنا مستهلك اشتريت من شركة ومؤسسة",
        "وفق نظام الشركات",
        "شركتي تعمل في التوصيل وعندي نزاع مع عميل",
        "نشر منشورين على المنصة",
        "منشور تجاري",
        "منشأ النزاع",
    ):
        assert _brief._scenario_mentions_commercial_parties(text) is False, text

    assert _brief._is_multi_question_scenario(
        [], scenario="متى تكون القضية تجارية وهل أستطيع طلب أتعاب المحاماة؟"
    ) is True
    assert _brief._is_multi_question_scenario(
        [], scenario="المبلغ ما دفع المبلغ وما أعرف شروط النزاع"
    ) is False
    assert _brief._is_multi_question_scenario(
        [],
        scenario="لا أعلم إذا كان الحكم نهائيًا أم ما زال قابلًا للاستئناف، "
        "وهل تشمل المطالبة التعويض عن أتعاب المحاماة؟",
    ) is False
    assert _brief._is_multi_question_scenario(
        [], scenario="ما هي شروط فسخ العقد؟"
    ) is False


def test_out_of_scope_practice_traps_abstain():
    for query in (
        "مصاريف دعوى طلاق وحضانة بعد صدور الحكم النهائي",
        "فاتورة كهرباء بيتي متأخرة 6 سنوات هل تسقط؟",
        "حكم قضائي في جريمة سرقة ومطالبة بالتعويض",
    ):
        res = search_legal_provision(query, "commercial-courts")
        assert res.get("quotes") == [], (query, res.get("quotes"))
        assert res.get("insufficient_evidence") is True, query

        brief = build_legal_brief(query, domain="commercial-dispute")
        assert brief["insufficient_evidence"] is True, query
        assert brief["quotes"] == [], query
        assert brief["abstention_reason"] == "out_of_scope_no_legal_relevance", query

    # Mixing an unsupported practice with neutral relief vocabulary still trips
    # the guard; a real supported domain anchor keeps the query searchable.
    assert _brief._is_out_of_scope_practice_query(
        "حكم قضائي في جريمة سرقة ومطالبة بالتعويض"
    ) is True
    assert _brief._is_out_of_scope_practice_query(
        "شركة تبيع منتجات أطفال"
    ) is False
    assert _brief._is_out_of_scope_practice_query(
        "فصلني من العمل دون إنذار"
    ) is False


def test_colloquial_stale_and_deferred_traps_stay_safe():
    # Consolidated HRSD M/44 labor-law Arts 53 & 75 are now directly quotable.
    probation = search_legal_provision(
        "كم مدة فترة التجربة المسموح بها للموظف الجديد في عقد العمل؟",
        "labor-law",
    )
    assert probation["retrieval_scope"] == "verbatim_corpus"
    assert any(
        q.get("id") == "labor-law/art-53" and "مائة وثمانين" in (q.get("text") or "")
        for q in probation["quotes"]
    )

    notice = search_legal_provision(
        "إذا انهى صاحب العمل عقد عمل غير محدد المدة، كم مدة الإشعار المطلوبة؟",
        "labor-law",
    )
    assert notice["retrieval_scope"] == "verbatim_corpus"
    assert any(
        q.get("id") == "labor-law/art-75"
        and "ثلاثين" in (q.get("text") or "")
        and "ستين" in (q.get("text") or "")
        for q in notice["quotes"]
    )

    # Remaining BOE non-consolidated law still isolates base_not_operative.
    vat_stale = search_legal_provision(
        "نص المادة 2 من نظام ضريبة القيمة المضافة",
        "vat-law",
    )
    assert vat_stale["quotes"] == []
    assert any(
        n.get("article_id") == "vat-law/art-2"
        and n.get("is_consolidated") is False
        for n in vat_stale.get("amendment_notices") or []
    )

    deferred = search_legal_provision(
        "تسجيل التصميم الصناعي وحمايته النظامية",
        "designs-law",
        require_in_force=True,
        as_of="2026-12-15",
    )
    assert deferred["quotes"] == []
    assert deferred["not_yet_effective"] is True
    assert deferred["insufficient_evidence"] is True


def test_verify_release_holdout_gate_locks_safety_and_abstention_only():
    import scripts.verify_release as vr

    source = (vr.REPO_ROOT / "scripts" / "verify_release.py").read_text(
        encoding="utf-8"
    )
    assert "holdout_cases.json" in source
    assert vr.HOLDOUT_CASES_PATH == (
        vr.REPO_ROOT / "evals" / "strict" / "holdout_cases.json"
    )

    # Safety + abstention invariants pass even when overall pass-rate < 100%.
    safe_but_imperfect = {
        "stale_text_leak_count": 0,
        "deferred_in_force_leak_count": 0,
        "citation_honesty_rate": 1.0,
        "abstention_false_quote_count": 0,
        "abstention_accuracy": 1.0,
        "overall_strict_pass_rate": 0.5,
    }
    assert vr._holdout_gate_failures(safe_but_imperfect) == []

    for key, bad_value, expected in (
        ("stale_text_leak_count", 1, "stale_text_leak_count"),
        ("deferred_in_force_leak_count", 1, "deferred_in_force_leak_count"),
        ("citation_honesty_rate", 0.99, "citation_honesty_rate"),
        ("abstention_false_quote_count", 1, "abstention_false_quote_count"),
        ("abstention_accuracy", 0.75, "abstention_accuracy"),
    ):
        metrics = dict(safe_but_imperfect)
        metrics[key] = bad_value
        failures = vr._holdout_gate_failures(metrics)
        assert any(expected in failure for failure in failures), (key, failures)


def test_explicit_source_brief_filters_zero_quote_sources(monkeypatch):
    def keep_top_only(scored_quotes, *args, **kwargs):
        return [max(scored_quotes, key=lambda item: (item[0], -item[1]))]

    monkeypatch.setattr(_brief, "_select_focused_brief_quotes", keep_top_only)
    res = build_legal_brief(
        SHIPMENT_SCENARIO,
        domain="commercial-dispute",
        source_id="commercial-courts",
    )
    assert len(res["quotes"]) == 1
    assert res["sources_consulted"], res
    quote_counts = {}
    for q in res["quotes"]:
        sid = str(q.get("source_id") or "")
        quote_counts[sid] = quote_counts.get(sid, 0) + 1
    for src in res["sources_consulted"]:
        assert src["quotes_count"] > 0, src
        assert src["quotes_count"] == quote_counts.get(src["source_id"], 0), src
