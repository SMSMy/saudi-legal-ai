"""
test_server.py — MCP tool registration regression tests.

Lesson (2026-08-12): build_legal_brief and find_legal_provision were
fully implemented in tools/reasoning.py since v0.3 but NEVER registered
as MCP tools — real OpenClaw agents had only 7 tools for the entire
project lifetime.  These tests lock the registration so dead-code
regression is impossible to miss again.
"""
import asyncio

import pytest

EXPECTED_TOOL_NAMES = {
    "search_legal_provision",
    "get_legal_article",
    "get_legal_brief",
    "get_legal_skill",
    "get_regulation_source",
    "list_legal_domains",
    "search_contract_risks",
}
REMOVED_OR_OPT_IN_TOOLS = {
    "get_legal_context",
    "get_source_status",
    "report_source_issue",
}


@pytest.fixture(scope="module")
def registered_tools() -> list[str]:
    from saudi_legal_mcp.server import mcp
    tools = asyncio.run(mcp.list_tools())
    return [t.name for t in tools]


def test_seven_default_tools_registered(registered_tools):
    names = set(registered_tools)
    missing = EXPECTED_TOOL_NAMES - names
    assert not missing, (
        f"Registered tools missing: {sorted(missing)}. "
        "Dead-code regression: tools exist in tools/*.py but are not "
        "exposed via @mcp.tool() in server.py."
    )
    assert len(names) == len(EXPECTED_TOOL_NAMES), (
        f"Unexpected extra tools: {sorted(names - EXPECTED_TOOL_NAMES)}"
    )
    assert not (names & REMOVED_OR_OPT_IN_TOOLS), (
        f"Removed/opt-in tools leaked into default surface: {sorted(names & REMOVED_OR_OPT_IN_TOOLS)}"
    )


def test_search_legal_provision_confidence_gate():
    """v0.4.7: weak sections (conf < 0.7) must be excluded, not warned."""
    from saudi_legal_mcp.server import search_legal_provision

    result = search_legal_provision(
        query="المهل الزمنية اعتراض الدائنين",
        source_id="bankruptcy-law",
    )
    if result.get("insufficient_evidence"):
        return  # acceptable outcome — gate may refuse everything

    for s in result.get("matched_sections", []):
        assert s["match_confidence"] >= 0.7, (
            f"Section below threshold leaked through the gate: "
            f"conf={s['match_confidence']}, heading={s['heading']}"
        )
    assert "excluded_low_confidence_count" in result



