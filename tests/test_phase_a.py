"""
test_phase_a.py — Phase A acceptance (plan 9, المرحلة أ).

Covers:
  1. text_status tagging for amended rows + no official quoting of 53/75.
  2. Unified ranking (3.2): 295/296/297 top-3, no 31/120/144 hijack.
  3. Commercial courts م24 summary + build_legal_brief gate.
  4. Skill-alone abstention gate.

Golden values below are TEMPORARY until a licensed reviewer confirms them
(plan 2.4/7); they are used for negative testing (reject the old) rather
than proving the new operative text.
"""
from __future__ import annotations

from saudi_legal_mcp.tools.corpus import get_article, iter_articles, search_articles
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    find_legal_provision,
    search_legal_provision,
)


# ── 1. consolidated labor-law (53/75) + remaining BOE stale isolation ───────

def test_labor_53_consolidated_operative_m44():
    a = get_article("labor-law", "53")
    assert a is not None
    assert a.get("status") == "in_force"
    assert a.get("text_status") == "operative"
    assert "مائة وثمانين" in a.get("text", "")
    assert "تسعين يوم" not in a.get("text", "")


def test_labor_75_consolidated_operative_m44():
    a = get_article("labor-law", "75")
    assert a is not None
    assert a.get("status") == "in_force"
    assert a.get("text_status") == "operative"
    assert "ثلاثين" in a.get("text", "") and "ستين" in a.get("text", "")


