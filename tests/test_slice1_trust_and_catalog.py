"""
test_slice1_trust_and_catalog.py — Slice 1 (M0 + M-1) acceptance tests.

Covers:
  1. Canceled-article defense in depth (_is_operative, article_record, ingest_laws, D-025/D-027).
  2. Separated corpus article status counts + no false freshness="synced".
  3. Unified catalog (data/catalog/catalog.json) decoupled dimensions & §20.12 anti-mixing guards.
  4. Quarantine-only UQN RSS monitor (scripts/watch_uqn_rss.py) + sequence-gap detection (D-030).
  5. Governance artifacts: DATA-LICENSE separation & synced ROADMAP (D-005 / D-016 / D-031).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from saudi_legal_mcp.server import list_legal_domains
from saudi_legal_mcp.tools.catalog import (
    NON_LAW_REFERENCE_AUTHORITIES,
    SAUDI_INSTRUMENT_AUTHORITIES,
    allows_verbatim_quotes,
    catalog_entries,
    catalog_summary_counts,
    domain_coverage,
    get_catalog_entry,
    load_catalog,
    validate_catalog,
)
from saudi_legal_mcp.tools.corpus import (
    _is_operative,
    article_record,
    corpus_file_stats,
    corpus_stats,
    get_article,
    load_corpus_file,
    search_articles,
)
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.skills import VALID_DOMAINS
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── 1. Canceled-article defense in depth & honest stats (M0) ─────────────────

def test_is_operative_fails_closed_on_canceled_even_with_operative_tag():
    """Review #1 / D-025: status=canceled must fail inside _is_operative() itself,
    even if a legacy corpus file mistakenly labels text_status='operative'."""
    poisoned = {
        "id": "commercial-courts/art-38",
        "article": "38",
        "status": "canceled",
        "text_status": "operative",
        "text": "نص ملغى",
    }
    assert _is_operative(poisoned) is False
    rec = article_record(poisoned)
    assert rec["is_operative"] is False
    assert rec["text_status"] == "canceled"
    assert rec["quote_policy"] == "historical_only"


def test_commercial_courts_canceled_articles_38_39_are_non_operative_and_excluded():
    corpus = load_corpus_file("commercial-courts")
    assert corpus is not None
    by_num = {str(a.get("article")): a for a in corpus["articles"]}
    for num in ("38", "39"):
        art = by_num[num]
        assert art["status"] == "canceled"
        assert art["text_status"] == "canceled"
        assert _is_operative(art) is False
        assert get_article("commercial-courts", num) is None

    hits = search_articles("عبء الإثبات", "commercial-courts", limit=10, article_hints=["38", "39"])
    assert not ({"38", "39"} & {h.get("article") for h in hits})


def test_corpus_stats_separate_in_force_amended_added_canceled():
    """Review #2 / D-025: article_count is total stored records, never in-force count."""
    cc = corpus_file_stats("commercial-courts")
    assert cc["article_count"] == 96
    assert cc["active_count"] == 76
    assert cc["in_force_count"] == 75
    assert cc["amended_count"] == 1
    assert cc["added_count"] == 0
    assert cc["canceled_count"] == 20
    assert cc["operative_count"] == 76  # MOJ consolidated: 75 in_force + 1 operative amended (Art 16)
    assert (
        cc["in_force_count"] + cc["amended_count"] + cc["added_count"] + cc["canceled_count"]
        == cc["article_count"]
    )

    labor = corpus_stats("labor-law")
    assert labor["article_count"] == 245
    assert labor["active_count"] == 245
    assert labor["in_force_count"] == 139
    assert labor["amended_count"] == 100
    assert labor["added_count"] == 6
    assert labor["canceled_count"] == 0
    assert labor["operative_count"] == 145  # 139 in_force + 6 added (100 amended are base_not_operative)


def test_corpus_freshness_never_claims_synced_without_content_check():
    """M0 / §8.5: local verbatim quotes must not report freshness='synced'."""
    result = search_legal_provision("مكافأة نهاية الخدمة", "labor-law")
    assert result["quotes"]
    freshness = result["provenance"]["freshness"]
    assert freshness != "synced"
    assert freshness == "unmonitored"


