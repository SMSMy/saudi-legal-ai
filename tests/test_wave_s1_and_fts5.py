"""
test_wave_s1_and_fts5.py — Wave S1 verbatim corpora, SQLite FTS5/BM25 local
retrieval, and browser-optional agent metadata acceptance tests.

Covers:
  1. Wave S1 official verbatim corpora: evidence-law (129), bankruptcy-law (231,
     with arts 46 & 147 amended/base_not_operative), whistleblower-protection (37).
  2. Zero-dependency SQLite FTS5/BM25 search:
     - direct Arabic article-number routing ("المادة 84", "المادة الرابعة والعشرون")
     - colloquial attached-pronoun query ("أفصله مكافأة نهاية خدمة" -> art 84)
     - canceled & stale articles never enter operative_fts
     - FTS5 syntax safety on adversarial punctuation/quotes
  3. Browser-optional contract (`agent_retrieval_mode`):
     - offline_self_contained=True on verbatim hits, False on summary-only/stale/insufficient
     - requires_browser is always False (zero HTTP/browser calls in MCP core)
     - verified official URLs exposed for browser-capable agents without fabrication.
"""
from __future__ import annotations

import hashlib
import re

from saudi_legal_mcp.tools.catalog import browser_optional_guidance, official_verification_urls
from saudi_legal_mcp.tools.corpus import (
    _fts_index_for,
    _is_operative,
    corpus_file_stats,
    get_article,
    load_corpus_file,
    search_articles,
)
from saudi_legal_mcp.tools.fts import build_fts_match_query, expand_query_term
from saudi_legal_mcp.tools.provenance import LINK_DOCUMENT, TEXT_ORIGIN_OFFICIAL
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision


# ── 1. Wave S1 Verbatim Corpora Integrity & Retrieval ────────────────────────

def test_wave_s1_corpora_counts_hashes_and_clean_text():
    expected = {
        "evidence-law": (129, 129, 0, "https://laws.boe.gov.sa/"),
        "bankruptcy-law": (231, 229, 2, "https://laws.moj.gov.sa/legislation/"),
        "whistleblower-protection": (37, 37, 0, "https://laws.boe.gov.sa/"),
    }
    for stem, (total, in_force, amended, url_prefix) in expected.items():
        corpus = load_corpus_file(stem)
        assert corpus is not None, f"missing Wave S1 corpus {stem}"
        assert corpus["article_count"] == total
        assert len(corpus["articles"]) == total
        assert corpus["document_url"].startswith(url_prefix)
        assert corpus["fetched_at"]

        stats = corpus_file_stats(stem)
        assert stats["article_count"] == total
        assert stats["in_force_count"] == in_force
        assert stats["amended_count"] == amended
        assert stats["canceled_count"] == 0

        keys = set()
        for art in corpus["articles"]:
            assert art["text"].strip(), f"{stem} art-{art['article']} empty"
            assert not re.search(r"<[^>]+>", art["text"]), f"{stem} art-{art['article']} HTML"
            assert art["sha256"] == hashlib.sha256(art["text"].encode("utf-8")).hexdigest()
            assert art["article_key"], f"{stem} art-{art['article']} missing article_key"
            keys.add(art["article_key"])
        assert len(keys) == total


def test_evidence_law_verbatim_digital_evidence_quotes():
    art55 = get_article("evidence-law", "55")
    assert art55 is not None
    assert "الدليل الرقمي" in art55["text"]

    result = search_legal_provision("حجية الدليل الرقمي في الإثبات", "evidence-law")
    assert result["insufficient_evidence"] is False
    assert result["retrieval_scope"] == "verbatim_corpus"
    assert result["text_origin"] == TEXT_ORIGIN_OFFICIAL
    assert result["quotes"]
    assert any("الدليل الرقمي" in q["text"] for q in result["quotes"])
    assert any(
        c["link_type"] == LINK_DOCUMENT and "laws.boe.gov.sa" in c["url"]
        for q in result["quotes"]
        for c in q["citations"]
    )


