"""
test_v085_regressions.py — locks the v0.8.4 line-review fixes shipped in v0.8.5:

  1. «متى» is matched via its normalized Arabic spelling «متي» in clause
     splitting (attached «ومتى» and comma-separated «، متى»).
  2. Information-request clauses without an interrogative marker («أريد معرفة
     شروط القضايا التجارية، وهل...») split before «وهل», while embedded
     indirect questions («لا أعرف هل...»، «لا أعلم إذا...») remain intact.
  3. A clause starting with interrogative «وما» («وما حكم...») counts as a
     direct question marker.
  4. Bare word-numeral currency amounts («خمسمائة ريال»، «بمائة ريال»،
     «عشرين ريالًا») are detected as explicit amounts and suppress the
     redundant claim-value / party-status clarifying questions.
  5. The resolved non-monthly notice-duration TODO is gone from the tail of
     `sources/labor-law.md`.
"""
from __future__ import annotations

from pathlib import Path

from saudi_legal_mcp.tools import _brief

REPO_ROOT = Path(__file__).resolve().parent.parent
LABOR_SOURCE_PATH = (
    REPO_ROOT / "saudi_legal_mcp" / "data" / "sources" / "labor-law.md"
)


def test_interrogative_split_matches_normalized_muta_marker():
    assert "متي" in _brief._INTERROGATIVE_CLAUSE_MARKERS
    for prompt in (
        "متى تكون القضية تجارية ومتى يحق طلب أتعاب المحاماة؟",
        "متى تكون القضية تجارية، ومتى يحق طلب أتعاب المحاماة؟",
        "متى تكون القضية تجارية، متى يحق طلب أتعاب المحاماة؟",
    ):
        clauses = _brief._extract_scenario_clauses(prompt)
        assert len(clauses) >= 2, (prompt, clauses)
        assert clauses[0].startswith("متى"), (prompt, clauses)
        assert clauses[1].startswith("متى"), (prompt, clauses)
        assert _brief._is_multi_question_scenario(clauses, scenario=prompt) is True


def test_request_style_splits_but_indirect_questions_stay_intact():
    for prompt in (
        "أريد معرفة شروط القضايا التجارية، وهل يحق طلب أتعاب المحاماة؟",
        "أريد معرفة شروط القضايا التجارية وهل يحق طلب أتعاب المحاماة؟",
        "أريد معرفة شروط القضايا التجارية، وما حكم المطالبة بالتعويض؟",
    ):
        clauses = _brief._extract_scenario_clauses(prompt)
        assert len(clauses) >= 2, (prompt, clauses)
        assert any("القضايا التجارية" in c for c in clauses), (prompt, clauses)
        assert any(
            c.startswith(("هل", "ما")) for c in clauses
        ), (prompt, clauses)
        assert _brief._is_multi_question_scenario(clauses, scenario=prompt) is True

    # Embedded indirect questions must not be split away from their clause.
    for prompt in (
        "حكمت المحكمة التجارية في دعوى تجارية، لكن لا أعرف هل الحكم "
        "قطعي نهائي، وهل يمكن المطالبة بمصاريف الدعوى وأتعاب المحاماة؟",
        "لا أعلم إذا كان الحكم نهائيًا أم ما زال قابلًا للاستئناف، "
        "وهل تشمل المطالبة التعويض عن أتعاب المحاماة؟",
    ):
        clauses = _brief._extract_scenario_clauses(prompt)
        assert len(clauses) == 1, (prompt, clauses)


def test_leading_waw_ma_clause_counts_as_direct_question():
    assert _brief._has_direct_question_marker(
        "وما حكم المطالبة بالتعويض؟"
    ) is True
    clauses = _brief._extract_scenario_clauses(
        "وما حكم المطالبة بالتعويض، وهل تشمل أتعاب المحاماة؟"
    )
    assert len(clauses) == 2, clauses
    assert clauses[0].startswith("وما"), clauses
    assert clauses[1].startswith("هل"), clauses


def test_word_numeral_currency_amount_detection_and_fact_suppression():
    for text in (
        "المبلغ خمسمائة ريال",
        "بمائة ريال",
        "بخمسمائة ريال",
        "عشرين ريالًا",
    ):
        assert _brief._scenario_has_explicit_amount(text) is True, text
    for vague in ("بآلاف الريالات", "بملايين الريالات"):
        assert _brief._scenario_has_explicit_amount(vague) is False, vague

    scenario = (
        "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
        "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية. "
        "وفازت المؤسسة على الشركة. "
        "السؤال: علماً أن المبلغ خمسمائة ريال. "
        "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
    )
    assert _brief._scenario_has_explicit_amount(scenario) is True
    art16 = {"id": "commercial-courts/art-16", "article": "16"}
    art164 = {"id": "commercial-courts-exec-reg/art-164", "article": "164"}
    questions = _brief._select_clarifying_questions(
        "commercial-dispute",
        scenario,
        [art16, art164],
        is_multi_question=True,
        quote_scores={
            "commercial-courts/art-16": 22.0,
            "commercial-courts-exec-reg/art-164": 32.0,
        },
    )
    assert len(questions) == 2, questions
    for question in questions:
        assert "قيمة المطالبة" not in question, question
        assert "صفة الأطراف" not in question, question


def test_labor_tail_no_longer_has_resolved_notice_duration_todo():
    text = LABOR_SOURCE_PATH.read_text(encoding="utf-8")
    assert "مدة إشعار الإنهاء للعمال غير ذوي الأجر الشهري" not in text
    assert "30 days by either party for non-monthly-paid workers" in text
