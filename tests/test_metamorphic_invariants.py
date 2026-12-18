"""
test_metamorphic_invariants.py — Layer 2 perturbation & invariant checks (v0.8.3).

Verifies without hand-authoring hundreds of cases:
  1. Noise-suffix invariance: appending «في السعودية», «حسب النظام السعودي»,
     or «حاليًا» to every strict `exact_article` query must not drop a
     previously-correct Top-1, must preserve Top-3 recall, and must not explode
     the number of returned quotes.
  2. Number-format & punctuation perturbations: replacing «5600 ريال» with
     grouped digits, Arabic-Indic digits, ر.س / SAR, or Arabic word amounts
     keeps the same governing articles and duplicate-question suppression;
     removing mid-sentence punctuation keeps the same governing article and
     clarification count.
  3. Structural invariants on every brief: no `sources_consulted` entry with
     `quotes_count == 0`, counts match `quotes[]`, and every article number
     mentioned in `clarifying_questions[]` belongs to an article in `quotes[]`.
  4. Hash-seed determinism: identical search/brief/contextual-expansion output
     across `PYTHONHASHSEED=1,2,42`.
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


def test_noise_suffix_perturbations_preserve_top_article_and_bounded_quotes():
    exact_cases = [
        c for c in load_strict_cases() if c["category"] == "exact_article"
    ]
    assert exact_cases, "strict exact_article cases must be present"
    for case in exact_cases:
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
    for amount in AMOUNT_VARIANTS:
        scenario = SHIPMENT_SCENARIO.format(amount=amount)
        res = build_legal_brief(scenario, domain="commercial-dispute")
        ids = [q.get("id") for q in res["quotes"]]
        assert set(ids) == {
            "commercial-courts/art-16",
            "commercial-courts-exec-reg/art-164",
        }, (amount, ids)
        assert res["insufficient_evidence"] is False, amount
        assert len(res["clarifying_questions"]) == 2, (
            amount,
            res["clarifying_questions"],
        )
        for q in res["clarifying_questions"]:
            assert "قيمة المطالبة" not in q, (amount, q)
            assert "صفة الأطراف" not in q, (amount, q)


def test_punctuation_removal_keeps_governing_article_and_duplicate_suppression():
    with_punct = (
        "حكمت المحكمة التجارية في دعوى تجارية، لكن لا أعرف هل الحكم "
        "قطعي نهائي، وهل يمكن المطالبة بمصاريف الدعوى وأتعاب المحاماة؟"
    )
    without_mid_punct = with_punct.replace("،", " ").replace("؛", " ")
    for scenario in (with_punct, without_mid_punct):
        res = build_legal_brief(scenario, domain="commercial-dispute")
        assert [q.get("id") for q in res["quotes"]] == [
            "commercial-courts-exec-reg/art-164"
        ], scenario
        assert len(res["clarifying_questions"]) == 1, (
            scenario,
            res["clarifying_questions"],
        )
        assert "المادة 164" in res["clarifying_questions"][0]
        assert "قيمة المطالبة" not in res["clarifying_questions"][0]

    # Two questions in one sentence without punctuation are detected; negative
    # «ما» («ما دفع», «ما أعرف») is never counted as an interrogative.
    assert _brief._is_multi_question_scenario(
        [], scenario="متى تكون القضية تجارية وهل أستطيع طلب أتعاب المحاماة؟"
    ) is True
    assert _brief._is_multi_question_scenario(
        [],
        scenario="ما دفع المبلغ وما أعرف شروط النزاع، هل يحق المطالبة؟",
    ) is False


def test_brief_structural_invariants_across_legal_suite():
    scenarios: list[tuple[str, str, str | None]] = [
        (c["query"], c["domain"], c.get("source_id"))
        for c in load_brief_cases()
        if c.get("expect_abstain") is False
    ]
    scenarios.extend([
        (SHIPMENT_SCENARIO.format(amount="5600 ريال"), "commercial-dispute", None),
        (
            SHIPMENT_SCENARIO.format(amount="5,600 ريال"),
            "commercial-dispute",
            "commercial-courts",
        ),
        (
            "في قضية تجارية صدر حكم من المحكمة التجارية حول نزاع مالي بمبلغ "
            "محدد 25000 ريال ولا أعلم إذا كان الحكم نهائيًا أم ما زال قابلًا "
            "للاستئناف، وهل تشمل المطالبة التعويض عن أتعاب المحاماة؟",
            "commercial-dispute",
            None,
        ),
        (
            "عندي نزاع تجاري وقضية بين مؤسسة وشركة على مبلغ 5600 ريال وصدر "
            "حكم ابتدائي لكن لا أعرف هل الحكم قطعي نهائي وهل يمكن المطالبة "
            "بأتعاب المحاماة والمصاريف؟",
            "commercial-dispute",
            None,
        ),
    ])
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
        "from saudi_legal_mcp.tools.reasoning import (\n"
        "    build_legal_brief, search_legal_provision,\n"
        ")\n"
        "from saudi_legal_mcp.tools.fts import _apply_contextual_query_expansions\n"
        "ship = " + repr(SHIPMENT_SCENARIO.format(amount="5600 ريال")) + "\n"
        "out = {}\n"
        "searches = [\n"
        "    ('اختصاص المحكمة التجارية في السعودية حاليًا', 'commercial-courts'),\n"
        "    ('ما عقوبة اختراق قاعدة بيانات عملاء شركة ونشر هوياتهم؟', 'pdpl'),\n"
        "]\n"
        "for q, sid in searches:\n"
        "    r = search_legal_provision(q, sid)\n"
        "    out['search:' + q] = [x.get('id') for x in (r.get('quotes') or [])]\n"
        "b = build_legal_brief(ship, domain='commercial-dispute')\n"
        "out['brief'] = {\n"
        "    'quotes': [x.get('id') for x in b['quotes']],\n"
        "    'clar': b['clarifying_questions'],\n"
        "    'sources': [(s['source_id'], s['quotes_count']) for s in b['sources_consulted']],\n"
        "}\n"
        "out['expansions'] = _apply_contextual_query_expansions(\n"
        "    ['مصاريف', 'الدعوى', 'أتعاب', 'المحاماة', 'بعد', 'الحكم', 'النهائي']\n"
        ")\n"
        "print(json.dumps(out, ensure_ascii=False, sort_keys=True))\n",
        encoding="utf-8",
    )
    outputs = []
    for seed in ("1", "2", "42"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["PYTHONPATH"] = (
            str(REPO_ROOT)
            + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        )
        env.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        outputs.append(json.loads(proc.stdout))
    assert outputs[0] == outputs[1] == outputs[2]
