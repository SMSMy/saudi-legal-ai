"""
test_slice5_brief_decomposition.py — Slice 5 regression and modularity locks.

Verifies:
  1. All four brief modules exist and each stays strictly <= 450 lines.
  2. `clarifying_templates.json` loads cleanly across the three canonical
     domains and `_clarify.py` contains zero brittle `.replace(` calls.
  3. All four `(has_amount, has_parties)` combinations assemble clean Arabic
     questions (or suppress cleanly) for art-16, art-6, and art-31.
  4. `parse_scenario` matches individual query-parser helpers.
  5. `build_legal_brief` performs zero duplicate `(query, source_id)` FTS
     searches inside a single request on `legal-generic-005` and
     `legal-generic-006`.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from evals.metrics.brief_eval_runner import load_brief_cases
from saudi_legal_mcp.tools import _brief, _clarify, _query_parser, corpus
from saudi_legal_mcp.tools.reasoning import build_legal_brief

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "saudi_legal_mcp" / "tools"
BRIEF_MODULES = ("_query_parser.py", "_clarify.py", "_brief_renderer.py", "_brief.py")


def test_brief_modules_stay_under_450_lines():
    for name in BRIEF_MODULES:
        path = TOOLS_DIR / name
        assert path.is_file(), f"Missing brief module: {name}"
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= 450, f"{name} exceeds 450-line budget: {line_count} lines"


def test_clarify_loads_json_without_str_replace():
    templates_path = REPO_ROOT / "saudi_legal_mcp" / "data" / "catalog" / "clarifying_templates.json"
    data = json.loads(templates_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0.0"
    domains = {t["domain"] for t in data["templates"]}
    assert domains == {"commercial-dispute", "labor-law-analysis", "data-privacy"}
    assert len(_clarify._CLARIFYING_TEMPLATE_SPECS) == len(data["templates"])
    assert len(_clarify._CLARIFYING_TEMPLATES) == len(data["templates"])

    clarify_src = (TOOLS_DIR / "_clarify.py").read_text(encoding="utf-8")
    assert ".replace(" not in clarify_src, "_clarify.py must not use str.replace"


def test_fact_suppression_all_combinations_art16_art6_art31():
    specs_by_id = {
        spec.required_article_id: spec
        for spec in _clarify._CLARIFYING_TEMPLATE_SPECS
        if spec.required_article_id in {
            "commercial-courts/art-16",
            "commercial-courts-exec-reg/art-6",
            "commercial-courts-exec-reg/art-31",
        }
    }
    assert set(specs_by_id) == {
        "commercial-courts/art-16",
        "commercial-courts-exec-reg/art-6",
        "commercial-courts-exec-reg/art-31",
    }

    combos = [
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ]
    for has_amount, has_parties in combos:
        facts = frozenset(
            f for f, on in (("has_amount", has_amount), ("has_parties", has_parties)) if on
        )
        q16 = _clarify._render_clarifying_template(specs_by_id["commercial-courts/art-16"], active_facts=facts)
        assert q16 is not None
        assert "طبيعة النشاط أو العقد" in q16
        assert ("صفة أطراف النزاع" in q16) is (not has_parties)
        assert ("قيمة المطالبة الأصلية" in q16) is (not has_amount)
        assert "، ،" not in q16 and "و و" not in q16 and q16.endswith(".")

        q6 = _clarify._render_clarifying_template(specs_by_id["commercial-courts-exec-reg/art-6"], active_facts=facts)
        if has_amount:
            assert q6 is None
        else:
            assert q6 is not None and "المبلغ الأصلي" in q6

        q31 = _clarify._render_clarifying_template(specs_by_id["commercial-courts-exec-reg/art-31"], active_facts=facts)
        if has_amount and has_parties:
            assert q31 is None
        else:
            assert q31 is not None
            assert ("ما قيمة المطالبة الأصلية" in q31) is (not has_amount)
            assert ("هل النزاع بين تاجرين" in q31) is (not has_parties)
            assert ": و" not in q31


def test_parse_scenario_matches_individual_helpers():
    samples = [
        "قضية شحنة بين مؤسسة وشركة بمبلغ 5600 ريال؛ ما اختصاص المحكمة التجارية وهل أستطيع طلب أتعاب المحاماة؟",
        "الطلاق والحضانة",
        "تأخر الراتب شهرين",
    ]
    for sample in samples:
        parsed = _query_parser.parse_scenario(sample)
        clauses = _brief._extract_scenario_clauses(sample)
        assert list(parsed.clauses) == clauses
        assert parsed.has_explicit_amount is _brief._scenario_has_explicit_amount(sample)
        assert parsed.has_commercial_parties is _brief._scenario_mentions_commercial_parties(sample)
        assert parsed.is_oos_practice is _brief._is_out_of_scope_practice_query(sample)
        expected_multi = _brief._is_multi_question_scenario(
            clauses, scenario=sample
        ) or _brief._scenario_has_multi_axis_clauses(sample, clauses)
        assert parsed.is_multi_question is expected_multi


def test_build_legal_brief_zero_duplicate_searches(monkeypatch):
    cases = {c["id"]: c for c in load_brief_cases()}
    orig = corpus.search_articles_with_meta
    for case_id in ("legal-generic-005", "legal-generic-006"):
        case = cases[case_id]
        seen: Counter[tuple[str, str]] = Counter()

        def spy(query, source_id, _orig=orig, _seen=seen, **kwargs):
            eff_q = corpus.strip_source_law_names(query, source_id)
            _seen[(eff_q, source_id)] += 1
            return _orig(query, source_id, **kwargs)

        monkeypatch.setattr(corpus, "search_articles_with_meta", spy)
        res = build_legal_brief(
            case["query"],
            domain=case["domain"],
            source_id=case.get("source_id"),
        )
        assert res["insufficient_evidence"] is False
        dups = {k: v for k, v in seen.items() if v > 1}
        assert not dups, f"{case_id} issued duplicate (query, source_id) searches: {dups}"


def test_brief_auto_discovery_preserves_real_quote_scores_for_clarify(monkeypatch):
    cases = {c["id"]: c for c in load_brief_cases()}
    orig = _brief._select_clarifying_questions
    captured: list[dict[str, float]] = []

    def spy_clarify(domain, scenario, quotes, *, is_multi_question=False, quote_scores=None, parsed=None):
        captured.append(dict(quote_scores or {}))
        return orig(
            domain,
            scenario,
            quotes,
            is_multi_question=is_multi_question,
            quote_scores=quote_scores,
            parsed=parsed,
        )

    monkeypatch.setattr(_brief, "_select_clarifying_questions", spy_clarify)
    for scenario in (cases["legal-generic-005"]["query"], "كم نصاب الدعوى التجارية"):
        res = build_legal_brief(scenario, domain="commercial-dispute", source_id=None)
        assert res["insufficient_evidence"] is False
        assert res["quotes"]

    assert len(captured) == 2
    for scores in captured:
        assert scores, "quote_scores must be passed to _select_clarifying_questions"
        assert any(v != 1.0 for v in scores.values()), f"scores flattened to 1.0: {scores}"
        assert max(scores.values()) > 5.0, f"expected real cross-source score, got {scores}"
        if len(scores) >= 2:
            assert len(set(scores.values())) >= 2, f"expected distinct quote scores, got {scores}"
