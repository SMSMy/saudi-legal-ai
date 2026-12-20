"""
test_slice6_xrefs_and_release_gates.py — Slice 6 regression tests (v0.9.0).

Locks:
  1. Deterministic bidirectional `article_xrefs.json` (`broken_xrefs == 0`,
     zero self-loops, exact forward/reverse symmetry, known statutory links).
  2. Compact `related_articles[]` integration in `get_legal_article`
     (`include_related=True/False`) and `search_legal_provision` (single-law
     and global `source_id=None`) with no Markdown bloat and warm lookup < 5ms.
  3. `verify_release.py` Gate 2.5 (`article_xrefs`), Gate 2.6 (version sync
     across pyproject.toml / __init__.py / README.md / ROADMAP.md), and
     Gate 4.7 (`holdout_v2.json`), plus `generate_release_evidence.py` wiring.
"""
from __future__ import annotations

import time
from pathlib import Path

from saudi_legal_mcp.tools.reasoning import get_legal_article, search_legal_provision
from saudi_legal_mcp.tools.xrefs import related_articles_for, validate_article_xrefs

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_article_xrefs_index_is_valid_symmetric_and_grounded():
    report = validate_article_xrefs()
    assert report["ok"] is True, report
    assert report["broken_xrefs"] == 0
    assert report["self_loops"] == 0
    assert report["asymmetric_edges"] == 0
    assert report["directed_edges"] >= 500

    cc16_ids = {
        r["article_id"]
        for r in related_articles_for(["commercial-courts/art-16"], limit=20)
    }
    assert "commercial-courts-exec-reg/art-11" in cc16_ids

    l41_ids = {
        r["article_id"]
        for r in related_articles_for(["labor-law/art-41"], limit=10)
    }
    assert "labor-exec-reg/art-14" in l41_ids

    pl31_ids = {
        r["article_id"]
        for r in related_articles_for(["pleadings-law/art-31"], limit=20)
    }
    assert "pleadings-exec-reg/art-1/31" in pl31_ids


def test_related_articles_wired_into_lookup_and_search_without_bloat():
    # get_legal_article(include_related=True vs False)
    with_rel = get_legal_article("commercial-courts", "16", include_related=True)
    rel = with_rel["related_articles"]
    assert 1 <= len(rel) <= 10
    quoted_ids = {q["id"] for q in with_rel["quotes"]}
    for item in rel:
        assert set(item) == {"article_id", "title_ar", "relation"}
        assert item["article_id"] not in quoted_ids

    without_rel = get_legal_article("commercial-courts", "16", include_related=False)
    assert without_rel["related_articles"] == []
    # Related links stay in structured JSON, never bloating answer_markdown.
    assert with_rel["answer_markdown"] == without_rel["answer_markdown"]

    # Warm lookup stays well under 5ms median with xrefs enabled.
    timings_ms: list[float] = []
    for _ in range(10):
        t0 = time.perf_counter()
        res = get_legal_article("commercial-courts", "16", include_related=True)
        timings_ms.append((time.perf_counter() - t0) * 1000.0)
        assert res["related_articles"]
    timings_ms.sort()
    assert timings_ms[len(timings_ms) // 2] < 5.0

    # Single-law search_legal_provision
    single = search_legal_provision("اختصاص المحكمة التجارية", "commercial-courts")
    assert single["retrieval_scope"] == "verbatim_corpus"
    assert isinstance(single["related_articles"], list)
    assert len(single["related_articles"]) <= 10
    assert any(
        r["article_id"] == "commercial-courts-exec-reg/art-11"
        for r in single["related_articles"]
    )

    # Cross-law global search_legal_provision(source_id=None)
    glob = search_legal_provision("اختصاص المحكمة التجارية", source_id=None)
    assert glob["retrieval_scope"] == "global_verbatim_corpus"
    assert isinstance(glob["related_articles"], list)
    assert len(glob["related_articles"]) <= 10


def test_verify_release_version_sync_and_gate47_wiring(tmp_path):
    import scripts.generate_release_evidence as gre
    import scripts.verify_release as vr

    assert vr._version_sync_failures() == []

    # Falsification: mismatched README badge fails version sync.
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.9.0"\n', encoding="utf-8")
    pkg = tmp_path / "saudi_legal_mcp"
    pkg.mkdir()
    (pkg / "__init__.py").write_text('__version__ = "0.9.0"\n', encoding="utf-8")
    (tmp_path / "README.md").write_text("version-0.8.6-blue (حاليًا `0.8.6`", encoding="utf-8")
    (tmp_path / "ROADMAP.md").write_text("v0.8.6 (أحدث إصدار رسمي", encoding="utf-8")
    bad = vr._version_sync_failures(tmp_path)
    assert len(bad) == 3, bad

    verify_src = (REPO_ROOT / "scripts" / "verify_release.py").read_text(encoding="utf-8")
    assert "build_xrefs.py" in verify_src
    assert "holdout_v2.json" in verify_src
    assert "_version_sync_failures" in verify_src
    assert "_run_holdout_v2_gate" in verify_src

    evidence_src = (REPO_ROOT / "scripts" / "generate_release_evidence.py").read_text(encoding="utf-8")
    assert "holdout_v2_evaluation" in evidence_src
    assert "article_xrefs_zero_broken" in evidence_src
    assert hasattr(gre, "_run_holdout_v2_evaluation")