def test_parse_boe_tags_canceled_and_emits_stable_article_keys():
    """D-025 + D-027: parse_boe marks canceled text_status='canceled' and assigns
    stable distinct article_key values independent of displayed article number."""
    pytest.importorskip("bs4")
    from scripts.ingest_laws import parse_boe

    html = """
    <html><body>
      <div class="article_item no_alternate" data-articleid="1001">
        <h3>المادة الأولى</h3>
        <div class="HTMLContainer">نص المادة الأولى السارية.</div>
      </div>
      <div class="article_item no_alternate canceled-article" data-articleid="1002">
        <h3>المادة الثانية</h3>
        <div class="HTMLContainer">نص المادة الثانية الملغاة.</div>
      </div>
      <div class="article_item no_alternate">
        <h3>المادة الثالثة</h3>
        <div class="HTMLContainer">نص المادة الثالثة الأصلية.</div>
      </div>
      <div class="article_item no_alternate">
        <h3>المادة الثالثة</h3>
        <div class="HTMLContainer">نص المادة الثالثة المكررة.</div>
      </div>
    </body></html>
    """.encode("utf-8")
    source = {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/test/1",
        "kind": "boe",
        "title_ar": "نظام اختبار",
        "instrument": "مرسوم اختبار",
        "publisher": "هيئة الخبراء",
        "min_articles": 1,
        "max_articles": 5,
    }
    parsed = parse_boe(html, source, "test-law")
    arts = {a["article"]: a for a in parsed["articles"]}

    assert arts["1"]["article_key"] == "test-law:boe-1001"
    assert arts["1"]["text_status"] == "operative"
    assert arts["1"]["quote_policy"] == "allow_verbatim"

    assert arts["2"]["article_key"] == "test-law:boe-1002"
    assert arts["2"]["status"] == "canceled"
    assert arts["2"]["text_status"] == "canceled"
    assert arts["2"]["quote_policy"] == "historical_only"
    assert _is_operative(arts["2"]) is False

    # Duplicate display number "3" preserves distinct stable article_keys.
    art3 = arts["3"]
    dup3 = art3["duplicate_versions"][0]
    assert art3["article_key"] != dup3["article_key"]


# ── 2. Unified Catalog & §20.12 Anti-Mixing Guards (M-1) ─────────────────────

def test_unified_catalog_passes_all_invariants():
    errors = validate_catalog(
        valid_regulations=VALID_REGULATIONS,
        valid_domains=VALID_DOMAINS,
        watch_registry_path=REPO_ROOT / "evals" / "source-registry.json",
    )
    assert errors == [], "\n".join(errors)
    assert load_catalog().get("schema_version") == "1.0"
    assert len(catalog_entries()) == 54


def test_anti_mixing_references_and_indices_are_never_counted_as_saudi_laws():
    """§20.12: regulation-index, saudi-laws, open-data-judicial-sources must never
    be classified or counted as Saudi statutory instruments."""
    for doc_id in ("regulation-index", "saudi-laws", "open-data-judicial-sources"):
        entry = get_catalog_entry(doc_id)
        assert entry is not None, doc_id
        assert entry["authority_type"] in NON_LAW_REFERENCE_AUTHORITIES
        assert entry["authority_type"] not in SAUDI_INSTRUMENT_AUTHORITIES
        assert entry["quote_policy"] != "allow_verbatim"
        assert allows_verbatim_quotes(doc_id) is False


def test_anti_mixing_fifa_and_saff_are_never_saudi_laws():
    """§20.12: FIFA and SAFF stay private_rulebook even if verbatim locally later."""
    for doc_id in ("fifa-rstp", "sports-law-saff"):
        entry = get_catalog_entry(doc_id)
        assert entry is not None
        assert entry["authority_type"] == "private_rulebook"
        assert entry["authority_type"] not in SAUDI_INSTRUMENT_AUTHORITIES


def test_anti_mixing_no_skill_file_as_source_file_anywhere():
    """§20.12: neither catalog.json nor source-registry.json may reference skills/."""
    for entry in catalog_entries():
        for field in ("summary_file", "source_file"):
            val = str(entry.get(field) or "").replace("\\", "/")
            assert "skills/" not in val, f"{entry['document_id']}.{field}={val}"

    reg = json.loads((REPO_ROOT / "evals" / "source-registry.json").read_text(encoding="utf-8"))
    for key, entry in reg.items():
        if key.startswith("_"):
            continue
        sf = str(entry.get("source_file") or "").replace("\\", "/")
        assert "skills/" not in sf, f"source-registry[{key}].source_file={sf}"