def test_list_legal_domains_reports_provenance_distribution_not_verified_count():
    """Wave 1: verified_count was a false maturity gate.  The tool now reports
    the actual link/provenance mix."""
    from saudi_legal_mcp import __version__
    from saudi_legal_mcp.server import list_legal_domains

    compact = list_legal_domains()
    assert compact.get("detail") == "compact"
    assert compact.get("server_version") == __version__
    assert "sources" in compact and len(compact["sources"]) == compact["regulation_count"]
    assert "provenance_by_source" not in compact

    result = list_legal_domains(detail="full")
    assert result.get("detail") == "full"
    assert result.get("server_version") == __version__
    assert "verified_count" not in result
    distribution = result["provenance_distribution"]
    assert set(distribution) == {
        "unlinked",
        "linked_portal",
        "linked_document",
        "fetched_official",
        "article_level",
    }
    assert sum(distribution.values()) == result["regulation_count"]
    assert result["corpus_sources"] == [
        "aml-law",
        "arbitration-law",
        "bankruptcy-law",
        "civil-transactions-law",
        "commercial-agency-law",
        "commercial-courts",
        "commercial-courts-exec-reg",
        "companies-law",
        "competition-law",
        "copyright-law",
        "designs-law",
        "e-commerce-law",
        "e-transactions-law",
        "enforcement-exec-reg",
        "enforcement-law",
        "evidence-law",
        "gosi-exec-reg",
        "gosi-law",
        "gosi-law-1421",
        "judicial-costs-exec-reg",
        "judicial-costs-law",
        "labor-exec-reg",
        "labor-inspection-reg",
        "labor-law",
        "legal-profession-exec-reg",
        "legal-profession-law",
        "non-saudi-property-law",
        "off-plan-sales-law",
        "patents-law-1425",
        "patents-utility-models-law",
        "pdpl",
        "pdpl-exec-regulations",
        "plant-varieties-law",
        "pleadings-exec-reg",
        "pleadings-law",
        "real-estate-brokerage-law",
        "real-estate-registration-exec-reg",
        "real-estate-registration-law",
        "rett-law",
        "saned-law",
        "sports-law",
        "trademarks-law",
        "unit-ownership-exec-reg",
        "unit-ownership-law",
        "vat-law",
        "whistleblower-protection",
    ]
    coverage = result["corpus_coverage"]
    assert coverage["labor-law"]["article_count"] == 249
    assert coverage["labor-exec-reg"]["article_count"] == 45
    assert coverage["labor-inspection-reg"]["article_count"] == 24
    assert coverage["gosi-law"]["article_count"] == 63
    assert coverage["gosi-exec-reg"]["article_count"] == 107
    assert coverage["gosi-law-1421"]["article_count"] == 71
    assert coverage["saned-law"]["article_count"] == 29
    assert coverage["real-estate-registration-law"]["article_count"] == 40
    assert coverage["real-estate-registration-exec-reg"]["article_count"] == 51
    assert coverage["unit-ownership-law"]["article_count"] == 33
    assert coverage["unit-ownership-exec-reg"]["article_count"] == 41
    assert coverage["real-estate-brokerage-law"]["article_count"] == 24
    assert coverage["off-plan-sales-law"]["article_count"] == 30
    assert coverage["non-saudi-property-law"]["article_count"] == 15
    assert coverage["vat-law"]["article_count"] == 53
    assert coverage["rett-law"]["article_count"] == 20
    assert coverage["copyright-law"]["article_count"] == 61
    assert coverage["trademarks-law"]["article_count"] == 52
    assert coverage["patents-law-1425"]["article_count"] == 65
    assert coverage["patents-utility-models-law"]["article_count"] == 69
    assert coverage["designs-law"]["article_count"] == 48
    assert coverage["plant-varieties-law"]["article_count"] == 59
    assert coverage["commercial-agency-law"]["article_count"] == 6
    assert coverage["e-transactions-law"]["article_count"] == 31
    assert coverage["competition-law"]["article_count"] == 28
    assert coverage["legal-profession-law"]["article_count"] == 56
    assert coverage["legal-profession-exec-reg"]["article_count"] == 90
    assert coverage["sports-law"]["article_count"] == 97
    assert coverage["aml-law"]["article_count"] == 52
    assert coverage["civil-transactions-law"]["article_count"] == 721
    assert coverage["pdpl"]["article_count"] == 43 + 38
    assert coverage["pdpl-exec-regulations"]["article_count"] == 38
    assert coverage["commercial-courts"]["article_count"] == 96
    assert coverage["commercial-courts-exec-reg"]["article_count"] == 281
    assert coverage["companies-law"]["article_count"] == 281
    assert coverage["arbitration-law"]["article_count"] == 58
    assert coverage["e-commerce-law"]["article_count"] == 26
    assert coverage["evidence-law"]["article_count"] == 129
    assert coverage["bankruptcy-law"]["article_count"] == 231
    assert coverage["whistleblower-protection"]["article_count"] == 37
    assert coverage["enforcement-law"]["article_count"] == 65
    assert coverage["enforcement-exec-reg"]["article_count"] == 54
    assert coverage["pleadings-law"]["article_count"] == 243
    assert coverage["pleadings-exec-reg"]["article_count"] == 639
    assert coverage["judicial-costs-law"]["article_count"] == 23
    assert coverage["judicial-costs-exec-reg"]["article_count"] == 17
    # pdpl must not be displayed as one ambiguous number: per-file split.
    files = result["corpus_files"]
    assert files["pdpl"]["article_count"] == 43
    assert files["pdpl-exec-regulations"]["article_count"] == 38
    assert files["labor-law"]["article_count"] == 249
    assert files["labor-exec-reg"]["article_count"] == 45
    assert files["labor-inspection-reg"]["article_count"] == 24
    assert files["gosi-law"]["article_count"] == 63
    assert files["gosi-exec-reg"]["article_count"] == 107
    assert files["gosi-law-1421"]["article_count"] == 71
    assert files["saned-law"]["article_count"] == 29
    assert files["real-estate-registration-law"]["article_count"] == 40
    assert files["real-estate-registration-exec-reg"]["article_count"] == 51
    assert files["unit-ownership-law"]["article_count"] == 33
    assert files["unit-ownership-exec-reg"]["article_count"] == 41
    assert files["real-estate-brokerage-law"]["article_count"] == 24
    assert files["off-plan-sales-law"]["article_count"] == 30
    assert files["non-saudi-property-law"]["article_count"] == 15
    assert files["vat-law"]["article_count"] == 53
    assert files["rett-law"]["article_count"] == 20
    assert files["copyright-law"]["article_count"] == 61
    assert files["trademarks-law"]["article_count"] == 52
    assert files["patents-law-1425"]["article_count"] == 65
    assert files["patents-utility-models-law"]["article_count"] == 69
    assert files["designs-law"]["article_count"] == 48
    assert files["plant-varieties-law"]["article_count"] == 59
    assert files["commercial-agency-law"]["article_count"] == 6
    assert files["e-transactions-law"]["article_count"] == 31
    assert files["competition-law"]["article_count"] == 28
    assert files["legal-profession-law"]["article_count"] == 56
    assert files["legal-profession-exec-reg"]["article_count"] == 90
    assert files["sports-law"]["article_count"] == 97
    assert files["aml-law"]["article_count"] == 52
    assert files["civil-transactions-law"]["article_count"] == 721
    assert files["commercial-courts"]["article_count"] == 96
    assert files["commercial-courts-exec-reg"]["article_count"] == 281
    assert files["companies-law"]["article_count"] == 281
    assert files["arbitration-law"]["article_count"] == 58
    assert files["e-commerce-law"]["article_count"] == 26
    assert files["evidence-law"]["article_count"] == 129
    assert files["bankruptcy-law"]["article_count"] == 231
    assert files["whistleblower-protection"]["article_count"] == 37
    assert files["enforcement-law"]["article_count"] == 65
    assert files["enforcement-exec-reg"]["article_count"] == 54
    assert files["pleadings-law"]["article_count"] == 243
    assert files["pleadings-exec-reg"]["article_count"] == 639
    assert files["judicial-costs-law"]["article_count"] == 23
    assert files["judicial-costs-exec-reg"]["article_count"] == 17
    # Honest document-level provenance: article_level count is the sole
    # remaining BOE Viewer link in vat-law (Art 49) after labor-law moved
    # to the official consolidated HRSD PDF.
    assert result["article_level_articles"] == 1

    labor = result["provenance_by_source"]["labor-law"]
    assert labor["dominant_provenance_level"] == "fetched_official"
    assert labor["provenance_levels"]["article_level"] == coverage["labor-law"]["article_url_count"]
    assert labor["provenance_levels"]["fetched_official"] > labor["provenance_levels"]["article_level"]
    assert "provenance_level" not in labor
    assert result["article_level_articles"] == 1


