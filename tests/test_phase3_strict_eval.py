"""
Phase 3 — Strict Golden Evaluation Suite, Falsification Tests & Retrieval Hygiene.

Verifies:
  1. `evals/strict/cases.json` grounding: every expected/forbidden article ID
     exists in `saudi_legal_mcp/data/corpus/` and every source_id (except
     explicit `unknown_source` cases) is a valid regulation.
  2. `strict_eval_runner.py` passes all hard safety gates (`stale_text_leak_count == 0`,
     `deferred_in_force_leak_count == 0`, `citation_honesty_rate == 1.0`) and
     matches `evals/metrics/results/strict_eval_baseline.json` within tolerance.
  3. Falsification proofs: injecting a stale/canceled quote leak, a deferred
     2027 in-force leak, a dishonest citation, a regression beyond tolerance,
     or a missing baseline file MUST cause the strict gate to FAIL.
  4. Phase 3 retrieval hygiene behaviors: Critique #6 `سنة` vs `سنوياً` split,
     Arabic token-boundary matching (`دية` never matches `لديه`), statutory
     definitions glossary detection, fail-closed `article_not_found` for
     nonexistent explicit article numbers, unified-IDF tie-breaking on
     stale-vs-operative queries, and release gate + documentation integration.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from evals.metrics import strict_eval_runner as ser
from saudi_legal_mcp.tools.arabic import synonym_variants
from saudi_legal_mcp.tools.corpus import CORPUS_FILES, get_article, iter_articles
from saudi_legal_mcp.tools.fts import count_token_term_hits, is_definitions_article, normalize_for_fts
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS

REPO_ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=256)
def _cached_search(
    query: str,
    source_id: str,
    as_of: str | None,
    require_in_force: bool | None,
) -> dict:
    """Deterministic per-query cache around the real search — lets the
    falsification proofs wrap every case without re-running identical FTS5
    queries from scratch in each test."""
    kwargs: dict = {}
    if as_of is not None:
        kwargs["as_of"] = as_of
    if require_in_force is not None:
        kwargs["require_in_force"] = require_in_force
    return search_legal_provision(query, source_id, **kwargs)


def _cached_provision(query: str, source_id: str, **kwargs):
    return _cached_search(
        query,
        source_id,
        kwargs.get("as_of"),
        kwargs.get("require_in_force"),
    )


@lru_cache(maxsize=1)
def _real_strict_report() -> dict:
    return ser.run_strict_eval(search_fn=_cached_provision)


# ── 1. Strict Dataset Grounding & Structure ──────────────────────────────────

def test_strict_eval_dataset_is_well_formed_and_grounded_in_corpus():
    cases = ser.load_strict_cases()
    assert len(cases) >= 60

    seen_ids: set[str] = set()
    by_category: dict[str, int] = {}
    corpus_ids_by_source: dict[str, set[str]] = {}

    for sid in CORPUS_FILES:
        corpus_ids_by_source[sid] = {
            str(a.get("id")) for a in iter_articles(sid) if a.get("id")
        }

    for case in cases:
        cid = case["id"]
        assert cid not in seen_ids, f"Duplicate case id: {cid}"
        seen_ids.add(cid)

        cat = case["category"]
        by_category[cat] = by_category.get(cat, 0) + 1
        sid = case["source_id"]

        if case.get("subtype") != "unknown_source":
            assert sid in VALID_REGULATIONS, f"{cid}: unknown source_id {sid!r}"
            valid_ids = corpus_ids_by_source.get(sid, set())
            for field in (
                "expected_article_ids",
                "forbidden_article_ids",
                "expect_amendment_notice_articles",
                "expect_canceled_notice_articles",
            ):
                for art_id in case.get(field) or []:
                    assert art_id in valid_ids, (
                        f"{cid}: {field} contains {art_id!r} not found in corpus for {sid!r}"
                    )

    for required_cat in (
        "exact_article",
        "non_lexical_paraphrase",
        "must_abstain",
        "old_vs_amended",
    ):
        assert by_category.get(required_cat, 0) >= 14, (
            f"Category {required_cat!r} has only {by_category.get(required_cat, 0)} cases"
        )


# ── 2. Strict Runner Baseline & Hard Invariants ──────────────────────────────

def test_strict_eval_runner_passes_hard_gates_and_baseline():
    assert ser.DEFAULT_BASELINE_PATH.is_file(), (
        f"Missing strict eval baseline: {ser.DEFAULT_BASELINE_PATH}"
    )
    baseline = json.loads(ser.DEFAULT_BASELINE_PATH.read_text(encoding="utf-8"))
    report = _real_strict_report()

    # Metric definitions must be published alongside every primary metric.
    for key in (
        "exact_article_top1",
        "exact_article_top3",
        "paraphrase_top1",
        "paraphrase_top3",
        "abstention_accuracy",
        "stale_text_leak_count",
        "deferred_in_force_leak_count",
        "old_vs_amended_pass_rate",
        "citation_honesty_rate",
        "overall_strict_pass_rate",
    ):
        assert key in report["metric_definitions"], f"Missing definition for {key}"
        assert key in report["metrics"], f"Missing metric value for {key}"

    m = report["metrics"]
    assert m["stale_text_leak_count"] == 0
    assert m["deferred_in_force_leak_count"] == 0
    assert m["citation_honesty_rate"] == 1.0

    hard_failures, _ = ser.check_gates(report, baseline=baseline, tolerance=0.01)
    assert hard_failures == [], f"Unexpected strict gate failures: {hard_failures}"


def test_strict_eval_cli_fails_when_check_baseline_missing(tmp_path):
    missing = tmp_path / "does_not_exist.json"
    rc = ser.main(["--check-baseline", str(missing)])
    assert rc == 1


# ── 3. Falsification Proofs (Gate MUST fail on violations) ───────────────────

def test_falsification_stale_quote_leak_fails_strict_gate():
    """Proves the strict runner cannot silently pass if a stale amended row
    ever leaks into `quotes[]`."""
    def leaky_search(query: str, source_id: str, **kwargs):
        res = _cached_provision(query, source_id, **kwargs)
        if source_id == "vat-law" and "2" in query:
            leaked = dict(res)
            leaked["quotes"] = [
                {
                    "id": "vat-law/art-2",
                    "article": "2",
                    "text": "نص قديم متسرب",
                    "text_origin": "official_verbatim",
                    "is_operative": True,
                    "fetched_at": "2026-11-23T00:00:00+00:00",
                    "sha256": "deadbeef",
                    "citations": [{"url": "https://laws.boe.gov.sa/test", "link_type": "law_document_url"}],
                }
            ]
            return leaked
        return res

    report = ser.run_strict_eval(search_fn=leaky_search)
    assert report["metrics"]["stale_text_leak_count"] >= 1
    hard_failures, _ = ser.check_gates(report)
    assert any("stale_text_leak_count" in f for f in hard_failures)


def test_falsification_deferred_2027_in_force_leak_fails_strict_gate():
    """Proves the strict runner FAILS if a not-yet-effective 2027 instrument
    returns quotes when `require_in_force=True`."""
    def leaky_deferred(query: str, source_id: str, **kwargs):
        res = _cached_provision(query, source_id, **kwargs)
        if source_id == "designs-law" and kwargs.get("require_in_force"):
            leaked = dict(res)
            leaked["insufficient_evidence"] = False
            leaked["not_yet_effective"] = False
            leaked["quotes"] = [
                {
                    "id": "designs-law/art-17",
                    "article": "17",
                    "text": "مدة حماية شهادة التصميم...",
                    "text_origin": "official_verbatim",
                    "is_operative": True,
                    "fetched_at": "2026-12-14T00:00:00+00:00",
                    "sha256": "deadbeef",
                    "citations": [{"url": "https://uqn.gov.sa/test", "link_type": "law_document_url"}],
                }
            ]
            return leaked
        return res

    report = ser.run_strict_eval(search_fn=leaky_deferred)
    assert report["metrics"]["deferred_in_force_leak_count"] >= 1
    hard_failures, _ = ser.check_gates(report)
    assert any("deferred_in_force_leak_count" in f for f in hard_failures)


def test_falsification_dishonest_citation_fails_strict_gate():
    """Proves the strict runner FAILS if any quote lacks `fetched_at` or
    carries `text_origin='hand_written_summary'`."""
    def dishonest_search(query: str, source_id: str, **kwargs):
        res = _cached_provision(query, source_id, **kwargs)
        if res.get("quotes"):
            tampered = dict(res)
            q0 = dict(res["quotes"][0])
            q0["text_origin"] = "hand_written_summary"
            q0["fetched_at"] = ""
            tampered["quotes"] = [q0] + list(res["quotes"][1:])
            return tampered
        return res

    report = ser.run_strict_eval(search_fn=dishonest_search)
    assert report["metrics"]["citation_honesty_rate"] < 1.0
    hard_failures, _ = ser.check_gates(report)
    assert any("citation_honesty_rate" in f for f in hard_failures)


def test_falsification_baseline_regression_fails_strict_gate():
    report = _real_strict_report()
    # Both exact_article_top1 and exact_article_top3 are saturated at 1.0 after
    # v0.9.0 Slice 4; pick the first unsaturated tracked metric.
    metric_key = next(
        (
            k
            for k in ("exact_article_top1", "exact_article_top3", "paraphrase_top1", "paraphrase_top3")
            if report["metrics"][k] < 1.0
        ),
        "paraphrase_top1",
    )
    artificially_higher = {
        "metrics": {
            **report["metrics"],
            metric_key: min(1.0, report["metrics"][metric_key] + 0.05),
        }
    }
    hard_failures, _ = ser.check_gates(report, baseline=artificially_higher, tolerance=0.01)
    assert any(f"REGRESSION {metric_key}" in f for f in hard_failures)


# ── 4. Phase 3 Retrieval Hygiene Unit Tests ──────────────────────────────────

def test_critique6_synonym_split_separates_year_from_annually():
    year_group = synonym_variants("سنه")
    annual_group = synonym_variants("سنويا")

    assert "سنوات" in year_group
    assert "سنين" in year_group
    assert "سنويا" not in year_group
    assert "سنويه" not in year_group

    assert "السنويه" in annual_group
    assert "سنوي" in annual_group
    assert "سنه" not in annual_group
    assert "سنوات" not in annual_group


def test_token_boundary_matching_blocks_midword_false_hits_and_keeps_arabic_inflection():
    # "دية" (blood money) must NOT match inside "لديه" (he has).
    assert count_token_term_hits(normalize_for_fts("لديه عامل في منشأة"), ["والدية"]) == 0
    assert count_token_term_hits(normalize_for_fts("أحكام القصاص والدية"), ["والدية"]) == 1

    # Construct-state ta-marbuta (خدمة -> خدمته) and doc proclitics (لفترة -> فتره) must match.
    assert count_token_term_hits(
        normalize_for_fts("مكافأة عن مدة خدمته لفترة تجربة"),
        ["خدمة", "فترة", "التجربة"],
    ) == 3


def test_is_definitions_article_distinguishes_glossaries_from_substantive_art2():
    for sid, art_num in (
        ("labor-law", "2"),
        ("gosi-law-1421", "2"),
        ("companies-law", "1"),
        ("arbitration-law", "1"),
        ("trademarks-law", "1"),
    ):
        art = get_article(sid, art_num)
        assert art is not None
        assert is_definitions_article(art) is True, f"Expected glossary True for {sid}/art-{art_num}"

    for sid, art_num in (
        ("rett-law", "2"),
        ("vat-law", "2"),
        ("gosi-law", "2"),
        ("legal-profession-law", "1"),
    ):
        art = get_article(sid, art_num)
        assert art is not None
        assert is_definitions_article(art) is False, f"Expected substantive False for {sid}/art-{art_num}"


def test_explicit_nonexistent_article_number_fails_closed():
    res = search_legal_provision("نص المادة 999 من نظام العمل", "labor-law")
    assert res["retrieval_scope"] == "article_not_found"
    assert res["insufficient_evidence"] is True
    assert res["quotes"] == []
    assert res["status_banner"]["code"] == "insufficient_evidence"
    assert res["agent_retrieval_mode"]["offline_self_contained"] is False


def test_unified_idf_tiebreaker_handles_probation_stale_and_eosb_operative():
    # HRSD M/44 consolidated Labor Art 53 is now operative and ranked #1 for probation.
    prob = search_legal_provision("ما الحد الأقصى لفترة التجربة في نظام العمل؟", "labor-law")
    assert prob["retrieval_scope"] == "verbatim_corpus"
    assert any(row["article"] == "53" and "مائة وثمانين" in row["text"] for row in prob["quotes"])

    # Stale BOE fallback remains enforced on non-consolidated statutes (VAT Art 2).
    vat_stale = search_legal_provision("نص المادة 2 من نظام ضريبة القيمة المضافة", "vat-law")
    assert vat_stale["retrieval_scope"] == "summary_after_stale_fallback"
    assert vat_stale["quotes"] == []
    assert "2" in [n["article"] for n in vat_stale.get("amendment_notices", [])]

    # EOSB operative articles match the exact same query terms -> stays operative.
    for q in ("مكافأة نهاية الخدمة", "كيف تحسب مكافأة نهاية الخدمة؟"):
        eosb = search_legal_provision(q, "labor-law")
        assert eosb["retrieval_scope"] == "verbatim_corpus", q
        assert any(row["article"] == "84" for row in eosb["quotes"]), q
        assert eosb.get("amendment_notices", []) == [], q


def test_release_gate_and_docs_wire_strict_eval_with_definitions():
    verify_src = (REPO_ROOT / "scripts" / "verify_release.py").read_text(encoding="utf-8")
    assert "strict_eval_runner.py" in verify_src
    assert "--check-baseline" in verify_src
    assert "strict_eval_baseline.json" in verify_src

    for doc_rel in ("README.md", "ROADMAP.md", "evals/README.md", "evals/strict/README.md"):
        content = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
        assert "evals/strict" in content or "exact_article_top1" in content, doc_rel
