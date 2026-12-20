"""
test_field_feedback_v081.py — regression locks for field-test findings after
v0.8.1:

  1. Loaded server version is visible in MCP instructions, tool docstrings,
     and structured responses (`server_version`) so clients can prove which
     build is actually loaded.
  2. Directed explicit article queries return ONLY the requested article in
     `quotes[]` (no weak neighbour articles such as Art 6/7 beside Art 164),
     while preserving the C1 `dropped_unanchored_quotes` audit trail.
  3. Ambiguous commercial-judgment finality/costs prompts retrieve Article 164
     of the Commercial Courts Implementing Regulation, request clarification,
     and never drift to unrelated enforcement/foreign-judgment/trademark noise.
  4. Multi-clause / multi-question brief selection stays focused: shipment
     brief keeps Art 16 + Art 164 (pruning secondary Art 6) with fact-aware,
     top-quote-bound clarifications (v0.8.3).
  5. Topic jurisdiction queries apply dominance pruning (Art 15 / Art 3
     removed) and clarifying questions suppress already-known facts.
"""
from __future__ import annotations

import importlib.metadata
import re

from saudi_legal_mcp import __version__
from saudi_legal_mcp import server
from saudi_legal_mcp.tools import _brief
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

SHIPMENT_SCENARIO = (
    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
    "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية. "
    "وفازت المؤسسة على الشركة. "
    "السؤال: علماً أن المبلغ 5600 ريال. "
    "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
)


def test_loaded_version_is_visible_in_instructions_docstrings_and_responses():
    try:
        installed = importlib.metadata.version("saudi-legal-ai")
    except importlib.metadata.PackageNotFoundError:
        installed = __version__
    assert __version__ == installed

    instr = server.mcp.instructions or ""
    assert f"v{__version__}" in instr

    brief_doc = server.get_legal_brief.__doc__ or ""
    assert f"v{__version__}" in brief_doc
    assert "v0.8.0" not in brief_doc
    assert "briefing-control fields" in brief_doc

    search_doc = server.search_legal_provision.__doc__ or ""
    assert f"v{__version__}" in search_doc
    assert "v0.8.0" not in search_doc

    responses = {
        "brief": server.get_legal_brief(SHIPMENT_SCENARIO, domain="commercial-dispute"),
        "provision": server.search_legal_provision(
            "المادة 16 من نظام المحاكم التجارية", "commercial-courts"
        ),
        "article": server.get_legal_article("commercial-courts", "16"),
        "status": server.get_source_status("commercial-courts"),
        "regulation": server.get_regulation_source("commercial-courts"),
        "skill": server.get_legal_skill("commercial-dispute"),
    }
    assert responses["regulation"].get("warning")
    assert responses["regulation"].get("fetched_date")
    assert "review_due_at" in responses["regulation"]
    assert responses["regulation"].get("statutory_status_label_ar")
    for name, resp in responses.items():
        assert resp.get("server_version") == __version__, name


def test_directed_explicit_article_returns_only_requested_article():
    required_164 = "commercial-courts-exec-reg/art-164"
    for query in (
        "المادة 164 من اللائحة التنفيذية لنظام المحاكم التجارية",
        "المادة 164 التعويض أتعاب المحاماة",
        "المادة 164",
    ):
        res = search_legal_provision(query, "commercial-courts-exec-reg")
        assert res["retrieval_scope"] == "verbatim_corpus", query
        assert res["insufficient_evidence"] is False, query
        ids = [q.get("id") for q in res["quotes"]]
        assert ids == [required_164], (query, ids)
        assert res["text_origin"] == "official_verbatim", query
        assert res.get("summary_supplement") is False, query

    res16 = search_legal_provision(
        "المادة 16 من نظام المحاكم التجارية", "commercial-courts"
    )
    assert [q.get("id") for q in res16["quotes"]] == ["commercial-courts/art-16"]


