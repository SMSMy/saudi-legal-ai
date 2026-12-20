"""
test_phase_b.py — Phase B acceptance (plan §2/§7/§9-ب).

Covers the structured amendments[] model + v1 composition:
  - schema, ordering, and per-article outcomes for 53/74/75/107 + PDPL-4;
  - v1 rules: article-scope chains compose to a *candidate* (still
    needs_review — never verified, never quoted); paragraph/insert,
    lexical, restructure, cancel and renumber rows are explicitly
    withheld (needs_review) or refused (failed);
  - typo display fixes never touch text/sha256 (§2.5);
  - golden values stay TEMPORARY until licensed review.
"""
from __future__ import annotations

import hashlib

from saudi_legal_mcp.tools.corpus import (
    article_record,
    get_article,
    load_corpus_file,
)
from saudi_legal_mcp.tools.reasoning import search_legal_provision


def _law(stem: str, num: str) -> dict:
    a = get_article(stem, num)
    assert a is not None
    return a


def _ops(article: dict) -> list[dict]:
    ops = article.get("amendments") or []
    assert ops, f"art-{article.get('article')}: amendments[] must be non-empty"
    return ops


_BOE_STALE_STEMS = (
    "vat-law",
    "gosi-law-1421",
    "commercial-agency-law",
    "e-transactions-law",
    "saned-law",
    "trademarks-law",
    "patents-law-1425",
)


def test_amendments_schema_and_fields():
    required = {
        "op_id", "scope", "target", "op", "insert_after", "quoted_text",
        "instrument", "issued_on_hijri", "issued_on_iso",
        "effective_on_hijri", "effective_on_iso", "effective_order",
        "parse_status",
    }
    for stem in ("labor-law", "pdpl", *_BOE_STALE_STEMS):
        corpus = load_corpus_file(stem)
        assert corpus, stem
        for article in corpus.get("articles", []):
            if article.get("status") != "amended":
                continue
            for op in _ops(article):
                missing = required - set(op.keys())
                assert not missing, f"{stem} art-{article.get('article')}: {missing}"
                assert op["parse_status"] in ("validated", "needs_review", "failed")


def test_ops_ordered_by_effective_date():
    for stem, num in (("gosi-law-1421", "38"), ("gosi-law-1421", "62"), ("e-transactions-law", "24")):
        ops = _ops(_law(stem, num))
        keys = [(o.get("effective_on_iso") or "9999", o.get("effective_order", 0)) for o in ops]
        assert keys == sorted(keys), f"{stem}/art-{num}: ops not in effective order"


def test_etx_24_validated_article_replace_with_correct_date():
    ops = _ops(_law("e-transactions-law", "24"))
    assert [(o["scope"], o["op"], o["parse_status"]) for o in ops] == [
        ("article", "replace", "validated"),
    ]
    assert ops[0]["instrument"] == "م/57" and ops[0]["effective_on_iso"] == "2015-05-20"


def test_labor_53_75_official_consolidated_operative_text():
    """Slice 4 upgrade: labor-law is now ingested directly from HRSD's official
    consolidated PDF through Royal Decree M/44, so Arts 53 & 75 are operative
    verbatim without requiring Phase B composition."""
    a53 = _law("labor-law", "53")
    assert a53["status"] == "in_force"
    assert a53["text_status"] == "operative"
    assert a53["quote_policy"] == "allow_verbatim"
    assert a53["consolidation_status"] == "not_required"
    assert a53["consolidated_text"] is None
    assert "مائة وثمانين" in a53["text"]
    assert "hrsd.gov.sa" in (a53.get("document_url") or "")

    a75 = _law("labor-law", "75")
    assert a75["status"] == "in_force"
    assert a75["text_status"] == "operative"
    assert "ثلاثين" in a75["text"] and "ستين" in a75["text"]


def test_etx_24_and_saned_7_consolidated_candidates_needs_review():
    a24 = _law("e-transactions-law", "24")
    assert a24["consolidation_status"] == "needs_review"
    assert a24["consolidation_method"] == "consolidated_from_instruments"
    text24 = a24["consolidated_text"]
    assert text24 and "مع عدم الإخلال بأي عقوبة" in text24
    assert a24["consolidation_sha256"] == hashlib.sha256(text24.encode("utf-8")).hexdigest()

    a7 = _law("saned-law", "7")
    assert a7["consolidation_status"] == "needs_review"
    text7 = a7["consolidated_text"]
    assert text7 and "2%" in text7
    assert a7["consolidation_sha256"] == hashlib.sha256(text7.encode("utf-8")).hexdigest()


def test_gosi_38_paragraph_replace_withheld_explicitly():
    a = _law("gosi-law-1421", "38")
    ops = _ops(a)
    assert any(
        o["scope"] == "paragraph" and o["op"] == "replace" and o["parse_status"] == "validated"
        for o in ops
    ), [(o["scope"], o["op"], o.get("target")) for o in ops]
    assert a["consolidation_status"] == "needs_review"
    assert a["consolidated_text"] is None