def test_consolidated_53_75_quoted_and_remaining_boe_stale_never_quoted():
    """Consolidated Labor Arts 53/75 quote verbatim as operative; remaining
    BOE base_not_operative rows (vat-law Art 2, gosi-law-1421 Art 38) never do."""
    r53 = search_legal_provision("ما الحد الأقصى لفترة التجربة في نظام العمل", "labor-law")
    assert r53["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "53" and "مائة وثمانين" in (q.get("text") or "") for q in r53.get("quotes", []))

    r75 = search_legal_provision("كم مدة إشعار إنهاء عقد العمل غير محدد المدة", "labor-law")
    assert r75["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "75" for q in r75.get("quotes", []))

    for sid, query, stale_num in (
        ("vat-law", "نص المادة 2 من نظام ضريبة القيمة المضافة", "2"),
        ("gosi-law-1421", "نص المادة 38 من نظام التأمينات الاجتماعية 1421", "38"),
    ):
        result = search_legal_provision(query, sid)
        for quote in result.get("quotes", []):
            assert quote.get("article") != stale_num, (
                f"stale article {sid}/{stale_num} quoted as operative"
            )
            assert quote.get("text_status") != "base_not_operative"
        hinted = search_articles(query, sid, limit=3, article_hints=[stale_num])
        assert [a.get("article") for a in hinted if a.get("article") == stale_num] == []


def test_all_amended_rows_are_tagged_base_not_operative():
    for source_id in (
        "labor-law", "pdpl", "vat-law", "gosi-law-1421",
        "commercial-agency-law", "e-transactions-law", "saned-law",
    ):
        for article in iter_articles(source_id):
            if article.get("status") == "amended":
                assert article.get("text_status") == "base_not_operative", (
                    f"{source_id} art-{article.get('article')}"
                )
            elif article.get("status") in ("in_force", "added"):
                assert article.get("text_status") == "operative", (
                    f"{source_id} art-{article.get('article')}"
                )


# ── 2. Unified ranking (plan 3.2/3.3) ───────────────────────────────────────

def test_added_articles_have_no_later_amendment():
    """Q1 guard (review): an added row is operative only while its history
    holds no later-dated operation.  All recorded ops must share a single
    decree date (audited 2026-11-23: labor 11/131/233/234/235/242 each carry
    one addition decree only).  A future ingest that appends a later-dated
    op to an added row fails loudly here instead of silently quoting stale
    text as operative."""
    from saudi_legal_mcp.tools.corpus import load_corpus_file
    for stem in ("labor-law", "pdpl"):
        corpus = load_corpus_file(stem)
        assert corpus, stem
        for article in corpus.get("articles", []):
            if article.get("status") == "added":
                dates = {i.get("date") for i in article.get("amendment_instruments", [])}
                assert len(dates) <= 1, (
                    f"{stem} art-{article.get('article')}: ops span {sorted(dates)} — "
                    "retag base_not_operative"
                )


def test_civil_template_query_returns_295_296_297():
    """Shared limitation template must rank the whole section first."""
    query = "لا تسمع الدعوى على المنكر بانقضاء"
    got = [a.get("article") for a in search_articles(query, "civil-transactions-law", limit=3)]
    assert got == ["295", "296", "297"]


def test_civil_ten_year_query_has_295_and_no_hint_hijack():
    """Reported failure: hints 31/120/144 occupied all seats (limit=3)."""
    query = "متى لا تسمع الدعوى على المنكر في الحقوق بعد عشر سنوات ومتى ينقضي الحق بالتقادم المدني"
    result = search_legal_provision(query, "civil-transactions-law")
    top = [s.get("article") for s in result.get("matched_sections", [])][:3]
    assert "295" in top
    assert not {"31", "120", "144"} & set(top)


def test_commercial_courts_ranking_not_structure_only():
    """A limitation query must surface the م24 section, not court structure."""
    result = find_legal_provision("مدة عدم سماع الدعوى التجارية", "commercial-courts")
    assert result.get("insufficient_evidence") is False
    bodies = " ".join(s.get("body", "") for s in result.get("matched_sections", []))
    assert "خمس" in bodies


# ── 3. م24 summary + brief gate (plan 4.3/5) ────────────────────────────────

def test_commercial_m24_summary_is_hand_written_not_verbatim():
    result = find_legal_provision("مدة عدم سماع الدعوى التجارية خمس سنوات", "commercial-courts")
    assert result.get("insufficient_evidence") is False
    assert result.get("text_origin") == "hand_written_summary"
    assert result.get("quotes") == []
    bodies = " ".join(s.get("body", "") for s in result.get("matched_sections", []))
    assert "خمس سنوات" in bodies
    assert "المادة 24" in bodies or "مادة 24" in bodies
    assert "إقرار" in bodies or "عذر" in bodies
    for section in result.get("matched_sections", []):
        assert section.get("text_origin") == "hand_written_summary"


def test_build_legal_brief_commercial_gives_five_years_or_abstains():
    result = build_legal_brief(
        scenario="ما مدة عدم سماع الدعوى التجارية من تاريخ نشوء الحق؟",
        domain="commercial-dispute",
        source_id="commercial-courts",
    )
    if result.get("insufficient_evidence"):
        assert result.get("brief") is None
    else:
        brief = result.get("brief") or ""
        assert "خمس" in brief
        assert "إقرار" in brief or "عذر" in brief


def test_stale_wins_falls_back_to_summary_with_notice():
    """Remaining BOE non-consolidated law (vat-law Art 2): stale outscores
    every quotable row → summary fallback with amendment notice, quotes == []."""
    result = search_legal_provision(
        "نص المادة 2 من نظام ضريبة القيمة المضافة", "vat-law"
    )
    assert result.get("retrieval_scope") == "summary_after_stale_fallback"
    notices = result.get("amendment_notices", [])
    assert [n.get("article") for n in notices] and "2" in [n.get("article") for n in notices]
    assert [q.get("article") for q in result.get("quotes", [])] == []


def test_notice_query_falls_back_with_notice_gosi_38():
    result = search_legal_provision(
        "نص المادة 38 من نظام التأمينات الاجتماعية 1421",
        "gosi-law-1421",
    )
    assert result.get("retrieval_scope") == "summary_after_stale_fallback"
    assert "38" in [n.get("article") for n in result.get("amendment_notices", [])]
    assert [q.get("article") for q in result.get("quotes", [])] == []


def test_tie_keeps_corpus_without_notices():
    """EOSB: operative 84 quoted directly without amendment notices."""
    result = search_legal_provision("كيف تحسب مكافأة نهاية الخدمة؟", "labor-law")
    assert result.get("retrieval_scope") == "verbatim_corpus"
    assert "84" in [q.get("article") for q in result.get("quotes", [])]
    assert result.get("amendment_notices", []) == []


def test_brief_carries_amendment_notice_not_stale_quote():
    result = build_legal_brief(
        scenario="معاش التقاعد المادة 38",
        domain="labor-law-analysis",
        source_id="gosi-law-1421",
    )
    assert result.get("insufficient_evidence") is True
    assert result.get("brief") is None
    assert result.get("quotes") == []
    assert result.get("abstention_reason") == "amended_base_not_operative"
    assert (result.get("status_banner") or {}).get("code") == "amended_base_not_operative"
    assert "38" in [n.get("article") for n in result.get("amendment_notices", [])]


def test_skill_alone_does_not_cancel_statutory_insufficient():
    """Plan 4.2: generic skill text is not evidence for a statutory ruling."""
    result = build_legal_brief(
        scenario="xyzxyz123 zzz",
        domain="labor-law-analysis",
        source_id="labor-law",
    )
    assert result.get("insufficient_evidence") is True
    assert result.get("brief") is None
