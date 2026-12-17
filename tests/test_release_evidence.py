"""
test_release_evidence.py — evidence-bundle generator invariants (v0.4.12).

The release evidence file is the public source of truth — every number
must come from an actual run.  These tests lock the generator's pure
components so a future edit cannot silently hard-code a fake value.
"""
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent


def test_sources_count_actual():
    import scripts.generate_release_evidence as gre
    from saudi_legal_mcp.tools.sources import VALID_REGULATIONS

    counts = gre._count_sources_by_status()
    assert sum(counts.values()) == len(VALID_REGULATIONS)
    assert sum(counts.values()) == 53
    assert counts["field_tested"] == 20
    assert counts["unverified"] == 33  # G1/G2 + Litigation + G3/G4 + G6 + G5/W-S2 + Final Gaps (not auto-promoted)
    assert counts["verified"] == 0


def test_git_commit_matches_actual_head():
    import scripts.generate_release_evidence as gre
    actual = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert gre._read_git_commit() == actual


def test_placeholder_gate_fires_behaviorally():
    import scripts.generate_release_evidence as gre
    assert gre._verify_placeholder_gate_fires() is True


def test_evidence_policy_fires_behaviorally():
    import scripts.generate_release_evidence as gre
    assert gre._verify_evidence_policy_enforced() is True


def test_confidence_threshold_imported_from_live_constant():
    import scripts.generate_release_evidence as gre
    from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD
    assert gre._read_confidence_threshold() == float(MATCH_CONFIDENCE_THRESHOLD)


def test_release_version_parsed_from_pyproject():
    import scripts.generate_release_evidence as gre
    import tomllib
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert gre._read_release_version() == data["project"]["version"]


def test_effective_date_gate_fires_behaviorally():
    import scripts.generate_release_evidence as gre
    assert gre._verify_effective_date_gate_fires() is True


def test_strict_evaluation_embedded_with_definitions_and_zero_leaks():
    import scripts.generate_release_evidence as gre
    se = gre._run_strict_evaluation()
    assert se["total_cases"] >= 60
    assert se["metrics"]["stale_text_leak_count"] == 0
    assert se["metrics"]["deferred_in_force_leak_count"] == 0
    assert se["metrics"]["citation_honesty_rate"] == 1.0
    assert "exact_article_top1" in se["metric_definitions"]


def test_brief_evaluation_embedded_with_governing_gate_and_definitions(monkeypatch):
    # Wiring-only unit test: the full 26-case live brief eval already runs in
    # `test_v080_brief_clarification_and_eval.py`; here we substitute the
    # runner so this module does not pay a second full evaluation pass.
    import scripts.generate_release_evidence as gre
    from evals.metrics import brief_eval_runner as ber

    synthetic_report = {
        "cases_path": "evals/strict/brief_cases.json",
        "counts": {
            "total_cases": 26,
            "slice_a_total": 13,
            "slice_a_passed": 13,
            "slice_b_total": 6,
            "slice_b_passed": 6,
            "slice_c_total": 6,
            "slice_c_passed": 6,
            "observation_total": 1,
        },
        "metrics": {
            "brief_oos_leak_count": 0,
            "false_abstention_count": 0,
            "slice_b_requirement_failure_count": 0,
            "slice_c_requirement_failure_count": 0,
            "governing_article_hit_count": 11,
            "governing_article_checked_count": 11,
            "governing_article_miss_count": 0,
            "governing_article_rate": 1.0,
            "observation_leak_count": 0,
        },
        "metric_definitions": ber.METRIC_DEFINITIONS,
    }
    monkeypatch.setattr(ber, "run_brief_eval", lambda: synthetic_report)

    be = gre._run_brief_evaluation()
    assert be["cases_path"] == "evals/strict/brief_cases.json"
    assert be["counts"]["total_cases"] == 26
    assert be["metrics"]["brief_oos_leak_count"] == 0
    assert be["metrics"]["false_abstention_count"] == 0
    assert be["metrics"]["slice_b_requirement_failure_count"] == 0
    assert be["metrics"]["slice_c_requirement_failure_count"] == 0
    assert be["metrics"]["governing_article_miss_count"] == 0
    assert be["metrics"]["governing_article_checked_count"] == 11
    assert be["metrics"]["governing_article_rate"] == 1.0
    assert "governing_article_miss_count" in be["metric_definitions"]
    assert "slice_b_requirement_failure_count" in be["metric_definitions"]
