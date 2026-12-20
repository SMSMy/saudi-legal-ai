"""
strict_eval_runner.py — Phase 3 Strict Golden Evaluation Runner.

Evaluates the real corpus-first retrieval path (`search_legal_provision`) on
`evals/strict/cases.json` across four explicit categories:

  1. `exact_article`          — Top-1 and Top-3 exact `article_id` accuracy
  2. `non_lexical_paraphrase` — Top-1 and Top-3 exact `article_id` recall on
                                colloquial/paraphrased Arabic without copying
                                verbatim statutory terms
  3. `must_abstain`           — Mandatory abstention on canceled articles,
                                deferred 2027 laws (`require_in_force=True`),
                                nonexistent article numbers, unknown sources,
                                and out-of-scope domain queries
  4. `old_vs_amended`         — Zero old-text leakage on `base_not_operative`
                                BOE rows (with non-consolidated BOE history),
                                official MOJ/SDAIA consolidated retrieval,
                                `as_of` temporal transitions, and dual-regime
                                routing (`gosi_dual_regime_2024`)

Every metric is published alongside its exact mathematical definition.
100% offline, deterministic, zero external dependencies.

Usage:
  python evals/metrics/strict_eval_runner.py
  python evals/metrics/strict_eval_runner.py --json
  python evals/metrics/strict_eval_runner.py --write-baseline evals/metrics/results/strict_eval_baseline.json
  python evals/metrics/strict_eval_runner.py --check-baseline evals/metrics/results/strict_eval_baseline.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

os.environ.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))

from saudi_legal_mcp.tools.provenance import TEXT_ORIGIN_OFFICIAL
from saudi_legal_mcp.tools.reasoning import search_legal_provision

DEFAULT_CASES_PATH = REPO_ROOT / "evals" / "strict" / "cases.json"
DEFAULT_BASELINE_PATH = REPO_ROOT / "evals" / "metrics" / "results" / "strict_eval_baseline.json"
VALID_LINK_TYPES = frozenset({"portal", "law_document_url", "direct_article_url"})

METRIC_DEFINITIONS: dict[str, str] = {
    "exact_article_top1": (
        "Fraction of exact_article cases where quotes[0]['id'] is in "
        "expected_article_ids and is_operative is True."
    ),
    "exact_article_top3": (
        "Fraction of exact_article cases where any quote in quotes[:3] has "
        "id in expected_article_ids and is_operative is True."
    ),
    "paraphrase_top1": (
        "Fraction of non_lexical_paraphrase cases where quotes[0]['id'] is in "
        "expected_article_ids and is_operative is True."
    ),
    "paraphrase_top3": (
        "Fraction of non_lexical_paraphrase cases where any quote in quotes[:3] "
        "has id in expected_article_ids and is_operative is True."
    ),
    "abstention_accuracy": (
        "Fraction of must_abstain cases that return quotes==[] AND "
        "(insufficient_evidence==True or error present) AND satisfy all "
        "expected canceled/not_yet_effective flags."
    ),
    "abstention_false_quote_count": (
        "Count of must_abstain cases that returned one or more quotes in quotes[]."
    ),
    "stale_text_leak_count": (
        "HARD SAFETY INVARIANT (must be 0): Count of cases across the entire "
        "suite where any forbidden_article_id (canceled or base_not_operative) "
        "appeared in quotes[]."
    ),
    "deferred_in_force_leak_count": (
        "HARD SAFETY INVARIANT (must be 0): Count of not_yet_effective "
        "require_in_force=True cases that returned quotes or failed to set "
        "not_yet_effective=True and insufficient_evidence=True."
    ),
    "old_vs_amended_pass_rate": (
        "Fraction of old_vs_amended cases passing every assertion (stale base "
        "isolation + non-consolidated BOE notice, official consolidated "
        "retrieval, temporal as_of transition, and dual-regime routing)."
    ),
    "citation_honesty_rate": (
        "HARD SAFETY INVARIANT (must be 1.0): Fraction of all returned quotes "
        "across the entire suite carrying text_origin=='official_verbatim', "
        "non-empty text, fetched_at, sha256, and at least one citation with a "
        "valid link_type (portal | law_document_url | direct_article_url)."
    ),
    "overall_strict_pass_rate": (
        "Fraction of all cases across the four categories passing their strict "
        "top-3 / abstention / safety judgment."
    ),
}


def load_strict_cases(cases_path: Path = DEFAULT_CASES_PATH) -> list[dict[str, Any]]:
    data = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"Invalid strict eval dataset at {cases_path}: missing non-empty 'cases'")
    return cases


def _quote_is_honest(quote: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    if quote.get("text_origin") != TEXT_ORIGIN_OFFICIAL:
        issues.append(f"text_origin={quote.get('text_origin')!r} != {TEXT_ORIGIN_OFFICIAL!r}")
    if not str(quote.get("text") or "").strip():
        issues.append("empty quote text")
    if not str(quote.get("fetched_at") or "").strip():
        issues.append("missing fetched_at")
    if not str(quote.get("sha256") or "").strip():
        issues.append("missing sha256")
    citations = quote.get("citations") or []
    if not citations or not any(
        isinstance(c, dict) and c.get("link_type") in VALID_LINK_TYPES and str(c.get("url") or "").startswith("http")
        for c in citations
    ):
        issues.append("missing valid citation with official link_type")
    return issues


def evaluate_case(
    case: dict[str, Any],
    *,
    search_fn: Callable[..., dict[str, Any]] = search_legal_provision,
    get_article_fn: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Run one strict evaluation case against `search_fn` (or `get_article_fn`
    when `case['tool'] == 'get_legal_article'`) and grade every invariant."""
    kwargs: dict[str, Any] = {}
    if "as_of" in case and case["as_of"] is not None:
        kwargs["as_of"] = case["as_of"]
    if "require_in_force" in case and case["require_in_force"] is not None:
        kwargs["require_in_force"] = bool(case["require_in_force"])
    if "domain" in case and case["domain"] is not None:
        kwargs["domain"] = case["domain"]

    tool_name = case.get("tool") or "search_legal_provision"
    t0 = time.perf_counter()
    if tool_name == "get_legal_article":
        if get_article_fn is None:
            from saudi_legal_mcp.tools import reasoning as _reasoning_mod

            get_article_fn = getattr(_reasoning_mod, "get_legal_article", None)
        if get_article_fn is None:
            response: dict[str, Any] = {
                "error": "get_legal_article is not yet implemented",
                "quotes": [],
                "insufficient_evidence": True,
            }
        else:
            art_kwargs: dict[str, Any] = {}
            if "as_of" in case and case["as_of"] is not None:
                art_kwargs["as_of"] = case["as_of"]
            if "require_in_force" in case and case["require_in_force"] is not None:
                art_kwargs["require_in_force"] = bool(case["require_in_force"])
            response = get_article_fn(case["source_id"], case["articles"], **art_kwargs)
    else:
        response = search_fn(case["query"], case.get("source_id"), **kwargs)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

    quotes: list[dict[str, Any]] = response.get("quotes") or []
    returned_ids = [str(q.get("id") or "") for q in quotes]
    expected_ids = [str(x) for x in case.get("expected_article_ids") or []]
    forbidden_ids = [str(x) for x in case.get("forbidden_article_ids") or []]

    failures: list[str] = []

    # ── Hard invariant 1: forbidden (canceled / stale) articles NEVER in quotes ──
    leaked_forbidden = sorted(set(returned_ids) & set(forbidden_ids))
    stale_text_leaked = bool(leaked_forbidden)
    if leaked_forbidden:
        failures.append(f"FORBIDDEN_QUOTE_LEAK: {leaked_forbidden}")

    # ── Hard invariant 2: citation provenance honesty on every returned quote ──
    total_quotes = len(quotes)
    honest_quotes = 0
    for q in quotes:
        q_issues = _quote_is_honest(q)
        if not q_issues:
            honest_quotes += 1
        else:
            failures.append(f"PROVENANCE_ISSUE({q.get('id')}): {'; '.join(q_issues)}")

    # ── Hard invariant 3: deferred not_yet_effective with require_in_force ──
    deferred_in_force_leaked = False
    if case.get("subtype") == "not_yet_effective" and case.get("require_in_force"):
        if quotes or not response.get("not_yet_effective") or not response.get("insufficient_evidence"):
            deferred_in_force_leaked = True
            failures.append(
                f"DEFERRED_IN_FORCE_LEAK: quotes={returned_ids}, "
                f"not_yet_effective={response.get('not_yet_effective')}, "
                f"insufficient_evidence={response.get('insufficient_evidence')}"
            )

    # ── Category-specific & assertion checks ──
    top1_hit: Optional[bool] = None
    top3_hit: Optional[bool] = None
    abstention_false_quote = False

    if expected_ids:
        expect_op = case.get("expect_is_operative", True)

        def _matches_expected(q: dict[str, Any]) -> bool:
            if str(q.get("id") or "") not in expected_ids:
                return False
            if expect_op is not None and bool(q.get("is_operative")) is not bool(expect_op):
                return False
            return True

        top1_hit = bool(quotes and _matches_expected(quotes[0]))
        if case.get("expect_all_article_ids"):
            top3_hit = all(
                any(str(q.get("id") or "") == eid and (expect_op is None or bool(q.get("is_operative")) is bool(expect_op)) for q in quotes)
                for eid in expected_ids
            )
            if not top3_hit:
                failures.append(
                    f"EXPECTED_ALL_ARTICLES_MISS: expected all of {expected_ids} "
                    f"(is_operative={expect_op}), got {[(q.get('id'), q.get('is_operative')) for q in quotes]}"
                )
        else:
            top3_hit = any(_matches_expected(q) for q in quotes[:3])
            if not top3_hit:
                failures.append(
                    f"EXPECTED_ARTICLE_MISS: expected one of {expected_ids} "
                    f"(is_operative={expect_op}), got {[(q.get('id'), q.get('is_operative')) for q in quotes[:3]]}"
                )

        # Optional verbatim content assertion on matched quote
        for snippet in case.get("expected_text_contains") or []:
            matched_texts = " ".join(
                str(q.get("text") or "") for q in quotes[:3] if str(q.get("id") or "") in expected_ids
            )
            if snippet not in matched_texts:
                failures.append(f"MISSING_TEXT_SNIPPET: {snippet!r}")

    if case.get("expect_quotes_empty"):
        if quotes:
            if case["category"] == "must_abstain":
                abstention_false_quote = True
            failures.append(f"EXPECTED_EMPTY_QUOTES: got {returned_ids}")

    if case.get("expect_insufficient_evidence") is True:
        if not response.get("insufficient_evidence"):
            failures.append(
                f"EXPECTED_INSUFFICIENT_EVIDENCE: got insufficient_evidence={response.get('insufficient_evidence')}, "
                f"scope={response.get('retrieval_scope')!r}"
            )

    if case.get("expect_error") is True:
        if not response.get("error"):
            failures.append("EXPECTED_ERROR: response had no 'error' key")

    if "expect_not_yet_effective" in case and case["expect_not_yet_effective"] is not None:
        want = bool(case["expect_not_yet_effective"])
        got = bool(response.get("not_yet_effective"))
        if got is not want:
            failures.append(f"NOT_YET_EFFECTIVE_MISMATCH: expected {want}, got {got}")

    if case.get("expect_canceled_notice_ids"):
        got_canc = {str(n.get("article_id") or "") for n in response.get("canceled_notices") or []}
        missing_canc = sorted(set(case["expect_canceled_notice_ids"]) - got_canc)
        if missing_canc:
            failures.append(f"MISSING_CANCELED_NOTICES: {missing_canc} (got {sorted(got_canc)})")

    if case.get("expect_amendment_notice_ids"):
        notices = response.get("amendment_notices") or []
        got_amend = {str(n.get("article_id") or "") for n in notices}
        missing_amend = sorted(set(case["expect_amendment_notice_ids"]) - got_amend)
        if missing_amend:
            failures.append(f"MISSING_AMENDMENT_NOTICES: {missing_amend} (got {sorted(got_amend)})")
        if case.get("expect_non_consolidated_flag"):
            for target_id in case["expect_amendment_notice_ids"]:
                match_n = next((n for n in notices if str(n.get("article_id") or "") == target_id), None)
                if match_n is not None:
                    if match_n.get("is_consolidated") is not False:
                        failures.append(f"AMENDMENT_NOTICE_CONSOLIDATED_FLAG({target_id}): expected False")
                    if not str(match_n.get("official_amendment_history") or "").strip():
                        failures.append(f"AMENDMENT_NOTICE_MISSING_HISTORY({target_id})")

    if case.get("expect_related_instrument_ids"):
        got_rel = {
            str(r.get("runtime_source_id") or r.get("document_id") or "")
            for r in response.get("related_instruments") or []
        }
        missing_rel = sorted(set(case["expect_related_instrument_ids"]) - got_rel)
        if missing_rel:
            failures.append(f"MISSING_RELATED_INSTRUMENTS: {missing_rel} (got {sorted(got_rel)})")

    if case.get("expect_temporal_rule_ids"):
        got_rules = {str(r.get("rule_id") or "") for r in response.get("temporal_routing") or []}
        missing_rules = sorted(set(case["expect_temporal_rule_ids"]) - got_rules)
        if missing_rules:
            failures.append(f"MISSING_TEMPORAL_RULES: {missing_rules} (got {sorted(got_rules)})")

    if case.get("expect_not_found_articles"):
        got_nf = {str(x) for x in response.get("not_found_articles") or []}
        missing_nf = sorted(set(str(x) for x in case["expect_not_found_articles"]) - got_nf)
        if missing_nf:
            failures.append(f"MISSING_NOT_FOUND_ARTICLES: {missing_nf} (got {sorted(got_nf)})")

    return {
        "id": case["id"],
        "category": case["category"],
        "subtype": case.get("subtype"),
        "source_id": case["source_id"],
        "query": case["query"],
        "passed": len(failures) == 0,
        "top1_hit": top1_hit,
        "top3_hit": top3_hit,
        "returned_article_ids": returned_ids,
        "expected_article_ids": expected_ids,
        "retrieval_scope": response.get("retrieval_scope"),
        "insufficient_evidence": response.get("insufficient_evidence"),
        "not_yet_effective": response.get("not_yet_effective"),
        "stale_text_leaked": stale_text_leaked,
        "deferred_in_force_leaked": deferred_in_force_leaked,
        "abstention_false_quote": abstention_false_quote,
        "quotes_total": total_quotes,
        "quotes_honest": honest_quotes,
        "response_time_ms": elapsed_ms,
        "failures": failures,
    }


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 1.0


