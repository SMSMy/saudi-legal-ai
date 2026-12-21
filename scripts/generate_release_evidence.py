"""
generate_release_evidence.py — Legal Release Gate evidence bundle (v0.9.3).

Produces releases/<version>-evidence.json — the public 'source of truth'
for a release.  EVERY number is pulled from an actual run:

  - release:           parsed from pyproject.toml
  - git_commit:        git rev-parse HEAD (subprocess)
  - generated_at:      wall-clock ISO timestamp
  - sources_by_verification_status: counted from committed manifests
  - article_xrefs:     bidirectional cross-reference integrity stats (broken_xrefs == 0)
  - skills:            fixed not_applicable policy string
  - tests:             pytest -q output parsed (real run)
  - strict_evaluation: Phase 3 strict corpus-first golden eval executed in-process
  - holdout_evaluation: zero-touch holdout (50 cases) executed in-process
  - holdout_v2_evaluation: frozen holdout_v2 (32 cases) executed in-process
  - brief_evaluation:  v0.8.0 dual brief eval executed in-process (OOS leaks,
                       false abstentions, Slice B/C constraints, governing hits)
  - evaluation:        legacy 105q summary eval_runner.run_eval() in-process
  - policy_gates:      match_confidence_threshold imported from live constant;
                       placeholder_dominated_abstention, evidence policy,
                       effective_date_gate_2027, article_xrefs_zero_broken,
                       claim_examples_pii_clean,
                       strict_eval_zero_leaks,
                       holdout_zero_leaks_honest_citations_and_abstention,
                       holdout_v2_zero_leaks_honest_citations_and_abstention,
                       brief_eval_zero_oos_leaks_and_false_abstentions, and
                       brief_eval_governing_article_misses_zero
                       VERIFIED BY BEHAVIOR, not by assumption

Usage:
  python scripts/generate_release_evidence.py [--out releases/<version>-evidence.json]
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT))

RELEASES_DIR = REPO_ROOT / "releases"

_SKILLS_POLICY = (
    "not_applicable (reasoning guides — see legal_response_policy.md)"
)


def _read_release_version() -> str:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def _read_git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def _count_sources_by_status() -> dict[str, int]:
    from saudi_legal_mcp.tools.sources import VALID_REGULATIONS

    counts: dict[str, int] = {}
    manifests_dir = REPO_ROOT / "saudi_legal_mcp" / "data" / "sources" / "manifests"
    for manifest_path in sorted(manifests_dir.glob("*.json")):
        if manifest_path.stem not in VALID_REGULATIONS:
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        status = manifest.get("verification_status", "unverified")
        counts[status] = counts.get(status, 0) + 1
    for status in ("field_tested", "verified", "unverified", "review_due", "outdated", "disputed"):
        counts.setdefault(status, 0)
    return counts


def _run_pytest() -> dict[str, int]:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-q", "--tb=short"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = result.stdout + "\n" + result.stderr
    passed = 0
    failed = 0
    m = re.search(r"(\d+) passed", output)
    if m:
        passed = int(m.group(1))
    m = re.search(r"(\d+) failed", output)
    if m:
        failed = int(m.group(1))
    return {"passed": passed, "failed": failed}


def _run_evaluation() -> dict:
    from evals.metrics.eval_runner import run_eval

    result = run_eval()
    return {
        "corpus_questions": result["total_questions"],
        "citation_precision": result["citation_precision_avg"],
        "source_recall": result["source_recall_avg"],
        "abstention_accuracy": result["abstention_accuracy"],
        "response_time_ms_avg": result["response_time_ms_avg"],
    }


def _run_strict_evaluation() -> dict:
    from evals.metrics.strict_eval_runner import run_strict_eval

    report = run_strict_eval()
    counts = report["counts"]
    metrics = report["metrics"]
    return {
        "cases_path": report["cases_path"],
        "total_cases": counts["total_cases"],
        "passed_cases": counts["passed_cases"],
        "failed_cases": counts["failed_cases"],
        "metrics": metrics,
        "metric_definitions": report["metric_definitions"],
    }


def _run_holdout_evaluation(cases_path: Path | None = None) -> dict:
    from evals.metrics.strict_eval_runner import run_strict_eval

    target = cases_path or (REPO_ROOT / "evals" / "strict" / "holdout_cases.json")
    report = run_strict_eval(target)
    counts = report["counts"]
    metrics = report["metrics"]
    failed_ids = [
        str(case.get("id") or "")
        for case in (report.get("by_case") or [])
        if not case.get("passed")
    ]
    return {
        "cases_path": report["cases_path"],
        "total_cases": counts["total_cases"],
        "passed_cases": counts["passed_cases"],
        "failed_cases": counts["failed_cases"],
        "failed_case_ids": failed_ids,
        "metrics": metrics,
        "metric_definitions": report["metric_definitions"],
    }


def _run_holdout_v2_evaluation() -> dict:
    return _run_holdout_evaluation(REPO_ROOT / "evals" / "strict" / "holdout_v2.json")


def _validate_article_xrefs() -> dict:
    from saudi_legal_mcp.tools.xrefs import validate_article_xrefs

    return validate_article_xrefs()


def _run_brief_evaluation() -> dict:
    from evals.metrics.brief_eval_runner import run_brief_eval

    report = run_brief_eval()
    return {
        "cases_path": report["cases_path"],
        "counts": report["counts"],
        "metrics": report["metrics"],
        "metric_definitions": report["metric_definitions"],
    }


def _verify_effective_date_gate_fires() -> bool:
    """BEHAVIORAL proof: a deferred 2027-05-26 instrument queried with
    require_in_force=True before its effective date must fail closed."""
    from saudi_legal_mcp.tools.reasoning import search_legal_provision

    result = search_legal_provision(
        "ما مدة حماية شهادة التصميم؟",
        "designs-law",
        require_in_force=True,
        as_of="2026-12-15",
    )
    return (
        result.get("not_yet_effective") is True
        and result.get("insufficient_evidence") is True
        and result.get("quotes") == []
    )


def _verify_placeholder_gate_fires() -> bool:
    """BEHAVIORAL proof: an all-placeholder summary-only scenario must
    return insufficient_evidence=True.  'true' in the evidence file
    means the gate demonstrably fired during generation, not that we
    assume the code exists.

    Final Gaps Wave note: bankruptcy-law and legal-profession-law now have full
    official verbatim corpora, so this behavioral check exercises
    sports-law-saff (a summary-only private rulebook with real [يحتاج تحقق]
    placeholder sections).
    """
    from saudi_legal_mcp.tools.reasoning import build_legal_brief

    result = build_legal_brief(
        scenario="التعويض المالي (Compensation)",
        domain="sports-dispute",
        source_id="sports-law-saff",
    )
    return result.get("insufficient_evidence") is True


def _verify_evidence_policy_enforced() -> bool:
    """BEHAVIORAL proof: enforce_evidence with zero evidence must yield
    insufficient_evidence=True."""
    from saudi_legal_mcp.tools.policy import enforce_evidence

    result = enforce_evidence("ادعاء تجريبي", [])
    return result.get("insufficient_evidence") is True


def _verify_claim_examples_clean() -> bool:
    """BEHAVIORAL proof: statement-of-claim examples pass PII anonymization scan."""
    from scripts.validate_claim_examples import validate_claim_examples

    return bool(validate_claim_examples().get("ok"))


def _read_confidence_threshold() -> float:
    from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD

    return float(MATCH_CONFIDENCE_THRESHOLD)


def build_evidence() -> dict:
    strict_eval = _run_strict_evaluation()
    strict_m = strict_eval["metrics"]
    strict_zero_leaks = (
        strict_m["stale_text_leak_count"] == 0
        and strict_m["deferred_in_force_leak_count"] == 0
        and strict_m["citation_honesty_rate"] == 1.0
    )
    holdout_eval = _run_holdout_evaluation()
    holdout_m = holdout_eval["metrics"]
    holdout_zero_leaks = (
        holdout_m["stale_text_leak_count"] == 0
        and holdout_m["deferred_in_force_leak_count"] == 0
        and holdout_m["citation_honesty_rate"] == 1.0
        and holdout_m["abstention_false_quote_count"] == 0
        and holdout_m["abstention_accuracy"] == 1.0
    )
    holdout_v2_eval = _run_holdout_v2_evaluation()
    holdout_v2_m = holdout_v2_eval["metrics"]
    holdout_v2_zero_leaks = (
        holdout_v2_m["stale_text_leak_count"] == 0
        and holdout_v2_m["deferred_in_force_leak_count"] == 0
        and holdout_v2_m["citation_honesty_rate"] == 1.0
        and holdout_v2_m["abstention_false_quote_count"] == 0
        and holdout_v2_m["abstention_accuracy"] == 1.0
    )
    xrefs_report = _validate_article_xrefs()
    brief_eval = _run_brief_evaluation()
    brief_m = brief_eval["metrics"]
    brief_zero_oos_and_false_abstentions = (
        brief_m["brief_oos_leak_count"] == 0
        and brief_m["false_abstention_count"] == 0
        and brief_m.get("slice_b_requirement_failure_count", 0) == 0
        and brief_m["slice_c_requirement_failure_count"] == 0
    )
    brief_governing_misses_zero = int(
        brief_m.get("governing_article_miss_count", 0)
    ) == 0
    return {
        "release": _read_release_version(),
        "git_commit": _read_git_commit(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources_by_verification_status": _count_sources_by_status(),
        "article_xrefs": xrefs_report,
        "skills_verification_status": _SKILLS_POLICY,
        "tests": _run_pytest(),
        "strict_evaluation": strict_eval,
        "holdout_evaluation": holdout_eval,
        "holdout_v2_evaluation": holdout_v2_eval,
        "brief_evaluation": brief_eval,
        "evaluation": _run_evaluation(),
        "policy_gates": {
            "match_confidence_threshold": _read_confidence_threshold(),
            "placeholder_dominated_abstention": _verify_placeholder_gate_fires(),
            "all_claims_require_evidence_or_insufficient_evidence": _verify_evidence_policy_enforced(),
            "effective_date_gate_2027": _verify_effective_date_gate_fires(),
            "article_xrefs_zero_broken": bool(xrefs_report.get("ok")) and xrefs_report.get("broken_xrefs") == 0,
            "claim_examples_pii_clean": _verify_claim_examples_clean(),
            "strict_eval_zero_leaks_and_honest_citations": strict_zero_leaks,
            "holdout_zero_leaks_honest_citations_and_abstention": holdout_zero_leaks,
            "holdout_v2_zero_leaks_honest_citations_and_abstention": holdout_v2_zero_leaks,
            "brief_eval_zero_oos_leaks_and_false_abstentions": brief_zero_oos_and_false_abstentions,
            "brief_eval_governing_article_misses_zero": brief_governing_misses_zero,
        },
    }


def main() -> int:
    evidence = build_evidence()
    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RELEASES_DIR / f"{evidence['release']}-evidence.json"
    out_path.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[generate_release_evidence] Written: {out_path}")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
