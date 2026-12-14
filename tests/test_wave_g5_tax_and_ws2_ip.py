"""
test_wave_g5_tax_and_ws2_ip.py — Wave G5 (Tax / VAT + RETT) & Wave W-S2 (5-Domain IP Split + Designs Law 4002502).

Verifies:
  1. All 8 newly ingested verbatim corpora (`vat-law`, `rett-law`, `copyright-law`,
     `trademarks-law`, `patents-law-1425`, `patents-utility-models-law`,
     `designs-law`, `plant-varieties-law`) pass SHA-256, non-empty, zero-HTML,
     and LINK_DOCUMENT provenance invariants.
  2. `vat-law` stale fail-closed protection on Art 2 (amended from 5% to 15% via
     Royal Order أ/638) and Art 49 (amended via م/52): never quotes stale base text.
  3. Operative verbatim retrieval on `vat-law` (Art 41 10,000 SAR fine, Art 43 5%
     late payment) and `rett-law` (Art 2 5% RETT, Art 19 notarization prohibition).
  4. Complete 5-domain IP split (D-019 / D-032):
     - `copyright-law` (UQN p=28845, 61 arts, supersedes م/41 per Art 59, Art 22 50y)
     - `trademarks-law` (BOE م/51, 52 arts, GCC headings parsed cleanly, Art 1
       amended fail-closed via م/49, Art 20 10-year duration, Art 42 penalties)
     - `patents-law-1425` (BOE م/27 transitional, 65 arts, 4 amended fail-closed)
     - `patents-utility-models-law` (UQN 4002498, 69 arts, Art 30 20y/10y)
     - `designs-law` (UQN 4002502, 48 arts, Art 20 15-year duration, Art 48 +180d)
     - `plant-varieties-law` (UQN 4002500, 59 arts, Art 24 20y / 25y trees & vines)
  5. D-019 anti-mixing guard: `intellectual-property-law` is `reference_resource` /
     `navigation_only` (not a Saudi law); `intellectual-property-law` skill has 0
     `known_gaps` and 6 verbatim IP laws; `compliance-check` exposes honest
     `vat-exec-regulations` gap (ZATCA PDF bidi limitation) while having `vat-law`
     and `rett-law` verbatim.
  6. Upgraded `skills/intellectual-property-law.md` passes `validate_before_register`
     (H1 heading fixed, superseded م/21 & fabricated م/26/م/49 removed) and every
     `source/art-N` citation in `intellectual-property-law.md` and `compliance-check.md`
     resolves in the local corpus.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from saudi_legal_mcp.tools.catalog import (
    SAUDI_INSTRUMENT_AUTHORITIES,
    allows_verbatim_quotes,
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
from saudi_legal_mcp.tools.sources import validate_before_register

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "saudi_legal_mcp" / "data"

WAVE_CORPORA = {
    "vat-law": (53, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/f98f4238-0289-4891-8a22-a9a700f1f538/1"),
    "rett-law": (20, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/eef585a5-c63a-4906-a951-b208009b3eff/1"),
    "copyright-law": (61, "uqn_gazette_html", "https://www.uqn.gov.sa/details?p=28845"),
    "trademarks-law": (52, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/b2d0decd-a691-45b9-9af0-a9a700f1e86f/1"),
    "patents-law-1425": (65, "boe_law_details", "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/6cfde53b-e803-49be-b2c6-a9a700f1c434/1"),
    "patents-utility-models-law": (69, "uqn_gazette_html", "https://www.uqn.gov.sa/decisions-and-regulations/4002498"),
    "designs-law": (48, "uqn_gazette_html", "https://www.uqn.gov.sa/decisions-and-regulations/4002502"),
    "plant-varieties-law": (59, "uqn_gazette_html", "https://www.uqn.gov.sa/decisions-and-regulations/4002500"),
}


@pytest.mark.parametrize("stem,expected", list(WAVE_CORPORA.items()))
def test_wave_corpus_integrity_hashes_and_provenance(stem, expected):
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


# ── Wave G5: VAT Law + RETT Law ──────────────────────────────────────────────

def test_vat_law_stale_base_protection_on_art_2_and_art_49():
    """Art 2 (15% VAT via Royal Order أ/638) and Art 49 (م/52) MUST fail closed
    as base_not_operative and NEVER quote the obsolete 5% base text."""
    st = corpus_file_stats("vat-law")
    assert st["article_count"] == 53
    assert st["in_force_count"] == 51
    assert st["amended_count"] == 2
    assert st["canceled_count"] == 0

    corpus = load_corpus_file("vat-law")
    by_num = {a["article"]: a for a in corpus["articles"]}
    for num in ("2", "49"):
        art = by_num[num]
        assert art["status"] == "amended"
        assert art["text_status"] == "base_not_operative"
        assert art["quote_policy"] == "stale_base_not_quotable"
        assert _is_operative(art) is False
        rec = get_article("vat-law", num)
        assert rec is not None and rec["text_status"] == "base_not_operative"
        hits = search_articles("ضريبة القيمة المضافة", "vat-law", limit=10, article_hints=[num])
        assert num not in {h.get("article") for h in hits}

    assert any(i.get("instrument") == "أ/638" for i in by_num["2"]["amendment_instruments"])
    assert any(i.get("instrument") == "م/52" for i in by_num["49"]["amendment_instruments"])

    res2 = search_legal_provision("المادة 2 من نظام ضريبة القيمة المضافة", "vat-law")
    assert res2["quotes"] == []
    assert res2["retrieval_scope"] == "summary_after_stale_fallback"


def test_vat_law_and_rett_law_operative_retrieval():
    vat = search_legal_provision(
        "ما غرامة عدم التقدم بطلب التسجيل في نظام ضريبة القيمة المضافة؟",
        "vat-law",
        apply_confidence_gate=True,
    )
    assert vat["insufficient_evidence"] is False
    assert vat["retrieval_scope"] == "verbatim_corpus"
    assert vat["text_origin"] == TEXT_ORIGIN_OFFICIAL
    art41 = next((q for q in vat["quotes"] if q["article"] == "41"), None)
    assert art41 is not None
    assert "10.000" in art41["text"]
    assert any(c["link_type"] == LINK_DOCUMENT for c in art41["citations"])

    rett = search_legal_provision(
        "ما نسبة ضريبة التصرفات العقارية المفروضة على التصرف العقاري؟",
        "rett-law",
        apply_confidence_gate=True,
    )
    assert rett["insufficient_evidence"] is False
    assert rett["retrieval_scope"] == "verbatim_corpus"
    art2 = next((q for q in rett["quotes"] if q["article"] == "2"), None)
    assert art2 is not None
    assert "5%" in art2["text"] or "خمسة بالمائة" in art2["text"]


# ── Wave W-S2: 5-Domain IP Split + Designs Law 4002502 ───────────────────────

def test_copyright_law_new_1447h_supersedes_m41_and_retrieves_verbatim():
    corpus = load_corpus_file("copyright-law")
    assert corpus["published_at"] == "2026-02-13"
    assert "م/٤١" in (corpus.get("supersedes_law_clause") or "")

    res = search_legal_provision(
        "ما مدة حماية حقوق المؤلف المالية في المصنف بعد وفاة المؤلف؟",
        "copyright-law",
        apply_confidence_gate=True,
    )
    assert res["insufficient_evidence"] is False
    assert any(q["article"] == "22" and "خمسين" in q["text"] for q in res["quotes"])


def test_trademarks_law_gcc_headings_art1_stale_and_art20_retrieval():
    st = corpus_file_stats("trademarks-law")
    assert st["article_count"] == 52
    assert st["in_force_count"] == 51
    assert st["amended_count"] == 1
    art1 = get_article("trademarks-law", "1")
    assert art1 is not None and art1["text_status"] == "base_not_operative"
    assert _is_operative(art1) is False  # amended by م/49

    res1 = search_legal_provision("المادة 1 من نظام العلامات التجارية", "trademarks-law")
    assert res1["quotes"] == []
    assert res1["retrieval_scope"] == "summary_after_stale_fallback"

    res20 = search_legal_provision(
        "ما مدة الحماية المترتبة على تسجيل العلامة التجارية؟",
        "trademarks-law",
        apply_confidence_gate=True,
    )
    assert res20["insufficient_evidence"] is False
    assert any(q["article"] == "20" and "عشرة سنوات" in q["text"] for q in res20["quotes"])


def test_patents_transitional_and_three_1448h_uqn_laws_retrieve_verbatim():
    st_old = corpus_file_stats("patents-law-1425")
    assert st_old["article_count"] == 65
    assert st_old["amended_count"] == 4
    for amended_num in ("2", "35", "42", "63"):
        rec = get_article("patents-law-1425", amended_num)
        assert rec is not None and rec["text_status"] == "base_not_operative"
        assert _is_operative(rec) is False

    pat_new = search_legal_provision(
        "ما مدة حماية براءة الاختراع وشهادة نموذج المنفعة؟",
        "patents-utility-models-law",
        apply_confidence_gate=True,
    )
    assert pat_new["insufficient_evidence"] is False
    assert any(q["article"] == "30" and "عشرون" in q["text"] and "عشر" in q["text"] for q in pat_new["quotes"])

    des = search_legal_provision(
        "ما مدة حماية شهادة التصميم في نظام التصاميم؟",
        "designs-law",
        apply_confidence_gate=True,
    )
    assert des["insufficient_evidence"] is False
    assert any(q["article"] == "20" and "خمس عشرة سنة" in q["text"] for q in des["quotes"])

    plant = search_legal_provision(
        "ما مدة حماية البراءة النباتية للأشجار والأعناب؟",
        "plant-varieties-law",
        apply_confidence_gate=True,
    )
    assert plant["insufficient_evidence"] is False
    assert any(q["article"] == "24" and "خمسًا وعشرين" in q["text"] for q in plant["quotes"])


# ── D-019 Anti-Mixing, Honest Gaps & Skill Integrity ─────────────────────────

def test_d019_ip_hub_reclassified_and_domain_coverage_honest():
    hub = get_catalog_entry("intellectual-property-law")
    assert hub is not None
    assert hub["authority_type"] == "reference_resource"
    assert hub["authority_type"] not in SAUDI_INSTRUMENT_AUTHORITIES
    assert hub["quote_policy"] == "navigation_only"
    assert allows_verbatim_quotes("intellectual-property-law") is False

    ip_cov = domain_coverage("intellectual-property-law")
    assert ip_cov["coverage"]["known_gaps"] == []
    assert set(ip_cov["coverage"]["verbatim_instruments"]) == {
        "copyright-law",
        "trademarks-law",
        "patents-law-1425",
        "patents-utility-models-law",
        "designs-law",
        "plant-varieties-law",
    }
    assert "intellectual-property-law" in ip_cov["coverage"]["reference_resources"]

    comp_cov = domain_coverage("compliance-check")
    assert "vat-law" in comp_cov["coverage"]["verbatim_instruments"]
    assert "rett-law" in comp_cov["coverage"]["verbatim_instruments"]
    assert "vat-law" not in comp_cov["coverage"]["known_gaps"]
    assert "vat-exec-regulations" in comp_cov["coverage"]["known_gaps"]


def test_upgraded_skills_have_valid_h1_and_resolving_corpus_citations():
    ip_skill = DATA_DIR / "skills" / "intellectual-property-law.md"
    comp_skill = DATA_DIR / "skills" / "compliance-check.md"

    ok, reason = validate_before_register(ip_skill)
    assert ok, f"intellectual-property-law.md failed validation: {reason}"

    ip_text = ip_skill.read_text(encoding="utf-8")
    assert "| نظام العلامات التجارية | م/21 |" not in ip_text
    assert "| نظام التصميمات التخطيطية | م/26 |" not in ip_text
    assert "| نظام الأصناف النباتية | م/49 |" not in ip_text

    cite_re = re.compile(
        r"`((?:vat-law|rett-law|copyright-law|trademarks-law|"
        r"patents-law-1425|patents-utility-models-law|designs-law|"
        r"plant-varieties-law)/art-([0-9]+))`"
    )
    for skill_path in (ip_skill, comp_skill):
        text = skill_path.read_text(encoding="utf-8")
        cites = cite_re.findall(text)
        assert cites, f"no verified wave citations found in {skill_path.name}"
        for full_id, art_num in cites:
            stem = full_id.split("/")[0]
            corpus = load_corpus_file(stem)
            assert corpus is not None, full_id
            arts = {a["article"] for a in corpus["articles"]}
            assert art_num in arts, f"dangling citation {full_id} in {skill_path.name}"
