"""
test_wave_g3_g4_labor_and_gosi.py — Wave G3 (Labor Exec Reg + Labor Inspection)
and Wave G4 (GOSI 1445H + GOSI Exec Reg + GOSI 1421H + SANED) acceptance tests.

Covers:
  1. Verbatim corpus integrity across all 6 new instruments (339 articles total),
     zero HTML tags, zero empty operative articles, balanced parentheses in HRSD
     PDF extraction (restoring table quantities & list numbers), and valid
     `LINK_DOCUMENT` provenance.
  2. `labor-exec-reg` canceled articles (`2`, `36`, `37`) isolated from FTS5 &
     returning `canceled_article_notice`, plus `مكرر` explicit/topical retrieval
     (`4 مكرر`, `15 مكرر`, `16 مكرر 1`, `16 مكرر 2`, `22 مكرر`) and negative
     year-swallowing guard (`المادة 22 مكرر 1446` -> `{"22 مكرر"}`).
  3. Dual GOSI regime (`gosi-law` 1445H + `gosi-exec-reg` 107 UQN articles vs
     `gosi-law-1421` with 7 `base_not_operative` amended articles & `58 مكرر`)
     and `saned-law` (29 articles, 3 `base_not_operative`, Art 10 90-day deadline).
  4. `hrsd_pdf_regulation` 5th change-detection profile + `diff_corpora`
     transition detection + `_normalize_pdf_parens` polarity auto-detection.
  5. Closed G3/G4 gaps in `catalog.json::domain_coverage` and upgraded skills
     (`labor-law-analysis`, `compliance-check`, `statement-of-claim`).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from saudi_legal_mcp.tools.catalog import domain_coverage, get_catalog_entry
from saudi_legal_mcp.tools.change_detection import (
    DETECTION_PROFILES,
    diff_corpora,
    get_detection_profile,
)
from saudi_legal_mcp.tools.corpus import (
    _explicit_article_numbers,
    _is_operative,
    corpus_file_stats,
    get_article,
    has_corpus,
    load_corpus_file,
    search_articles,
)
from saudi_legal_mcp.tools.provenance import (
    LINK_DOCUMENT,
    TEXT_ORIGIN_OFFICIAL,
    classify_url,
)
from saudi_legal_mcp.tools.reasoning import (
    _article_numbers_in_text,
    search_legal_provision,
)
from saudi_legal_mcp.tools.skills import read_skill

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── 1. Corpus Integrity & Provenance Across All 6 G3/G4 Instruments ──────────

@pytest.mark.parametrize(
    "stem,expected_total,expected_operative,expected_canceled,expected_profile",
    [
        ("labor-exec-reg", 45, 42, 3, "hrsd_pdf_regulation"),
        ("labor-inspection-reg", 24, 24, 0, "boe_law_details"),
        ("gosi-law", 63, 63, 0, "boe_law_details"),
        ("gosi-exec-reg", 107, 107, 0, "uqn_gazette_html"),
        ("gosi-law-1421", 71, 64, 0, "boe_law_details"),
        ("saned-law", 29, 26, 0, "boe_law_details"),
    ],
)
def test_g3_g4_corpus_integrity_and_provenance(
    stem: str,
    expected_total: int,
    expected_operative: int,
    expected_canceled: int,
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
    assert stats["canceled_count"] == expected_canceled

    for art in corpus["articles"]:
        text = art.get("text") or ""
        assert "<p" not in text and "<div" not in text and "<br" not in text
        if art.get("status") != "canceled":
            assert text.strip(), f"Empty non-canceled article: {art.get('id')}"
        assert art["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_labor_exec_reg_pdf_has_balanced_parens_and_preserved_numbers():
    """Regression guard: block-level footer filtering & mirrored-paren polarity
    fix must leave 0 unbalanced parens and preserve in-body digits/quantities."""
    corpus = load_corpus_file("labor-exec-reg")
    assert corpus is not None
    by_num = {a["article"]: a for a in corpus["articles"]}

    for art in corpus["articles"]:
        depth = 0
        for ch in art["text"]:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                assert depth >= 0, f"Unbalanced ')' in {art['id']}: {art['text'][:120]}"
        assert depth == 0, f"Unclosed '(' in {art['id']}"

    assert "(10)" in by_num["4 مكرر"]["text"]
    assert "10." in by_num["14"]["text"]
    assert "14." in by_num["27"]["text"]
    assert "(160)" in by_num["27"]["text"]
    assert "(95)" in by_num["27"]["text"]
    assert "(50)" in by_num["29"]["text"]
    assert "(100)" in by_num["29"]["text"]
    assert "(20)" in by_num["29"]["text"]


# ── 2. Canceled Isolation & Mukarrar (`مكرر`) Routing in `labor-exec-reg` ────

def test_labor_exec_reg_canceled_articles_are_isolated():
    for num in ("2", "36", "37"):
        assert get_article("labor-exec-reg", num) is None
        res = search_legal_provision(f"المادة {num}", "labor-exec-reg")
        assert res["retrieval_scope"] == "canceled_article_notice"
        assert res["quotes"] == []
        assert any(n["article"] == num for n in res.get("canceled_notices") or [])

    hits = search_articles("ملغاة", "labor-exec-reg", limit=10, article_hints=["2", "36", "37"])
    assert not ({"2", "36", "37"} & {h.get("article") for h in hits})


def test_mukarrar_explicit_topical_and_year_guard():
    # Negative guard: 4-digit Hijri year after مكرر must NOT be swallowed.
    assert _explicit_article_numbers("المادة 22 مكرر 1446") == {"22 مكرر"}
    assert _article_numbers_in_text("المادة 22 مكرر 1446") == {"22 مكرر"}
    assert _explicit_article_numbers("المادة 16 مكرر (1)") == {"16 مكرر 1"}
    assert _explicit_article_numbers("المادة ١٦ مكرر ٢") == {"16 مكرر 2"}

    # Explicit mukarrar queries
    for q, expected_art, expected_token in (
        ("المادة 4 مكرر", "4 مكرر", "تحديث بياناتها"),
        ("المادة 15 مكرر", "15 مكرر", "بيانات التدريب"),
        ("المادة 16 مكرر 1", "16 مكرر 1", "الطلاب والخريجين"),
        ("المادة 16 مكرر (2)", "16 مكرر 2", "عقد التدريب"),
        ("المادة 22 مكرر", "22 مكرر", "إجازة تعويضية"),
    ):
        res = search_legal_provision(q, "labor-exec-reg")
        assert res["retrieval_scope"] == "verbatim_corpus", q
        assert res["text_origin"] == TEXT_ORIGIN_OFFICIAL, q
        assert any(q_item["article"] == expected_art for q_item in res["quotes"]), q
        top = next(q_item for q_item in res["quotes"] if q_item["article"] == expected_art)
        assert expected_token in top["text"]

    # Topical queries (no explicit article number) must also retrieve mukarrar
    # articles cleanly without Phase C dropping them.
    res_comp = search_legal_provision(
        "إجازة تعويضية مدفوعة الأجر بدل ساعات العمل الإضافية", "labor-exec-reg"
    )
    assert res_comp["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "22 مكرر" for q in res_comp["quotes"])

    res_upd = search_legal_provision(
        "تحديث بيانات المنشأة وعنوانها عبر المنصة خلال عشرة أيام", "labor-exec-reg"
    )
    assert res_upd["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "4 مكرر" for q in res_upd["quotes"])

    # Operative core articles (Art 6 passport ban, Art 18 electronic contract, Art 19 probation)
    res_pass = search_legal_provision("عدم الاحتفاظ بجواز سفر العامل غير السعودي", "labor-exec-reg")
    assert any(q["article"] == "6" for q in res_pass["quotes"])

    res_prob = search_legal_provision("فترة التجربة 180 يوماً وتقسيمها إلى مدد متصلة", "labor-exec-reg")
    assert any(q["article"] == "19" for q in res_prob["quotes"])


# ── 3. Labor Inspection & Dual GOSI + SANED Retrieval & Stale Protection ─────

def test_labor_inspection_and_dual_gosi_and_saned_retrieval():
    # Labor inspection
    res_insp = search_legal_provision("تدابير مفتشي العمل بحق مخالفي نظام العمل", "labor-inspection-reg")
    assert res_insp["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "12" for q in res_insp["quotes"])

    # New GOSI Law (1445H): Art 10 certificate, Art 17 formula, Art 26 180 months
    res_gosi17 = search_legal_provision("احتساب المعاش 2.25 متوسط الأجر", "gosi-law")
    assert res_gosi17["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "17" for q in res_gosi17["quotes"])

    res_gosi10 = search_legal_provision("شهادة من المؤسسة للشركات التي تملك الدولة أكثر من 50", "gosi-law")
    assert any(q["article"] == "10" for q in res_gosi10["quotes"])

    # New GOSI Exec Reg (1445H, UQN 107 articles): Art 17 contributory wage
    res_greg = search_legal_provision("عناصر الأجر الخاضع لحسم الاشتراك العمولة", "gosi-exec-reg")
    assert res_greg["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "17" for q in res_greg["quotes"])

    # Parallel GOSI Law 1421H: operative Art 18 (2%), Art 27 (work injury), Art 58 مكرر
    res_1421_27 = search_legal_provision("إصابة عمل حادث يقع للمشترك أثناء طريقه", "gosi-law-1421")
    assert res_1421_27["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "27" for q in res_1421_27["quotes"])

    res_58m = search_legal_provision("المادة 58 مكرر", "gosi-law-1421")
    assert res_58m["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "58 مكرر" for q in res_58m["quotes"])

    # Stale amended Art 38 in gosi-law-1421 MUST NOT be quoted as operative
    art_38 = get_article("gosi-law-1421", "38")
    assert art_38 is not None and _is_operative(art_38) is False
    res_38 = search_legal_provision("المادة 38", "gosi-law-1421")
    assert res_38["retrieval_scope"] == "summary_after_stale_fallback"
    assert res_38["quotes"] == []

    # SANED Law: operative Art 10 (90-day registration) & stale Art 1 refusal
    res_saned = search_legal_provision("التسجيل خلال تسعين يوماً من ترك العمل", "saned-law")
    assert res_saned["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "10" for q in res_saned["quotes"])

    art_s1 = get_article("saned-law", "1")
    assert art_s1 is not None and _is_operative(art_s1) is False
    res_saned1 = search_legal_provision("المادة 1", "saned-law")
    assert res_saned1["retrieval_scope"] == "summary_after_stale_fallback"
    assert res_saned1["quotes"] == []


# ── 4. HRSD PDF Change-Detection Profile & Paren Normalization ───────────────

def test_hrsd_pdf_regulation_profile_and_diff_engine():
    from scripts.ingest_laws import _normalize_pdf_parens, corpus_content_sha256

    assert "hrsd_pdf_regulation" in DETECTION_PROFILES
    prof = get_detection_profile("hrsd_pdf_regulation")
    assert prof["can_detect_article_cancellation"] is True
    assert prof["amended_text_is_consolidated"] is True
    assert prof["can_detect_article_amendment"] is True
    assert "inline_canceled_marker" in prof["article_level_signals"]
    assert "mukarrar_article_numbering" in prof["article_level_signals"]

    # Auto-polarity detection: mirrored lines get flipped, logical lines stay untouched.
    mirrored = ["المادة )4 مكرر(", "خلال عشرة )10( أيام."]
    assert _normalize_pdf_parens(mirrored) == ["المادة (4 مكرر)", "خلال عشرة (10) أيام."]
    logical = ["المادة (4 مكرر)", "خلال عشرة (10) أيام."]
    assert _normalize_pdf_parens(logical) == logical

    # Synthetic HRSD PDF corpus diff: edition change + cancel Art 5 + add Art 23 مكرر
    art1_v1 = {
        "id": "labor-exec-reg/art-1",
        "article_key": "labor-exec-reg:hrsd-1:aaaa1111",
        "article": "1",
        "text": "نص المادة الأولى الأصلي.",
        "status": "in_force",
        "text_status": "operative",
        "sha256": hashlib.sha256("نص المادة الأولى الأصلي.".encode()).hexdigest(),
    }
    art5_v1 = {
        "id": "labor-exec-reg/art-5",
        "article_key": "labor-exec-reg:hrsd-5:bbbb2222",
        "article": "5",
        "text": "نص المادة الخامسة الساري.",
        "status": "in_force",
        "text_status": "operative",
        "sha256": hashlib.sha256("نص المادة الخامسة الساري.".encode()).hexdigest(),
    }
    art5_v2 = {
        "id": "labor-exec-reg/art-5",
        "article_key": "labor-exec-reg:hrsd-5:bbbb2222",
        "article": "5",
        "text": "(ملغاة)",
        "status": "canceled",
        "text_status": "canceled",
        "sha256": hashlib.sha256("(ملغاة)".encode()).hexdigest(),
    }
    art23m_v2 = {
        "id": "labor-exec-reg/art-23-مكرر",
        "article_key": "labor-exec-reg:hrsd-23m:cccc3333",
        "article": "23 مكرر",
        "text": "نص مادة مكررة مضافة جديدة.",
        "status": "added",
        "text_status": "operative",
        "sha256": hashlib.sha256("نص مادة مكررة مضافة جديدة.".encode()).hexdigest(),
    }
    c1 = {
        "law": "labor-exec-reg",
        "change_detection_profile": "hrsd_pdf_regulation",
        "law_metadata": {"law_status": "in_force", "issuance_tools": [{"label": "قرار 115921"}]},
        "articles": [art1_v1, art5_v1],
        "content_sha256": corpus_content_sha256([art1_v1, art5_v1], law_status="in_force"),
    }
    c2 = {
        "law": "labor-exec-reg",
        "change_detection_profile": "hrsd_pdf_regulation",
        "law_metadata": {"law_status": "in_force", "issuance_tools": [{"label": "قرار 120000"}]},
        "articles": [art1_v1, art5_v2, art23m_v2],
        "content_sha256": corpus_content_sha256([art1_v1, art5_v2, art23m_v2], law_status="in_force"),
    }
    assert _is_operative(art5_v2) is False
    diff = diff_corpora(c1, c2)
    assert diff["has_legislative_change"] is True
    assert diff["requires_human_review"] is True
    assert [x["article"] for x in diff["article_level"]["canceled"]] == ["5"]
    assert [x["article"] for x in diff["article_level"]["added"]] == ["23 مكرر"]


# ── 5. Closed G3/G4 Gaps in Catalog & Upgraded Skills ────────────────────────

def test_g3_g4_gaps_closed_and_upgraded_skills_verify_citations():
    for doc_id in (
        "labor-exec-reg",
        "labor-inspection-reg",
        "gosi-law",
        "gosi-exec-reg",
        "gosi-law-1421",
        "saned-law",
    ):
        entry = get_catalog_entry(doc_id)
        assert entry is not None, doc_id
        assert entry["content_status"] == "official_verbatim_local"
        assert entry["quote_policy"] == "allow_verbatim"
        assert entry["known_gap"] is False

    for skill_id in ("labor-law-analysis", "compliance-check", "statement-of-claim"):
        cov = domain_coverage(skill_id)["coverage"]
        verbatim = set(cov["verbatim_instruments"])
        gaps = set(cov["known_gaps"])
        assert not ({"labor-exec-regulations", "gosi-law"} & gaps), skill_id
        assert not (verbatim & gaps), skill_id
        assert {"labor-exec-reg", "gosi-law", "gosi-exec-reg", "gosi-law-1421", "saned-law"} <= verbatim

    # Compliance check closed vat-law in Wave G5 while honestly keeping the
    # ZATCA VAT implementing regulations PDF bidi limitation as an open gap.
    comp_gaps = set(domain_coverage("compliance-check")["coverage"]["known_gaps"])
    assert "vat-exec-regulations" in comp_gaps

    # Every explicit `source/art-N` cited in upgraded labor & compliance skills exists in corpus.
    for skill_id in ("labor-law-analysis", "compliance-check"):
        content = read_skill(skill_id, include_content=True, max_chars=30000)["content"] or ""
        refs = re.findall(r"`([a-z0-9-]+)/art-([0-9]+(?:\s+مكرر(?:\s+[0-9]+)?)?)`", content)
        for src, art_num in refs:
            assert has_corpus(src), f"{skill_id} cited missing corpus {src}"
            corpus = load_corpus_file(src)
            assert any(str(a["article"]) == art_num for a in corpus["articles"]), (
                f"{skill_id} cited {src}/art-{art_num} which does not exist"
            )