def test_ambiguous_finality_and_costs_brief_returns_article_164_with_clarification():
    # Exact field-test prompt (هـ): previously returned Enforcement Law /
    # foreign-judgment articles with clarification_needed=False.
    short = build_legal_brief(
        "حكم تجاري مع غموض القطعية والمصاريف",
        domain="commercial-dispute",
    )
    ids = [q.get("id") for q in short["quotes"]]
    assert ids == ["commercial-courts-exec-reg/art-164"], ids
    assert short["insufficient_evidence"] is False
    assert short["clarification_needed"] is True
    assert short["clarifying_questions"]
    q164 = short["clarifying_questions"][0]
    assert "164" in q164 and "نهائيًا" in q164
    assert not any(
        noise in (q.get("id") or "")
        for q in short["quotes"]
        for noise in ("enforcement", "trademarks", "bankruptcy")
    )

    # Longer phrasing keeps the same governing article and only asks the
    # Art 164 clarification (no extra generic Art 16/6 question).
    medium = build_legal_brief(
        "حكمت المحكمة التجارية في دعوى تجارية، لكن لا أعرف هل الحكم "
        "قطعي نهائي، وهل يمكن المطالبة بمصاريف الدعوى وأتعاب المحاماة؟",
        domain="commercial-dispute",
    )
    ids_medium = [q.get("id") for q in medium["quotes"]]
    assert ids_medium == ["commercial-courts-exec-reg/art-164"], ids_medium
    assert medium["clarification_needed"] is True
    assert len(medium["clarifying_questions"]) == 1
    assert "164" in medium["clarifying_questions"][0]

    # Longer natural phrasings with «نزاع تجاري» / «قضية» / explicit amounts
    # must keep ONLY Art 164 (no Art 16/52/88/6 leakage) and a single Art 164
    # clarification, without asking about facts already stated.
    long_variants = (
        "في قضية تجارية صدر حكم من المحكمة التجارية حول نزاع مالي بمبلغ "
        "محدد 25000 ريال ولا أعلم إذا كان الحكم نهائيًا أم ما زال قابلًا "
        "للاستئناف، وهل تشمل المطالبة التعويض عن أتعاب المحاماة؟",
        "عندي نزاع تجاري وقضية بين مؤسسة وشركة على مبلغ 5600 ريال وصدر "
        "حكم ابتدائي لكن لا أعرف هل الحكم قطعي نهائي وهل يمكن المطالبة "
        "بأتعاب المحاماة والمصاريف؟",
        "بخصوص نزاع تجاري بين مؤسسة وشركة على مبلغ 50000 ريال صدر فيه "
        "حكم ابتدائي؛ هل هو قطعي نهائي؟ وهل تُضمَّن مصاريف التقاضي وأتعاب "
        "المحاماة في الحكم؟",
    )
    for variant in long_variants:
        res = build_legal_brief(variant, domain="commercial-dispute")
        ids = [q.get("id") for q in res["quotes"]]
        assert ids == ["commercial-courts-exec-reg/art-164"], (variant, ids)
        assert not (
            {"commercial-courts/art-16", "commercial-courts/art-52",
             "commercial-courts/art-88", "commercial-courts-exec-reg/art-6"}
            & set(ids)
        ), (variant, ids)
        questions = res["clarifying_questions"]
        assert res["clarification_needed"] is True
        assert len(questions) == 1, (variant, questions)
        assert "164" in questions[0]
        asked_nums = re.findall(r"الماد(?:ة|ه)\s*\(?\s*([0-9]+)", questions[0])
        assert asked_nums == ["164"], (variant, questions[0])
        assert "قيمة المطالبة" not in questions[0]
        assert "صفة الأطراف" not in questions[0]


def test_shipment_brief_clarifying_questions_stay_minimal_and_relevant():
    for source_id in (None, "commercial-courts"):
        result = build_legal_brief(
            SHIPMENT_SCENARIO,
            domain="commercial-dispute",
            source_id=source_id,
        )
        ids = [q.get("id") for q in result["quotes"]]
        assert set(ids) == {
            "commercial-courts/art-16",
            "commercial-courts-exec-reg/art-164",
        }, (source_id, ids)
        assert len(ids) == 2

        questions = result["clarifying_questions"]
        assert result["clarification_needed"] is True
        assert len(questions) == 2, questions
        assert any(re.search(r"المادة\s+164(?!\d)", q) for q in questions)
        assert any(re.search(r"المادة\s+16(?!\d)", q) for q in questions)
        # The Art 6 value clarification must not fire on a fee/compensation
        # prompt that never mentions claim value/nisab/statement of claim.
        assert not any("المادة 6 المقتبسة" in q for q in questions)
        # Fact-presence suppression: the scenario already states commercial
        # parties («مؤسسة وشركة») and an explicit amount («5600 ريال»), so no
        # clarification may re-ask party type or claim value.
        for q in questions:
            assert "صفة الأطراف" not in q, q
            assert "قيمة المطالبة" not in q, q
            assert "5600" not in q, q
        art16_q = next(
            q for q in questions if re.search(r"المادة\s+16(?!\d)", q)
        )
        assert "طبيعة النشاط أو العقد" in art16_q


