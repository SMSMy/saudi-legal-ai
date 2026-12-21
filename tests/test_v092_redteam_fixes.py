"""
test_v092_redteam_fixes.py — regression locks for v0.9.2 red-team fixes (Slices 1 & 2).

Covers:
  1. T5-d: OOS practice-area guard (traffic, cybercrime/defamation/extortion,
     nationality/naturalization) + local cross-source vocab floor while keeping
     supported mixed queries («مرور الزمن», «حق المرور», agency nationality,
     labor dismissal for defamation) searchable.
  2. T8-b: unified `summary_after_stale_fallback` contract
     (`insufficient_evidence=True` when `quotes == []`) and zero raw internal
     status codes (`base_not_operative`, `needs_review`, `field_tested`,
     `unverified`) in user-facing prose across tools.
  3. T9-b: `corpus_envelope` preserves caller `as_of` while keeping `fetched_at`.
  4. T9-c: `get_legal_brief` validates `domain` explicitly and prioritizes
     statutory abstention (`not_yet_effective`) over generic OOS abstention.
  5. T12: `search_contract_risks` / `find_risks` uses word-boundary exact/stem
     matching, preserves underscore-joined tokens, excludes `clause_category`,
     and enforces term-coverage thresholds.
  6. T11: zero `TO VERIFY` / `base_not_operative` in `skills/*.md` and clean
     Markdown boundary truncation without dangling tokens (`- [`, `**`, `#`).
  7. T4-a / T4-b: `GlobalFTSIndex` (`source_id=None`) recovers long narrative
     and colloquial possessive queries while keeping all `T5-a..d` and long OOS
     traps fail-closed.
  8. T7-a / T7-c: diacritic-safe query tokenization, scoped probation extension
     rules, and `غاب` / `بسبب` handling put `labor-law/art-53` and `art-117` #1
     without breaking repeat-probation (`art-54`), sale-on-trial (`art-310`), or
     sick-termination (`art-82`).
"""
from __future__ import annotations

import re
from pathlib import Path

from saudi_legal_mcp import server
from saudi_legal_mcp.tools import _brief_renderer, _summary_search, arabic, catalog, fts
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    get_legal_article,
    search_legal_provision,
)
from saudi_legal_mcp.tools.search import find_risks
from saudi_legal_mcp.tools.skills import VALID_DOMAINS
from saudi_legal_mcp.tools.sources import read_source

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "saudi_legal_mcp" / "data" / "skills"
RAW_STATUS_CODES = (
    "base_not_operative",
    "amended_base_not_operative",
    "needs_review",
    "field_tested",
    "unverified",
)


def _assert_no_raw_status_codes(text: str, label: str) -> None:
    for code in RAW_STATUS_CODES:
        assert not re.search(rf"\b{re.escape(code)}\b", text or ""), (label, code)


