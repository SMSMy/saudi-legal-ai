"""Gen-2 retrieval unit tests (v0.9.0 / Slice 2).

Covers:
  - `arabic_stem.light_stem_arabic` & `proclitic_stem_variants` invariants
    (symmetric, min_stem >= 3, raw orthographic cues before folding, feminine
    plural bound pronouns, `الكتروني` nisba guard, no double-alif `ااء`).
  - `arabic._is_stopword_token` (preserves lexical legal words «معنى», «كلي»,
    «فهم», «ولي», «مالي» while excluding colloquial/pronoun stopwords).
  - Dual-channel SQLite FTS5 (`FTS_CACHE_SCHEMA_VERSION == "4"`) MATCH syntax.
  - Positive IDF / Okapi BM25 on small dense statutes (`rett-law`).
  - OOV resilience for colloquial queries + closed OOS rejection.
  - `GlobalFTSIndex` single-stem deduplication (`pdpl-exec-regulations` indexed
    once), domain filtering, zero stale/canceled/deferred leaks, and cross-law
    `search_legal_provision(query, source_id=None)`.
"""
from __future__ import annotations

from saudi_legal_mcp.tools.arabic import _is_stopword_token, tokenize_query
from saudi_legal_mcp.tools.arabic_stem import (
    light_stem_arabic,
    normalize_for_fts_stem,
    proclitic_stem_variants,
)
from saudi_legal_mcp.tools.corpus import _global_fts_index, search_global_articles
from saudi_legal_mcp.tools.fts import (
    FTS_CACHE_SCHEMA_VERSION,
    build_dual_fts_match_query,
)
from saudi_legal_mcp.tools.reasoning import search_legal_provision


def test_arabic_stem_invariants_and_guards():
    assert light_stem_arabic("مكافأة") == light_stem_arabic("مكافآت")
    assert light_stem_arabic("خدمة") == light_stem_arabic("خدمته")
    assert light_stem_arabic("عمولة") == light_stem_arabic("عمولته")
    assert light_stem_arabic("شركة") == light_stem_arabic("شركات")
    assert light_stem_arabic("بيانات") == light_stem_arabic("بياناتهم")
    assert light_stem_arabic("مالية") == light_stem_arabic("ماليًا") == light_stem_arabic("ماليا")
    assert light_stem_arabic("أولاً") == light_stem_arabic("أول")
    assert light_stem_arabic("وفقاً") == light_stem_arabic("وفق") == light_stem_arabic("وفقا")
    assert light_stem_arabic("تسربت") == light_stem_arabic("تسرب")
    assert light_stem_arabic("أفسخ") == light_stem_arabic("فسخ")
    assert light_stem_arabic("يتعثر") == light_stem_arabic("تعثر")
    assert light_stem_arabic("يستحق") == light_stem_arabic("تستحق") == light_stem_arabic("استحق")
    assert light_stem_arabic("تقدر") == light_stem_arabic("يقدر") == light_stem_arabic("قدرتها")
    assert light_stem_arabic("الاستحقاق") == light_stem_arabic("للاستحقاق") == light_stem_arabic("استحقاق")
    assert light_stem_arabic("دائن") == light_stem_arabic("دائنيهم")
    # No double-alif on hamza-on-ya construct plurals.
    assert "ااء" not in light_stem_arabic("دائنيهم")
    assert "ااء" not in light_stem_arabic("عملائهم")
    # Guards: `الكتروني` must not collapse to `كترو`, `عشرين`/`قانون`/`تنظيم` stay intact.
    assert light_stem_arabic("الكتروني") == "الكتروني"
    assert light_stem_arabic("إلكتروني") == "الكتروني"
    assert light_stem_arabic("قانون") == "قانون"
    assert light_stem_arabic("عشرين") == "عشرين"
    assert light_stem_arabic("تنظيم") == "تنظيم"
    assert light_stem_arabic("تنفيذ") == "تنفيذ"
    assert "نسب" in proclitic_stem_variants("بنسبة")
    assert "موظف" in proclitic_stem_variants("وللموظف")
    assert normalize_for_fts_stem("مكافأة نهاية الخدمة") == "مكافا نهاي خدم"


