"""
test_release_evidence.py — evidence-bundle generator invariants (v0.4.12).

The release evidence file is the public source of truth — every number
must come from an actual run.  These tests lock the generator's pure
components so a future edit cannot silently hard-code a fake value.
"""
import json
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