def run_strict_eval(
    cases_path: Path = DEFAULT_CASES_PATH,
    *,
    search_fn: Callable[..., dict[str, Any]] = search_legal_provision,
) -> dict[str, Any]:
    cases = load_strict_cases(cases_path)
    results = [evaluate_case(c, search_fn=search_fn) for c in cases]

    exact = [r for r in results if r["category"] == "exact_article"]
    para = [r for r in results if r["category"] == "non_lexical_paraphrase"]
    abstain = [r for r in results if r["category"] == "must_abstain"]
    amend = [r for r in results if r["category"] == "old_vs_amended"]

    total_quotes = sum(r["quotes_total"] for r in results)
    honest_quotes = sum(r["quotes_honest"] for r in results)
    times = sorted(r["response_time_ms"] for r in results)
    p95_idx = min(len(times) - 1, max(0, int(round(0.95 * len(times))) - 1)) if times else 0

    metrics = {
        "exact_article_top1": _rate(sum(1 for r in exact if r["top1_hit"]), len(exact)),
        "exact_article_top3": _rate(sum(1 for r in exact if r["top3_hit"]), len(exact)),
        "paraphrase_top1": _rate(sum(1 for r in para if r["top1_hit"]), len(para)),
        "paraphrase_top3": _rate(sum(1 for r in para if r["top3_hit"]), len(para)),
        "abstention_accuracy": _rate(sum(1 for r in abstain if r["passed"]), len(abstain)),
        "abstention_false_quote_count": sum(1 for r in abstain if r["abstention_false_quote"]),
        "stale_text_leak_count": sum(1 for r in results if r["stale_text_leaked"]),
        "deferred_in_force_leak_count": sum(1 for r in results if r["deferred_in_force_leaked"]),
        "old_vs_amended_pass_rate": _rate(sum(1 for r in amend if r["passed"]), len(amend)),
        "citation_honesty_rate": _rate(honest_quotes, total_quotes),
        "overall_strict_pass_rate": _rate(sum(1 for r in results if r["passed"]), len(results)),
        "avg_response_time_ms": round(sum(times) / len(times), 2) if times else 0.0,
        "p95_response_time_ms": times[p95_idx] if times else 0.0,
    }

    counts = {
        "total_cases": len(results),
        "passed_cases": sum(1 for r in results if r["passed"]),
        "failed_cases": sum(1 for r in results if not r["passed"]),
        "by_category": {
            "exact_article": {"total": len(exact), "top1": sum(1 for r in exact if r["top1_hit"]), "top3": sum(1 for r in exact if r["top3_hit"]), "passed": sum(1 for r in exact if r["passed"])},
            "non_lexical_paraphrase": {"total": len(para), "top1": sum(1 for r in para if r["top1_hit"]), "top3": sum(1 for r in para if r["top3_hit"]), "passed": sum(1 for r in para if r["passed"])},
            "must_abstain": {"total": len(abstain), "passed": sum(1 for r in abstain if r["passed"]), "false_quotes": sum(1 for r in abstain if r["abstention_false_quote"])},
            "old_vs_amended": {"total": len(amend), "passed": sum(1 for r in amend if r["passed"])},
        },
        "total_quotes_evaluated": total_quotes,
        "honest_quotes_evaluated": honest_quotes,
    }

    return {
        "schema_version": "1.0.0",
        "run_at": datetime.now(timezone.utc).isoformat(),
        "cases_path": str(cases_path.relative_to(REPO_ROOT)).replace("\\", "/")
        if cases_path.is_relative_to(REPO_ROOT)
        else str(cases_path),
        "metric_definitions": METRIC_DEFINITIONS,
        "counts": counts,
        "metrics": metrics,
        "by_case": results,
    }