def test_t5d_oos_traffic_cyber_nationality_abstain_and_mixed_stay_searchable():
    oos_cases = (
        ("ما غرامة قطع الإشارة الحمراء والقيادة بدون رخصة في نظام المرور؟", "commercial-dispute"),
        ("ما عقوبة السب والقذف والتشهير والابتزاز في نظام الجرائم المعلوماتية؟", "commercial-dispute"),
        ("ما شروط التجنس والحصول على الجنسية السعودية؟", "commercial-dispute"),
        ("كم مخالفة ساهر للتفحيط وعدم تجديد الاستمارة؟", "commercial-dispute"),
        ("ما شروط الفحص الدوري للسيارة؟", "commercial-dispute"),
    )
    for query, domain in oos_cases:
        res = build_legal_brief(query, domain=domain)
        assert res["insufficient_evidence"] is True, query
        assert res["quotes"] == [], query
        assert res["brief"] is None, query
        assert res["abstention_reason"] == "out_of_scope_no_legal_relevance", query

        global_res = search_legal_provision(query, None)
        assert global_res["insufficient_evidence"] is True, query
        assert global_res["quotes"] == [], query

    # Single-law traffic collocation guard must not leak commercial-courts articles.
    slp_traffic = search_legal_provision(
        "ما عقوبة قطع الإشارة الحمراء في نظام المرور؟", "commercial-courts"
    )
    assert slp_traffic["insufficient_evidence"] is True
    assert slp_traffic["quotes"] == []

    # Legitimate supported queries and mixed anchored queries remain searchable.
    for query, sid in (
        ("عدم سماع الدعوى بمرور الزمن", "civil-transactions-law"),
        ("حق المرور في الأرض المملوكة", "civil-transactions-law"),
    ):
        ok = search_legal_provision(query, sid)
        assert ok["insufficient_evidence"] is False, query
        assert ok["quotes"], query

    agency = build_legal_brief(
        "هل يشترط الجنسية السعودية في الوكالة التجارية؟",
        domain="commercial-dispute",
    )
    assert agency["insufficient_evidence"] is False
    assert agency["quotes"]

    labor_def = build_legal_brief(
        "شركة فصلت موظفاً بسبب قذف زميله",
        domain="labor-law-analysis",
    )
    assert labor_def["insufficient_evidence"] is False
    assert labor_def["quotes"]

    # Ensure paired commercial-agency anchors exist in Arabic guard helpers.
    assert arabic.has_supported_domain_anchor(
        arabic.tokenize_query("الوكالة التجارية")
    ) is True


def test_t8b_stale_fallback_contract_unified_and_no_raw_codes_in_prose():
    cases = (
        ("نص المادة 2 من نظام ضريبة القيمة المضافة", "vat-law", "2"),
        ("نص المادة 38 من نظام التأمينات الاجتماعية 1421", "gosi-law-1421", "38"),
        ("نص المادة 24 من نظام التعاملات الإلكترونية", "e-transactions-law", "24"),
    )
    for query, sid, art_num in cases:
        slp = search_legal_provision(query, sid)
        art = get_legal_article(sid, art_num)

        assert slp["retrieval_scope"] == "summary_after_stale_fallback"
        assert slp["quotes"] == []
        assert slp["insufficient_evidence"] is True
        assert art["insufficient_evidence"] is True
        assert art["quotes"] == []
        assert slp["text_origin"] == "hand_written_summary"
        assert slp["amendment_notices"]
        assert slp["status_banner"]["code"] == "amended_base_not_operative"

        _assert_no_raw_status_codes(slp.get("answer_markdown") or "", f"slp:{sid}")
        _assert_no_raw_status_codes(art.get("answer_markdown") or "", f"art:{sid}")
        _assert_no_raw_status_codes(
            (slp.get("status_banner") or {}).get("markdown") or "",
            f"banner:{sid}",
        )
        for notice in slp.get("amendment_notices") or []:
            _assert_no_raw_status_codes(notice.get("warning") or "", f"warn:{sid}")

    brief = build_legal_brief(
        "أتعاب المحاماة ومصاريف التقاضي في نزاع تجاري",
        domain="commercial-dispute",
    )
    _assert_no_raw_status_codes(brief.get("brief") or "", "brief")
    _assert_no_raw_status_codes(
        (brief.get("status_banner") or {}).get("markdown") or "",
        "brief_banner",
    )

    reg = server.get_regulation_source("vat-law")
    status = server.get_source_status("vat-law")
    _assert_no_raw_status_codes(reg.get("answer_markdown") or "", "reg:vat-law")
    _assert_no_raw_status_codes(
        (status.get("status_banner") or {}).get("markdown") or "",
        "status:vat-law",
    )