def test_bankruptcy_law_verbatim_and_moj_consolidated_amended_rows_are_operative():
    # Phase 1 upgrade: MOJ consolidated bankruptcy-law incorporates م/89 on
    # Arts 46 & 147, making all 231 articles operative verbatim.
    for num in ("46", "147"):
        art = get_article("bankruptcy-law", num)
        assert art is not None
        assert art["status"] == "amended"
        assert art["text_status"] == "operative"
        assert _is_operative(art) is True
        assert art["consolidation_status"] == "not_required"
        res_direct = search_legal_provision(f"المادة {num}", "bankruptcy-law")
        assert res_direct["retrieval_scope"] == "verbatim_corpus"
        assert any(q.get("article") == num for q in res_direct["quotes"])

    # Operative search returns verbatim quotes (including MOJ consolidated 46/147).
    result = search_legal_provision("تعليق المطالبات في إعادة التنظيم المالي", "bankruptcy-law")
    assert result["retrieval_scope"] == "verbatim_corpus"
    assert result["quotes"]
    for q in result.get("quotes", []):
        assert q.get("text_status") == "operative"

    # Real creditor objection query in bankruptcy-law answers from official statute.
    brief = build_legal_brief(
        scenario="اعتراض الدائنين على حكم المحكمة في نظام الإفلاس",
        domain="commercial-dispute",
        source_id="bankruptcy-law",
    )
    assert brief["insufficient_evidence"] is False


def test_whistleblower_protection_verbatim_quotes():
    art15 = get_article("whistleblower-protection", "15")
    assert art15 is not None
    assert "سرية" in art15["text"]

    result = search_legal_provision(
        "حماية المبلغين والشهود والخبراء والضحايا وإخفاء الهوية",
        "whistleblower-protection",
    )
    assert result["insufficient_evidence"] is False
    assert result["retrieval_scope"] == "verbatim_corpus"
    assert result["text_origin"] == TEXT_ORIGIN_OFFICIAL
    assert any(q.get("article") in ("4", "5", "15") for q in result["quotes"])


# ── 2. SQLite FTS5 / BM25 Retrieval & Safety ─────────────────────────────────

def test_fts5_direct_article_number_routing_numeric_and_arabic_words():
    res_num = search_legal_provision("المادة 84", "labor-law")
    assert res_num["insufficient_evidence"] is False
    assert res_num["retrieval_scope"] == "verbatim_corpus"
    assert res_num["quotes"][0]["article"] == "84"
    assert "نصف شهر" in res_num["quotes"][0]["text"]

    res_word = search_legal_provision("المادة الرابعة والعشرون", "commercial-courts")
    assert res_word["insufficient_evidence"] is False
    assert res_word["retrieval_scope"] == "verbatim_corpus"
    assert res_word["quotes"][0]["article"] == "24"

    # Compound operative Arabic number ("153") still routes cleanly to 153.
    res_compound = search_legal_provision("المادة الثالثة والخمسون بعد المائة", "labor-law")
    assert res_compound["insufficient_evidence"] is False
    assert res_compound["retrieval_scope"] == "verbatim_corpus"
    assert res_compound["quotes"][0]["article"] == "153"


def test_explicit_stale_article_request_never_hijacks_compound_number():
    """Falsification regression: asking directly for a stale amended article
    by digits or Arabic words must enter summary_after_stale_fallback with
    amendment_notices and offline_self_contained=False."""
    for source_id, art_num, queries in (
        ("vat-law", "2", ("المادة 2", "المادة الثانية")),
        ("gosi-law-1421", "38", ("المادة 38", "المادة الثامنة والثلاثون")),
    ):
        for q in queries:
            res = search_legal_provision(q, source_id)
            assert res["retrieval_scope"] == "summary_after_stale_fallback", (source_id, q)
            assert res["quotes"] == [], (source_id, q, res["quotes"])
            notices = [n.get("article") for n in res.get("amendment_notices", [])]
            assert art_num in notices, (source_id, q, notices)
            assert res["agent_retrieval_mode"]["offline_self_contained"] is False


def test_explicit_canceled_article_request_returns_canceled_notice_not_unrelated_article():
    """Falsification regression (D-025): asking directly for canceled articles
    38 or 39 in commercial-courts must return canceled_article_notice +
    insufficient_evidence=True + quotes=[], never silently return art 24."""
    for art_num, queries in (
        ("38", ("المادة 38", "المادة الثامنة والثلاثون")),
        ("39", ("المادة 39", "المادة التاسعة والثلاثون")),
    ):
        for q in queries:
            res = search_legal_provision(q, "commercial-courts")
            assert res["retrieval_scope"] == "canceled_article_notice", q
            assert res["insufficient_evidence"] is True, q
            assert res["quotes"] == [], q
            canceled = [n.get("article") for n in res.get("canceled_notices", [])]
            assert art_num in canceled, (q, canceled)
            assert "ملغاة" in (res.get("answer_markdown") or "")
            assert res["agent_retrieval_mode"]["offline_self_contained"] is False


