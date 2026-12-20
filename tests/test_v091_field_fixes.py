"""
test_v091_field_fixes.py — regression locks for v0.9.1 Slice 1 field-test fixes.

Covers general retrieval and brief fixes (with zero hardcoded article numbers):
  - Case 10a: contextual period alias («فترة» -> «مدة» under statutory period cues)
    and IDF-balanced cross-source scoring keep `labor-law/art-53` ahead of `art-54`
    for duration/cap queries while keeping `art-54` for repeat-probation queries and
    preserving `para-009` (`labor-law/art-117`) without global expansion noise.
  - Case 6: short complete-coverage and phrase+direct-IDF dominance pruning remove
    incidental prefix/title matches (`art-79`, `art-15`) beside `commercial-courts/art-17`
    while preserving multi-article retrieval (`evidence-law`, `civil-transactions-law`,
    `labor-law` EOSB, and international jurisdiction `art-15`).
  - Case 7: `SECONDARY_STEM_PROTECT_RATIO` prevents weak implementing-regulation hits
    (`pdpl-exec-regulations/art-7`, `art-26`, `art-22`) from attaching to a dominant
    statutory penalty article (`pdpl/art-35`) while keeping regulation-targeted queries.
  - Anti-hardcoding lock: core retrieval/brief files contain zero article-number checks
    for these specific field-test articles.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_case_10a_probation_duration_prefers_art53_and_keeps_art54_repeat():
    max_brief = build_legal_brief(
        "ما الحد الأقصى لفترة التجربة في نظام العمل؟",
        domain="labor-law-analysis",
    )
    assert max_brief["insufficient_evidence"] is False
    assert max_brief["quotes"]
    assert max_brief["quotes"][0]["id"] == "labor-law/art-53"
    assert "مائة وثمانين" in (max_brief["quotes"][0].get("text") or "")

    for query in (
        "فترة التجربة",
        "فترة التجربة في نظام العمل",
        "مدة فترة التجربة في نظام العمل",
        "كم مدة فترة التجربة للموظف الجديد؟",
    ):
        brief = build_legal_brief(query, domain="labor-law-analysis")
        assert brief["insufficient_evidence"] is False, query
        assert brief["quotes"], query
        assert brief["quotes"][0]["id"] == "labor-law/art-53", (
            query,
            [q.get("id") for q in brief["quotes"]],
        )
        assert "مائة وثمانين" in (brief["quotes"][0].get("text") or ""), query

        slp = search_legal_provision(query, "labor-law")
        assert slp["quotes"], query
        assert slp["quotes"][0]["id"] == "labor-law/art-53", (
            query,
            [q.get("id") for q in slp["quotes"]],
        )

    repeat_slp = search_legal_provision(
        "هل يجوز وضع العامل تحت فترة تجربة مرة أخرى؟",
        "labor-law",
    )
    assert repeat_slp["quotes"]
    assert repeat_slp["quotes"][0]["id"] == "labor-law/art-54"

    repeat_brief = build_legal_brief(
        "هل يجوز وضع العامل تحت فترة تجربة مرة أخرى؟",
        domain="labor-law-analysis",
    )
    assert repeat_brief["quotes"]
    assert repeat_brief["quotes"][0]["id"] == "labor-law/art-54"


def test_case_10a_contextual_alias_does_not_regress_sick_leave_para009():
    res = search_legal_provision(
        "لو مرض الموظف شهرين كم راتب يصرف له خلال فترة الغياب؟",
        "labor-law",
    )
    assert res["quotes"]
    assert res["quotes"][0]["id"] == "labor-law/art-117"


def test_case_6_spatial_jurisdiction_prunes_noise_and_keeps_multi_article_queries():
    spatial_court = search_legal_provision(
        "الاختصاص المكاني للمحكمة التجارية",
        "commercial-courts",
    )
    assert [q["id"] for q in spatial_court["quotes"]] == ["commercial-courts/art-17"]
    dropped_court = spatial_court.get("dropped_unanchored_quotes") or []
    assert "79" in dropped_court
    assert "15" in dropped_court

    spatial_law = search_legal_provision(
        "الاختصاص المكاني في نظام المحاكم التجارية",
        "commercial-courts",
    )
    assert [q["id"] for q in spatial_law["quotes"]] == ["commercial-courts/art-17"]
    dropped_law = spatial_law.get("dropped_unanchored_quotes") or []
    assert "79" in dropped_law

    # Multi-article and international jurisdiction queries remain intact.
    digital = search_legal_provision("الإثبات بالدليل الرقمي", "evidence-law")
    assert len(digital["quotes"]) >= 2

    civil_10y = search_legal_provision(
        "متى لا تسمع الدعوى على المنكر بانقضاء عشر سنوات في نظام المعاملات المدنية؟",
        "civil-transactions-law",
    )
    civil_ids = [q["id"] for q in civil_10y["quotes"]]
    assert "civil-transactions-law/art-295" in civil_ids
    assert "civil-transactions-law/art-296" in civil_ids

    eosb = search_legal_provision("مكافأة نهاية الخدمة", "labor-law")
    eosb_ids = [q["id"] for q in eosb["quotes"]]
    assert "labor-law/art-84" in eosb_ids
    assert "labor-law/art-85" in eosb_ids

    intl = search_legal_provision(
        "الاختصاص الدولي للمحاكم التجارية",
        "commercial-courts",
    )
    assert intl["quotes"]
    assert intl["quotes"][0]["id"] == "commercial-courts/art-15"


def test_case_7_pdpl_secondary_stem_cap_prunes_weak_reg_but_keeps_reg_queries():
    penalty = search_legal_provision("عقوبة نشر بيانات حساسة", "pdpl")
    assert [q["id"] for q in penalty["quotes"]] == ["pdpl/art-35"]

    exact_penalty = search_legal_provision(
        "ما هي عقوبة الإفصاح عن بيانات حساسة أو نشرها بقصد الإضرار بصاحب البيانات؟",
        "pdpl",
    )
    assert [q["id"] for q in exact_penalty["quotes"]] == ["pdpl/art-35"]

    # Implementing-regulation-targeted queries continue returning pdpl-exec-regulations/*.
    breach_72h = search_legal_provision(
        "ما مدة الإشعار بتسرب البيانات الشخصية 72 ساعة؟",
        "pdpl",
    )
    assert any(q["id"].startswith("pdpl-exec-regulations/") for q in breach_72h["quotes"])

    records = search_legal_provision("سجل أنشطة معالجة البيانات الشخصية", "pdpl")
    assert any(q["id"].startswith("pdpl-exec-regulations/") for q in records["quotes"])

    breach_duty = search_legal_provision(
        "التزام جهة التحكم بإشعار الجهة المختصة وصاحب البيانات عند حدوث تسرب بيانات شخصية",
        "pdpl",
    )
    assert any(q["id"].startswith("pdpl-exec-regulations/") for q in breach_duty["quotes"])


def test_no_hardcoded_field_test_article_numbers_in_retrieval_core():
    forbidden_nums = {"53", "54", "17", "79", "15", "35", "26"}
    art_id_re = re.compile(r"\bart-(?:53|54|17|79|15|35|26)\b")
    for rel in (
        "saudi_legal_mcp/tools/fts.py",
        "saudi_legal_mcp/tools/arabic.py",
        "saudi_legal_mcp/tools/_brief.py",
        "saudi_legal_mcp/tools/_query_parser.py",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not art_id_re.search(node.value), (rel, node.value)
                assert node.value not in forbidden_nums, (rel, node.value)