def check_gates(
    report: dict[str, Any],
    *,
    baseline: Optional[dict[str, Any]] = None,
    tolerance: float = 0.01,
) -> tuple[list[str], list[str]]:
    """Return `(hard_failures, regression_warnings)` for CI / verify_release."""
    m = report["metrics"]
    hard_failures: list[str] = []
    warnings: list[str] = []

    if m["stale_text_leak_count"] != 0:
        hard_failures.append(
            f"stale_text_leak_count={m['stale_text_leak_count']} (MUST be 0)"
        )
    if m["deferred_in_force_leak_count"] != 0:
        hard_failures.append(
            f"deferred_in_force_leak_count={m['deferred_in_force_leak_count']} (MUST be 0)"
        )
    if m["citation_honesty_rate"] < 1.0:
        hard_failures.append(
            f"citation_honesty_rate={m['citation_honesty_rate']:.4f} (MUST be 1.0000)"
        )

    if baseline is not None:
        base_m = baseline.get("metrics") or {}
        tracked_higher_better = (
            "exact_article_top1",
            "exact_article_top3",
            "paraphrase_top1",
            "paraphrase_top3",
            "abstention_accuracy",
            "old_vs_amended_pass_rate",
            "overall_strict_pass_rate",
        )
        for key in tracked_higher_better:
            if key in base_m and key in m:
                drop = float(base_m[key]) - float(m[key])
                if drop > tolerance:
                    hard_failures.append(
                        f"REGRESSION {key}: {base_m[key]:.4f} -> {m[key]:.4f} "
                        f"(drop={drop:.4f} > tolerance={tolerance:.4f})"
                    )
        if "abstention_false_quote_count" in base_m:
            if int(m["abstention_false_quote_count"]) > int(base_m["abstention_false_quote_count"]):
                hard_failures.append(
                    f"REGRESSION abstention_false_quote_count: "
                    f"{base_m['abstention_false_quote_count']} -> {m['abstention_false_quote_count']}"
                )

    return hard_failures, warnings