def test_t9b_corpus_envelope_preserves_caller_as_of():
    patents = get_legal_article("patents-utility-models-law", "9", as_of="2027-06-01")
    assert patents["as_of"] == "2027-06-01"
    assert patents["fetched_at"] and patents["fetched_at"] != "2027-06-01"
    assert patents["instrument_status"] == "in_force"
    assert patents["not_yet_effective"] is False

    designs_future = get_legal_article("designs-law", "1", as_of="2027-06-01")
    assert designs_future["as_of"] == "2027-06-01"
    assert designs_future["fetched_at"]

    designs_now = get_legal_article("designs-law", "1", as_of="2026-12-15")
    assert designs_now["as_of"] == "2026-12-15"
    assert designs_now["not_yet_effective"] is True


def test_t9c_brief_validates_domain_and_prioritizes_statutory_abstention():
    invalid = build_legal_brief(
        scenario="شروط تسجيل التصميم الصناعي",
        domain="intellectual-property",
        source_id="designs-law",
        require_in_force=True,
    )
    assert "error" in invalid
    assert invalid["valid_options"] == sorted(VALID_DOMAINS)
    assert invalid["insufficient_evidence"] is True
    assert invalid["brief"] is None
    assert invalid["quotes"] == []
    assert invalid["disclaimer"]

    valid = build_legal_brief(
        scenario="شروط تسجيل التصميم الصناعي",
        domain="contract-review",
        source_id="designs-law",
        require_in_force=True,
    )
    assert valid["insufficient_evidence"] is True
    assert valid["not_yet_effective"] is True
    assert valid["effective_on_iso"] == "2027-05-26"
    assert valid["abstention_reason"] == "not_yet_effective"
    assert valid["quotes"] == []


def test_t12_risk_search_word_boundary_underscore_and_coverage():
    bogus = find_risks(query="كلمة_غير_موجودة_اطلاقا")
    assert bogus["total_found"] == 0
    assert bogus["risks"] == []

    penalty = find_risks(query="شرط جزائي")
    assert penalty["total_found"] == 2
    assert all(
        "جزائي" in " ".join(str(r.get(k) or "") for k in ("clause_text", "risk_reason", "saudi_legal_note", "recommended_revision", "related_regulation"))
        for r in penalty["risks"]
    )

    indemn = find_risks(query="indemnification")
    assert indemn["total_found"] == 1
    assert "performance bond" not in (indemn["risks"][0].get("clause_text") or "").lower()

    three_term = find_risks(query="termination notice period")
    assert three_term["total_found"] >= 1
    for r in three_term["risks"]:
        blob = " ".join(
            str(r.get(k) or "").lower()
            for k in ("clause_text", "risk_reason", "saudi_legal_note", "recommended_revision", "related_regulation")
        )
        matched = sum(1 for tok in ("termination", "notice", "period") if re.search(rf"\b{tok}\b", blob))
        assert matched >= 2, (blob[:120], matched)


def test_t11_skills_clean_and_brief_truncation_clean_boundaries():
    skill_files = sorted(SKILLS_DIR.glob("*.md"))
    assert skill_files
    for path in skill_files:
        text = path.read_text(encoding="utf-8")
        assert "to verify" not in text.lower(), path.name
        assert "base_not_operative" not in text, path.name

    sample = "سطر تمهيدي مكتمل عن الالتزامات التعاقدية.\n- [ ] بند غير مكتمل طويل جداً يجب ألا يترك قوساً مفتوحاً"
    cut = _brief_renderer._truncate_clean_markdown(sample, 52)
    assert len(cut) <= 52
    assert not cut.rstrip("…").endswith(("- [", "[", "-", "**", "`"))
    assert cut.endswith("…")

    heading_sample = "محتوى أول واضح وكامل.\n### عنوان يتيم في نهاية المقطع بدون متن بعده"
    cut_h = _brief_renderer._truncate_clean_markdown(heading_sample, 45)
    assert "###" not in cut_h
    assert len(cut_h) <= 45

    bold_sample = "نص تعاقدي واضح مع **عبارة مهمة جدا طويلة لم تكتمل"
    cut_b = _brief_renderer._truncate_clean_markdown(bold_sample, 34)
    assert cut_b.count("**") % 2 == 0
    assert len(cut_b) <= 34

    brief = build_legal_brief(
        "أتعاب المحاماة ومصاريف التقاضي في نزاع تجاري بين مؤسسة وشركة بمبلغ 50000 ريال",
        domain="commercial-dispute",
    )
    body = brief.get("brief") or ""
    assert not re.search(r"-\s*\[\s*…", body)
    assert not body.rstrip().endswith(("- [", "[", "**"))