def test_dominance_pruning_removes_incidental_jurisdiction_articles():
    result = search_legal_provision("اختصاص المحكمة التجارية", "commercial-courts")
    assert result["retrieval_scope"] == "verbatim_corpus"
    ids = [q.get("id") for q in result["quotes"]]
    assert ids == ["commercial-courts/art-16"], ids
    assert "commercial-courts/art-15" not in ids
    assert "commercial-courts/art-3" not in ids
    dropped = result.get("dropped_unanchored_quotes") or []
    assert "15" in dropped and "3" in dropped, dropped
    assert result.get("summary_supplement") is False
    assert all(
        s.get("text_origin") == "official_verbatim"
        for s in result.get("matched_sections", [])
    )


def test_clarifying_questions_cues_fact_suppression_and_caps():
    art16 = {"id": "commercial-courts/art-16", "article": "16"}
    art6 = {"id": "commercial-courts-exec-reg/art-6", "article": "6"}
    art164 = {"id": "commercial-courts-exec-reg/art-164", "article": "164"}

    # Bare «نزاع» / «قيمة» / «أصلية» must not trigger Art 16 / Art 6 templates.
    bare = "عندي نزاع تجاري على قيمة أصلية غير محددة"
    qs_bare = _brief._select_clarifying_questions(
        "commercial-dispute", bare, [art16, art6],
        is_multi_question=False,
    )
    assert qs_bare == [], qs_bare

    # Explicit jurisdiction cue triggers the Art 16 template; capped at one
    # question for single-axis scenarios even with multiple eligible quotes.
    qs_single = _brief._select_clarifying_questions(
        "commercial-dispute",
        "ما اختصاص المحكمة التجارية في هذا النزاع؟",
        [art16, art6, art164],
        is_multi_question=False,
        quote_scores={
            "commercial-courts/art-16": 10.0,
            "commercial-courts-exec-reg/art-6": 9.0,
            "commercial-courts-exec-reg/art-164": 8.0,
        },
    )
    assert len(qs_single) == 1 and "المادة 16" in qs_single[0]

    # Explicit amount + commercial parties suppress the redundant Art 6
    # question and trim Art 16's known-fact sub-questions.
    qs_known = _brief._select_clarifying_questions(
        "commercial-dispute",
        "التزام مؤسسة وشركة بمبلغ 5600 ريال على عقد تجاري، واختصاص المحكمة التجارية، "
        "واحتساب قيمة المطالبة الأصلية",
        [art16, art6, art164],
        is_multi_question=True,
        quote_scores={
            "commercial-courts/art-16": 20.0,
            "commercial-courts-exec-reg/art-6": 30.0,
            "commercial-courts-exec-reg/art-164": 25.0,
        },
    )
    assert not any("المادة 6" in q for q in qs_known), qs_known
    art16_q = next(q for q in qs_known if "المادة 16" in q)
    assert "صفة الأطراف" not in art16_q
    assert "قيمة المطالبة" not in art16_q
    assert "طبيعة النشاط أو العقد" in art16_q

    # Single-axis quotes below 0.75 of the top score are not eligible to
    # inject clarifications.
    qs_low = _brief._select_clarifying_questions(
        "commercial-dispute",
        "اختصاص المحكمة التجارية مع غموض القطعية والمصاريف",
        [{"id": "commercial-courts-exec-reg/art-164", "article": "164"}, art16],
        is_multi_question=False,
        quote_scores={
            "commercial-courts-exec-reg/art-164": 40.0,
            "commercial-courts/art-16": 10.0,
        },
    )
    assert len(qs_low) == 1
    assert "المادة 164" in qs_low[0]