def test_documented_gaps_preserved_and_exposed_in_domain_coverage():
    """D-022 + §20.5: commercial-agency-law and e-transactions-law were closed
    in Final Gaps Wave into official_verbatim_local; remaining honest gaps
    (vat-exec-regulations) stay tracked and exposed in domain_coverage."""
    for doc_id in ("commercial-agency-law", "e-transactions-law"):
        entry = get_catalog_entry(doc_id)
        assert entry is not None
        assert entry["known_gap"] is False
        assert entry["content_status"] == "official_verbatim_local"
        assert entry["quote_policy"] == "allow_verbatim"

    contract_cov = domain_coverage("contract-review")
    assert "commercial-agency-law" in contract_cov["coverage"]["verbatim_instruments"]
    assert "e-transactions-law" in contract_cov["coverage"]["verbatim_instruments"]
    assert contract_cov["coverage"]["known_gaps"] == []

    comm_cov = domain_coverage("commercial-dispute")
    assert "commercial-courts" in comm_cov["coverage"]["verbatim_instruments"]
    assert "evidence-law" in comm_cov["coverage"]["verbatim_instruments"]
    assert "bankruptcy-law" in comm_cov["coverage"]["verbatim_instruments"]
    assert "enforcement-law" in comm_cov["coverage"]["verbatim_instruments"]
    assert "pleadings-law" in comm_cov["coverage"]["verbatim_instruments"]
    assert "competition-law" in comm_cov["coverage"]["verbatim_instruments"]
    assert "commercial-agency-law" in comm_cov["coverage"]["verbatim_instruments"]
    assert comm_cov["coverage"]["known_gaps"] == []

    comp_cov = domain_coverage("compliance-check")
    assert "vat-exec-regulations" in comp_cov["coverage"]["known_gaps"]


def test_catalog_counts_and_list_legal_domains_do_not_expose_combined_sources_count():
    """D-016 / §20.5: decoupled counts, never a single combined 'sources_count'."""
    counts = catalog_summary_counts()
    assert "sources_count" not in counts
    assert counts["verbatim_saudi_instruments_count"] == 46
    assert counts["summary_only_saudi_instruments_count"] == 1
    assert counts["documented_gap_saudi_instruments_count"] == 0
    assert counts["rulebooks_count"] == 2
    assert counts["reference_resources_count"] == 5
    assert counts["known_skill_gaps_count"] == 1

    domains_compact = list_legal_domains()
    assert domains_compact["detail"] == "compact"
    assert domains_compact["catalog_schema_version"] == "1.0"
    assert domains_compact["catalog_counts"] == counts
    assert domains_compact["sources"]

    domains_resp = list_legal_domains(detail="full")
    assert domains_resp["detail"] == "full"
    assert domains_resp["catalog_schema_version"] == "1.0"
    assert domains_resp["catalog_counts"] == counts
    assert set(domains_resp["domain_coverage"]) == VALID_DOMAINS


def test_summary_only_source_never_returns_verbatim_quotes():
    """§20.12: quote_policy=summary_only must never produce official_verbatim quotes."""
    assert allows_verbatim_quotes("zatca-e-invoicing") is False
    assert allows_verbatim_quotes("intellectual-property-law") is False
    assert allows_verbatim_quotes("competition-law") is True
    assert allows_verbatim_quotes("legal-profession-law") is True
    assert allows_verbatim_quotes("evidence-law") is True
    assert allows_verbatim_quotes("bankruptcy-law") is True
    assert allows_verbatim_quotes("whistleblower-protection") is True
    assert allows_verbatim_quotes("labor-law") is True
    res = search_legal_provision("المرحلة الأولى الإصدار والحفظ الفوترة الإلكترونية", "zatca-e-invoicing")
    assert res["quotes"] == []
    assert res["text_origin"] != "official_verbatim"


# ── 3. Quarantine-only UQN RSS monitor (D-030 / Review #4–5) ─────────────────

