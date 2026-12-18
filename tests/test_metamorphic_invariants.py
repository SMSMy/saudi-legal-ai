"""
test_metamorphic_invariants.py — Layer 2 perturbation & invariant checks (v0.8.3).

Verifies without hand-authoring hundreds of cases:
  1. Noise-suffix invariance: appending «في السعودية», «حسب النظام السعودي»,
     or «حاليًا» to every strict `exact_article` query must leave query
     tokenization unchanged (trailing noise stripped) and, on a representative
     cross-domain slice, must preserve Top-1 / Top-3 and bound quote counts.
  2. Number-format & punctuation perturbations: replacing «5600 ريال» with
     grouped digits, Arabic-Indic digits, ر.س / SAR, or Arabic word amounts
     keeps fact-presence suppression and governing articles; removing
     mid-sentence punctuation keeps the governing article and clarification cap.
  3. Structural invariants on briefs: no `sources_consulted` entry with
     `quotes_count == 0`, counts match `quotes[]`, and every article number
     mentioned in `clarifying_questions[]` belongs to an article in `quotes[]`.
  4. Hash-seed determinism: identical retrieval/contextual-expansion output
     across PYTHONHASHSEED=1,2,42 (executed in parallel for test-suite speed).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from evals.metrics.brief_eval_runner import load_brief_cases
from evals.metrics.strict_eval_runner import load_strict_cases
from saudi_legal_mcp.tools import _brief
from saudi_legal_mcp.tools.arabic import (
    _strip_trailing_query_noise,
    tokenize_query,
)
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

REPO_ROOT = Path(__file__).resolve().parent.parent

SHIPMENT_SCENARIO = (
    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
    "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية. "
    "وفازت المؤسسة على الشركة. "
    "السؤال: علماً أن المبلغ {amount}. "
    "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
)
NOISE_SUFFIXES = ("في السعودية", "حسب النظام السعودي", "حاليًا")
AMOUNT_VARIANTS = (
    "5600 ريال",
    "5,600 ريال",
    "٥٦٠٠ ر.س",
    "5600 SAR",
    "خمسة آلاف ريال",
    "بآلاف الريالات",
    "٥٬٦٠٠ ريال",
)
# Representative cross-domain exact cases for end-to-end perturbed searches.
_NOISE_PROBE_IDS = frozenset({"exact-010", "exact-022"})


def test_noise_suffix_perturbations_preserve_top_article_and_bounded_quotes():
    exact_cases = [
        c for c in load_strict_cases() if c["category"] == "exact_article"
    ]
    assert exact_cases, "strict exact_article cases must be present"
    for case in exact_cases:
        base_terms = tokenize_query(case["query"])
        for noise in NOISE_SUFFIXES:
            noisy_query = f"{case['query']} {noise}"
            # Appended jurisdiction/time boilerplate is trimmed before scoring.
            assert _strip_trailing_query_noise(noisy_query).strip() == case[
                "query"
            ].strip(), (case["id"], noise)
            assert tokenize_query(noisy_query) == base_terms, (case["id"], noise)
        if case["id"] not in _NOISE_PROBE_IDS:
            continue
        expected = set(case["expected_article_ids"])
        base = search_legal_provision(case["query"], case["source_id"])
        base_ids = [q.get("id") for q in base.get("quotes") or []]
        base_top1_ok = bool(base_ids and base_ids[0] in expected)
        base_top3_ok = any(qid in expected for qid in base_ids[:3])
        for noise in NOISE_SUFFIXES:
            res = search_legal_provision(
                f"{case['query']} {noise}", case["source_id"]
            )
            ids = [q.get("id") for q in res.get("quotes") or []]
            assert not res.get("insufficient_evidence"), (case["id"], noise)
            assert ids, (case["id"], noise)
            if base_top1_ok:
                assert ids[0] in expected, (
                    case["id"], noise, base_ids[:3], ids[:3]
                )
            if base_top3_ok:
                assert any(qid in expected for qid in ids[:3]), (
                    case["id"], noise, base_ids[:3], ids[:3]
                )
            assert len(ids) <= max(len(base_ids) + 1, 4), (
                "quote list exploded under noise",
                case["id"],
                noise,
                len(base_ids),
                len(ids),
            )


def test_amount_format_perturbations_preserve_shipment_governing_articles():
    art16 = {"id": "commercial-courts/art-16", "article": "16"}
    art164 = {"id": "commercial-courts-exec-reg/art-164", "article": "164"}
    scores = {
        "commercial-courts/art-16": 22.0,
        "commercial-courts-exec-reg/art-164": 32.0,
    }
    for amount in AMOUNT_VARIANTS:
        scenario = SHIPMENT_SCENARIO.format(amount=amount)
        assert _brief._scenario_has_explicit_amount(scenario) is True, amount
        # Direct fact-suppression check: every amount syntax suppresses the
        # claim-value / party-status sub-questions.
        qs = _brief._select_clarifying_questions(
            "commercial-dispute",
            scenario,
            [art16, art164],
            is_multi_question=True,
            quote_scores=scores,
        )
        assert len(qs) == 2, (amount, qs)
        for q in qs:
            assert "قيمة المطالبة" not in q, (amount, q)
            assert "صفة الأطراف" not in q, (amount, q)

    # End-to-end governing-article check on grouped digits.
    res = build_legal_brief(
        SHIPMENT_SCENARIO.format(amount="5,600 ريال"),
        domain="commercial-dispute",
    )
    ids = [q.get("id") for q in res["quotes"]]
    assert set(ids) == {
        "commercial-courts/art-16",
        "commercial-courts-exec-reg/art-164",
    }, ids
    assert res["insufficient_evidence"] is False
    assert len(res["clarifying_questions"]) == 2, res["clarifying_questions"]
    for q in res["clarifying_questions"]:
        assert "قيمة المطالبة" not in q, q
        assert "صفة الأطراف" not in q, q


def test_punctuation_removal_keeps_governing_article_and_duplicate_suppression():
    without_mid_punct = (
        "حكمت المحكمة التجارية في دعوى تجارية لكن لا أعرف هل الحكم "
        "قطعي نهائي وهل يمكن المطالبة بمصاريف الدعوى وأتعاب المحاماة؟"
    )
    res = build_legal_brief(without_mid_punct, domain="commercial-dispute")
    assert [q.get("id") for q in res["quotes"]] == [
        "commercial-courts-exec-reg/art-164"
    ]
    assert len(res["clarifying_questions"]) == 1, res["clarifying_questions"]
    assert "المادة 164" in res["clarifying_questions"][0]
    assert "قيمة المطالبة" not in res["clarifying_questions"][0]

    # Two questions in one sentence without punctuation are detected; negative
    # «ما» («ما دفع», «ما أعرف») is never counted as an interrogative.
    assert _brief._is_multi_question_scenario(
        [], scenario="متى تكون القضية تجارية وهل أستطيع طلب أتعاب المحاماة؟"
    ) is True
    assert _brief._is_multi_question_scenario(
        [],
        scenario="متى تكون القضية تجارية، وهل أستطيع طلب أتعاب المحاماة؟",
    ) is True
    assert _brief._is_multi_question_scenario(
        [],
        scenario="ما دفع المبلغ وما أعرف شروط النزاع، هل يحق المطالبة؟",
    ) is False


def test_brief_structural_invariants_across_legal_suite():
    cases_by_id = {c["id"]: c for c in load_brief_cases()}
    scenarios: list[tuple[str, str, str | None]] = []
    labor_case = cases_by_id.get("legal-generic-001")
    if labor_case is not None:
        scenarios.append(
            (labor_case["query"], labor_case["domain"], labor_case.get("source_id"))
        )
    scenarios.append(
        (
            SHIPMENT_SCENARIO.format(amount="5,600 ريال"),
            "commercial-dispute",
            "commercial-courts",
        )
    )
    arabic_digits = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    for query, domain, source_id in scenarios:
        res = build_legal_brief(query, domain=domain, source_id=source_id)
        assert res["insufficient_evidence"] is False, query
        quote_counts = {}
        for q in res["quotes"]:
            sid = str(q.get("source_id") or "")
            quote_counts[sid] = quote_counts.get(sid, 0) + 1
        for src in res["sources_consulted"]:
            sid = src["source_id"]
            assert src["quotes_count"] > 0, (query, src)
            assert src["quotes_count"] == quote_counts.get(sid, 0), (
                query,
                sid,
                src["quotes_count"],
                quote_counts.get(sid, 0),
            )
        quote_article_nums = {
            str(q.get("article") or "").strip()
            for q in res["quotes"]
            if q.get("article") is not None
        }
        for question in res["clarifying_questions"]:
            for match in re.finditer(
                r"الماد(?:ة|ه)\s*\(?\s*([0-9]+|[٠-٩]+)\s*\)?", question
            ):
                num = match.group(1).translate(arabic_digits)
                assert num in quote_article_nums, (
                    "clarifying question cites an unquoted article",
                    query,
                    num,
                    quote_article_nums,
                    question,
                )


def test_deterministic_outputs_across_pythonhashseed(tmp_path):
    script = tmp_path / "hashseed_probe.py"
    script.write_text(
        "import json\n"
        "from saudi_legal_mcp.tools.corpus import search_articles\n"
        "from saudi_legal_mcp.tools.fts import _apply_contextual_query_expansions\n"
        "out = {}\n"
        "searches = [\n"
        "    ('اختصاص المحكمة التجارية في السعودية حاليًا', 'commercial-courts'),\n"
        "    ('ما عقوبة اختراق قاعدة بيانات عملاء شركة ونشر هوياتهم؟', 'pdpl'),\n"
        "]\n"
        "for q, sid in searches:\n"
        "    rows = search_articles(q, sid, limit=5)\n"
        "    out['search:' + q] = [\n"
        "        (r.get('id'), r.get('relevance_score'), r.get('_bm25_score'))\n"
        "        for r in rows\n"
        "    ]\n"
        "out['expansions'] = _apply_contextual_query_expansions(\n"
        "    ['مصاريف', 'الدعوى', 'أتعاب', 'المحاماة', 'بعد', 'الحكم', 'النهائي']\n"
        ")\n"
        "print(json.dumps(out, ensure_ascii=False, sort_keys=True))\n",
        encoding="utf-8",
    )
    procs: list[tuple[str, subprocess.Popen]] = []
    for seed in ("1", "2", "42"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["PYTHONPATH"] = (
            str(REPO_ROOT)
            + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        )
        env.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))
        procs.append((
            seed,
            subprocess.Popen(
                [sys.executable, str(script)],
                cwd=str(REPO_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            ),
        ))
    outputs = []
    for seed, proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, (seed, err)
        outputs.append(json.loads(out))
    assert outputs[0] == outputs[1] == outputs[2]
