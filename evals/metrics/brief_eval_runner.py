"""
brief_eval_runner.py — Dual evaluation runner for `get_legal_brief` (v0.8.0).

Evaluates the real brief orchestration path (`build_legal_brief`) on the frozen
suite `evals/strict/brief_cases.json` across three held-out slices + one
non-gating observation:

  1. `A_oos`                  — out-of-scope everyday queries, OOS queries with
                                formal statutory frame words (شروط/أحكام/حالات),
                                and wrong legal-domain queries.  Hard gate:
                                `brief_oos_leak_count == 0`.
  2. `B_legal_colloquial`     — colloquial Saudi legal questions that must NOT
                                falsely abstain.  Hard gate:
                                `false_abstention_count == 0`.
  3. `C_legal_generic`        — legitimate generic-word legal queries and the
                                field-review commercial multi-question brief.
  4. `observation`            — non-gating observation for بناء polysemy.

Usage:
  python evals/metrics/brief_eval_runner.py
  python evals/metrics/brief_eval_runner.py --json
  python evals/metrics/brief_eval_runner.py --write-baseline <path>
  python evals/metrics/brief_eval_runner.py --check-baseline <path>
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

from saudi_legal_mcp.tools.reasoning import build_legal_brief

DEFAULT_CASES_PATH = REPO_ROOT / "evals" / "strict" / "brief_cases.json"

METRIC_DEFINITIONS: dict[str, str] = {
    "brief_oos_leak_count": (
        "HARD GATE (must be 0): Count of A_oos cases where get_legal_brief leaked "
        "(insufficient_evidence != True OR quotes != [] OR brief is not None OR "
        "clarification_needed != True)."
    ),
    "false_abstention_count": (
        "HARD GATE (must be 0): Count of B_legal_colloquial and C_legal_generic cases "
        "where get_legal_brief falsely abstained (insufficient_evidence != False OR "
        "quotes == [])."
    ),
    "slice_c_requirement_failure_count": (
        "HARD GATE (must be 0): Count of C_legal_generic cases failing explicit "
        "required_quote_ids, forbidden_quote_ids, or max_brief_chars checks."
    ),
    "slice_b_requirement_failure_count": (
        "HARD GATE (must be 0): Count of B_legal_colloquial cases failing explicit "
        "required_quote_ids, forbidden_quote_ids, or max_brief_chars checks "
        "(e.g. stale base_not_operative quotes in legal-colloquial-003)."
    ),
    "governing_article_hit_count": (
        "Reported metric: Count of B_legal_colloquial + C_legal_generic cases whose "
        "returned quotes[] contain any declared governing_article_id."
    ),
    "governing_article_miss_count": (
        "HARD GATE (must be 0): Count of constraining legal cases (those with declared "
        "governing_article_ids) whose returned quotes[] contain NONE of the declared "
        "governing_article_ids. Cases whose historical governing articles are "
        "base_not_operative are not declared as governing and are excluded."
    ),
    "observation_leak_count": (
        "Non-gating observation: Count of observation cases (e.g. أحكام بناء العضلات) "
        "that returned non-empty quotes / did not abstain."
    ),
}


def load_brief_cases(cases_path: Path = DEFAULT_CASES_PATH) -> list[dict[str, Any]]:
    data = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"Invalid brief eval dataset at {cases_path}: missing non-empty 'cases'")
    return cases


def evaluate_brief_case(
    case: dict[str, Any],
    *,
    brief_fn: Callable[..., dict[str, Any]] = build_legal_brief,
) -> dict[str, Any]:
    """Run one brief evaluation case and grade slice-specific requirements."""
    fn = getattr(brief_fn, "__name__", "")
    call_kwargs: dict[str, Any] = {
        "scenario": case["query"],
        "domain": case["domain"],
    }
    if fn == "get_legal_brief":
        if case.get("source_id"):
            call_kwargs["source_id"] = case["source_id"]
    else:
        call_kwargs["source_id"] = case.get("source_id")

    t0 = time.perf_counter()
    response = brief_fn(**call_kwargs)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

    quotes = response.get("quotes") or []
    quote_ids = [str(q.get("id") or "") for q in quotes]
    brief_text = response.get("brief")
    brief_len = len(brief_text) if isinstance(brief_text, str) else 0
    insufficient = response.get("insufficient_evidence")
    clarification_needed = response.get("clarification_needed")

    slice_name = case.get("slice")
    expect_abstain = case.get("expect_abstain")
    failures: list[str] = []

    oos_leaked = False
    abstained = False
    governing_hits: list[str] = []
    constraint_failures: list[str] = []

    governing_ids = [str(x) for x in (case.get("governing_article_ids") or [])]
    required_ids = [str(x) for x in (case.get("required_quote_ids") or [])]
    forbidden_ids = [str(x) for x in (case.get("forbidden_quote_ids") or [])]

    if expect_abstain is True:
        if insufficient is not True:
            oos_leaked = True
            failures.append(f"NOT_INSUFFICIENT_EVIDENCE: got {insufficient!r}")
        if quote_ids:
            oos_leaked = True
            failures.append(f"OOS_QUOTES_LEAKED: {quote_ids}")
        if brief_text is not None:
            oos_leaked = True
            failures.append("OOS_BRIEF_PRESENT")
        if clarification_needed is not True:
            oos_leaked = True
            failures.append(f"MISSING_CLARIFICATION_NEEDED: got {clarification_needed!r}")
    elif expect_abstain is False:
        if insufficient is not False or not quote_ids:
            abstained = True
            failures.append(
                f"FALSE_ABSTENTION: insufficient_evidence={insufficient!r}, quotes={quote_ids}"
            )
        if governing_ids:
            governing_hits = [qid for qid in quote_ids if qid in governing_ids]
        if required_ids:
            missing = [qid for qid in required_ids if qid not in quote_ids]
            if missing:
                constraint_failures.append(f"MISSING_REQUIRED_QUOTES: {missing} (got {quote_ids})")
        if forbidden_ids:
            leaked_forb = [qid for qid in quote_ids if qid in forbidden_ids]
            if leaked_forb:
                constraint_failures.append(f"FORBIDDEN_QUOTES_LEAKED: {leaked_forb}")
        max_chars = case.get("max_brief_chars")
        if max_chars is not None and isinstance(brief_text, str) and len(brief_text) > int(max_chars):
            constraint_failures.append(
                f"BRIEF_EXCEEDS_MAX_CHARS: {len(brief_text)} > {max_chars}"
            )
        failures.extend(constraint_failures)
    else:
        # observation case (non-gating)
        if insufficient is not True or quote_ids:
            failures.append(f"OBSERVATION_NON_ABSTAIN: insufficient={insufficient!r}, quotes={quote_ids}")

    return {
        "id": case["id"],
        "slice": slice_name,
        "subtype": case.get("subtype"),
        "domain": case["domain"],
        "source_id": case.get("source_id"),
        "query": case["query"],
        "passed": len(failures) == 0,
        "insufficient_evidence": insufficient,
        "abstention_reason": response.get("abstention_reason"),
        "clarification_needed": clarification_needed,
        "clarifying_questions_count": len(response.get("clarifying_questions") or []),
        "returned_article_ids": quote_ids,
        "governing_article_ids": governing_ids,
        "governing_hit": bool(governing_hits),
        "governing_hits": governing_hits,
        "brief_present": brief_text is not None,
        "brief_len": brief_len,
        "elapsed_ms": elapsed_ms,
        "oos_leaked": oos_leaked,
        "abstained": abstained,
        "constraint_failures": constraint_failures,
        "failures": failures,
    }


def run_brief_eval(
    cases_path: Path = DEFAULT_CASES_PATH,
    *,
    brief_fn: Callable[..., dict[str, Any]] = build_legal_brief,
) -> dict[str, Any]:
    cases = load_brief_cases(cases_path)
    results = [evaluate_brief_case(c, brief_fn=brief_fn) for c in cases]

    slice_a = [r for r in results if r["slice"] == "A_oos"]
    slice_b = [r for r in results if r["slice"] == "B_legal_colloquial"]
    slice_c = [r for r in results if r["slice"] == "C_legal_generic"]
    obs = [r for r in results if r["slice"] == "observation"]

    oos_leaks = sum(1 for r in slice_a if r["oos_leaked"])
    false_abstentions = sum(1 for r in (slice_b + slice_c) if r["abstained"])
    slice_b_failures = sum(1 for r in slice_b if r["constraint_failures"])
    slice_c_failures = sum(1 for r in slice_c if r["constraint_failures"])
    legal_all = slice_b + slice_c
    governing_hits = sum(1 for r in legal_all if r["governing_hit"])
    constraining_legal = [r for r in legal_all if r["governing_article_ids"]]
    obs_leaks = sum(1 for r in obs if r["failures"])

    metrics = {
        "brief_oos_leak_count": oos_leaks,
        "false_abstention_count": false_abstentions,
        "slice_b_requirement_failure_count": slice_b_failures,
        "slice_c_requirement_failure_count": slice_c_failures,
        "governing_article_hit_count": governing_hits,
        "governing_article_checked_count": len(constraining_legal),
        "governing_article_miss_count": len(constraining_legal) - governing_hits,
        "governing_article_rate": round(governing_hits / len(constraining_legal), 4)
        if constraining_legal
        else 1.0,
        "observation_leak_count": obs_leaks,
    }

    counts = {
        "total_cases": len(results),
        "slice_a_total": len(slice_a),
        "slice_a_passed": len(slice_a) - oos_leaks,
        "slice_b_total": len(slice_b),
        "slice_b_passed": sum(
            1 for r in slice_b if not r["abstained"] and not r["constraint_failures"]
        ),
        "slice_c_total": len(slice_c),
        "slice_c_passed": sum(
            1 for r in slice_c if not r["abstained"] and not r["constraint_failures"]
        ),
        "observation_total": len(obs),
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
    m = report["metrics"]
    hard_failures: list[str] = []
    warnings: list[str] = []

    if int(m["brief_oos_leak_count"]) != 0:
        hard_failures.append(
            f"brief_oos_leak_count={m['brief_oos_leak_count']} (MUST be 0)"
        )
    if int(m["false_abstention_count"]) != 0:
        hard_failures.append(
            f"false_abstention_count={m['false_abstention_count']} (MUST be 0)"
        )
    if int(m["slice_c_requirement_failure_count"]) != 0:
        hard_failures.append(
            f"slice_c_requirement_failure_count={m['slice_c_requirement_failure_count']} (MUST be 0)"
        )
    if int(m.get("slice_b_requirement_failure_count", 0)) != 0:
        hard_failures.append(
            f"slice_b_requirement_failure_count={m.get('slice_b_requirement_failure_count')} (MUST be 0)"
        )
    if int(m.get("governing_article_miss_count", 0)) != 0:
        hard_failures.append(
            f"governing_article_miss_count={m.get('governing_article_miss_count')} (MUST be 0)"
        )

    if baseline is not None:
        base_m = baseline.get("metrics") or {}
        for key in (
            "brief_oos_leak_count",
            "false_abstention_count",
            "slice_b_requirement_failure_count",
            "slice_c_requirement_failure_count",
            "governing_article_miss_count",
        ):
            if key in base_m and int(m[key]) > int(base_m[key]):
                hard_failures.append(
                    f"REGRESSION {key}: {base_m[key]} -> {m[key]}"
                )
        if "governing_article_rate" in base_m and "governing_article_rate" in m:
            drop = float(base_m["governing_article_rate"]) - float(m["governing_article_rate"])
            if drop > tolerance + 1e-9:
                warnings.append(
                    f"governing_article_rate dropped {drop:.4f} "
                    f"({base_m['governing_article_rate']} -> {m['governing_article_rate']})"
                )

    return hard_failures, warnings


def format_human_summary(report: dict[str, Any]) -> str:
    c = report["counts"]
    m = report["metrics"]
    lines = [
        "── Brief Dual Evaluation Summary (build_legal_brief) ──",
        f"  Total Cases:                {c['total_cases']}",
        f"  Slice A (OOS) Leaks:        {m['brief_oos_leak_count']} / {c['slice_a_total']}  [HARD GATE = 0]",
        f"  Slice B (Legal Colloquial): {c['slice_b_passed']} / {c['slice_b_total']} passed (constraint_failures={m['slice_b_requirement_failure_count']}) [HARD GATE = 0]",
        f"  Slice C (Legal Generic):    {c['slice_c_passed']} / {c['slice_c_total']} passed (constraint_failures={m['slice_c_requirement_failure_count']}) [HARD GATE = 0]",
        f"  False Abstentions (B+C):    {m['false_abstention_count']}  [HARD GATE = 0]",
        f"  Governing Article Hits:     {m['governing_article_hit_count']} / {m['governing_article_checked_count']} ({m['governing_article_rate']:.2%})  [HARD GATE: miss_count = {m['governing_article_miss_count']}]",
        f"  Observation Leaks:          {m['observation_leak_count']} / {c['observation_total']} (non-gating)",
    ]
    failed = [r for r in report["by_case"] if r["failures"]]
    if failed:
        lines.append("\n  Failed / Leaked Cases:")
        for r in failed:
            lines.append(f"    - [{r['id']}] ({r['slice']}/{r['domain']}): {' | '.join(r['failures'])}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run dual brief evaluation for get_legal_brief.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="Path to brief cases JSON")
    parser.add_argument("--json", action="store_true", help="Print full JSON report to stdout")
    parser.add_argument("--write-baseline", type=Path, default=None, help="Write JSON report to this path")
    parser.add_argument("--check-baseline", type=Path, default=None, help="Compare against saved baseline JSON")
    parser.add_argument("--tolerance", type=float, default=0.01, help="Allowed metric drop vs baseline")
    args = parser.parse_args(argv)

    report = run_brief_eval(args.cases)

    if args.write_baseline is not None:
        args.write_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.write_baseline.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    baseline = None
    if args.check_baseline is not None:
        if not args.check_baseline.exists():
            print(
                f"BRIEF EVAL GATE FAILURES:\n  - Baseline file not found: {args.check_baseline}",
                file=sys.stderr,
            )
            return 1
        baseline = json.loads(args.check_baseline.read_text(encoding="utf-8"))

    hard_failures, warnings = check_gates(report, baseline=baseline, tolerance=args.tolerance)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(format_human_summary(report), file=sys.stderr)
    else:
        print(format_human_summary(report))

    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    if hard_failures:
        print("\nBRIEF EVAL GATE FAILURES:", file=sys.stderr)
        for f in hard_failures:
            print(f"  - {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