def test_gosi_62_mixed_ops_withheld():
    a = _law("gosi-law-1421", "62")
    ops = _ops(a)
    assert len(ops) >= 2
    assert a["consolidation_status"] == "needs_review"
    assert a["consolidated_text"] is None


def test_pdpl4_official_consolidated_operative_text():
    """Phase 1 upgrade: PDPL is now ingested directly from SDAIA's official
    consolidated PDF incorporating Royal Decree M/148, so Art. 4 is operative
    verbatim without requiring Phase B composition."""
    corpus = load_corpus_file("pdpl")
    a = next(x for x in corpus["articles"] if str(x.get("article")) == "4")
    assert a["status"] == "in_force"
    assert a["text_status"] == "operative"
    assert a["quote_policy"] == "allow_verbatim"
    assert a["consolidation_status"] == "not_required"
    assert a["consolidated_text"] is None
    assert "الحق في العلم" in a["text"]
    assert "sdaia.gov.sa" in (a.get("document_url") or "")


def test_no_verified_status_in_v1():
    for stem in ("labor-law", "pdpl", *_BOE_STALE_STEMS):
        corpus = load_corpus_file(stem)
        for article in corpus.get("articles", []):
            assert article.get("consolidation_status") in (
                "needs_review", "failed", "not_required",
            ), f"{stem} art-{article.get('article')}"
            if article.get("consolidation_status") != "needs_review":
                assert article.get("consolidated_text") is None


def test_in_force_rows_need_no_consolidation():
    a = get_article("labor-law", "84")
    assert a is not None
    assert a["consolidation_status"] == "not_required"
    assert a["consolidated_text"] is None


def test_cancel_rows_marked_canceled_not_composed():
    # HRSD consolidated labor-law natively marks Art. 150, 197, 203 as canceled.
    labor_corpus = load_corpus_file("labor-law")
    assert labor_corpus is not None
    labor_by_num = {str(x.get("article")): x for x in labor_corpus["articles"]}
    for num in ("150", "197", "203"):
        art = labor_by_num[num]
        assert art["status"] == "canceled"
        assert art["text_status"] == "canceled"
        assert art["consolidation_status"] == "not_required"
        assert art["consolidated_text"] is None

    # SDAIA consolidated PDPL natively marks Art. 32 as canceled / non-operative.
    corpus = load_corpus_file("pdpl")
    a32 = next(x for x in corpus["articles"] if str(x.get("article")) == "32")
    assert a32["status"] == "canceled"
    assert a32["text_status"] == "canceled"
    assert a32["consolidation_status"] == "not_required"
    assert a32["consolidated_text"] is None


def test_quotes_carry_ops_but_never_composed_text():
    for stem, num in (
        ("e-transactions-law", "24"),
        ("saned-law", "7"),
        ("gosi-law-1421", "38"),
        ("vat-law", "2"),
    ):
        rec = article_record(_law(stem, num))
        assert rec["is_operative"] is False
        assert rec["amendments"], (stem, num)
        assert "consolidated_text" not in rec
        assert rec["consolidation_status"] == "needs_review"


def test_stale_still_never_quoted_with_model_present():
    result = search_legal_provision("نص المادة 2 من نظام ضريبة القيمة المضافة", "vat-law")
    assert [q.get("article") for q in result.get("quotes", [])] == []
    assert "2" in [n.get("article") for n in result.get("amendment_notices", [])]


def test_labor_234_consolidated_clean_spelling():
    a = _law("labor-law", "234")
    assert "شهراً" in a["text"]
    assert "شهاً" not in a["text"]
    assert hashlib.sha256(a["text"].encode("utf-8")).hexdigest() == a["sha256"]


def test_effective_not_before_issued_where_both_known():
    for stem in ("labor-law", "pdpl", *_BOE_STALE_STEMS):
        corpus = load_corpus_file(stem)
        for article in corpus.get("articles", []):
            for op in article.get("amendments", []):
                iso_e, iso_i = op.get("effective_on_iso"), op.get("issued_on_iso")
                if iso_e and iso_i:
                    assert iso_e >= iso_i, (
                        f"{stem} art-{article.get('article')} {op.get('op_id')}: "
                        f"effective {iso_e} < issued {iso_i}"
                    )


def test_notice_cites_structured_latest_operation():
    result = search_legal_provision("نص المادة 24 من نظام التعاملات الإلكترونية", "e-transactions-law")
    notices = result.get("amendment_notices", [])
    n24 = next(n for n in notices if n.get("article") == "24")
    assert n24.get("operation") == "استبدال كامل للمادة"
    assert n24.get("instrument") == "م/57"
    assert n24.get("effective_on_iso") == "2015-05-20"
