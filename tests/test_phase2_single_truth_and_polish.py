"""
test_phase2_single_truth_and_polish.py — Phase 2 (v0.7) regression tests:
  1. Single source of truth in `sources.py` / `get_regulation_source`:
     corpus-backed laws return auto-generated official metadata & structural
     overviews (0 `[يحتاج تحقق]`, no hand-typed article numbers) and suppress
     stale hand-written summaries; summary-only / private rulebooks stay
     honestly labeled.
  2. Streamlined, client-neutral MCP tool surface in `server.py`:
     zero "OpenClaw" hardcoding in `mcp.instructions` or tool docstrings,
     concise `get_regulation_source` docstring (no 53-item list), and clear
     default workflow pointing to `search_legal_provision`.
  3. Persistent on-disk SQLite FTS5 cache keyed by `content_sha256` in
     `fts.py` + `corpus.py`: hit/miss lifecycle, hash invalidation, `as_of`
     isolation, corrupt-file recovery, and memory/unwritable fallback.
  4. Modularized `reasoning.py` façade (< 600 lines) with submodules
     `_summary_search.py`, `_notices.py`, `_brief.py`, preserving all
     backwards-compatible exports and monkeypatch hooks.
  5. Public docs, packaging exclusions (`pyproject.toml`), and dataset
     runtime boundary (`saudi-contract-risk-dataset.csv` clean).
"""
from __future__ import annotations

import inspect
import tomllib
from pathlib import Path

import pytest