def test_t4_global_long_and_colloquial_queries_recover_while_oos_stay_blocked():
    t4a = search_legal_provision(
        "شركة لديها نزاع مع مقاول بخصوص تسوية ودية قبل إقامة الدعوى التجارية، هل تغني عن الإخطار؟",
        None,
    )
    assert t4a["insufficient_evidence"] is False
    t4a_ids = [q["id"] for q in t4a["quotes"]]
    assert t4a_ids[0] == "commercial-courts-exec-reg/art-71", t4a_ids
    assert "commercial-courts-exec-reg/art-71" in t4a_ids[:2]

    t4b = search_legal_provision(
        "صاحب المحل طردني من شغلي فجأة بدون سبب وباقي في عقدي المحدد خمس شهور، كم تعويضي؟",
        None,
    )
    assert t4b["insufficient_evidence"] is False
    t4b_ids = [q["id"] for q in t4b["quotes"]]
    assert t4b_ids[0] == "labor-law/art-77", t4b_ids

    for oos_query in (
        "ما هي أحكام الطلاق والخلع والحضانة والنفقة في نظام الأحوال الشخصية؟",
        "ما عقوبة القتل العمد والقصاص والدية في الشريعة والنظام الجنائي؟",
        "ما هي عقوبة جريمة التشهير والابتزاز في نظام مكافحة جرائم المعلوماتية؟",
        "ما غرامة قطع الإشارة الحمراء والقيادة بدون رخصة في نظام المرور؟",
        "فاتورة المياه والإنترنت المنزلي متأخرة من أربع سنوات هل تسقط تلقائياً؟",
        "شروط وأحكام حجز تذاكر السفر السياحية وتعديل موعد الفندق",
        "شروط وأحكام تغيير زيت محرك السيارة وصيانة الفرامل الدورية",
        "طريقة تخمير عجينة البيتزا الإيطالية وحرارة الفرن المناسبة",
        "شروط وضوابط التسجيل في برنامج حساب المواطن واستحقاق الدعم الشهري للأسرة ذات الدخل المحدود",
        "هل يجوز سحب رخصة الطيران التجاري عند مخالفة قواعد السلامة الجوية في المطارات الدولية؟",
        "أحكام وضوابط الابتعاث الخارجي والمنح الدراسية للطلاب في الجامعات الحكومية والخاصة",
    ):
        res = search_legal_provision(oos_query, None)
        assert res["insufficient_evidence"] is True, (oos_query, res.get("quotes"))
        assert res["quotes"] == [], (oos_query, res.get("quotes"))

    # Possessive `-ي` guard checks (definite adjectives, alif maqsura, dual-oblique).
    for skip_word in ("المكاني", "الدولي", "المنزلي", "انهى", "مضى", "دعوى", "مائتي", "مئتي"):
        assert fts._possessive_ya_base(skip_word) is None, skip_word
    assert fts._possessive_ya_base("عقدي") == "عقد"
    assert fts._possessive_ya_base("تعويضي") == "تعويض"


