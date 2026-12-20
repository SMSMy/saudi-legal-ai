"""
test_v084_regressions.py — v0.8.4 field-test regression locks:

  1. Punctuation-free / compressed multi-question shipment prompts split into
     independent question clauses at interrogative conjunctions/markers
     («وهل»، «وما» الاستفهامية، «، هل»، «، وما») so Art 16 + Art 164 both
     survive selection instead of one paired source being dropped.
  2. Paired-instrument `note_ar` metadata is generic scope guidance only:
     no unquoted article numbers or fixed monetary thresholds leak into
     `related_instruments` or response/brief markdown.
  3. Labor-law summary sections 3, 4, and 6 align Arabic and English post-M/44
     content (180-day probation cap, 30/60-day notice, compensatory leave) with
     no stale 90-day/60-day English contradictions and no TODO remnants.
  4. The four remaining MCP tools (beyond the original five) attach
     `server_version` to structured responses.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from saudi_legal_mcp import __version__
from saudi_legal_mcp.tools import _brief
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = REPO_ROOT / "saudi_legal_mcp" / "data" / "catalog" / "catalog.json"
LABOR_SOURCE_PATH = (
    REPO_ROOT / "saudi_legal_mcp" / "data" / "sources" / "labor-law.md"
)

COMPRESSED_SHIPMENT_PROMPTS = (
    (
        "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه القضية بين "
        "مؤسسة وشركة على شحنة أغراض كهربائية منزلية وفازت المؤسسة على الشركة "
        "والمبلغ 5600 ريال وهل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
    ),
    (
        "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه القضية بين "
        "مؤسسة وشركة على شحنة أغراض كهربائية منزلية وفازت المؤسسة على الشركة "
        "والمبلغ 5600 ريال، هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
    ),
    (
        "وش الشروط التي تجعل القضية تجارية بدلًا من شخصية أو عامة بين مؤسسة "
        "وشركة على شحنة أغراض كهربائية منزلية بمبلغ 5600 ريال، وما حكم "
        "المطالبة بالتعويض أو أتعاب المحاماة؟"
    ),
)


def test_interrogative_boundaries_split_compressed_shipment_prompts():
    for prompt in COMPRESSED_SHIPMENT_PROMPTS:
        clauses = _brief._extract_scenario_clauses(prompt)
        assert len(clauses) >= 2, (prompt, clauses)
        assert any("الشروط" in clause for clause in clauses), clauses
        assert any(
            clause.startswith(("هل", "ما", "متى", "كيف", "كم"))
            for clause in clauses
        ), clauses
        assert _brief._is_multi_question_scenario(clauses, scenario=prompt) is True

    # Negative/relative «وما» must not be treated as an interrogative split.
    negative = (
        "ما دفع المبلغ وما أعرف شروط النزاع "
        "وهل يحق للمطالبة بالتعويض أو أتعاب المحاماة؟"
    )
    clauses = _brief._extract_scenario_clauses(negative)
    assert len(clauses) == 1, clauses
    assert "وما أعرف" in clauses[0], clauses


def test_compressed_shipment_brief_keeps_art16_and_art164():
    res = build_legal_brief(
        COMPRESSED_SHIPMENT_PROMPTS[0],
        domain="commercial-dispute",
    )
    ids = [q.get("id") for q in res.get("quotes") or []]
    assert set(ids) == {
        "commercial-courts/art-16",
        "commercial-courts-exec-reg/art-164",
    }, ids
    assert res["insufficient_evidence"] is False
    assert len(res["clarifying_questions"]) == 2, res["clarifying_questions"]
    for question in res["clarifying_questions"]:
        assert "قيمة المطالبة" not in question
        assert "صفة الأطراف" not in question

    brief_text = res.get("brief") or ""
    assert "المادة 31" not in brief_text
    assert "500,000" not in brief_text
    assert "16(2)" not in brief_text


def test_paired_instrument_notes_carry_no_unquoted_article_or_amount_leaks():
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    article_ref_re = re.compile(r"الماد(?:ة|ه)\s*\d|16\s*\(2\)")
    amount_re = re.compile(r"(?:100,000|500,000)")
    checked = 0
    for entry in catalog.get("entries", []):
        for pair in entry.get("paired_instruments") or []:
            note = str(pair.get("note_ar") or "")
            checked += 1
            assert not article_ref_re.search(note), (entry.get("document_id"), note)
            assert not amount_re.search(note), (entry.get("document_id"), note)
    assert checked > 0

    res = search_legal_provision("المادة 16", "commercial-courts")
    md = res.get("answer_markdown") or ""
    assert "صكوك مقترنة" in md
    assert "المادة 31" not in md
    assert "500,000" not in md

    # Scenario 5 (finality + fees only) must not mention unquoted Art 16/31.
    brief_res = build_legal_brief(
        "عندي نزاع تجاري بين مؤسسة وشركة على 50 ألف ريال وصدر حكم ابتدائي؛ "
        "هل هو قطعي وهل تُضمَّن أتعاب المحاماة؟",
        domain="commercial-dispute",
    )
    brief_ids = [q.get("id") for q in brief_res.get("quotes") or []]
    assert brief_ids == ["commercial-courts-exec-reg/art-164"], brief_ids
    brief_text = brief_res.get("brief") or ""
    assert "المادة 31" not in brief_text
    assert "500,000" not in brief_text
    assert "16(2)" not in brief_text


def _labor_section(text: str, number: int) -> str:
    match = re.search(
        rf"^### {number}\..*?(?=^### \d+\.|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, f"missing section {number}"
    return match.group(0)


def test_labor_summary_sections_3_4_6_are_consistent_and_todo_free():
    text = LABOR_SOURCE_PATH.read_text(encoding="utf-8")
    assert "90 days" not in text
    assert "180 with written agreement" not in text
    assert "at least 60 days for monthly-paid workers" not in text

    sec3 = _labor_section(text, 3)
    sec4 = _labor_section(text, 4)
    sec6 = _labor_section(text, 6)
    for section in (sec3, sec4, sec6):
        assert "TODO" not in section

    assert "180 days" in sec3 and "المادة 53 بتعديل م/44" in sec3
    assert "paid compensatory leave" in sec4 and "المادة 107" in sec4
    assert "30 days by the worker and 60 days by the employer" in sec6
    assert "المادة 75 بتعديل م/44" in sec6

    # Consolidated HRSD M/44 labor-law now quotes operative 180-day / 30-60 day text directly.
    probation = search_legal_provision(
        "ما الحد الأقصى لفترة التجربة في نظام العمل؟", "labor-law"
    )
    assert probation["retrieval_scope"] == "verbatim_corpus"
    art53_quotes = [q for q in probation["quotes"] if q.get("article") == "53"]
    assert art53_quotes and "مائة وثمانين" in (art53_quotes[0].get("text") or "")
    assert "تسعين" not in (art53_quotes[0].get("text") or "")

    notice = search_legal_provision(
        "ما مدة إشعار إنهاء العقد غير محدد المدة إذا كان الأجر شهريًا؟",
        "labor-law",
    )
    assert notice["retrieval_scope"] == "verbatim_corpus"
    assert any(
        q.get("article") == "75"
        and "ثلاثين" in (q.get("text") or "")
        and "ستين" in (q.get("text") or "")
        for q in notice["quotes"]
    )


def test_remaining_tools_attach_server_version(monkeypatch):
    from saudi_legal_mcp import server

    monkeypatch.setattr(server, "ENABLE_LOCAL_REPORTS", False)
    responses = {
        "article": server.get_legal_article("labor-law", "84"),
        "context": server.get_legal_context("Employment Contract"),
        "context_error": server.get_legal_context("Unknown Contract"),
        "risks": server.search_contract_risks(contract_type="NDA"),
        "report": server.report_source_issue("labor-law", "outdated", "audit test"),
    }
    for name, resp in responses.items():
        assert resp.get("server_version") == __version__, name
