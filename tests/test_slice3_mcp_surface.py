"""Slice 3 unit tests: streamlined 7-tool MCP surface + O(1) `get_legal_article`."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from saudi_legal_mcp import server
from saudi_legal_mcp.tools.corpus import (
    clear_corpus_caches,
    normalize_requested_article,
)
from saudi_legal_mcp.tools.reasoning import get_legal_article
from saudi_legal_mcp.tools.search import find_risks
from saudi_legal_mcp.tools.sources import build_source_status_fields, read_source


def test_normalize_requested_article_variants():
    assert normalize_requested_article("84") == "84"
    assert normalize_requested_article(84) == "84"
    assert normalize_requested_article("٨٤") == "84"
    assert normalize_requested_article("المادة 84") == "84"
    assert normalize_requested_article("المادة الرابعة والثمانون") == "84"
    assert normalize_requested_article("16 مكرر 1") == "16 مكرر 1"
    assert normalize_requested_article("16-مكرر-1") == "16 مكرر 1"
    assert normalize_requested_article("١٦ مكرر (١)") == "16 مكرر 1"
    assert normalize_requested_article("1 / 163") == "1/163"
    assert normalize_requested_article("المادة 22-مكرر") == "22 مكرر"


def test_get_legal_article_isolation_caps_and_speed():
    # Single operative article — full uncapped text + O(1) warm lookup < 5ms.
    first = get_legal_article("labor-law", "84")
    assert first["insufficient_evidence"] is False
    assert first["retrieval_scope"] == "direct_article_lookup"
    assert [q["id"] for q in first["quotes"]] == ["labor-law/art-84"]
    assert first["quotes"][0]["is_operative"] is True
    assert isinstance(first["related_articles"], list)
    for rel in first["related_articles"]:
        assert {"article_id", "title_ar", "relation"} <= set(rel)
    assert get_legal_article("labor-law", "84", include_related=False)["related_articles"] == []

    # Warm timing over 10 runs (median < 5ms).
    samples_ms: list[float] = []
    for _ in range(10):
        t0 = time.perf_counter()
        res = get_legal_article("labor-law", "84")
        samples_ms.append((time.perf_counter() - t0) * 1000.0)
        assert res["quotes"][0]["id"] == "labor-law/art-84"
    samples_ms.sort()
    median_ms = samples_ms[len(samples_ms) // 2]
    assert median_ms < 5.0, f"Warm get_legal_article median too slow: {median_ms:.2f}ms"

    # Multi-article lookup + ordinal form + mukarrar + compound slash.
    multi = get_legal_article("companies-law", ["4", "156"])
    assert {q["id"] for q in multi["quotes"]} == {"companies-law/art-4", "companies-law/art-156"}

    ordinal = get_legal_article("labor-law", "الرابعة والثمانون")
    assert [q["id"] for q in ordinal["quotes"]] == ["labor-law/art-84"]

    mukarrar = get_legal_article("labor-exec-reg", "16 مكرر 1")
    assert [q["id"] for q in mukarrar["quotes"]] == ["labor-exec-reg/art-16-مكرر-1"]

    compound = get_legal_article("pleadings-exec-reg", "1/163")
    assert [q["id"] for q in compound["quotes"]] == ["pleadings-exec-reg/art-1/163"]

    # Mixed batch: operative + canceled + missing in one call.
    mixed = get_legal_article("commercial-courts", ["16", "38", "999"])
    assert [q["id"] for q in mixed["quotes"]] == ["commercial-courts/art-16"]
    assert [n["article_id"] for n in mixed["canceled_notices"]] == ["commercial-courts/art-38"]
    assert mixed["not_found_articles"] == ["999"]
    assert mixed["insufficient_evidence"] is False

    # Canceled-only fails closed.
    canc = get_legal_article("commercial-courts", "38")
    assert canc["insufficient_evidence"] is True
    assert canc["quotes"] == []
    assert canc["retrieval_scope"] == "canceled_article_notice"
    assert [n["article_id"] for n in canc["canceled_notices"]] == ["commercial-courts/art-38"]

    # Consolidated HRSD M/44 labor-law Art 53 is directly quotable as operative.
    l53 = get_legal_article("labor-law", "53")
    assert l53["insufficient_evidence"] is False
    assert [q["id"] for q in l53["quotes"]] == ["labor-law/art-53"]
    assert "مائة وثمانين" in l53["quotes"][0]["text"]

    # Amended base_not_operative fails closed and isolates into amendment_notices[].
    stale = get_legal_article("vat-law", "2")
    assert stale["insufficient_evidence"] is True
    assert stale["quotes"] == []
    assert stale["retrieval_scope"] == "direct_article_amended_not_operative"
    assert stale["status_banner"]["code"] == "amended_base_not_operative"
    assert any(n["article_id"] == "vat-law/art-2" for n in stale["amendment_notices"])

    # Deferred law with require_in_force=True fails closed; False exposes flagged text.
    deferred_blocked = get_legal_article(
        "designs-law", "20", as_of="2026-12-15", require_in_force=True
    )
    assert deferred_blocked["insufficient_evidence"] is True
    assert deferred_blocked["not_yet_effective"] is True
    assert deferred_blocked["quotes"] == []

    deferred_open = get_legal_article(
        "designs-law", "20", as_of="2026-12-15", require_in_force=False
    )
    assert deferred_open["insufficient_evidence"] is False
    assert deferred_open["quotes"][0]["not_yet_effective"] is True
    assert deferred_open["quotes"][0]["is_operative"] is False

    # Max 10 articles cap & unknown/non-corpus errors.
    too_many = get_legal_article("labor-law", [str(i) for i in range(1, 12)])
    assert "error" in too_many and too_many["max_articles"] == 10
    unknown = get_legal_article("labor-la", "84")
    assert "error" in unknown and "labor-law" in unknown["did_you_mean"]
    non_corpus = get_legal_article("zatca-e-invoicing", "1")
    assert "error" in non_corpus and non_corpus["retrieval_scope"] == "no_verbatim_corpus"

    # include_amendments=False omits raw amendment_history on operative quotes.
    clear_corpus_caches()
    no_hist = get_legal_article("labor-law", "84", include_amendments=False)
    assert "amendment_history" not in no_hist["quotes"][0]


def test_list_legal_domains_compact_and_full_modes():
    compact_all = server.list_legal_domains()
    assert compact_all["detail"] == "compact"
    assert "sources" in compact_all
    assert "provenance_by_source" not in compact_all
    required_keys = {
        "source_id", "title_ar", "authority_type",
        "content_status", "instrument_status", "operative_count",
    }
    assert required_keys <= set(compact_all["sources"][0])

    compact_labor = server.list_legal_domains(domain="labor-law-analysis", detail="compact")
    raw_bytes = json.dumps(compact_labor, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(raw_bytes) <= 4096, f"Domain compact payload exceeded 4 KB: {len(raw_bytes)} bytes"
    assert any(s["source_id"] == "labor-law" for s in compact_labor["sources"])

    full = server.list_legal_domains(domain="labor-law-analysis", detail="full")
    assert full["detail"] == "full"
    assert list(full["domain_coverage"]) == ["labor-law-analysis"]
    assert "provenance_by_source" in full

    bad_detail = server.list_legal_domains(detail="verbose")
    assert "error" in bad_detail
    bad_domain = server.list_legal_domains(domain="unknown-domain")
    assert "error" in bad_domain


def test_get_regulation_source_merges_status_and_review_due_warning(monkeypatch):
    reg = read_source("commercial-courts")
    assert reg["warning"]
    assert "field_tested" not in reg["warning"]
    assert "unverified" not in reg["warning"]
    assert reg["fetched_date"]
    assert "review_due_at" in reg
    assert reg["statutory_status_label_ar"]

    # Simulate an approaching review_due_at manifest value.
    from saudi_legal_mcp.tools import manifests as manifests_mod

    monkeypatch.setattr(
        manifests_mod,
        "read_manifest",
        lambda _sid: {"verification_status": "field_tested", "review_due_at": "2026-12-25T00:00:00Z"},
    )
    fields = build_source_status_fields("commercial-courts")
    assert "موعد المراجعة" in (fields["warning"] or "")


def test_search_contract_risks_bilingual_query_and_policy():
    ar = server.search_contract_risks(query="تحكيم")
    assert ar["total_found"] > 0
    assert ar["query"]["query"] == "تحكيم"
    assert all("_policy" in r for r in ar["risks"])

    en = server.search_contract_risks(query="arbitration")
    assert en["total_found"] > 0
    assert any("arbitration" in (r["recommended_revision"] + r["clause_text"] + r["risk_reason"]).lower() for r in en["risks"])

    # Exact existing contract_type filter still works alongside query.
    combined = find_risks(contract_type="SaaS Agreement", query="jurisdiction")
    assert combined["total_found"] > 0
    assert combined["match_confidence"] is None


def test_report_source_issue_registered_only_when_enabled():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert len(names) == 7
    assert "report_source_issue" not in names
    assert "get_legal_context" not in names
    assert "get_source_status" not in names
    assert Path(server.__file__).is_file()