def test_t7_probation_extension_and_sick_leave_ranking_without_regressions():
    tokens = arabic.tokenize_query("وقّعت عقد عمل جديد")
    assert "وقعت" in tokens
    assert "وق" not in tokens and "عت" not in tokens

    t7a_q = "وقّعت عقد عمل جديد ووضعوا لي شرط تجربة أربعة شهور، هل يحق لصاحب العمل تمديدها إلى ستة شهور؟"
    t7a_brief = build_legal_brief(t7a_q, domain="labor-law-analysis")
    assert t7a_brief["insufficient_evidence"] is False
    assert t7a_brief["quotes"][0]["id"] == "labor-law/art-53", [q["id"] for q in t7a_brief["quotes"]]

    t7a_slp = search_legal_provision(t7a_q, "labor-law")
    assert t7a_slp["quotes"][0]["id"] == "labor-law/art-53", [q["id"] for q in t7a_slp["quotes"]]

    repeat_q = "هل يجوز وضع العامل تحت فترة تجربة مرة أخرى؟"
    assert search_legal_provision(repeat_q, "labor-law")["quotes"][0]["id"] == "labor-law/art-54"
    assert build_legal_brief(repeat_q, domain="labor-law-analysis")["quotes"][0]["id"] == "labor-law/art-54"

    sale_trial = search_legal_provision(
        "ما هو الحكم إذا كان المشتري يشترط تجربة السلعة المبيعة قبل لزوم البيع ومدة الفسخ؟",
        None,
    )
    assert sale_trial["quotes"][0]["id"] == "civil-transactions-law/art-310"

    t7c_slp = search_legal_provision(
        "الموظف غاب بسبب مرض شهرين ونصف خلال فترة العمل، كم يستحق من أجره؟",
        "labor-law",
    )
    assert t7c_slp["quotes"][0]["id"] == "labor-law/art-117", [q["id"] for q in t7c_slp["quotes"]]

    sick_term = search_legal_provision(
        "هل يجوز لصاحب العمل فصل الموظف بسبب المرض؟",
        "labor-law",
    )
    assert sick_term["quotes"][0]["id"] == "labor-law/art-82", [q["id"] for q in sick_term["quotes"]]


def test_t8a_vat_coverage_gap_disclosed_and_validated(monkeypatch):
    gaps = catalog.coverage_gaps_for_source("vat-law")
    assert len(gaps) == 1
    assert gaps[0]["gap_id"] == "vat-exec-regulations"
    assert gaps[0]["status"] == "zatca_pdf_bidi_blocked"
    assert catalog.validate_catalog() == []

    # validate_catalog rejects non-list and unknown related_sources entries.
    live_data = catalog.load_catalog()
    bad_non_list = {
        **live_data,
        "skill_gaps": [{**live_data["skill_gaps"][0], "related_sources": "vat-law"}],
    }
    monkeypatch.setattr(catalog, "load_catalog", lambda: bad_non_list)
    errs_non_list = catalog.validate_catalog()
    assert any("related_sources must be a list" in e for e in errs_non_list), errs_non_list

    bad_unknown = {
        **live_data,
        "skill_gaps": [{**live_data["skill_gaps"][0], "related_sources": ["nonexistent-law-id"]}],
    }
    monkeypatch.setattr(catalog, "load_catalog", lambda: bad_unknown)
    errs_unknown = catalog.validate_catalog()
    assert any("nonexistent-law-id" in e for e in errs_unknown), errs_unknown
    monkeypatch.undo()

    for inc in (False, True):
        src = read_source("vat-law", include_content=inc)
        assert [g["gap_id"] for g in src["coverage_gaps"]] == ["vat-exec-regulations"]
        md = src["answer_markdown"]
        assert "اللائحة التنفيذية لنظام ضريبة القيمة المضافة" in md
        assert "vat-exec-regulations" in md
        assert "zatca_pdf_bidi_blocked" not in md
        assert md.count("فجوات التغطية المعروفة") == 1

    slp = search_legal_provision("نسبة ضريبة القيمة المضافة", source_id="vat-law")
    assert slp["quotes"]
    assert [g["gap_id"] for g in slp["coverage_gaps"]] == ["vat-exec-regulations"]
    assert "vat-exec-regulations" in slp["answer_markdown"]
    assert "اللائحة التنفيذية لنظام ضريبة القيمة المضافة" in slp["answer_markdown"]
    assert "zatca_pdf_bidi_blocked" not in slp["answer_markdown"]

    gslp = search_legal_provision(
        "نسبة ضريبة القيمة المضافة التوريدات الخاضعة للضريبة",
        source_id=None,
    )
    assert any(q.get("source_id") == "vat-law" for q in gslp["quotes"])
    assert [g["gap_id"] for g in gslp["coverage_gaps"]] == ["vat-exec-regulations"]
    assert "vat-exec-regulations" in gslp["answer_markdown"]
    assert "اللائحة التنفيذية لنظام ضريبة القيمة المضافة" in gslp["answer_markdown"]
    assert "zatca_pdf_bidi_blocked" not in gslp["answer_markdown"]

    brief = build_legal_brief(
        "نسبة ضريبة القيمة المضافة",
        domain="compliance-check",
        source_id="vat-law",
    )
    assert brief["insufficient_evidence"] is False
    assert [g["gap_id"] for g in brief["coverage_gaps"]] == ["vat-exec-regulations"]
    brief_md = brief.get("brief") or ""
    assert "vat-exec-regulations" in brief_md
    assert "اللائحة التنفيذية لنظام ضريبة القيمة المضافة" in brief_md
    assert "zatca_pdf_bidi_blocked" not in brief_md

    abstain_brief = build_legal_brief(
        "نص المادة 2 من نظام ضريبة القيمة المضافة",
        domain="compliance-check",
        source_id="vat-law",
    )
    assert abstain_brief["insufficient_evidence"] is True
    assert [g["gap_id"] for g in abstain_brief["coverage_gaps"]] == ["vat-exec-regulations"]