from saudi_legal_mcp import server
from saudi_legal_mcp.tools.corpus import (
    CORPUS_FILES,
    _fts_index_for,
    clear_corpus_caches,
    corpus_stats,
    search_articles,
)
from saudi_legal_mcp.tools.fts import compute_fts_cache_key
from saudi_legal_mcp.tools.provenance import (
    TEXT_ORIGIN_CORPUS_METADATA,
    TEXT_ORIGIN_HAND_WRITTEN,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── 1. Single Source of Truth in sources.py / get_regulation_source ──────────

def test_all_corpus_sources_return_clean_corpus_overview_with_zero_placeholders():
    """Every corpus-backed source via get_regulation_source(include_content=True)
    must return auto-generated corpus metadata/overview with ZERO `[يحتاج تحقق]`
    placeholders and real official `law_document_url` citations."""
    for source_id in sorted(CORPUS_FILES):
        res = server.get_regulation_source(source_id, include_content=True)
        assert "error" not in res, source_id
        assert res["single_source_of_truth"] == "verbatim_corpus", source_id
        assert res["preferred_tool"] == "search_legal_provision", source_id
        assert res["text_origin"] == TEXT_ORIGIN_CORPUS_METADATA, source_id
        assert res["quotes"] == [], source_id
        assert res["content"], source_id
        assert "يحتاج تحقق" not in res["content"], f"placeholder leaked in {source_id}"
        assert "يحتاج تحقق" not in (res.get("answer_markdown") or ""), source_id
        assert res["citations"], source_id
        assert all(c["link_type"] == "law_document_url" for c in res["citations"]), source_id
        assert res["corpus_stats"]["article_count"] == corpus_stats(source_id)["article_count"]
        assert res["status_banner"]["code"] in ("official_operative", "not_yet_effective")


@pytest.mark.parametrize(
    "source_id",
    ["bankruptcy-law", "civil-transactions-law", "labor-law", "commercial-courts", "pdpl"],
)
def test_formerly_placeholder_heavy_laws_serve_zero_placeholders(source_id):
    """High-placeholder legacy summaries (e.g. bankruptcy-law had 62 markers)
    must never leak through get_regulation_source."""
    res = server.get_regulation_source(source_id, include_content=True)
    assert "يحتاج تحقق" not in (res["content"] or "")
    assert "يحتاج تحقق" not in (res["answer_markdown"] or "")
    assert res["single_source_of_truth"] == "verbatim_corpus"


@pytest.mark.parametrize(
    "source_id",
    ["designs-law", "patents-utility-models-law", "plant-varieties-law"],
)
def test_deferred_ip_laws_banner_and_gate_in_get_regulation_source(source_id):
    res = server.get_regulation_source(source_id, include_content=True)
    assert res["not_yet_effective"] is True
    assert res["instrument_status"] == "not_yet_effective"
    assert res["effective_on_iso"] == "2027-05-26"
    assert res["status_banner"]["code"] == "not_yet_effective"
    assert "2027-05-26" in res["content"]


def test_get_regulation_source_surfaces_paired_instruments_and_temporal_routing():
    labor = server.get_regulation_source("labor-law", include_content=True)
    related_ids = {r["runtime_source_id"] for r in labor["related_instruments"]}
    assert "labor-exec-reg" in related_ids
    assert "labor-exec-reg" in labor["content"]

    gosi = server.get_regulation_source("gosi-law", include_content=True)
    rule_ids = {r["rule_id"] for r in gosi["temporal_routing"]}
    assert "gosi_dual_regime_2024" in rule_ids
    assert "2024-07-03" in gosi["content"]
    assert "م/33" in gosi["content"] and "م/273" in gosi["content"]


def test_verbatim_corpus_retrieval_decoupled_from_summary_files(monkeypatch):
    """Slice 1: modifying or disabling summary search must not affect
    `search_legal_provision` on verbatim corpus sources."""
    from saudi_legal_mcp.tools import reasoning as rmod

    def boom(*args, **kwargs):
        raise AssertionError("verbatim_corpus must never call summary helpers")

    monkeypatch.setattr(rmod, "_summary_search", boom)
    monkeypatch.setattr(rmod, "_extract_article_hints", boom)
    monkeypatch.setattr(rmod, "_summary_top_section", boom)

    res = rmod.search_legal_provision("كيف تحسب مكافأة نهاية الخدمة؟", "labor-law")
    assert res["insufficient_evidence"] is False
    assert res["retrieval_scope"] == "verbatim_corpus"
    assert res["summary_supplement"] is False
    assert any(q["id"] == "labor-law/art-84" for q in res["quotes"])


def test_corpus_source_suppresses_legacy_summary_section_and_extracts_overview_section():
    suppressed = server.get_regulation_source("labor-law", section="نطاقات")
    assert suppressed["legacy_summary_suppressed"] is True
    assert suppressed["content"] is None
    assert suppressed["preferred_tool"] == "search_legal_provision"
    assert "search_legal_provision" in (suppressed["retrieval_hint"] or "")
    assert suppressed["citations"]

    overview_sec = server.get_regulation_source("labor-law", section="الفهرس الهيكلي")
    assert overview_sec["legacy_summary_suppressed"] is False
    assert overview_sec["content"] is not None
    assert "الفصل الأول التعريفات" in overview_sec["content"]
    assert "الباب الثالث" in overview_sec["content"]
    assert "يحتاج تحقق" not in overview_sec["content"]


def test_summary_only_and_private_rulebook_sources_stay_honestly_labeled():
    zatca = server.get_regulation_source("zatca-e-invoicing", include_content=True)
    assert zatca["single_source_of_truth"] == "hand_written_summary"
    assert zatca["text_origin"] == TEXT_ORIGIN_HAND_WRITTEN
    assert zatca["status_banner"]["code"] == "summary_only"
    assert zatca["content"]

    fifa = server.get_regulation_source("fifa-rstp", include_content=True)
    assert fifa["text_origin"] == TEXT_ORIGIN_HAND_WRITTEN
    assert fifa["status_banner"]["code"] == "private_rulebook"


def test_mcp_get_regulation_source_does_not_expose_legacy_override():
    sig = inspect.signature(server.get_regulation_source)
    assert "allow_legacy_summary" not in sig.parameters


# ── 2. Streamlined & Client-Neutral MCP Tool Surface ─────────────────────────

def test_server_instructions_and_tool_docstrings_are_client_neutral():
    instr = server.mcp.instructions or ""
    assert "openclaw" not in instr.lower()
    assert "search_legal_provision" in instr
    assert "get_legal_article" in instr
    assert "get_legal_skill" in instr
    assert "list_legal_domains" in instr
    assert len(instr) < 2000

    tool_names = (
        "search_legal_provision",
        "get_legal_article",
        "get_legal_brief",
        "get_legal_skill",
        "get_regulation_source",
        "list_legal_domains",
        "search_contract_risks",
    )
    for name in tool_names:
        doc = getattr(server, name).__doc__ or ""
        assert "openclaw" not in doc.lower(), f"OpenClaw leak in {name}.__doc__"
        assert len(doc) < 1600, f"docstring bloated in {name}.__doc__: {len(doc)} chars"


def test_get_regulation_source_docstring_is_concise_without_53_item_list():
    doc = server.get_regulation_source.__doc__ or ""
    assert len(doc) < 1600, f"docstring still bloated: {len(doc)} chars"
    assert "list_legal_domains" in doc
    assert "search_legal_provision" in doc
    assert "real-estate-registration-exec-reg" not in doc
    assert "unit-ownership-exec-reg" not in doc


# ── 3. Persistent On-Disk SQLite FTS5 Cache (content_sha256) ─────────────────

def test_persistent_fts5_disk_cache_hit_miss_and_identical_results(tmp_path, monkeypatch):
    monkeypatch.setenv("SAUDI_LEGAL_FTS_CACHE_DIR", str(tmp_path))
    clear_corpus_caches()

    idx_cold = _fts_index_for("labor-law")
    assert idx_cold.cache_hit is False
    assert idx_cold.cache_path is not None and idx_cold.cache_path.is_file()
    assert idx_cold.cache_path.parent == tmp_path
    cold_hits = search_articles("مكافأة نهاية الخدمة", "labor-law", limit=3)
    assert cold_hits

    # Simulate process restart: wipe all in-process LRU caches.
    clear_corpus_caches()
    idx_warm = _fts_index_for("labor-law")
    assert idx_warm.cache_hit is True
    assert idx_warm.cache_path == idx_cold.cache_path
    warm_hits = search_articles("مكافأة نهاية الخدمة", "labor-law", limit=3)
    assert [a["id"] for a in warm_hits] == [a["id"] for a in cold_hits]
    assert [a["relevance_score"] for a in warm_hits] == [a["relevance_score"] for a in cold_hits]


def test_persistent_fts5_cache_key_changes_when_content_sha256_changes():
    k1 = compute_fts_cache_key(
        source_id="labor-law",
        stems=("labor-law",),
        content_hashes=("aaa111",),
        effective_states=("labor-law:in_force",),
        as_of_key="2026-12-15",
    )
    k2 = compute_fts_cache_key(
        source_id="labor-law",
        stems=("labor-law",),
        content_hashes=("bbb222",),
        effective_states=("labor-law:in_force",),
        as_of_key="2026-12-15",
    )
    assert k1 and k2 and k1 != k2
    assert compute_fts_cache_key(
        source_id="labor-law",
        stems=("labor-law",),
        content_hashes=("",),
        as_of_key="2026-12-15",
    ) is None


def test_persistent_fts5_cache_isolates_as_of_dates_on_deferred_law(tmp_path, monkeypatch):
    monkeypatch.setenv("SAUDI_LEGAL_FTS_CACHE_DIR", str(tmp_path))
    clear_corpus_caches()

    idx_before = _fts_index_for("designs-law", as_of="2026-12-15")
    idx_after = _fts_index_for("designs-law", as_of="2027-06-01")
    assert idx_before.cache_path != idx_after.cache_path
    assert len(idx_before.operative_rows) == 0 and len(idx_before.upcoming_rows) == 48
    assert len(idx_after.operative_rows) == 48 and len(idx_after.upcoming_rows) == 0

    clear_corpus_caches()
    idx_before_warm = _fts_index_for("designs-law", as_of="2026-12-15")
    idx_after_warm = _fts_index_for("designs-law", as_of="2027-06-01")
    assert idx_before_warm.cache_hit is True and len(idx_before_warm.operative_rows) == 0
    assert idx_after_warm.cache_hit is True and len(idx_after_warm.operative_rows) == 48


def test_persistent_fts5_cache_memory_mode_and_corrupt_or_unwritable_fallback(tmp_path, monkeypatch):
    # Explicit memory mode writes zero files
    monkeypatch.setenv("SAUDI_LEGAL_FTS_CACHE_DIR", "memory")
    clear_corpus_caches()
    idx_mem = _fts_index_for("vat-law")
    assert idx_mem.cache_hit is False
    assert idx_mem.cache_path is None

    # Corrupt cache file on disk recovers cleanly without raising
    monkeypatch.setenv("SAUDI_LEGAL_FTS_CACHE_DIR", str(tmp_path))
    clear_corpus_caches()
    idx1 = _fts_index_for("vat-law")
    assert idx1.cache_path is not None
    idx1.cache_path.write_bytes(b"not-a-valid-sqlite-database")
    clear_corpus_caches()
    idx_recovered = _fts_index_for("vat-law")
    assert idx_recovered.cache_hit is False
    assert len(idx_recovered.operative_rows) > 0

    # Unwritable cache dir (a regular file passed as directory path) falls back to :memory:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    monkeypatch.setenv("SAUDI_LEGAL_FTS_CACHE_DIR", str(blocker))
    clear_corpus_caches()
    idx_fallback = _fts_index_for("vat-law")
    assert idx_fallback.cache_hit is False
    assert idx_fallback.cache_path is None
    assert len(idx_fallback.operative_rows) > 0


# ── 4. Modularized reasoning.py Façade ───────────────────────────────────────

def test_reasoning_py_is_slim_and_modularized():
    reasoning_path = REPO_ROOT / "saudi_legal_mcp" / "tools" / "reasoning.py"
    lines = reasoning_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) < 600, f"reasoning.py grew back too large: {len(lines)} lines"

    tools_dir = REPO_ROOT / "saudi_legal_mcp" / "tools"
    for sub in (
        "_summary_search.py",
        "_notices.py",
        "_brief.py",
        "_query_parser.py",
        "_clarify.py",
        "_brief_renderer.py",
        "_article_lookup.py",
    ):
        assert (tools_dir / sub).is_file(), f"Missing modular submodule: {sub}"

    import saudi_legal_mcp.tools.reasoning as rmod

    expected_exports = (
        "search_legal_provision",
        "get_legal_article",
        "find_legal_provision",
        "build_legal_brief",
        "normalize_phrase",
        "_normalize_arabic",
        "_tokenize_query",
        "_synonym_variants",
        "_score_section",
        "_summary_search",
        "_article_numbers_in_text",
        "_extract_ordered_article_numbers",
        "_amendment_notice",
        "_build_canceled_notices",
        "_MAX_SECTIONS_RETURNED",
        "VALID_REGULATIONS",
        "MATCH_CONFIDENCE_THRESHOLD",
    )
    for sym in expected_exports:
        assert hasattr(rmod, sym), f"Missing re-exported symbol in reasoning.py: {sym}"