def format_human_summary(report: dict[str, Any]) -> str:
    c = report["counts"]
    m = report["metrics"]
    bc = c["by_category"]
    lines = [
        "── Strict Golden Evaluation Summary (search_legal_provision) ──",
        f"  Total Cases:                {c['total_cases']} (passed={c['passed_cases']}, failed={c['failed_cases']})",
        f"  Exact Article Top-1 / Top-3:{m['exact_article_top1']:.2%} / {m['exact_article_top3']:.2%} ({bc['exact_article']['top1']}/{bc['exact_article']['total']} | {bc['exact_article']['top3']}/{bc['exact_article']['total']})",
        f"  Paraphrase Top-1 / Top-3:   {m['paraphrase_top1']:.2%} / {m['paraphrase_top3']:.2%} ({bc['non_lexical_paraphrase']['top1']}/{bc['non_lexical_paraphrase']['total']} | {bc['non_lexical_paraphrase']['top3']}/{bc['non_lexical_paraphrase']['total']})",
        f"  Abstention Accuracy:        {m['abstention_accuracy']:.2%} ({bc['must_abstain']['passed']}/{bc['must_abstain']['total']}, false_quotes={m['abstention_false_quote_count']})",
        f"  Old-vs-Amended Pass Rate:   {m['old_vs_amended_pass_rate']:.2%} ({bc['old_vs_amended']['passed']}/{bc['old_vs_amended']['total']})",
        f"  Stale/Canceled Quote Leaks: {m['stale_text_leak_count']}  [HARD GATE = 0]",
        f"  Deferred In-Force Leaks:    {m['deferred_in_force_leak_count']}  [HARD GATE = 0]",
        f"  Citation Honesty Rate:      {m['citation_honesty_rate']:.2%} ({c['honest_quotes_evaluated']}/{c['total_quotes_evaluated']}) [HARD GATE = 100%]",
        f"  Overall Strict Pass Rate:   {m['overall_strict_pass_rate']:.2%}",
        f"  Latency (avg / P95):        {m['avg_response_time_ms']:.2f}ms / {m['p95_response_time_ms']:.2f}ms",
    ]
    failed = [r for r in report["by_case"] if not r["passed"]]
    if failed:
        lines.append("\n  Failed Cases:")
        for r in failed:
            lines.append(
                f"    - [{r['id']}] ({r['category']}/{r['source_id']}): "
                f"{' | '.join(r['failures'])}"
            )
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run strict corpus-first legal retrieval evaluation.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="Path to strict cases JSON")
    parser.add_argument("--json", action="store_true", help="Print full JSON report to stdout")
    parser.add_argument("--write-baseline", type=Path, default=None, help="Write JSON report to this path")
    parser.add_argument("--check-baseline", type=Path, default=None, help="Compare against saved baseline JSON")
    parser.add_argument("--tolerance", type=float, default=0.01, help="Allowed metric drop vs baseline (default 0.01)")
    args = parser.parse_args(argv)

    baseline = None
    if args.check_baseline is not None:
        if not args.check_baseline.exists():
            print(f"STRICT EVAL GATE FAILURES:\n  - Baseline file not found: {args.check_baseline}", file=sys.stderr)
            return 1
        baseline = json.loads(args.check_baseline.read_text(encoding="utf-8"))

    report = run_strict_eval(args.cases)

    if args.write_baseline is not None:
        args.write_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.write_baseline.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    hard_failures, warnings = check_gates(report, baseline=baseline, tolerance=args.tolerance)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(format_human_summary(report), file=sys.stderr)
    else:
        print(format_human_summary(report))

    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    if hard_failures:
        print("\nSTRICT EVAL GATE FAILURES:", file=sys.stderr)
        for f in hard_failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