def test_server_search_tool_returns_verbatim_corpus_quote():
    """The registered tool, not only the internal function, must return the
    verbatim article and its document link."""
    from saudi_legal_mcp.server import search_legal_provision

    result = search_legal_provision("مكافأة نهاية الخدمة", "labor-law")
    assert result["insufficient_evidence"] is False
    assert result["retrieval_scope"] == "verbatim_corpus"
    article_84 = [q for q in result["quotes"] if q["article"] == "84"]
    assert article_84
    assert article_84[0]["text_origin"] == "official_verbatim"
    assert article_84[0]["fetched_at"]
    assert "hrsd.gov.sa" in result["answer_markdown"]


def test_instructions_carry_drafting_rules_contract():
    """The four drafting rules must be delivered in the default
    instructions (empirically proven to reach clients via the MCP
    initialize handshake).  Guards the discovery-#5 contract."""
    from saudi_legal_mcp.server import mcp
    instr = mcp.instructions or ""
    assert "DRAFTING RULES" in instr
    assert "معلومة عامة خارج قاعدة المعرفة الموثَّقة" in instr
    assert "غير موثَّق" in instr
    assert "citation_note" in instr
    assert "insufficient_evidence" in instr
    # context-bloat guard: default guidance stays compact
    assert len(instr) < 2000, f"instructions grew too large: {len(instr)}"



def test_answer_drafting_rules_present_in_tool_docstrings():
    """v0.4.15 guard: OpenClaw surfaces tool descriptions to the model
    (empirically verified), NOT the MCP instructions field.  The four
    drafting rules must therefore live in the docstrings of every
    text-producing tool — deletion from any of them fails this test."""
    from saudi_legal_mcp import server
    required_tools = {
        "get_regulation_source",
        "search_legal_provision",
        "get_legal_article",
        "get_legal_brief",
    }
    markers = (
        "DRAFTING RULES",
        "معلومة عامة خارج قاعدة المعرفة الموثَّقة",
        "غير موثَّق",
        "citation_note",
        "insufficient_evidence",
    )
    for name in required_tools:
        fn = getattr(server, name, None)
        assert fn is not None, f"tool {name} not found in server module"
        doc = fn.__doc__ or ""
        missing = [m for m in markers if m not in doc]
        assert not missing, (
            f"{name} docstring missing drafting-rule markers: {missing}"
        )
    for name in EXPECTED_TOOL_NAMES:
        fn = getattr(server, name, None)
        assert fn is not None, f"tool {name} not found in server module"
        doc = fn.__doc__ or ""
        assert len(doc) < 1600, f"{name} docstring exceeds 1600 chars: {len(doc)}"
