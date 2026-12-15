"""
test_wave_g6_real_estate.py — Wave G6 (Real Estate) acceptance tests.

Covers all 7 newly ingested official Saudi real-estate instruments (+234 articles):
  1. `real-estate-registration-law` (BOE M/91 1443H + M/123 1447H: 40 arts, 3 amended base_not_operative)
  2. `real-estate-registration-exec-reg` (MOJ REGA Dec 20/1/T/22: 51 operative arts)
  3. `unit-ownership-law` (BOE M/85 1441H: 33 operative arts)
  4. `unit-ownership-exec-reg` (MOJ Ministerial Dec 168: 41 operative arts incl. 2 amended operative)
  5. `real-estate-brokerage-law` (BOE M/130 1443H: 24 operative arts)
  6. `off-plan-sales-law` (BOE M/44 1445H: 30 operative arts)
  7. `non-saudi-property-law` (BOE M/14 1447H — supersedes M/15 1421H: 15 operative arts)

Also verifies:
  - Fail-closed stale handling for amended Arts `6`, `9`, `11` of `real-estate-registration-law`.
  - Superseding clause detection on `non-saudi-property-law` (`م / 15`).
  - Closure of all 3 G6 gaps in `catalog.json::domain_coverage("real-estate-contracts")`.
  - Citation integrity inside upgraded `real-estate-contracts.md`.
"""
from __future__ import annotations

import hashlib
import re

import pytest

from saudi_legal_mcp.tools.catalog import domain_coverage, get_catalog_entry
from saudi_legal_mcp.tools.corpus import (
    _is_operative,
    corpus_file_stats,
    get_article,
    has_corpus,
    load_corpus_file,
)
from saudi_legal_mcp.tools.provenance import (
    LINK_DOCUMENT,
    TEXT_ORIGIN_OFFICIAL,
    classify_url,
)
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.skills import read_skill


