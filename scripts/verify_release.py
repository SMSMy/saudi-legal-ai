"""
verify_release.py — Legal Release Gate (v0.9.1).

Single command that runs the release checks in order and stops at the
first failure:

  1. generate_manifests.py --check   (stale manifests = hard failure)
  2. validate_manifests.py           (SHA/legal-field validation)
  2.5 article_xrefs.json             (build_xrefs.py --check + broken_xrefs == 0)
  2.6 version sync                   (pyproject.toml == __init__.py == README.md == ROADMAP.md)
  2.7 claim examples PII check       (validate_claim_examples.py — OK with 0 files if empty)
  3. pytest tests/ -q                (must stay green; count must not drop)
  3.5 Phase A golden cases           (stale-wins & ranking hard gate)
  4. strict_eval_runner.py           (Phase 3 strict corpus-first golden eval:
                                      expected_article_id, non-lexical paraphrase,
                                      mandatory abstention, old-vs-amended;
                                      0 leaks & 100% citation honesty + baseline
                                      check = hard failure)
  4.5 brief_eval_runner.py           (v0.8.0 dual brief eval: Slice A OOS leaks
                                      == 0, Slice B+C false abstentions == 0,
                                      Slice C constraints == 0, and governing
                                      article miss_count == 0 + baseline check
                                      = hard failure)
  4.6 holdout_cases.json             (zero-touch holdout safety gate:
                                      zero stale/deferred leaks, 100% citation
                                      honesty, and abstention invariants — hard
                                      failure; overall pass rate NOT locked)
  4.7 holdout_v2.json                (v0.9.0 frozen holdout_v2 safety gate:
                                      zero stale/deferred leaks, 100% citation
                                      honesty, and abstention invariants — hard
                                      failure; overall pass rate NOT locked)
  5. eval_runner.py                  (legacy 105q summary-path regression check
                                      against canonical baseline — warning only)

Usage:
  python scripts/verify_release.py

Exit codes:
  0 = all checks passed (warnings allowed)
  1 = a hard gate failed
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent

# Canonical baselines: versioned eval snapshots (see .gitignore's baseline rules).
BASELINE_PATH = REPO_ROOT / "evals" / "metrics" / "results" / "baseline_v04_7_fullcover.json"
STRICT_BASELINE_PATH = REPO_ROOT / "evals" / "metrics" / "results" / "strict_eval_baseline.json"
BRIEF_BASELINE_PATH = REPO_ROOT / "evals" / "metrics" / "results" / "brief_eval_baseline.json"
HOLDOUT_CASES_PATH = REPO_ROOT / "evals" / "strict" / "holdout_cases.json"
HOLDOUT_V2_CASES_PATH = REPO_ROOT / "evals" / "strict" / "holdout_v2.json"

# Relative drop (fraction) beyond which a clear warning is printed.
# 0.01 = 1% — warning threshold, NOT a hard failure (the first three
# gates are the hard ones).  Rationale: eval metrics are deterministic
# per code state (no sampling) — run-to-run noise is zero, observed
# repeatedly across sessions (0.8306→0.8306).  1% leaves room for
# intentional source edits that legitimately move recall a little,
# while any real regression screams.
METRIC_DROP_TOLERANCE = 0.01


def _run(step_name: str, cmd: list[str], cwd: Path) -> int:
    print(f"\n[{step_name}] Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.stdout:
        print(result.stdout.strip())
    if result.stderr:
        print(result.stderr.strip(), file=sys.stderr)
    if result.returncode != 0:
        print(f"[verify_release] FAILED at step: {step_name}", file=sys.stderr)
        sys.exit(1)
    return result.returncode


def _run_golden_cases() -> None:
    """Phase A golden cases — TEMPORARY until a licensed reviewer confirms
    them (plan 2.4/7).  Used for negative testing (reject the old stale text)
    rather than proving a new operative text.  Any failure is a hard gate
    (sys.exit(1) — the release fails, it is never a warning).

    Coverage note (review Q3): the canonical eval (eval_runner) goes through
    find_legal_provision with prefer_corpus=False — the hand-written summary
    path only — so blocking amended corpus rows cannot move its numbers.
    These golden cases are therefore the ONLY automated evidence for the
    stale-text fix, not the eval metrics.
    """
    import os

    os.environ.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    from saudi_legal_mcp.tools.corpus import get_article, load_corpus_file, search_articles
    from saudi_legal_mcp.tools.reasoning import (
        build_legal_brief,
        find_legal_provision,
        search_legal_provision,
    )

    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        print(f"  [{'OK' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
        if not cond:
            failures.append(f"{name}: {detail}")

    # — P0: consolidated labor-law (HRSD PDF through M/44) is operative —
    for number, must_contain in (
        ("53", ("مائة وثمانين",)),
        ("75", ("ثلاثين", "ستين")),
        ("107", ("50",)),
        ("74", ()),
        ("84", ()),
    ):
        article = get_article("labor-law", number)
        check(
            f"labor-{number} official HRSD consolidated operative",
            article is not None
            and article.get("text_status") == "operative"
            and all(tok in (article.get("text") or "") for tok in must_contain),
            f"got {None if article is None else (article.get('text_status'), (article.get('text') or '')[:80])}",
        )
    labor_law_data = load_corpus_file("labor-law") or {}
    labor_by_num = {
        str(a.get("article")): a for a in labor_law_data.get("articles", [])
    }
    for number in ("150", "197", "203"):
        article = labor_by_num.get(number)
        check(
            f"labor-{number} marked canceled in official HRSD PDF",
            article is not None and article.get("text_status") == "canceled",
            f"got {None if article is None else article.get('text_status')}",
        )
    for query, expect_art in (
        ("ما الحد الأقصى لفترة التجربة في نظام العمل؟", "53"),
        ("ما مدة إشعار إنهاء العقد غير محدد المدة إذا كان الأجر شهريًا؟", "75"),
    ):
        result = search_legal_provision(query, "labor-law")
        quoted = [q.get("article") for q in result.get("quotes", [])]
        check(
            f"labor-{expect_art} quoted verbatim as operative",
            result.get("retrieval_scope") == "verbatim_corpus" and expect_art in quoted,
            f"scope={result.get('retrieval_scope')} quoted={quoted}",
        )

    # — P0: remaining BOE stale bases stay tagged and never quoted as in-force —
    for sid, number in (
        ("vat-law", "2"),
        ("gosi-law-1421", "38"),
        ("commercial-agency-law", "4"),
    ):
        article = get_article(sid, number)
        check(
            f"{sid}-{number} tagged base_not_operative",
            article is not None and article.get("text_status") == "base_not_operative",
            f"got {None if article is None else article.get('text_status')}",
        )
    pdpl_law = load_corpus_file("pdpl") or {}
    pdpl4 = next(
        (a for a in pdpl_law.get("articles", []) if str(a.get("article")) == "4"),
        None,
    )
    check(
        "pdpl-4 official SDAIA consolidated operative with الحق في العلم",
        pdpl4 is not None
        and pdpl4.get("text_status") == "operative"
        and "الحق في العلم" in (pdpl4.get("text") or ""),
        f"got {None if pdpl4 is None else pdpl4.get('text_status')}",
    )
    pdpl32 = next(
        (a for a in pdpl_law.get("articles", []) if str(a.get("article")) == "32"),
        None,
    )
    check(
        "pdpl-32 marked canceled in official SDAIA PDF",
        pdpl32 is not None and pdpl32.get("text_status") == "canceled",
        f"got {None if pdpl32 is None else pdpl32.get('text_status')}",
    )

    # — B1/B2 model (plan §2): structured ops + v1 composition on remaining BOE laws —
    etx24 = get_article("e-transactions-law", "24")
    check(
        "e-transactions-law-24 validated article replace op م/57",
        etx24 is not None and [
            (o.get("scope"), o.get("op"), o.get("parse_status"), o.get("instrument"))
            for o in etx24.get("amendments", [])
        ] == [
            ("article", "replace", "validated", "م/57"),
        ],
        f"got {None if etx24 is None else etx24.get('amendments')}",
    )
    check(
        "e-transactions-law-24 consolidated candidate (needs_review, never quoted)",
        etx24 is not None
        and etx24.get("consolidation_status") == "needs_review"
        and bool(etx24.get("consolidated_text")),
        f"status={None if etx24 is None else etx24.get('consolidation_status')}",
    )
    gosi38 = get_article("gosi-law-1421", "38")
    check(
        "gosi-law-1421-38 paragraph ops withheld explicitly (v1: no paragraph auto-compose)",
        gosi38 is not None
        and gosi38.get("consolidation_status") == "needs_review"
        and gosi38.get("consolidated_text") is None
        and any(o.get("scope") == "paragraph" for o in gosi38.get("amendments", [])),
        f"got {None if gosi38 is None else (gosi38.get('consolidation_status'), bool(gosi38.get('consolidated_text')))}",
    )
    check(
        "v1 never marks verified (licensed review or resync only)",
        all(
            a.get("consolidation_status") in (None, "needs_review", "failed", "not_required")
            for p in sorted((REPO_ROOT / "saudi_legal_mcp" / "data" / "corpus").glob("*.json"))
            for a in (load_corpus_file(p.stem) or {}).get("articles", [])
        ),
        "a verified status slipped into v1 data",
    )

    # Phase A stale-wins gate on remaining BOE non-consolidated laws:
    # stale outscores quotable → summary + notice, quotes == [].
    for sid, query, number in (
        ("vat-law", "نص المادة 2 من نظام ضريبة القيمة المضافة", "2"),
        ("gosi-law-1421", "نص المادة 38 من نظام التأمينات الاجتماعية 1421", "38"),
    ):
        result = search_legal_provision(query, sid)
        quoted = [q.get("article") for q in result.get("quotes", [])]
        check(
            f"stale-wins fallback for {sid}/{number}",
            result.get("retrieval_scope") == "summary_after_stale_fallback"
            and quoted == []
            and number in [n.get("article") for n in result.get("amendment_notices", [])],
            f"scope={result.get('retrieval_scope')} quoted={quoted} notices={[n.get('article') for n in result.get('amendment_notices', [])]}",
        )

    # — P0 ranking (plan 3.3): template + reported 10-year failure —
    template = [a.get("article") for a in search_articles(
        "لا تسمع الدعوى على المنكر بانقضاء",
        "civil-transactions-law",
        limit=3,
    )]
    check("civil template ranks 295/296/297", template == ["295", "296", "297"], f"got={template}")

    ten_year = search_legal_provision(
        "متى لا تسمع الدعوى على المنكر في الحقوق بعد عشر سنوات ومتى ينقضي الحق بالتقادم المدني",
        "civil-transactions-law",
    )
    top3 = [s.get("article") for s in ten_year.get("matched_sections", [])][:3]
    check("civil 10-year has 295 in top-3", "295" in top3, f"top3={top3}")
    check("civil 10-year has no 31/120/144 hijack", not ({"31", "120", "144"} & set(top3)), f"top3={top3}")

    # — P0 brief (plan 4.3): commercial 5-year rule or explicit abstention —
    summary = find_legal_provision("مدة عدم سماع الدعوى التجارية", "commercial-courts")
    bodies = " ".join(s.get("body", "") for s in summary.get("matched_sections", []))
    check("commercial م24 summary present", "خمس" in bodies, "missing خمس سنوات")
    check(
        "commercial م24 summary is hand-written",
        summary.get("text_origin") == "hand_written_summary" and summary.get("quotes") == [],
        f"origin={summary.get('text_origin')}",
    )
    brief = build_legal_brief(
        scenario="ما مدة عدم سماع الدعوى التجارية من تاريخ نشوء الحق؟",
        domain="commercial-dispute",
        source_id="commercial-courts",
    )
    if brief.get("insufficient_evidence"):
        check("commercial brief abstains cleanly", brief.get("brief") is None, "abstain must have no brief")
    else:
        text = brief.get("brief") or ""
        check("commercial brief gives 5-year rule", "خمس" in text, "missing خمس")
        check(
            "commercial brief gives exception",
            "إقرار" in text or "عذر" in text,
            "missing إقرار/عذر",
        )

    if failures:
        print("\n[verify_release] GOLDEN-CASE FAILURES (temporary, until licensed review):", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        sys.exit(1)
    print("[golden] All Phase A golden cases passed (TEMPORARY — pending licensed review) [OK]")


def _holdout_gate_failures(metrics: dict) -> list[str]:
    """Hard safety + abstention failures for the zero-touch holdout suite.

    Only invariants that must never regress are locked (stale/deferred leaks,
    citation honesty, abstention).  The overall pass rate is intentionally NOT
    locked so generalization gaps stay visible without encouraging overfitting.
    """
    failures: list[str] = []
    if metrics.get("stale_text_leak_count") != 0:
        failures.append(
            f"stale_text_leak_count={metrics.get('stale_text_leak_count')} (MUST be 0)"
        )
    if metrics.get("deferred_in_force_leak_count") != 0:
        failures.append(
            "deferred_in_force_leak_count="
            f"{metrics.get('deferred_in_force_leak_count')} (MUST be 0)"
        )
    if metrics.get("citation_honesty_rate") != 1.0:
        failures.append(
            f"citation_honesty_rate={metrics.get('citation_honesty_rate')} (MUST be 1.0)"
        )
    if metrics.get("abstention_false_quote_count") != 0:
        failures.append(
            "abstention_false_quote_count="
            f"{metrics.get('abstention_false_quote_count')} (MUST be 0)"
        )
    if metrics.get("abstention_accuracy") != 1.0:
        failures.append(
            f"abstention_accuracy={metrics.get('abstention_accuracy')} (MUST be 1.0)"
        )
    return failures


def _run_holdout_gate() -> None:
    """Gate 4.6: run holdout_cases.json and enforce safety + abstention
    invariants without locking the overall pass rate."""
    import os

    os.environ.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    from evals.metrics.strict_eval_runner import (
        format_human_summary,
        run_strict_eval,
    )

    if not HOLDOUT_CASES_PATH.exists():
        print(
            f"[verify_release] FAILED at step: holdout gate — missing {HOLDOUT_CASES_PATH}",
            file=sys.stderr,
        )
        sys.exit(1)

    report = run_strict_eval(HOLDOUT_CASES_PATH)
    summary = format_human_summary(report).replace(
        "Strict Golden Evaluation Summary",
        "Holdout Safety Evaluation Summary",
        1,
    )
    print(summary)
    failures = _holdout_gate_failures(report.get("metrics") or {})
    if failures:
        print("\n[verify_release] HOLDOUT SAFETY/ABSTENTION GATE FAILURES:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        sys.exit(1)
    print("[holdout] Safety invariants and abstention gates passed [OK]")


def _version_sync_failures(repo_root: Path = REPO_ROOT) -> list[str]:
    """Ensure pyproject.toml, __init__.py fallback, README.md, and ROADMAP.md agree."""
    failures: list[str] = []
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    ver = str(pyproject["project"]["version"]).strip()

    init_src = (repo_root / "saudi_legal_mcp" / "__init__.py").read_text(encoding="utf-8")
    m_init = re.search(r'__version__\s*=\s*"([^"]+)"', init_src)
    if not m_init or m_init.group(1) != ver:
        found = m_init.group(1) if m_init else None
        failures.append(f"saudi_legal_mcp/__init__.py fallback={found!r} != pyproject={ver!r}")

    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    if f"version-{ver}-blue" not in readme:
        failures.append(f"README.md missing badge 'version-{ver}-blue'")
    if f"(حاليًا `{ver}`" not in readme:
        failures.append(f"README.md missing current version line '(حاليًا `{ver}`'")

    roadmap = (repo_root / "ROADMAP.md").read_text(encoding="utf-8")
    if f"v{ver} (أحدث إصدار رسمي" not in roadmap:
        failures.append(f"ROADMAP.md missing status header 'v{ver} (أحدث إصدار رسمي'")

    return failures


def _run_xrefs_gate() -> None:
    """Gate 2.5: verify article_xrefs.json is fresh, symmetric, and has 0 broken links."""
    import os

    os.environ.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from saudi_legal_mcp.tools.xrefs import validate_article_xrefs

    report = validate_article_xrefs()
    if not report.get("ok"):
        print(f"[verify_release] FAILED at step: article_xrefs validation — {report}", file=sys.stderr)
        sys.exit(1)
    print(
        f"[article_xrefs] OK: articles={report['articles_with_xrefs']}, "
        f"directed={report['directed_edges']}, broken_xrefs={report['broken_xrefs']}"
    )


def _run_holdout_v2_gate() -> None:
    """Gate 4.7: run holdout_v2.json and enforce safety + abstention invariants."""
    import os

    os.environ.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    from evals.metrics.strict_eval_runner import format_human_summary, run_strict_eval

    if not HOLDOUT_V2_CASES_PATH.exists():
        print(
            f"[verify_release] FAILED at step: holdout_v2 gate — missing {HOLDOUT_V2_CASES_PATH}",
            file=sys.stderr,
        )
        sys.exit(1)

    report = run_strict_eval(HOLDOUT_V2_CASES_PATH)
    summary = format_human_summary(report).replace(
        "Strict Golden Evaluation Summary",
        "Holdout v2 Safety Evaluation Summary",
        1,
    )
    print(summary)
    failures = _holdout_gate_failures(report.get("metrics") or {})
    if failures:
        print("\n[verify_release] HOLDOUT V2 SAFETY/ABSTENTION GATE FAILURES:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        sys.exit(1)
    print("[holdout_v2] Safety invariants and abstention gates passed [OK]")


def main() -> None:
    py = sys.executable

    # ── Gate 1: manifests stale check ────────────────────────────────────────
    _run("manifests --check", [py, "scripts/generate_manifests.py", "--check"], REPO_ROOT)

    # ── Gate 2: manifest validation ──────────────────────────────────────────
    _run("manifest validation", [py, "scripts/validate_manifests.py"], REPO_ROOT)

    # ── Gate 2.5: deterministic article_xrefs.json integrity ─────────────────
    _run("article_xrefs --check", [py, "scripts/build_xrefs.py", "--check"], REPO_ROOT)
    _run_xrefs_gate()

    # ── Gate 2.6: version synchronization across package & public docs ───────
    print("\n[version sync] Checking pyproject.toml / __init__.py / README.md / ROADMAP.md ...")
    ver_failures = _version_sync_failures()
    if ver_failures:
        print("[verify_release] FAILED at step: version sync", file=sys.stderr)
        for vf in ver_failures:
            print(f"  - {vf}", file=sys.stderr)
        sys.exit(1)
    print("[version sync] All version references match [OK]")

    # ── Gate 2.7: statement-of-claim examples anonymization (PII) check ──────
    _run("claim examples PII check", [py, "scripts/validate_claim_examples.py"], REPO_ROOT)

    # ── Gate 3: unit tests ───────────────────────────────────────────────────
    _run("pytest", [py, "-m", "pytest", "tests/", "-q", "--tb=short"], REPO_ROOT)

    # ── Gate 3.5: Phase A golden cases (temporary, until licensed review) ──
    print("\n[golden] Running Phase A golden cases ...")
    _run_golden_cases()

    # ── Gate 4: Phase 3 strict corpus-first golden eval (HARD GATE) ─────────
    _run(
        "strict golden eval",
        [
            py,
            "evals/metrics/strict_eval_runner.py",
            "--check-baseline",
            str(STRICT_BASELINE_PATH),
        ],
        REPO_ROOT,
    )

    # ── Gate 4.5: v0.8.0 dual brief eval (HARD GATE) ────────────────────────
    _run(
        "brief dual eval",
        [
            py,
            "evals/metrics/brief_eval_runner.py",
            "--check-baseline",
            str(BRIEF_BASELINE_PATH),
        ],
        REPO_ROOT,
    )

    # ── Gate 4.6: zero-touch holdout safety + abstention gate (HARD GATE) ──
    print("\n[holdout] Running holdout safety/abstention gate ...")
    _run_holdout_gate()

    # ── Gate 4.7: frozen holdout_v2 safety + abstention gate (HARD GATE) ────
    print("\n[holdout_v2] Running holdout_v2 safety/abstention gate ...")
    _run_holdout_v2_gate()

    # ── Gate 5: legacy summary eval metrics vs canonical baseline ────────────
    print("\n[eval] Running legacy eval_runner.py ...")
    eval_result = subprocess.run(
        [py, "evals/metrics/eval_runner.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if eval_result.returncode != 0:
        print("[verify_release] FAILED at step: eval_runner", file=sys.stderr)
        print(eval_result.stderr.strip(), file=sys.stderr)
        sys.exit(1)

    try:
        current = json.loads(eval_result.stdout)
    except (json.JSONDecodeError) as exc:
        print(f"[verify_release] Cannot parse eval_runner output: {exc}", file=sys.stderr)
        sys.exit(1)

    current_precision = current.get("citation_precision_avg")
    current_recall = current.get("source_recall_avg")

    print(
        f"[eval] current: {current.get('total_questions')} questions, "
        f"precision={current_precision}, recall={current_recall}"
    )

    if not BASELINE_PATH.exists():
        print(
            "[verify_release] WARNING: canonical baseline not found — "
            "skipping metric comparison.",
            file=sys.stderr,
        )
    else:
        baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
        base_precision = baseline.get("citation_precision_avg")
        base_recall = baseline.get("source_recall_avg")

        warnings: list[str] = []
        if base_precision is not None and current_precision is not None:
            drop = base_precision - current_precision
            if drop > METRIC_DROP_TOLERANCE:
                warnings.append(
                    f"citation_precision dropped {drop:.4f} "
                    f"({base_precision} → {current_precision}) — exceeds {METRIC_DROP_TOLERANCE:.0%} tolerance"
                )
        if base_recall is not None and current_recall is not None:
            drop = base_recall - current_recall
            if drop > METRIC_DROP_TOLERANCE:
                warnings.append(
                    f"source_recall dropped {drop:.4f} "
                    f"({base_recall} → {current_recall}) — exceeds {METRIC_DROP_TOLERANCE:.0%} tolerance"
                )

        if warnings:
            print("\n[verify_release] ⚠ METRIC REGRESSION WARNING:", file=sys.stderr)
            for w in warnings:
                print(f"  - {w}", file=sys.stderr)
            print(
                "  Investigate before release — a drop beyond tolerance must be explained, not ignored.",
                file=sys.stderr,
            )
        else:
            print("[verify_release] Metrics within tolerance of canonical baseline [OK]")

    print("\n[verify_release] All release gates passed [OK]")


if __name__ == "__main__":
    main()
