"""
test_wave_final_gaps.py — Final Gaps Closure Wave:
  - commercial-agency-law (BOE Decree 11 1382H, 6 arts)
  - e-transactions-law (BOE M/18 1428H, 31 arts)
  - competition-law (BOE M/75 1440H, 28 arts)
  - legal-profession-law (MOJ M/38 1422H consolidated through M/21 1447H, 56 arts)
  - legal-profession-exec-reg (MOJ Decision 676 1446H, 90 arts)
  - sports-law (UQN p=28707, Royal Decree M/121 1447H, 97 arts)
  - aml-law (MOJ M/20 1439H consolidated through M/223 1447H, 52 arts)

Verifies corpus integrity, stale/canceled fail-closed guards, MOJ `مكرر` routing,
anti-mixing between `sports-law` (saudi_law) and FIFA/SAFF (private_rulebook),
zero remaining gaps in 9/10 skills, and resolving citations in all upgraded skills.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from saudi_legal_mcp.tools.catalog import (
    SAUDI_INSTRUMENT_AUTHORITIES,
    all_domains_coverage,
    domain_coverage,
    get_catalog_entry,
)
from saudi_legal_mcp.tools.corpus import (
    _is_operative,
    corpus_file_stats,
    get_article,
    load_corpus_file,
    search_articles,
)
from saudi_legal_mcp.tools.provenance import LINK_DOCUMENT, TEXT_ORIGIN_OFFICIAL
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.skills import VALID_DOMAINS
from saudi_legal_mcp.tools.sources import validate_before_register

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "saudi_legal_mcp" / "data"

FINAL_WAVE_CORPORA = {
    "commercial-agency-law": (6, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/b19a8aa6-7b50-43f0-ab8c-a9a700f1a446/1"),
    "e-transactions-law": (31, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/6f509360-2c39-4358-ae2a-a9a700f2ed16/1"),
    "competition-law": (28, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/e3605c0d-ef87-4cff-b5da-aa3f0102bbb4/1"),
    "legal-profession-law": (56, "moj_gateway_json", "https://laws.moj.gov.sa/legislation/PP5rr6HnHC8skiEH5baGkg"),
    "legal-profession-exec-reg": (90, "moj_gateway_json", "https://laws.moj.gov.sa/legislation/5huwCrAuvCK62BbuXv7fjg"),
    "sports-law": (97, "uqn_gazette_html", "https://www.uqn.gov.sa/details?p=28707"),
    "aml-law": (52, "moj_gateway_json", "https://laws.moj.gov.sa/legislation/Pks9qcrIXuX5Lae5DxuqhA"),
}


@pytest.mark.parametrize("stem,expected", list(FINAL_WAVE_CORPORA.items()))
def test_final_wave_corpus_integrity_hashes_and_provenance(stem, expected):
    exp_count, exp_profile, exp_url = expected
    corpus = load_corpus_file(stem)
    assert corpus is not None, f"missing corpus {stem}"
    assert corpus["article_count"] == exp_count
    assert len(corpus["articles"]) == exp_count
    assert corpus["change_detection_profile"] == exp_profile
    assert corpus["document_url"] == exp_url
    assert corpus["fetched_at"]
    assert corpus["source_sha256"]
    assert corpus["safety"]["empty_in_force_articles"] == 0
    assert corpus["safety"]["html_tags_in_text"] is False

    seen_keys = set()
    for art in corpus["articles"]:
        assert art["text"].strip(), f"{stem}/{art['article']} empty text"
        assert art["sha256"] == hashlib.sha256(art["text"].encode("utf-8")).hexdigest()
        assert "<div" not in art["text"] and "<script" not in art["text"]
        assert art["article_key"] not in seen_keys
        seen_keys.add(art["article_key"])


def test_commercial_agency_and_e_transactions_stale_protection_and_operative_retrieval():
    st_ag = corpus_file_stats("commercial-agency-law")
    assert st_ag["article_count"] == 6
    assert st_ag["in_force_count"] == 3
    assert st_ag["amended_count"] == 3
    for num in ("4", "5", "6"):
        rec = get_article("commercial-agency-law", num)
        assert rec is not None and rec["text_status"] == "base_not_operative"
        assert _is_operative(rec) is False

    ag = search_legal_provision(
        "المادة 1 من نظام الوكالات التجارية بشأن قصر الوكالة على السعوديين",
        "commercial-agency-law",
        apply_confidence_gate=True,
    )
    assert ag["insufficient_evidence"] is False
    assert any(q["article"] == "1" and "لغير السعوديين" in q["text"] for q in ag["quotes"])

    ag_stale = search_legal_provision(
        "المادة 4 من نظام الوكالات التجارية بشأن العقوبات",
        "commercial-agency-law",
    )
    assert ag_stale["quotes"] == []
    assert ag_stale["retrieval_scope"] == "summary_after_stale_fallback"

    st_et = corpus_file_stats("e-transactions-law")
    assert st_et["article_count"] == 31
    assert st_et["amended_count"] == 1
    rec24 = get_article("e-transactions-law", "24")
    assert rec24 is not None and rec24["text_status"] == "base_not_operative"
    assert _is_operative(rec24) is False

    et = search_legal_provision(
        "هل يعد التوقيع الإلكتروني بمثابة التوقيع الخطي في المادة 14 من نظام التعاملات الإلكترونية؟",
        "e-transactions-law",
        apply_confidence_gate=True,
    )
    assert et["insufficient_evidence"] is False
    assert any(q["article"] == "14" and "التوقيع الخطي" in q["text"] for q in et["quotes"])

    et_stale = search_legal_provision(
        "المادة 24 من نظام التعاملات الإلكترونية",
        "e-transactions-law",
    )
    assert et_stale["quotes"] == []
    assert et_stale["retrieval_scope"] == "summary_after_stale_fallback"


def test_competition_law_verbatim_retrieval_and_supersession():
    corpus = load_corpus_file("competition-law")
    assert "م / 25" in (corpus.get("supersedes_law_clause") or "")

    res = search_legal_provision(
        "ما المهلة الإلزامية لإبلاغ الهيئة قبل إتمام عملية التركز الاقتصادي؟",
        "competition-law",
        apply_confidence_gate=True,
    )
    assert res["insufficient_evidence"] is False
    assert res["text_origin"] == TEXT_ORIGIN_OFFICIAL
    art7 = next((q for q in res["quotes"] if q["article"] == "7"), None)
    assert art7 is not None and "تسعين" in art7["text"]
    assert any(c["link_type"] == LINK_DOCUMENT for c in art7["citations"])


def test_legal_profession_law_canceled_art25_isolated_and_mukarrar_and_exec_reg():
    st = corpus_file_stats("legal-profession-law")
    assert st["article_count"] == 56
    assert st["canceled_count"] == 1
    assert st["operative_count"] == 55
    assert get_article("legal-profession-law", "25") is None
    assert "25" not in {
        h["article"]
        for h in search_articles("الحقوق المتنازع عليها", "legal-profession-law", limit=10, article_hints=["25"])
    }

    res_mkr = search_legal_provision(
        "المادة 21 مكرر من نظام المحاماة بشأن العضوية الأساسية للهيئة السعودية للمحامين",
        "legal-profession-law",
        apply_confidence_gate=True,
    )
    assert res_mkr["insufficient_evidence"] is False
    assert any(q["article"] == "21 مكرر" and "تسعين" in q["text"] for q in res_mkr["quotes"])

    res_reg = search_legal_provision(
        "ما مهلة اتخاذ المحامي مقراً لائقاً لمزاولة المهنة في المادة 13؟",
        "legal-profession-exec-reg",
        apply_confidence_gate=True,
    )
    assert res_reg["insufficient_evidence"] is False
    assert any(q["article"] == "13" and "تسعين" in q["text"] for q in res_reg["quotes"])


def test_sports_law_closes_g7_and_preserves_rulebook_separation():
    corpus = load_corpus_file("sports-law")
    assert corpus["published_at"] == "2025-12-12"
    assert "م/55" in (corpus.get("supersedes_law_clause") or "")

    sp_entry = get_catalog_entry("sports-law")
    assert sp_entry is not None
    assert sp_entry["authority_type"] in SAUDI_INSTRUMENT_AUTHORITIES
    assert sp_entry["quote_policy"] == "allow_verbatim"

    # Anti-mixing: FIFA & SAFF stay private_rulebook while sports-law is saudi_law
    sp_cov = domain_coverage("sports-dispute")["coverage"]
    assert sp_cov["verbatim_instruments"] == ["sports-law"]
    assert set(sp_cov["rulebooks"]) == {"fifa-rstp", "sports-law-saff"}
    assert sp_cov["known_gaps"] == []

    res = search_legal_provision(
        "ما اختصاص مركز التحكيم في المنازعات الرياضية وفق نظام الرياضة؟",
        "sports-law",
        apply_confidence_gate=True,
    )
    assert res["insufficient_evidence"] is False
    assert any(q["article"] in ("56", "57") and "التحكيم" in q["text"] for q in res["quotes"])


def test_aml_law_verbatim_retrieval_and_mukarrar_article():
    corpus = load_corpus_file("aml-law")
    assert "م/٣١" in (corpus.get("supersedes_law_clause") or "")

    res12 = search_legal_provision(
        "ما مدة الاحتفاظ بالسجلات والمستندات في نظام مكافحة غسل الأموال؟",
        "aml-law",
        apply_confidence_gate=True,
    )
    assert res12["insufficient_evidence"] is False
    assert any(q["article"] == "12" and "عشر سنوات" in q["text"] for q in res12["quotes"])

    res_mkr = search_legal_provision(
        "المادة 49 مكرر من نظام مكافحة غسل الأموال حول اللجنة الدائمة",
        "aml-law",
        apply_confidence_gate=True,
    )
    assert res_mkr["insufficient_evidence"] is False
    assert any(q["article"] == "49 مكرر" and "اللجنة الدائمة" in q["text"] for q in res_mkr["quotes"])


def test_nine_of_ten_skills_zero_gaps_and_upgraded_skill_citations_resolve():
    all_cov = all_domains_coverage(VALID_DOMAINS)
    zero_gap_domains = [d for d, info in all_cov.items() if info["coverage"]["known_gaps"] == []]
    assert len(zero_gap_domains) == 9
    assert all_cov["compliance-check"]["coverage"]["known_gaps"] == ["vat-exec-regulations"]

    cite_re = re.compile(
        r"`((?:commercial-agency-law|e-transactions-law|competition-law|"
        r"legal-profession-law|legal-profession-exec-reg|sports-law|aml-law)/"
        r"art-([0-9]+(?:\s+مكرر(?:\s+[0-9]+)?)?))`"
    )
    for skill_name in (
        "sports-dispute.md",
        "compliance-check.md",
        "commercial-dispute.md",
        "legal-drafting.md",
        "contract-review.md",
    ):
        path = DATA_DIR / "skills" / skill_name
        ok, reason = validate_before_register(path)
        assert ok, f"{skill_name}: {reason}"
        text = path.read_text(encoding="utf-8")
        cites = cite_re.findall(text)
        assert cites, f"no verified final-gap citations in {skill_name}"
        for full_id, art_num in cites:
            stem = full_id.split("/")[0]
            corpus = load_corpus_file(stem)
            assert corpus is not None, full_id
            by_num = {a["article"]: a for a in corpus["articles"]}
            assert art_num in by_num, f"dangling citation {full_id} in {skill_name}"
            assert _is_operative(by_num[art_num]), f"non-operative citation {full_id} in {skill_name}"