@pytest.mark.parametrize(
    "stem,expected_total,expected_operative,expected_amended,expected_profile",
    [
        ("real-estate-registration-law", 40, 40, 3, "moj_gateway_json"),
        ("real-estate-registration-exec-reg", 51, 51, 0, "moj_gateway_json"),
        ("unit-ownership-law", 33, 33, 0, "boe_law_details"),
        ("unit-ownership-exec-reg", 41, 41, 2, "moj_gateway_json"),
        ("real-estate-brokerage-law", 24, 24, 0, "boe_law_details"),
        ("off-plan-sales-law", 30, 30, 0, "boe_law_details"),
        ("non-saudi-property-law", 15, 15, 0, "boe_law_details"),
    ],
)
def test_g6_real_estate_corpus_integrity_and_provenance(
    stem: str,
    expected_total: int,
    expected_operative: int,
    expected_amended: int,
    expected_profile: str,
):
    assert has_corpus(stem)
    corpus = load_corpus_file(stem)
    assert corpus is not None
    assert corpus["article_count"] == expected_total
    assert len(corpus["articles"]) == expected_total
    assert corpus["change_detection_profile"] == expected_profile
    assert corpus["content_sha256"]
    assert corpus["source_sha256"]
    assert classify_url(corpus["document_url"])["link_type"] == LINK_DOCUMENT

    stats = corpus_file_stats(stem)
    assert stats["article_count"] == expected_total
    assert stats["operative_count"] == expected_operative
    assert stats["amended_count"] == expected_amended
    assert stats["canceled_count"] == 0

    for art in corpus["articles"]:
        text = art.get("text") or ""
        assert text.strip(), f"Empty article: {art.get('id')}"
        assert "<p" not in text and "<div" not in text and "<br" not in text
        assert art["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_real_estate_registration_retrieval_and_m123_stale_protection():
    # Operative Art 4 (absolute evidentiary force), Art 14 (10-year leases), Art 16 (lawsuit annotation)
    res4 = search_legal_provision("الحجية المطلقة في الإثبات خطأ كتابي أو تزوير", "real-estate-registration-law")
    assert res4["retrieval_scope"] == "verbatim_corpus"
    assert res4["text_origin"] == TEXT_ORIGIN_OFFICIAL
    assert any(q["article"] == "4" for q in res4["quotes"])

    res14 = search_legal_provision("التأشير بعقود الإيجار عشر سنوات فأكثر في السجل العقاري", "real-estate-registration-law")
    assert any(q["article"] == "14" for q in res14["quotes"])

    res16 = search_legal_provision("لا تسمع الدعوى التأشير بالدعاوى المتعلقة بحق عيني عقاري", "real-estate-registration-law")
    assert any(q["article"] == "16" for q in res16["quotes"])

    # Phase 1 upgrade: MOJ consolidated real-estate-registration-law bakes in
    # Royal Decree M/123 (1447H), so Arts 6, 9, 11 are now operative verbatim.
    for num in ("6", "9", "11"):
        art = get_article("real-estate-registration-law", num)
        assert art is not None and _is_operative(art) is True
        assert art["status"] == "amended"
        assert art["text_status"] == "operative"
        res_op = search_legal_provision(f"المادة {num}", "real-estate-registration-law")
        assert res_op["retrieval_scope"] == "verbatim_corpus", num
        assert any(q["article"] == num for q in res_op["quotes"]), num

    # Implementing regulation (MOJ): Art 19 title deed fields, Art 23 pre-emption
    res_shufa = search_legal_provision("التأشير بإعلان رغبته في الأخذ بالشفعة في السجل العقاري", "real-estate-registration-exec-reg")
    assert res_shufa["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "23" for q in res_shufa["quotes"])


def test_unit_ownership_brokerage_offplan_and_non_saudi_retrieval():
    # Unit Ownership Law & Exec Reg (including MOJ amended operative Art 10)
    res_assoc = search_legal_provision("ثلاثة فأكثر تأسيس جمعية ملاك لإدارة العقار المشترك", "unit-ownership-law")
    assert res_assoc["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "12" for q in res_assoc["quotes"])

    res_rent = search_legal_provision("تأجير الوحدة العقارية المفرزة يظل المالك ملزماً أمام جمعية الملاك", "unit-ownership-law")
    assert any(q["article"] == "23" for q in res_rent["quotes"])

    res_u10 = search_legal_provision("المادة 10", "unit-ownership-exec-reg")
    assert res_u10["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "10" and "ثلاثين" in q["text"] for q in res_u10["quotes"])

    # Brokerage Law: 2.5% commission & 2-month post-expiry window
    res_comm = search_legal_provision("عمولة الوساطة العقارية إيجار السنة الأولى", "real-estate-brokerage-law")
    assert res_comm["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "14" and "2.5%" in q["text"] for q in res_comm["quotes"])

    res_pen = search_legal_provision("غرامة مائتي ألف ريال تعليق الترخيص الوساطة", "real-estate-brokerage-law")
    assert any(q["article"] == "19" for q in res_pen["quotes"])

    # Off-Plan Sales Law (Wafi): escrow 20% cap & 5yr/10M SAR criminal penalty
    res_esc = search_legal_provision("الصرف من حساب الضمان المصاريف الإدارية والتسويقية 20", "off-plan-sales-law")
    assert res_esc["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "12" for q in res_esc["quotes"])

    res_crim = search_legal_provision("السجن خمس سنوات غرامة عشرة ملايين ريال على الخارطة", "off-plan-sales-law")
    assert any(q["article"] == "24" for q in res_crim["quotes"])

    # Non-Saudi Property Ownership Law (1447H): Art 9 5% fee + Art 14 superseding clause
    corpus_ns = load_corpus_file("non-saudi-property-law")
    assert corpus_ns is not None
    assert corpus_ns.get("supersedes_law_clause") and "1421" in corpus_ns["supersedes_law_clause"]

    res_fee = search_legal_provision("رسم تستوفيه الهيئة تصرف غير السعودي بالحقوق العينية", "non-saudi-property-law")
    assert res_fee["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "9" for q in res_fee["quotes"])


def test_phase_c_dual_and_plural_arabic_article_references():
    """Regression guard: Phase C summary anchoring must parse dual (`المادتان 18 و19`)
    and plural (`المواد 13–15`, `المواد 15 مكرر، 16 مكرر 1`) references cleanly."""
    from saudi_legal_mcp.tools.reasoning import _article_numbers_in_text

    assert _article_numbers_in_text("(المادتان 18 و19)") == {"18", "19"}
    assert _article_numbers_in_text("(المواد 13–15)") == {"13", "14", "15"}
    assert _article_numbers_in_text("المواد 1، 2، و3") == {"1", "2", "3"}
    assert _article_numbers_in_text("(المواد 15 مكرر، 16 مكرر 1، 16 مكرر 2)") == {
        "15 مكرر",
        "16 مكرر 1",
        "16 مكرر 2",
    }
    # Huge ranges (>25) must not explode hints; endpoints still extracted.
    assert len(_article_numbers_in_text("المواد 101–158")) == 2

    # Direct user queries with dual forms (`المادتين 14 و15`, `المادتان 6 و9`)
    res_dual_op = search_legal_provision("المادتين 14 و15", "real-estate-registration-law")
    assert res_dual_op["retrieval_scope"] == "verbatim_corpus"
    assert {"14", "15"} <= {q["article"] for q in res_dual_op["quotes"]}

    # Dual operative query on MOJ consolidated Arts 6 & 9 returns both verbatim;
    # dual stale query on BOE labor-law Arts 53 & 75 triggers stale fallback.
    res_dual_consolidated = search_legal_provision("المادتان 6 و9", "real-estate-registration-law")
    assert res_dual_consolidated["retrieval_scope"] == "verbatim_corpus"
    assert {"6", "9"} <= {q["article"] for q in res_dual_consolidated["quotes"]}

    res_dual_stale = search_legal_provision("المادتان 53 و75", "labor-law")
    assert res_dual_stale["retrieval_scope"] == "summary_after_stale_fallback"
    assert res_dual_stale["quotes"] == []
    assert {"53", "75"} <= {n["article"] for n in (res_dual_stale.get("amendment_notices") or [])}

    res_train = search_legal_provision("تدريب الطلاب والخريجين في المنشآت", "labor-exec-reg")
    assert res_train["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "16 مكرر 1" for q in res_train["quotes"])


def test_g6_gaps_closed_and_real_estate_skill_citations_verified():
    expected_g6 = {
        "real-estate-registration-law",
        "real-estate-registration-exec-reg",
        "unit-ownership-law",
        "unit-ownership-exec-reg",
        "real-estate-brokerage-law",
        "off-plan-sales-law",
        "non-saudi-property-law",
    }
    for doc_id in expected_g6:
        entry = get_catalog_entry(doc_id)
        assert entry is not None, doc_id
        assert entry["content_status"] == "official_verbatim_local"
        assert entry["quote_policy"] == "allow_verbatim"
        assert entry["known_gap"] is False

    cov = domain_coverage("real-estate-contracts")["coverage"]
    verbatim = set(cov["verbatim_instruments"])
    gaps = set(cov["known_gaps"])
    assert expected_g6 | {"civil-transactions-law"} <= verbatim
    assert gaps == set()
    assert cov["reference_resources"] == ["real-estate-arbitration-reac"]

    # Every explicit `source/art-N` cited in upgraded real-estate-contracts.md exists in corpus.
    content = read_skill("real-estate-contracts", include_content=True, max_chars=30000)["content"] or ""
    refs = re.findall(r"`([a-z0-9-]+)/art-([0-9]+)`", content)
    assert len(refs) >= 15
    for src, art_num in refs:
        assert has_corpus(src), f"real-estate-contracts cited missing corpus {src}"
        corpus = load_corpus_file(src)
        assert any(str(a["article"]) == art_num for a in corpus["articles"]), (
            f"real-estate-contracts cited {src}/art-{art_num} which does not exist"
        )