def test_t11_no_dangling_markdown_or_midword_arabic_cuts():
    # Pre-truncated inputs (len <= max_chars) are cleaned WITHOUT appending `…`.
    for raw, expected in (
        ("سطر مكتمل.\n- [", "سطر مكتمل."),
        ("سطر مكتمل.\n- [ ]", "سطر مكتمل."),
        ("ملاحظة مهمة مع **", "ملاحظة مهمة مع"),
        ("مقدمة واضحة\n| أ | ب\n| ع | غ", "مقدمة واضحة"),
    ):
        cleaned = _brief_renderer._truncate_clean_markdown(raw, 200)
        assert cleaned == expected, (raw, cleaned)
        assert "…" not in cleaned

    # Arabic word is never sliced mid-word.
    word_sample = "قواعد تطبيق النظام التجاري السعودي في المحاكم"
    cut_word = _brief_renderer._truncate_clean_markdown(word_sample, 11)
    assert "تطبي…" not in cut_word
    assert cut_word.endswith("…")
    assert cut_word[:-1] == "قواعد"

    # `_extract_relevant_skill_excerpt` strips dangling Markdown markers too.
    excerpt = _summary_search._extract_relevant_skill_excerpt(
        "# القسم الأول\nتوضيح بشأن المنازعات التجارية.\n- [",
        "نزاع تجاري",
        budget=400,
    )
    assert not excerpt.rstrip().endswith(("- [", "[", "- [ ]"))

    # Real `commercial-dispute` brief has zero dangling `- [` or mid-word `تطبي…`.
    brief = build_legal_brief(
        "نزاع تجاري بين شركتين حول تطبيق أحكام الاختصاص في المحكمة التجارية",
        domain="commercial-dispute",
    )
    body = brief.get("brief") or ""
    assert brief["insufficient_evidence"] is False
    assert not re.search(r"(?m)^\s*[-*+]\s*\[\s*$", body)
    assert not re.search(r"-\s*\[\s*…", body)
    assert "تطبي…" not in body
    # Every ellipsis immediately following an Arabic word in quotes must end a full token.
    for q in brief.get("quotes") or []:
        full_tokens = set(re.findall(r"[\u0600-\u06FF]+", q.get("text") or ""))
        blk = _brief_renderer._format_quote_block(q, max_text_chars=240)
        for m in re.finditer(r"([\u0600-\u06FF]+)…" , blk):
            assert m.group(1) in full_tokens, (m.group(0), blk)
