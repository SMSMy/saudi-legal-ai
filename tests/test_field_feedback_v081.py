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
     brief keeps Art 6/16/164 without sparse clarifications for Art 6.
"""
from __future__ import annotations

import importlib.metadata

from saudi_legal_mcp import __version__
from saudi_legal_mcp import server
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
        "status": server.get_source_status("commercial-courts"),
        "regulation": server.get_regulation_source("commercial-courts"),
        "skill": server.get_legal_skill("commercial-dispute"),
    }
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
    # Art 164 clarification (no extra generic Art 16 question).
    medium = build_legal_brief(
        "حكمت المحكمة التجارية في دعوى تجارية، لكن لا أعرف هل الحكم "
        "قطعي نهائي، وهل يمكن المطالبة بمصاريف الدعوى وأتعاب المحاماة؟",
        domain="commercial-dispute",
    )
    ids_medium = [q.get("id") for q in medium["quotes"]]
    assert "commercial-courts-exec-reg/art-164" in ids_medium
    assert medium["clarification_needed"] is True
    assert len(medium["clarifying_questions"]) == 1
    assert "164" in medium["clarifying_questions"][0]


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
            "commercial-courts-exec-reg/art-6",
        }, (source_id, ids)
        assert len(ids) <= 3

        questions = result["clarifying_questions"]
        assert result["clarification_needed"] is True
        assert len(questions) == 2, questions
        assert any("164" in q for q in questions)
        assert any("16" in q for q in questions)
        # The Art 6 value clarification must not fire on a fee/compensation
        # prompt that never mentions claim value/nisab/statement of claim.
        assert not any("المادة 6 المقتبسة" in q for q in questions)