def test_fts5_colloquial_attached_pronoun_query_finds_labor_article_84():
    """ROADMAP documented colloquial case: 'أفصله' maps to 'افصل'/'انهاء' via
    conservative synonym-bounded suffix check and retrieves art-84 verbatim."""
    variants = expand_query_term("أفصله")
    assert "افصل" in variants
    assert "انهاء" in variants

    res = search_legal_provision("أفصله مكافأة نهاية خدمة", "labor-law")
    assert res["insufficient_evidence"] is False
    assert res["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "84" for q in res["quotes"])


def test_fts5_excludes_canceled_and_stale_from_operative_index():
    cc_idx = _fts_index_for("commercial-courts")
    cc_nums = {a["article"] for a in cc_idx.operative_rows}
    for canceled_num in ("38", "39", "50", "57"):
        assert canceled_num not in cc_nums

    # MOJ consolidated bankruptcy-law Arts 46 & 147 ARE operative in operative_rows.
    bk_idx = _fts_index_for("bankruptcy-law")
    bk_nums = {a["article"] for a in bk_idx.operative_rows}
    assert {"46", "147"} <= bk_nums

    # Consolidated HRSD M/44 labor-law Arts 53 & 75 are now operative in operative_rows.
    lb_idx = _fts_index_for("labor-law")
    lb_op_nums = {a["article"] for a in lb_idx.operative_rows}
    assert {"53", "75"} <= lb_op_nums
    assert lb_idx.stale_rows == []

    # BOE stale gosi-law-1421 Arts 10 & 38 remain isolated in stale_rows.
    gosi_idx = _fts_index_for("gosi-law-1421")
    gosi_op_nums = {a["article"] for a in gosi_idx.operative_rows}
    assert "10" not in gosi_op_nums
    assert "38" not in gosi_op_nums
    gosi_stale_nums = {a["article"] for a in gosi_idx.stale_rows}
    assert {"10", "38"} <= gosi_stale_nums


def test_fts5_handles_hostile_query_punctuation_without_operational_error():
    hostile_queries = [
        'المادة "84" OR (DROP TABLE operative_fts); -- * ^',
        'NOT "" NEAR/5 (((مكافأة)))',
        "'' ;; -- \\ / [] {}",
    ]
    for q in hostile_queries:
        # Must never raise sqlite3.OperationalError.
        _ = build_fts_match_query([q])
        res = search_articles(q, "labor-law", limit=3)
        assert isinstance(res, list)


# ── 3. Browser-Optional Agent Contract (`agent_retrieval_mode`) ──────────────

def test_browser_optional_guidance_for_verbatim_summary_stale_and_insufficient():
    # Verbatim hit: self-contained offline + official verification URLs included.
    verb = search_legal_provision("حجية الدليل الرقمي في الإثبات", "evidence-law")
    mode = verb["agent_retrieval_mode"]
    assert mode["offline_self_contained"] is True
    assert mode["requires_browser"] is False
    assert mode["if_no_browser"]
    urls = mode["if_browser_available"]["verify_official_urls"]
    assert any("laws.boe.gov.sa/BoeLaws/Laws/LawDetails/2716057c" in u["url"] for u in urls)

    # Summary-only hit: NOT self-contained offline, guides both offline & browser agents.
    summ = search_legal_provision(
        "المرحلة الأولى الإصدار والحفظ الفوترة الإلكترونية الربط والتكامل",
        "zatca-e-invoicing",
    )
    smode = summ["agent_retrieval_mode"]
    assert smode["offline_self_contained"] is False
    assert smode["requires_browser"] is False
    assert "ملخص" in smode["if_no_browser"]
    assert any("zatca.gov.sa" in u["url"] for u in smode["if_browser_available"]["verify_official_urls"])

    # Stale fallback (vat-law Art. 2): NOT self-contained offline; warns offline agent not to quote old text.
    stale = search_legal_provision("نص المادة 2 من نظام ضريبة القيمة المضافة", "vat-law")
    st_mode = stale["agent_retrieval_mode"]
    assert stale["retrieval_scope"] == "summary_after_stale_fallback"
    assert st_mode["offline_self_contained"] is False
    assert "معدّلة" in st_mode["if_no_browser"]

    # Insufficient evidence: instructs offline abstention + lists official catalog URLs.
    insuff = search_legal_provision("xyzxyzqqq zzzkkk", "evidence-law")
    assert insuff["insufficient_evidence"] is True
    imode = insuff["agent_retrieval_mode"]
    assert imode["offline_self_contained"] is False
    assert "امتنع" in imode["if_no_browser"]
    assert official_verification_urls("evidence-law")
    assert browser_optional_guidance(
        "evidence-law", has_verbatim_quotes=False, insufficient_evidence=True
    )["requires_browser"] is False