def test_uqn_rss_monitor_quarantines_new_items_and_detects_sequence_gap(tmp_path):
    from scripts.watch_uqn_rss import load_state, run_monitor

    rss_day1 = tmp_path / "rss_day1.xml"
    rss_day1.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel>
          <title>أم القرى — قرارات وأنظمة</title>
          <item>
            <title>الموافقة على نظام التصاميم</title>
            <link>https://uqn.gov.sa/decisions-and-regulations/4002502</link>
            <pubDate>Fri, 27 Nov 2026 08:00:00 +0300</pubDate>
          </item>
          <item>
            <title>قرار وزاري رقم 1</title>
            <link>https://uqn.gov.sa/decisions-and-regulations/4002501</link>
            <pubDate>Thu, 26 Nov 2026 08:00:00 +0300</pubDate>
          </item>
        </channel></rss>
        """,
        encoding="utf-8",
    )
    state_path = tmp_path / "state.json"
    quarantine_dir = tmp_path / "quarantine"

    # Run 1: discovers 4002501 & 4002502 into quarantine only.
    r1 = run_monitor(state_path=state_path, quarantine_dir=quarantine_dir, input_xml=rss_day1)
    assert r1["quarantine_only"] is True
    assert r1["highest_seen_id"] == 4002502
    assert r1["new_items_count"] == 2
    assert r1["sequence_gap_detected"] is False
    assert r1["quarantine_file"] and Path(r1["quarantine_file"]).exists()

    # Run 2 (same feed): idempotent — no new quarantine file.
    r2 = run_monitor(state_path=state_path, quarantine_dir=quarantine_dir, input_xml=rss_day1)
    assert r2["new_items_count"] == 0
    assert r2["sequence_gap_detected"] is False
    assert r2["quarantine_file"] is None

    # Run 3 (burst >50 items rolled off): min ID jumped from 4002502 to 4002560 → gap alert!
    rss_gap = tmp_path / "rss_gap.xml"
    rss_gap.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>قرار لاحق 2</title>
            <link>https://uqn.gov.sa/decisions-and-regulations/4002561</link>
          </item>
          <item>
            <title>قرار لاحق 1</title>
            <link>https://uqn.gov.sa/decisions-and-regulations/4002560</link>
          </item>
        </channel></rss>
        """,
        encoding="utf-8",
    )
    r3 = run_monitor(state_path=state_path, quarantine_dir=quarantine_dir, input_xml=rss_gap)
    assert r3["sequence_gap_detected"] is True
    assert r3["gap_span"]["after_id"] == 4002502
    assert r3["gap_span"]["before_id"] == 4002560
    assert r3["gap_span"]["missing_count_estimate"] == 57
    assert r3["highest_seen_id"] == 4002561

    # Run 4 (malformed XML): fails closed and preserves prior state intact.
    bad_xml = tmp_path / "bad.xml"
    bad_xml.write_text("<html>not rss", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed RSS XML"):
        run_monitor(state_path=state_path, quarantine_dir=quarantine_dir, input_xml=bad_xml)
    preserved = load_state(state_path)
    assert preserved["highest_seen_id"] == 4002561


def test_uqn_rss_monitor_rejects_non_allowlisted_host():
    from scripts.watch_uqn_rss import fetch_rss

    with pytest.raises(ValueError, match="HTTPS required"):
        fetch_rss("http://uqn.gov.sa/rssFeed/21")
    with pytest.raises(ValueError, match="non-allowlisted"):
        fetch_rss("https://example.com/rssFeed/21")
    with pytest.raises(ValueError, match="non-allowlisted"):
        fetch_rss("https://uqn.gov.sa@evil.com/rssFeed/21")


def test_uqn_rss_monitor_surfaces_unparsed_link_items_in_quarantine(tmp_path):
    """D-030: unexpected URL slug changes must surface in quarantine, never drop silently."""
    from scripts.watch_uqn_rss import run_monitor

    rss_slug = tmp_path / "rss_slug.xml"
    rss_slug.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>نظام جديد بصيغة رابط مختلفة</title>
            <link>https://uqn.gov.sa/new-beta-slug/designs-law</link>
          </item>
        </channel></rss>
        """,
        encoding="utf-8",
    )
    report = run_monitor(
        state_path=tmp_path / "state.json",
        quarantine_dir=tmp_path / "quarantine",
        input_xml=rss_slug,
    )
    assert report["unparsed_link_items_count"] == 1
    assert report["quarantine_file"] and Path(report["quarantine_file"]).exists()


# ── 4. Governance & License Hygiene (D-005 / D-031) ──────────────────────────

def test_data_license_and_synced_roadmap_exist():
    data_license = REPO_ROOT / "DATA-LICENSE"
    assert data_license.exists()
    dl_text = data_license.read_text(encoding="utf-8")
    assert "MIT" in dl_text
    assert "uqn.gov.sa" in dl_text
    assert "laws.boe.gov.sa" in dl_text

    roadmap = (REPO_ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    assert "D-005" in roadmap
    assert "DATA-LICENSE" in roadmap
    assert "الطريق الوحيد لـ`verified`" not in roadmap
