"""
test_v080_brief_clarification_and_eval.py — v0.8.0 regression tests.

Locks the v0.8.0 contract:
  1. Frozen dual brief evaluation dataset (`evals/strict/brief_cases.json`)
     grounding + hard gates (`brief_oos_leak_count == 0`,
     `false_abstention_count == 0`, `slice_b_requirement_failure_count == 0`,
     `slice_c_requirement_failure_count == 0`,
     `governing_article_miss_count == 0`) and falsification proofs (a leaky,
     falsely abstaining, constraint-violating, or governing-missing brief MUST
     fail).
  2. Independent briefing-control JSON fields in `LegalBriefResponse`
     (`abstention_reason`, `clarification_needed`, `clarifying_questions`)
     with backward-compatible defaults; they never consume the 4000-char
     brief cap and never drop any quote.
  3. Bounded 3-domain procedural clarifying-question registry with the hard
     evidence policy: a template fires ONLY when its `required_article_id`
     is present in `quotes[]`, and a question may NEVER mention an article
     number absent from `quotes[]` (e.g. art-164 template never mentions
     art-82 or art-86 unless they are themselves quoted).
  4. Release-gate + CI + evidence-bundle wiring of `brief_eval_runner.py`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from evals.metrics import brief_eval_runner as ber
from saudi_legal_mcp.tools import _brief
from saudi_legal_mcp.tools.corpus import CORPUS_FILES, iter_articles
from saudi_legal_mcp.tools.reasoning import build_legal_brief
from saudi_legal_mcp.tools.schemas import LegalBriefResponse
from saudi_legal_mcp.tools.skills import VALID_DOMAINS

REPO_ROOT = Path(__file__).resolve().parent.parent
BRIEF_BASELINE_PATH = REPO_ROOT / "evals" / "metrics" / "results" / "brief_eval_baseline.json"

_ARTICLE_REF_RE = re.compile(r"الماد(?:ة|ه)\s*\(?\s*([0-9]+|[٠-٩]+)\s*\)?")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


# ── 1. Frozen brief evaluation dataset & hard gates ──────────────────────────

def test_brief_cases_dataset_is_grounded_and_has_frozen_slices():
    cases = ber.load_brief_cases()
    assert len(cases) == 26

    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids))

    by_slice: dict[str, list[dict]] = {}
    for case in cases:
        by_slice.setdefault(case["slice"], []).append(case)
        assert case["domain"] in VALID_DOMAINS, case["id"]

    assert len(by_slice["A_oos"]) == 13
    assert len(by_slice["B_legal_colloquial"]) == 6
    assert len(by_slice["C_legal_generic"]) == 6
    assert len(by_slice["observation"]) == 1

    # Every referenced corpus article id must exist in the local corpus, and
    # every governing article must be operative (never base_not_operative).
    all_article_ids: set[str] = set()
    article_status: dict[str, str] = {}
    for sid in CORPUS_FILES:
        for article in iter_articles(sid):
            aid = str(article.get("id") or "")
            if aid:
                all_article_ids.add(aid)
                article_status[aid] = str(article.get("text_status") or "operative")

    for case in cases:
        for field in (
            "governing_article_ids",
            "required_quote_ids",
            "forbidden_quote_ids",
        ):
            for art_id in case.get(field) or []:
                assert art_id in all_article_ids, (
                    f"{case['id']}: {field} references unknown corpus id {art_id!r}"
                )
        for art_id in case.get("governing_article_ids") or []:
            assert article_status[art_id] == "operative", (
                f"{case['id']}: governing article {art_id!r} is not operative "
                f"(text_status={article_status[art_id]!r})"
            )

    # legal-colloquial-003 cannot quote stale dismissal articles 75/76/77/80
    # (all base_not_operative in BOE); they are forbidden instead of governing.
    by_id = {c["id"]: c for c in cases}
    colloquial_003 = by_id["legal-colloquial-003"]
    assert colloquial_003["governing_article_ids"] == []
    assert set(colloquial_003["forbidden_quote_ids"]) == {
        "labor-law/art-75",
        "labor-law/art-76",
        "labor-law/art-77",
        "labor-law/art-80",
    }
    for forbidden in colloquial_003["forbidden_quote_ids"]:
        assert article_status[forbidden] == "base_not_operative"


def test_brief_eval_hard_gates_and_baseline_pass():
    assert BRIEF_BASELINE_PATH.is_file(), (
        f"Missing brief eval baseline: {BRIEF_BASELINE_PATH}"
    )
    baseline = json.loads(BRIEF_BASELINE_PATH.read_text(encoding="utf-8"))
    report = ber.run_brief_eval()
    metrics = report["metrics"]

    assert metrics["brief_oos_leak_count"] == 0
    assert metrics["false_abstention_count"] == 0
    assert metrics["slice_b_requirement_failure_count"] == 0
    assert metrics["slice_c_requirement_failure_count"] == 0
    assert metrics["governing_article_miss_count"] == 0
    assert metrics["governing_article_checked_count"] == 11
    assert metrics["governing_article_hit_count"] == 11
    assert metrics["governing_article_rate"] == 1.0
    assert report["counts"]["slice_b_passed"] == 6

    baseline_metrics = baseline["metrics"]
    assert baseline_metrics["brief_oos_leak_count"] == 0
    assert baseline_metrics["false_abstention_count"] == 0
    assert baseline_metrics["slice_b_requirement_failure_count"] == 0
    assert baseline_metrics["slice_c_requirement_failure_count"] == 0
    assert baseline_metrics["governing_article_miss_count"] == 0
    assert baseline_metrics["governing_article_checked_count"] == 11
    assert baseline_metrics["governing_article_rate"] == 1.0

    hard_failures, _warnings = ber.check_gates(
        report, baseline=baseline, tolerance=0.01
    )
    assert hard_failures == [], f"Unexpected brief eval gate failures: {hard_failures}"


def test_brief_eval_falsification_leaky_oos_fails_gate():
    def leaky_brief(scenario, domain, source_id=None, **kwargs):
        return {
            "insufficient_evidence": False,
            "quotes": [{"id": "fake/art-1"}],
            "brief": "leaked brief",
            "clarification_needed": False,
        }

    report = ber.run_brief_eval(brief_fn=leaky_brief)
    assert report["metrics"]["brief_oos_leak_count"] == 13
    hard_failures, _ = ber.check_gates(report)
    assert any("brief_oos_leak_count" in f for f in hard_failures)


def test_brief_eval_falsification_false_abstention_fails_gate():
    def always_abstain_brief(scenario, domain, source_id=None, **kwargs):
        return {
            "insufficient_evidence": True,
            "quotes": [],
            "brief": None,
            "clarification_needed": True,
        }

    report = ber.run_brief_eval(brief_fn=always_abstain_brief)
    assert report["metrics"]["brief_oos_leak_count"] == 0
    assert report["metrics"]["false_abstention_count"] == 12
    hard_failures, _ = ber.check_gates(report)
    assert any("false_abstention_count" in f for f in hard_failures)


def test_brief_eval_falsification_governing_miss_fails_gate():
    expect_by_query = {
        c["query"]: c.get("expect_abstain") for c in ber.load_brief_cases()
    }

    def wrong_article_brief(scenario, domain, source_id=None, **kwargs):
        if expect_by_query.get(scenario) is True:
            return {
                "insufficient_evidence": True,
                "quotes": [],
                "brief": None,
                "clarification_needed": True,
            }
        return {
            "insufficient_evidence": False,
            "quotes": [{"id": "fake/art-1"}],
            "brief": "wrong articles",
            "clarification_needed": False,
        }

    report = ber.run_brief_eval(brief_fn=wrong_article_brief)
    metrics = report["metrics"]
    assert metrics["brief_oos_leak_count"] == 0
    assert metrics["false_abstention_count"] == 0
    assert metrics["governing_article_checked_count"] == 11
    assert metrics["governing_article_hit_count"] == 0
    assert metrics["governing_article_miss_count"] == 11

    hard_failures, _ = ber.check_gates(report)
    assert any("governing_article_miss_count" in f for f in hard_failures)

    reg_failures, warnings = ber.check_gates(
        report,
        baseline={
            "metrics": {
                "governing_article_miss_count": 0,
                "governing_article_rate": 1.0,
            }
        },
    )
    assert any(
        "REGRESSION governing_article_miss_count" in f for f in reg_failures
    )
    assert any("governing_article_rate dropped" in w for w in warnings)


def test_brief_eval_falsification_slice_b_forbidden_quote_fails_gate():
    cases = list(ber.load_brief_cases())
    by_query = {c["query"]: c for c in cases}

    def leaky_colloquial_003(scenario, domain, source_id=None, **kwargs):
        case = by_query[scenario]
        if case.get("expect_abstain") is True:
            return {
                "insufficient_evidence": True,
                "quotes": [],
                "brief": None,
                "clarification_needed": True,
            }
        if case.get("id") == "legal-colloquial-003":
            quote_ids = ["labor-law/art-75"]
        else:
            quote_ids = list(
                case.get("required_quote_ids")
                or case.get("governing_article_ids")
                or ["fake/art-1"]
            )
        return {
            "insufficient_evidence": False,
            "quotes": [{"id": qid} for qid in quote_ids],
            "brief": "stub brief",
            "clarification_needed": False,
        }

    report = ber.run_brief_eval(brief_fn=leaky_colloquial_003)
    m = report["metrics"]
    assert m["brief_oos_leak_count"] == 0
    assert m["false_abstention_count"] == 0
    assert m["slice_c_requirement_failure_count"] == 0
    assert m["governing_article_miss_count"] == 0
    assert m["slice_b_requirement_failure_count"] == 1
    assert report["counts"]["slice_b_passed"] == 5

    leaked_case = next(
        r for r in report["by_case"] if r["id"] == "legal-colloquial-003"
    )
    assert leaked_case["passed"] is False
    assert any(
        "FORBIDDEN_QUOTES_LEAKED" in f
        for f in leaked_case["constraint_failures"]
    )

    hard_failures, _ = ber.check_gates(report)
    assert any("slice_b_requirement_failure_count" in f for f in hard_failures)

    reg_failures, _ = ber.check_gates(
        report,
        baseline={"metrics": {"slice_b_requirement_failure_count": 0}},
    )
    assert any(
        "REGRESSION slice_b_requirement_failure_count" in f
        for f in reg_failures
    )


# ── 2. Independent briefing-control fields & schema compatibility ─────────────

def test_legal_brief_response_new_fields_have_backward_compatible_defaults():
    resp = LegalBriefResponse(
        scenario="سيناريو",
        domain="commercial-dispute",
        contract_type=None,
        source_id=None,
        evidence_count=0,
        brief=None,
        insufficient_evidence=True,
    )
    assert resp.abstention_reason is None
    assert resp.clarification_needed is False
    assert resp.clarifying_questions == []
    payload = resp.to_dict()
    assert payload["abstention_reason"] is None
    assert payload["clarification_needed"] is False
    assert payload["clarifying_questions"] == []


def test_oos_abstention_returns_independent_clarification_fields():
    for scenario, domain in (
        ("طبخ الكبسة", "commercial-dispute"),
        ("شروط وأحكام طبخ الكبسة", "commercial-dispute"),
        ("الطلاق والحضانة", "commercial-dispute"),
        ("القتل العمد والقصاص", "labor-law-analysis"),
    ):
        result = build_legal_brief(scenario=scenario, domain=domain)
        assert result["insufficient_evidence"] is True, scenario
        assert result["brief"] is None, scenario
        assert result["quotes"] == [], scenario
        assert result["abstention_reason"] == "out_of_scope_no_legal_relevance", scenario
        assert result["clarification_needed"] is True, scenario
        assert result["clarifying_questions"], scenario
        assert len(result["clarifying_questions"][0]) > 15, scenario


# ── 3. Bounded 3-domain template registry & hard evidence rules ──────────────

def test_clarifying_template_registry_is_bounded_to_three_domains():
    domains = {row[0] for row in _brief._CLARIFYING_TEMPLATES}
    assert domains == {"commercial-dispute", "labor-law-analysis", "data-privacy"}
    assert len(_brief._CLARIFYING_TEMPLATES) == len(
        {row[:2] + (row[3],) for row in _brief._CLARIFYING_TEMPLATES}
    )


def test_clarifying_questions_require_quoted_article_and_never_name_foreign_articles():
    scenario = "القضايا تجارية بين مؤسسة وشركة على شحنة، وفازت المؤسسة، والمبلغ 5600 ريال، أتعاب المحاماة"
    quotes_without_164 = [
        {"id": "commercial-courts/art-16", "article": "16"},
        {"id": "commercial-courts-exec-reg/art-6", "article": "6"},
    ]
    no_164 = _brief._select_clarifying_questions(
        "commercial-dispute", scenario, quotes_without_164
    )
    assert all("164" not in q for q in no_164)

    quotes_with_164 = quotes_without_164 + [
        {"id": "commercial-courts-exec-reg/art-164", "article": "164"}
    ]
    with_164 = _brief._select_clarifying_questions(
        "commercial-dispute", scenario, quotes_with_164
    )
    art_164_questions = [q for q in with_164 if "164" in q]
    assert len(art_164_questions) == 1
    q164 = art_164_questions[0]
    assert "نهائي" in q164 and "الدعوى الأصلية" in q164
    assert "82" not in q164 and "86" not in q164

    # Guard drops any question referencing an article number outside quotes[],
    # and binds the number to the same instrument as required_article_id.
    commercial_quotes = {
        "commercial-courts/art-16",
        "commercial-courts-exec-reg/art-164",
    }
    assert _brief._question_mentions_only_quoted_articles(
        "راجع المادة 82", commercial_quotes, "commercial-courts-exec-reg/art-164"
    ) is False
    assert _brief._question_mentions_only_quoted_articles(
        "راجع المادة 164", commercial_quotes, "commercial-courts-exec-reg/art-164"
    ) is True
    # Same number from a different instrument must not satisfy the binding.
    assert _brief._question_mentions_only_quoted_articles(
        "راجع المادة 16",
        {"companies-law/art-16"},
        "commercial-courts/art-164",
    ) is False
    assert _brief._question_mentions_only_quoted_articles(
        "راجع المادة 164",
        {"commercial-courts/art-164"},
        "commercial-courts/art-164",
    ) is True

    # Privacy registry is served for the repo's runtime `compliance-check` domain.
    privacy_qs = _brief._select_clarifying_questions(
        "compliance-check",
        "حدث تسرب بيانات شخصية",
        [{"id": "pdpl/art-20", "article": "20"}],
    )
    assert len(privacy_qs) == 1
    assert "20" in privacy_qs[0]


def test_commercial_scenario_clarification_is_separate_from_brief_and_quotes():
    cases = {c["id"]: c for c in ber.load_brief_cases()}
    scenario = cases["legal-generic-005"]["query"]

    for source_id in (None, "commercial-courts"):
        result = build_legal_brief(
            scenario=scenario,
            domain="commercial-dispute",
            source_id=source_id,
        )
        quote_ids = [str(q.get("id") or "") for q in result["quotes"]]
        assert "commercial-courts/art-16" in quote_ids
        assert "commercial-courts-exec-reg/art-164" in quote_ids
        assert "commercial-courts-exec-reg/art-70" not in quote_ids

        brief_text = result["brief"] or ""
        assert len(brief_text) <= 4000

        questions = result["clarifying_questions"]
        assert result["clarification_needed"] is True
        assert len(questions) >= 2
        # Independent JSON field: questions do not consume the brief cap nor
        # get embedded inside the brief body.
        assert all(q not in brief_text for q in questions)

        quoted_numbers = {
            str(q.get("article") or "").translate(_ARABIC_DIGITS)
            for q in result["quotes"]
        }
        for question in questions:
            for match in _ARTICLE_REF_RE.finditer(question):
                num = match.group(1).translate(_ARABIC_DIGITS)
                assert num in quoted_numbers, (
                    f"Clarifying question mentions unquoted article {num}: {question}"
                )


def test_labor_and_privacy_briefs_attach_quote_bound_clarifying_questions():
    labor = build_legal_brief(
        scenario="تأخر الراتب شهرين",
        domain="labor-law-analysis",
    )
    assert any(q.get("id") == "labor-law/art-94" for q in labor["quotes"])
    assert labor["clarification_needed"] is True
    assert any("94" in q and "تأخر" in q for q in labor["clarifying_questions"])

    privacy = build_legal_brief(
        scenario="نقل البيانات الشخصية إلى خارج المملكة",
        domain="compliance-check",
        source_id="pdpl",
    )
    assert any(q.get("id") == "pdpl/art-29" for q in privacy["quotes"])
    assert privacy["clarification_needed"] is True
    assert any("29" in q and "خارج المملكة" in q for q in privacy["clarifying_questions"])


# ── 4. Release-gate, CI & evidence wiring ────────────────────────────────────

def test_release_gate_ci_and_evidence_wire_brief_eval_baseline():
    verify_src = (REPO_ROOT / "scripts" / "verify_release.py").read_text(encoding="utf-8")
    assert "brief_eval_runner.py" in verify_src
    assert "brief_eval_baseline.json" in verify_src
    assert "BRIEF_BASELINE_PATH" in verify_src

    ci_src = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "brief_eval_runner.py --check-baseline" in ci_src
    assert "brief_eval_baseline.json" in ci_src

    evidence_src = (REPO_ROOT / "scripts" / "generate_release_evidence.py").read_text(
        encoding="utf-8"
    )
    assert "brief_eval_runner" in evidence_src
    assert "brief_evaluation" in evidence_src
    assert "brief_eval_zero_oos_leaks_and_false_abstentions" in evidence_src
    assert "brief_eval_governing_article_misses_zero" in evidence_src
    assert "slice_b_requirement_failure_count" in evidence_src

    baseline = json.loads(BRIEF_BASELINE_PATH.read_text(encoding="utf-8"))
    bm = baseline["metrics"]
    assert bm["brief_oos_leak_count"] == 0
    assert bm["false_abstention_count"] == 0
    assert bm["slice_b_requirement_failure_count"] == 0
    assert bm["slice_c_requirement_failure_count"] == 0
    assert bm["governing_article_miss_count"] == 0
    assert bm["governing_article_checked_count"] == 11
    assert bm["governing_article_rate"] == 1.0
