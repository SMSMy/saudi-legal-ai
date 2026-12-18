"""
test_brief_selection_and_summary_hygiene.py — regression locks for field-test
findings after v0.8.0:

  1. `get_legal_brief` on the commercial-shipment scenario selects only the
     focused relevant set (Art 16 jurisdiction + Art 164 compensation/fees +
     Art 6 claim-value rule) and never attaches low-relevance procedural tail
     articles (e.g. Commercial Courts Art 11 service-of-notice or Art 35
     urgent requests).
  2. `search_legal_provision` on a corpus-backed source never appends an
     unverified/off-topic `hand_written_summary` section next to official
     verbatim quotes (e.g. Art 16 direct query must return only official
     `matched_sections`, with no `to_verify` / `[يحتاج تحقق]` section).
  3. Normalized/proclitic duplicate query terms collapse before FTS scoring.
"""
from __future__ import annotations

from saudi_legal_mcp.tools._summary_search import summary_supplement_allowed
from saudi_legal_mcp.tools.fts import (
    _canonical_query_term_key,
    _dedupe_query_terms,
)
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    search_legal_provision,
)

SHIPMENT_SCENARIO = (
    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
    "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية. "
    "وفازت المؤسسة على الشركة. "
    "السؤال: علماً أن المبلغ 5600 ريال. "
    "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
)
CONVERSATIONAL_SHIPMENT_SCENARIO = "طيب تمام استخدمه وقل لي " + SHIPMENT_SCENARIO
_RELEVANT_SHIPMENT_IDS = {
    "commercial-courts/art-16",
    "commercial-courts-exec-reg/art-164",
    "commercial-courts-exec-reg/art-6",
}
_NOISE_SHIPMENT_IDS = {
    "commercial-courts/art-11",  # service-of-notice addresses
    "commercial-courts/art-35",  # urgent-request expiry
}


def test_shipment_brief_selects_focused_relevant_quotes_without_procedural_noise():
    for scenario in (SHIPMENT_SCENARIO, CONVERSATIONAL_SHIPMENT_SCENARIO):
        for source_id in (None, "commercial-courts"):
            result = build_legal_brief(
                scenario=scenario,
                domain="commercial-dispute",
                source_id=source_id,
            )
            ids = [str(q.get("id") or "") for q in result["quotes"]]
            assert "commercial-courts/art-16" in ids, (scenario, source_id, ids)
            assert "commercial-courts-exec-reg/art-164" in ids, (scenario, source_id, ids)
            assert "commercial-courts-exec-reg/art-6" in ids, (scenario, source_id, ids)
            assert len(ids) <= 3, (scenario, source_id, ids)
            assert not (_NOISE_SHIPMENT_IDS & set(ids)), (scenario, source_id, ids)
            assert set(ids) <= _RELEVANT_SHIPMENT_IDS, (scenario, source_id, ids)
            assert all(q.get("text_origin") == "official_verbatim" for q in result["quotes"])


def test_direct_article_16_search_never_attaches_unverified_summary_section():
    for query in (
        "المادة 16 المحاكم التجارية",
        "المادة 16 اختصاص المحكمة التجارية",
        "اختصاص المحكمة التجارية",
    ):
        result = search_legal_provision(query, "commercial-courts")
        assert result["retrieval_scope"] == "verbatim_corpus", query
        assert result["quotes"], query
        assert any(q["id"] == "commercial-courts/art-16" for q in result["quotes"]), query
        assert result.get("summary_supplement") is False, query
        origins = [m.get("text_origin") for m in result["matched_sections"]]
        assert origins and all(o == "official_verbatim" for o in origins), (query, origins)
        for section in result["matched_sections"]:
            body = str(section.get("body") or "")
            assert "to_verify" not in body, query
            assert "[يحتاج تحقق]" not in body, query


def test_summary_supplement_guard_filters_unverified_and_mismatched_sections():
    unverified = {
        "heading": "### 1. الاختصاص الحصري للمحكمة العمالية",
        "body": "| حالة التحقق | to_verify | <!-- TODO: يحتاج تحقق -->",
    }
    quotes_16 = [{"id": "commercial-courts/art-16", "article": "16"}]
    assert summary_supplement_allowed(
        unverified, "اختصاص المحكمة التجارية", quotes_16
    ) is False

    mismatched = {
        "heading": "## مدة عدم سماع الدعوى التجارية",
        "body": "لا تُسمع الدعوى التجارية بعد مضي خمس سنوات (المادة 24).",
    }
    assert summary_supplement_allowed(
        mismatched, "المادة 16 المحاكم التجارية", quotes_16
    ) is False

    clean_match = {
        "heading": "## مدة عدم سماع الدعوى التجارية",
        "body": "القاعدة العامة: خمس سنوات من نشوء الحق (المادة 24).",
    }
    assert summary_supplement_allowed(
        clean_match,
        "المادة 24 خمس سنوات",
        [{"id": "commercial-courts/art-24", "article": "24"}],
    ) is True


def test_query_term_dedupe_collapses_normalized_and_proclitic_duplicates():
    terms = ["مؤسسة", "المؤسسة", "وشركة", "الشركة", "تجارية"]
    assert _canonical_query_term_key("مؤسسة") == _canonical_query_term_key("المؤسسة")
    assert _canonical_query_term_key("وشركة") == _canonical_query_term_key("الشركة")
    assert _dedupe_query_terms(terms) == ["مؤسسة", "وشركة", "تجارية"]

    # Contextual additions remain deduplicated even when normalized duplicates
    # existed in the original query.
    expanded = ["تاجر", "المطالبة", "مطالبه", "سنوات", "تسمع", "دعاوى"]
    deduped = _dedupe_query_terms(expanded)
    assert len(deduped) == len({_canonical_query_term_key(t) for t in deduped})