def test_stopword_token_keeps_legal_words_and_excludes_colloquial():
    for keep in ("معنى", "كلي", "فهم", "ولي", "مالي"):
        assert _is_stopword_token(keep) is False, keep
        assert keep in tokenize_query(keep), keep

    for drop in ("عندي", "لديهم", "عليهم", "منهم", "ويبي", "وهل", "ومتى", "بعضهم", "غيرها"):
        assert _is_stopword_token(drop) is True, drop
        assert tokenize_query(drop) == [], drop


def test_dual_channel_fts_schema_and_match_syntax():
    assert FTS_CACHE_SCHEMA_VERSION == "4"
    expr = build_dual_fts_match_query(["مكافأة", "الخدمة"])
    assert "{article_label chapter body amendment_history}" in expr
    assert "{label_stem chapter_stem body_stem}" in expr
    assert " OR " in expr


def test_small_dense_statute_positive_idf_rett_art2():
    res = search_legal_provision(
        "ما نسبة ضريبة التصرفات العقارية المفروضة على التصرف العقاري؟",
        "rett-law",
    )
    assert res["insufficient_evidence"] is False
    assert res["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "2" for q in res["quotes"])


def test_oov_resilience_and_oos_closure():
    # Colloquial OOV noise alongside valid in-vocab legal terms still retrieves.
    colloquial = search_legal_provision(
        "أونلاين عجبني أرجع المنتج خلال أسبوع",
        "e-commerce-law",
    )
    assert colloquial["insufficient_evidence"] is False
    assert any(q.get("article") == "13" for q in colloquial["quotes"])

    # Out-of-scope culinary and personal-status queries still fail closed.
    for oos in (
        "شروط وأحكام طبخ الكبسة السعودية",
        "شروط الطلاق وحضانة الأطفال والنفقة الزوجية",
    ):
        r_single = search_legal_provision(oos, "commercial-courts")
        assert r_single["insufficient_evidence"] is True
        assert r_single["quotes"] == []

        r_global = search_legal_provision(oos, source_id=None)
        assert r_global["insufficient_evidence"] is True
        assert r_global["quotes"] == []


def test_global_fts_deduplicates_stems_and_isolates_non_operative():
    gidx = _global_fts_index(as_of="2026-12-15")
    ids = [str(r.get("id") or "") for r in gidx.rows]
    # Every corpus article id must appear at most once (pdpl-exec-regulations not doubled).
    assert len(ids) == len(set(ids))
    assert sum(1 for aid in ids if aid.startswith("pdpl-exec-regulations/")) == 38
    # Zero canceled, stale base_not_operative, or deferred 2027-05-26 articles.
    for row in gidx.rows:
        assert row.get("status") != "canceled"
        assert row.get("text_status") != "base_not_operative"
        law = str((row.get("_corpus") or {}).get("law") or "")
        assert law not in ("designs-law", "plant-varieties-law", "integrated-circuits-law")

    # Domain filtering limits hits to the domain's verbatim instruments.
    labor_hits = search_global_articles("مكافأة نهاية الخدمة", domain="labor-law-analysis", limit=3)
    assert labor_hits
    assert all(h.get("_source_id") in ("labor-law", "labor-exec-reg", "labor-inspection-reg", "gosi-law", "gosi-law-1421", "saned-law", "labor-law-violations") for h in labor_hits)

    # Public search_legal_provision(source_id=None) stamps source_id on every quote.
    cross = search_legal_provision("مكافأة نهاية الخدمة عند انتهاء علاقة العمل", source_id=None)
    assert cross["insufficient_evidence"] is False
    assert cross["retrieval_scope"] == "global_verbatim_corpus"
    assert cross["sources_consulted"]
    assert all(q.get("source_id") for q in cross["quotes"])
    assert any(q.get("id") == "labor-law/art-84" for q in cross["quotes"])
