"""
test_e2e_designs_law_flip.py — Slice 1 end-to-end proof (D-030 / D-032 / Review #5).

Proves the complete pipeline without network dependency or a regional worker:
  1. Official UQN URL `/decisions-and-regulations/4002502` classifies honestly
     as `law_document_url` (never `portal`).
  2. Golden official fixture `tests/fixtures/uqn_designs_law_4002502.html`
     passes `scripts/ingest_laws.py::parse_uqn` (48 contiguous articles, zero
     empty texts, zero HTML tags, valid per-article SHA-256 + `article_key`).
  3. Structural drift in the UQN page fails closed (raises ValueError, writes
     nothing).
  4. Real eval-question flip in an isolated sandboxed data directory:
     - BEFORE ingestion: "ما مدة حماية شهادة التصميم في نظام التصاميم؟"
       returns `insufficient_evidence: True` and `quotes: []`.
     - AFTER ingestion through `parse_uqn` + `write_corpus`: the exact same
       query flips to `insufficient_evidence: False`, `retrieval_scope ==
       "verbatim_corpus"`, and quotes official Article 20 ("خمس عشرة سنة")
       with `law_document_url`, valid `sha256`, and honest freshness.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("bs4")

from saudi_legal_mcp.tools import catalog as catalog_mod
from saudi_legal_mcp.tools import corpus as corpus_mod
from saudi_legal_mcp.tools import reasoning as reasoning_mod
from saudi_legal_mcp.tools import sources as sources_mod
from saudi_legal_mcp.tools.provenance import LINK_DOCUMENT, TEXT_ORIGIN_OFFICIAL, classify_url
from scripts.ingest_laws import SOURCES, parse_uqn, write_corpus

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "uqn_designs_law_4002502.html"
DESIGNS_URL = "https://www.uqn.gov.sa/decisions-and-regulations/4002502"


def test_uqn_decisions_url_classifies_as_law_document_url():
    for url in (
        DESIGNS_URL,
        "https://uqn.gov.sa/decisions-and-regulations/4002502",
    ):
        info = classify_url(url)
        assert info["link_type"] == LINK_DOCUMENT, url
        assert info["is_deep_link"] is False


def test_designs_law_golden_fixture_parses_all_48_articles_cleanly():
    assert FIXTURE_PATH.exists(), f"missing golden fixture: {FIXTURE_PATH}"
    html_bytes = FIXTURE_PATH.read_bytes()
    parsed = parse_uqn(html_bytes, SOURCES["designs-law"], "designs-law")

    assert parsed["article_count"] == 48
    assert len(parsed["articles"]) == 48
    assert parsed["published_at"] == "2026-11-27"
    assert parsed["published_hijri"] == "1448-06-17"
    assert parsed["document_url"] == DESIGNS_URL
    assert parsed["safety"]["contiguous_numbers"] is True
    assert parsed["safety"]["empty_in_force_articles"] == 0
    assert parsed["safety"]["html_tags_in_text"] is False

    by_num = {a["article"]: a for a in parsed["articles"]}
    assert set(by_num) == {str(i) for i in range(1, 49)}

    # Verify per-article SHA-256 and stable article_key (D-027).
    keys = set()
    for art in parsed["articles"]:
        assert art["sha256"] == hashlib.sha256(art["text"].encode("utf-8")).hexdigest()
        assert art["article_key"].startswith("designs-law:uqn-")
        assert art["quote_policy"] == "allow_verbatim"
        keys.add(art["article_key"])
    assert len(keys) == 48

    assert "خمس عشرة سنة" in by_num["20"]["text"]
    assert "مائة وثمانين" in by_num["48"]["text"]


def test_designs_law_parser_fails_closed_on_structure_change(tmp_path):
    """D-030: UQN is beta; any layout change must fail closed and write nothing."""
    broken_html = (
        FIXTURE_PATH.read_text(encoding="utf-8")
        .replace('class="article-desc"', 'class="redesigned-beta-body"')
        .encode("utf-8")
    )
    with pytest.raises(ValueError, match="article-desc"):
        parse_uqn(broken_html, SOURCES["designs-law"], "designs-law")
    assert list(tmp_path.glob("*.json")) == []


def test_end_to_end_eval_question_flips_from_insufficient_evidence_to_verbatim_quote(
    tmp_path, monkeypatch
):
    """Review #5 core milestone: one real official instrument crosses the ingest
    gate and flips a real eval question from insufficient_evidence=True to a
    verbatim, linked, hashed quote."""
    query = "ما مدة حماية شهادة التصميم في نظام التصاميم؟"

    # ── BEFORE ingestion: real IP summary has no Designs Law coverage ────────
    before = reasoning_mod.search_legal_provision(
        query,
        "intellectual-property-law",
        apply_confidence_gate=True,
    )
    assert before["insufficient_evidence"] is True
    assert before["quotes"] == []

    # ── Ingest golden fixture into an isolated sandboxed data tree ───────────
    sandbox_data = tmp_path / "data"
    (sandbox_data / "corpus").mkdir(parents=True)
    (sandbox_data / "sources").mkdir(parents=True)
    (sandbox_data / "catalog").mkdir(parents=True)

    # Copy the existing IP summary so the sandbox mirrors real runtime layout.
    src_ip = REPO_ROOT / "saudi_legal_mcp" / "data" / "sources" / "intellectual-property-law.md"
    shutil.copy2(src_ip, sandbox_data / "sources" / "intellectual-property-law.md")

    # Minimal summary stub for the split designs-law instrument in sandbox.
    (sandbox_data / "sources" / "designs-law.md").write_text(
        "# نظام التصاميم\n\n"
        "## نظرة عامة\n"
        f"- المصدر الرسمي: {DESIGNS_URL}\n",
        encoding="utf-8",
    )

    # Parse and write real verbatim corpus via the production ingest pipeline.
    parsed = parse_uqn(FIXTURE_PATH.read_bytes(), SOURCES["designs-law"], "designs-law")
    out_file = write_corpus("designs-law", parsed, sandbox_data / "corpus")
    assert out_file.exists()

    # Register designs-law in sandbox catalog with allow_verbatim.
    sandbox_catalog = {
        "schema_version": "1.0",
        "entries": [
            {
                "document_id": "designs-law",
                "runtime_source_id": "designs-law",
                "watch_registry_id": None,
                "corpus_stem": "designs-law",
                "summary_file": "sources/designs-law.md",
                "title_ar": "نظام التصاميم",
                "publisher": "جريدة أم القرى",
                "jurisdiction": "SA",
                "authority_type": "saudi_law",
                "content_status": "official_verbatim_local",
                "quote_policy": "allow_verbatim",
                "link_type": "law_document_url",
                "monitoring_strength": "document_content_watch",
                "skill_links": ["intellectual-property-law"],
            }
        ],
        "skill_gaps": [],
    }
    (sandbox_data / "catalog" / "catalog.json").write_text(
        json.dumps(sandbox_catalog, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Point runtime to sandbox cleanly and restore all caches afterwards.
    monkeypatch.setenv("REPO_PATH", str(sandbox_data))
    monkeypatch.setitem(corpus_mod.CORPUS_FILES, "designs-law", ("designs-law",))
    monkeypatch.setattr(sources_mod, "VALID_REGULATIONS", sources_mod.VALID_REGULATIONS | {"designs-law"})
    monkeypatch.setattr(reasoning_mod, "VALID_REGULATIONS", reasoning_mod.VALID_REGULATIONS | {"designs-law"})
    corpus_mod.load_corpus_file.cache_clear()
    catalog_mod.clear_catalog_cache()
    try:
        # ── AFTER ingestion (BEFORE effective_on_iso 2027-05-26): honest
        # deferred-effective gate — never presents upcoming law as in-force.
        upcoming = reasoning_mod.search_legal_provision(
            query,
            "designs-law",
            apply_confidence_gate=True,
            as_of="2026-12-15",
        )
        assert upcoming["insufficient_evidence"] is False
        assert upcoming["retrieval_scope"] == "upcoming_not_yet_effective"
        assert upcoming["not_yet_effective"] is True
        assert upcoming["instrument_status"] == "not_yet_effective"
        assert upcoming["effective_on_iso"] == "2027-05-26"
        assert upcoming["text_origin"] == TEXT_ORIGIN_OFFICIAL
        assert upcoming["provenance"]["freshness"] != "synced"
        assert upcoming["agent_retrieval_mode"]["offline_self_contained"] is False

        art20_up = next((q for q in upcoming["quotes"] if q.get("article") == "20"), None)
        assert art20_up is not None, [q.get("article") for q in upcoming["quotes"]]
        assert "خمس عشرة سنة" in art20_up["text"]
        assert art20_up["is_operative"] is False
        assert art20_up["not_yet_effective"] is True
        assert art20_up["quote_policy"] == "not_yet_effective_notice"
        assert DESIGNS_URL in upcoming["answer_markdown"]

        # Strict mode (require_in_force=True) blocks upcoming instruments closed.
        blocked = reasoning_mod.search_legal_provision(
            query,
            "designs-law",
            apply_confidence_gate=True,
            require_in_force=True,
            as_of="2026-12-15",
        )
        assert blocked["insufficient_evidence"] is True
        assert blocked["retrieval_scope"] == "not_yet_effective_blocked"
        assert blocked["quotes"] == []

        # ── ON/AFTER effective_on_iso (2027-06-01): flips cleanly to operative
        # verbatim_corpus with allow_verbatim.
        after = reasoning_mod.search_legal_provision(
            query,
            "designs-law",
            apply_confidence_gate=True,
            as_of="2027-06-01",
        )
        assert after["insufficient_evidence"] is False
        assert after["retrieval_scope"] == "verbatim_corpus"
        assert after["not_yet_effective"] is False
        assert after["instrument_status"] == "in_force"
        assert after["text_origin"] == TEXT_ORIGIN_OFFICIAL
        assert after["provenance"]["freshness"] != "synced"

        art20 = next((q for q in after["quotes"] if q.get("article") == "20"), None)
        assert art20 is not None, [q.get("article") for q in after["quotes"]]
        assert "خمس عشرة سنة" in art20["text"]
        assert art20["text_origin"] == TEXT_ORIGIN_OFFICIAL
        assert art20["is_operative"] is True
        assert art20["quote_policy"] == "allow_verbatim"
        assert any(
            c["link_type"] == LINK_DOCUMENT and c["url"] == DESIGNS_URL
            for c in art20["citations"]
        )
        assert DESIGNS_URL in after["answer_markdown"]

        # Second check: Article 48 (effective date = 180 days after publication).
        eff = reasoning_mod.search_legal_provision(
            "متى يعمل بنظام التصاميم بعد نشره في الجريدة الرسمية؟",
            "designs-law",
            apply_confidence_gate=True,
            as_of="2027-06-01",
        )
        assert eff["insufficient_evidence"] is False
        assert eff["retrieval_scope"] == "verbatim_corpus"
        assert any(
            q.get("article") == "48" and "مائة وثمانين" in q.get("text", "")
            for q in eff["quotes"]
        )
    finally:
        corpus_mod.load_corpus_file.cache_clear()
        catalog_mod.clear_catalog_cache()