def test_reasoning_score_section_monkeypatch_reaches_summary_search(monkeypatch):
    """Preserve `scripts/audit_substring_vs_wordboundary.py` monkeypatch contract."""
    import saudi_legal_mcp.tools.reasoning as rmod

    called = {"count": 0}
    orig = rmod._score_section

    def spy_scorer(section, query_terms):
        called["count"] += 1
        return orig(section, query_terms)

    monkeypatch.setattr(rmod, "_score_section", spy_scorer)
    res = rmod.find_legal_provision("الفوترة الإلكترونية", "zatca-e-invoicing")
    assert res["insufficient_evidence"] is False
    assert called["count"] > 0


# ── 5. Packaging, Datasets Boundary & Public Docs Hygiene ────────────────────

def test_packaging_excludes_legacy_markdown_datasets_and_judicial_placeholders():
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "semver starts at 0.4.0" not in pyproject_text
    data = tomllib.loads(pyproject_text)
    excludes = (
        data.get("tool", {})
        .get("setuptools", {})
        .get("exclude-package-data", {})
        .get("saudi_legal_mcp", [])
    )
    assert "data/datasets/*.md" in excludes
    assert any("judicial-decisions" in p for p in excludes)
    assert any("judicial-reasoning" in p for p in excludes)

    csv_text = (
        REPO_ROOT / "saudi_legal_mcp" / "data" / "datasets" / "saudi-contract-risk-dataset.csv"
    ).read_text(encoding="utf-8")
    assert "يحتاج تحقق" not in csv_text


def test_public_docs_synced_to_v060_and_honest_metrics():
    roadmap = (REPO_ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    assert "v0.5.1 (أحدث إصدار" not in roadmap
    assert "v0.6.0" in roadmap
    assert "4,587" in roadmap

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "4,587" in readme
    assert "4,127" in readme
    assert "كلمات مفتاحية" in readme or "مسار الملخص" in readme
    assert "corpus_metadata_generated" in readme
