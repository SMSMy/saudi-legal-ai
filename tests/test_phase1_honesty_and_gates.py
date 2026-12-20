"""
test_phase1_honesty_and_gates.py — Phase 1 (v0.7.0) acceptance & falsification tests.

Covers all five pillars of Phase 1 (Honesty & Quotability):
  A. Six upgraded official consolidated statutes (5 MOJ Legislative Gateway JSON +
     1 SDAIA official PDF) eliminating 65 stale `base_not_operative` rows
     (repo-wide `base_not_operative` drops from 186 -> 121).
  B. Full BOE amendment-history transparency for the remaining 121 `base_not_operative`
     rows (`official_amendment_history`, explicit non-consolidated label,
     `quoted_amendment_candidate` strictly inside `amendment_notices[]` — NEVER `quotes[]`).
  C. Instrument-level effective-date gate (`effective_on_iso`, `instrument_status`,
     isolated `upcoming_fts`, `require_in_force=True` fail-closed, exact boundary `as_of`
     flip on `2027-05-25` vs `2027-05-26`, while `sports-law` & `copyright-law` stay `in_force`).
  D. Bidirectional `paired_instruments` (all 10 statute <-> exec-reg pairs with
     generic metadata notes that never inject unquoted article numbers or
     fixed monetary thresholds) and
     `temporal_routing` (`gosi_dual_regime_2024`, `ip_1448h_transition_2027`), plus
     negative validation checks on `validate_catalog()`.
  E. Upfront `status_banner` covering all 7 `STATUS_BANNER_CODES` in both JSON and
     line 1 of `answer_markdown` / `brief`.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from saudi_legal_mcp import server as server_mod
from saudi_legal_mcp.tools.catalog import (
    clear_catalog_cache,
    paired_instruments,
    temporal_routing_rules,
    validate_catalog,
)
from saudi_legal_mcp.tools.corpus import (
    article_record,
    corpus_dir,
    corpus_file_stats,
    get_article,
    load_corpus_file,
    search_articles,
)
from saudi_legal_mcp.tools.provenance import STATUS_BANNER_CODES
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── A. Six Official Consolidated Statutes (MOJ + SDAIA) ──────────────────────

@pytest.mark.parametrize(
    "stem,expected_profile,expected_total,expected_operative,expected_canceled",
    [
        ("pdpl", "sdaia_pdf_statute", 43, 42, 1),
        ("labor-law", "hrsd_pdf_statute", 249, 211, 38),
        ("commercial-courts", "moj_gateway_json", 96, 76, 20),
        ("pleadings-law", "moj_gateway_json", 243, 168, 75),
        ("arbitration-law", "moj_gateway_json", 58, 58, 0),
        ("bankruptcy-law", "moj_gateway_json", 231, 231, 0),
        ("real-estate-registration-law", "moj_gateway_json", 40, 40, 0),
    ],
)
def test_six_upgraded_statutes_have_zero_base_not_operative_and_official_provenance(
    stem: str,
    expected_profile: str,
    expected_total: int,
    expected_operative: int,
    expected_canceled: int,
):
    data = load_corpus_file(stem)
    assert data is not None
    assert data["change_detection_profile"] == expected_profile
    assert data["article_count"] == expected_total

    stats = corpus_file_stats(stem)
    assert stats["article_count"] == expected_total
    assert stats["operative_count"] == expected_operative
    assert stats["canceled_count"] == expected_canceled

    bno = [a["article"] for a in data["articles"] if a.get("text_status") == "base_not_operative"]
    assert bno == [], f"{stem} unexpectedly retained base_not_operative rows: {bno}"

    for art in data["articles"]:
        assert art.get("consolidation_status") == "not_required", (stem, art["article"])
        assert art.get("consolidated_text") is None


def test_pdpl_sdaia_consolidated_articles_are_directly_quotable():
    for num, phrase in (
        ("4", "الحق في العلم"),
        ("12", "سياسة خصوصية"),
        ("15", "إفصاح"),
        ("29", "نقل البيانات"),
    ):
        res = search_legal_provision(f"المادة {num}", "pdpl")
        assert res["retrieval_scope"] == "verbatim_corpus", num
        assert res["insufficient_evidence"] is False
        pdpl_quotes = [q for q in res["quotes"] if q.get("id") == f"pdpl/art-{num}"]
        assert pdpl_quotes, f"expected pdpl/art-{num} quote, got {[q.get('id') for q in res['quotes']]}"
        assert pdpl_quotes[0]["is_operative"] is True
        assert pdpl_quotes[0]["text_status"] == "operative"
        assert phrase in pdpl_quotes[0]["text"] or num in ("12", "15", "29")


def test_repo_wide_base_not_operative_dropped_to_21_and_zero_verified():
    total_bno = 0
    for path in sorted(corpus_dir().glob("*.json")):
        data = load_corpus_file(path.stem)
        assert data is not None
        for art in data.get("articles", []):
            assert art.get("consolidation_status") != "verified", (path.stem, art.get("article"))
            if art.get("text_status") == "base_not_operative":
                total_bno += 1
    assert total_bno == 21


# ── B. Full BOE Amendment History Transparency (Remaining 21 rows) ───────────

def test_gosi_1421_art_38_surfaces_full_non_truncated_amendment_history_never_in_quotes():
    raw_art38 = get_article("gosi-law-1421", "38")
    assert raw_art38 is not None
    full_hist = (raw_art38.get("amendment_history") or "").strip()
    assert len(full_hist) > 600, "test premise: GOSI 1421 Art. 38 history exceeds 600 chars"

    res = search_legal_provision("المادة 38", "gosi-law-1421")
    assert res["retrieval_scope"] == "summary_after_stale_fallback"
    assert res["quotes"] == []

    notices = res.get("amendment_notices") or []
    n38 = next((n for n in notices if n.get("article") == "38"), None)
    assert n38 is not None, notices
    assert n38["is_consolidated"] is False
    assert n38["amendment_text_label"] == "سجل تعديل رسمي (هيئة الخبراء) — ليس نصًا موحّدًا"
    assert n38["official_amendment_history"] == full_hist
    assert len(n38["official_amendment_history"]) > 600
    assert "laws.boe.gov.sa" in (n38.get("source_document_url") or "")

    md = res.get("answer_markdown") or ""
    assert "سجل التعديل الرسمي (ليس نصًا موحّدًا)" in md
    # v0.8.6: full raw BOE history stays in `official_amendment_history`
    # (JSON only); answer_markdown renders only the latest amendment so older
    # superseded texts never confuse readers.
    assert n38["latest_history_excerpt"] in md
    assert full_hist[:120] not in md
    # Amendment section must appear BEFORE the final disclaimer.
    assert md.find("سجل التعديل الرسمي (ليس نصًا موحّدًا)") < md.rfind("**إخلاء المسؤولية:**")


@pytest.mark.parametrize(
    "source_id,art_num,expected_phrase",
    [
        ("e-transactions-law", "24", "مع عدم الإخلال بأي عقوبة"),
        ("saned-law", "7", "2%"),
    ],
)
def test_quoted_amendment_candidate_lives_only_in_amendment_notices_never_in_quotes(
    source_id: str, art_num: str, expected_phrase: str
):
    raw = get_article(source_id, art_num)
    assert raw is not None
    rec = article_record(raw)
    assert "consolidated_text" not in rec
    assert rec["is_operative"] is False

    res = search_legal_provision(f"المادة {art_num}", source_id)
    assert res["retrieval_scope"] == "summary_after_stale_fallback"
    assert res["quotes"] == []
    n = next(x for x in res["amendment_notices"] if x["article"] == art_num)
    assert n["is_consolidated"] is False
    assert n["quoted_amendment_candidate"] and expected_phrase in n["quoted_amendment_candidate"]
    assert n["quoted_amendment_note"] and "مرشّح" in n["quoted_amendment_note"]
    assert expected_phrase in (res.get("answer_markdown") or "")


@pytest.mark.parametrize(
    "source_id,art_num",
    [("gosi-law-1421", "38"), ("vat-law", "2")],
)
def test_withheld_paragraph_and_mixed_ops_have_no_candidate_but_expose_full_history(
    source_id: str, art_num: str
):
    raw = get_article(source_id, art_num)
    assert raw is not None
    res = search_legal_provision(f"المادة {art_num}", source_id)
    assert res["retrieval_scope"] == "summary_after_stale_fallback"
    assert res["quotes"] == []
    n = next(x for x in res["amendment_notices"] if x["article"] == art_num)
    assert n["quoted_amendment_candidate"] is None
    assert n["quoted_amendment_note"] is None
    assert n["official_amendment_history"] == (raw.get("amendment_history") or "").strip()


@pytest.mark.parametrize(
    "source_id,operative_num,stale_num",
    [("gosi-law-1421", "1", "38"), ("vat-law", "1", "2")],
)
def test_mixed_operative_and_stale_explicit_query_keeps_operative_quote_and_attaches_notice(
    source_id: str, operative_num: str, stale_num: str
):
    res = search_legal_provision(f"المادة {operative_num} والمادة {stale_num}", source_id)
    assert res["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == operative_num for q in res["quotes"])
    assert all(q["article"] != stale_num for q in res["quotes"])
    assert any(n["article"] == stale_num for n in (res.get("amendment_notices") or []))
    md = res.get("answer_markdown") or ""
    assert "سجل التعديل الرسمي (ليس نصًا موحّدًا)" in md
    assert md.find("سجل التعديل الرسمي (ليس نصًا موحّدًا)") < md.rfind("**إخلاء المسؤولية:**")
    assert res["status_banner"]["code"] == "official_operative"


# ── C. Instrument-Level Effective-Date Gate ──────────────────────────────────

@pytest.mark.parametrize(
    "source_id,query,expected_article",
    [
        ("designs-law", "ما مدة حماية شهادة التصميم؟", "20"),
        ("patents-utility-models-law", "براءة الاختراع شهادة نموذج المنفعة", "1"),
        ("plant-varieties-law", "شهادة الأصناف النباتية الجديدة", "1"),
    ],
)
def test_deferred_1448h_ip_laws_are_gated_before_2027_05_26_and_flip_on_effective_date(
    source_id: str, query: str, expected_article: str
):
    # 1. Excluded from default operative FTS index before 2027-05-26.
    assert search_articles(query, source_id, include_upcoming=False, as_of="2026-12-15") == []

    stats_before = corpus_file_stats(source_id, as_of="2026-12-15")
    assert stats_before["instrument_status"] == "not_yet_effective"
    assert stats_before["not_yet_effective"] is True
    assert stats_before["effective_on_iso"] == "2027-05-26"
    assert stats_before["operative_count"] == 0
    assert stats_before["upcoming_count"] == stats_before["article_count"]

    # 2. Explicit query before 2027-05-26 returns upcoming_not_yet_effective (never operative).
    res_before = search_legal_provision(query, source_id, as_of="2026-12-15")
    assert res_before["retrieval_scope"] == "upcoming_not_yet_effective"
    assert res_before["not_yet_effective"] is True
    assert res_before["instrument_status"] == "not_yet_effective"
    assert res_before["effective_on_iso"] == "2027-05-26"
    assert res_before["insufficient_evidence"] is False
    assert res_before["quotes"], source_id
    for q in res_before["quotes"]:
        assert q["is_operative"] is False
        assert q["not_yet_effective"] is True
        assert q["text_status"] == "not_yet_effective"
        assert q["quote_policy"] == "not_yet_effective_notice"
    assert res_before["agent_retrieval_mode"]["offline_self_contained"] is False
    assert res_before["status_banner"]["code"] == "not_yet_effective"
    assert (res_before["answer_markdown"] or "").splitlines()[0] == res_before["status_banner"]["markdown"]

    # 3. Strict require_in_force=True blocks closed (including via MCP server tool).
    res_blocked = search_legal_provision(query, source_id, require_in_force=True, as_of="2026-12-15")
    assert res_blocked["retrieval_scope"] == "not_yet_effective_blocked"
    assert res_blocked["insufficient_evidence"] is True
    assert res_blocked["not_yet_effective"] is True
    assert res_blocked["quotes"] == []
    assert res_blocked["status_banner"]["code"] == "not_yet_effective"

    # 4. Exact day-before boundary (2027-05-25) is STILL not_yet_effective;
    #    exact effective date (2027-05-26) flips cleanly to operative verbatim_corpus.
    res_day_before = search_legal_provision(query, source_id, as_of="2027-05-25")
    assert res_day_before["not_yet_effective"] is True
    assert res_day_before["retrieval_scope"] == "upcoming_not_yet_effective"

    res_effective_day = search_legal_provision(query, source_id, as_of="2027-05-26")
    assert res_effective_day["not_yet_effective"] is False
    assert res_effective_day["instrument_status"] == "in_force"
    assert res_effective_day["retrieval_scope"] == "verbatim_corpus"
    assert res_effective_day["agent_retrieval_mode"]["offline_self_contained"] is True
    assert all(q["is_operative"] is True for q in res_effective_day["quotes"])
    assert res_effective_day["status_banner"]["code"] == "official_operative"


def test_mcp_server_tool_exposes_require_in_force_gate():
    blocked = server_mod.search_legal_provision(
        "ما مدة حماية شهادة التصميم؟",
        "designs-law",
        require_in_force=True,
    )
    assert blocked["retrieval_scope"] == "not_yet_effective_blocked"
    assert blocked["insufficient_evidence"] is True
    assert blocked["quotes"] == []


@pytest.mark.parametrize(
    "source_id,eff_iso,query",
    [
        ("sports-law", "2026-06-10", "الأندية الرياضية الخاصة"),
        ("copyright-law", "2026-08-12", "حماية حقوق المؤلف المصنفات الأدبية"),
    ],
)
def test_already_effective_2026_laws_remain_in_force_today(
    source_id: str, eff_iso: str, query: str
):
    stats = corpus_file_stats(source_id, as_of="2026-12-15")
    assert stats["effective_on_iso"] == eff_iso
    assert stats["instrument_status"] == "in_force"
    assert stats["not_yet_effective"] is False
    assert stats["operative_count"] == stats["article_count"]

    res = search_legal_provision(query, source_id, require_in_force=True, as_of="2026-12-15")
    assert res["retrieval_scope"] == "verbatim_corpus"
    assert res["not_yet_effective"] is False
    assert res["insufficient_evidence"] is False
    assert res["quotes"]
    assert res["status_banner"]["code"] == "official_operative"

    # Historical as_of before effective date honestly flips to not_yet_effective.
    hist = search_legal_provision(query, source_id, as_of="2026-01-01")
    assert hist["not_yet_effective"] is True
    assert hist["retrieval_scope"] == "upcoming_not_yet_effective"


# ── D. Paired Statutes & Temporal Routing Rules ──────────────────────────────

def test_commercial_courts_surfaces_paired_exec_reg_with_generic_scope_note():
    res = search_legal_provision("المادة 16", "commercial-courts")
    assert res["retrieval_scope"] == "verbatim_corpus"
    related = res.get("related_instruments") or []
    pair = next((p for p in related if p.get("document_id") == "commercial-courts-exec-reg"), None)
    assert pair is not None, related
    assert pair["relation"] == "implementing_regulation"
    note = pair["note_ar"]
    assert "النصاب" in note and "مصاريف التقاضي" in note
    assert "المادة" not in note
    assert "500,000" not in note and "100,000" not in note

    md = res.get("answer_markdown") or ""
    assert "صكوك مقترنة" in md
    assert note in md
    assert "500,000" not in md
    assert "المادة 31" not in md

    # Bidirectional check: exec-reg points back to statute.
    rev = paired_instruments("commercial-courts-exec-reg")
    assert any(p["document_id"] == "commercial-courts" and p["relation"] == "parent_statute" for p in rev)


def test_all_ten_statute_exec_reg_pairs_are_bidirectional():
    expected_pairs = [
        ("commercial-courts", "commercial-courts-exec-reg"),
        ("labor-law", "labor-exec-reg"),
        ("pleadings-law", "pleadings-exec-reg"),
        ("enforcement-law", "enforcement-exec-reg"),
        ("judicial-costs-law", "judicial-costs-exec-reg"),
        ("gosi-law", "gosi-exec-reg"),
        ("real-estate-registration-law", "real-estate-registration-exec-reg"),
        ("unit-ownership-law", "unit-ownership-exec-reg"),
        ("legal-profession-law", "legal-profession-exec-reg"),
        ("pdpl", "pdpl-exec-regulations"),
    ]
    for statute_id, reg_id in expected_pairs:
        fwd = paired_instruments(statute_id)
        rev = paired_instruments(reg_id)
        assert any(p["document_id"] == reg_id for p in fwd), f"{statute_id} missing pair -> {reg_id}"
        assert any(p["document_id"] == statute_id for p in rev), f"{reg_id} missing pair -> {statute_id}"


def test_temporal_routing_surfaces_for_gosi_and_ip_transitions():
    for gosi_src in ("gosi-law", "gosi-exec-reg", "gosi-law-1421"):
        rules = temporal_routing_rules(gosi_src)
        assert any(r["rule_id"] == "gosi_dual_regime_2024" and r["cutoff_iso"] == "2024-07-03" for r in rules), gosi_src

    res_gosi = search_legal_provision("الاشتراكات التقاعدية", "gosi-law")
    assert any(r["rule_id"] == "gosi_dual_regime_2024" for r in res_gosi["temporal_routing"])
    assert "2024-07-03" in (res_gosi.get("answer_markdown") or "")

    for ip_src in ("patents-law-1425", "designs-law", "patents-utility-models-law", "plant-varieties-law"):
        rules = temporal_routing_rules(ip_src)
        assert any(r["rule_id"] == "ip_1448h_transition_2027" and r["cutoff_iso"] == "2027-05-26" for r in rules), ip_src

    res_pat = search_legal_provision("مدة حماية براءة الاختراع", "patents-law-1425")
    assert any(r["rule_id"] == "ip_1448h_transition_2027" for r in res_pat["temporal_routing"])
    assert "2027-05-26" in (res_pat.get("answer_markdown") or "")


def test_validate_catalog_passes_live_and_rejects_malformed_phase1_fields(tmp_path, monkeypatch):
    # Live catalog must validate cleanly with zero errors.
    assert validate_catalog() == []

    # Copy real catalog into a sandbox and mutate Phase 1 fields to verify fail-closed checks.
    real_data = REPO_ROOT / "saudi_legal_mcp" / "data"
    sandbox = tmp_path / "data"
    (sandbox / "catalog").mkdir(parents=True)
    # Symlink or point catalog.json only; validate_catalog checks catalog.json paths relative to REPO_PATH.
    raw_catalog = json.loads((real_data / "catalog" / "catalog.json").read_text(encoding="utf-8"))

    def run_mutated(mutator) -> list[str]:
        mut = copy.deepcopy(raw_catalog)
        mutator(mut)
        (sandbox / "catalog" / "catalog.json").write_text(
            json.dumps(mut, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        monkeypatch.setenv("REPO_PATH", str(sandbox))
        clear_catalog_cache()
        try:
            return validate_catalog()
        finally:
            clear_catalog_cache()

    # 1. Invalid effective_on_iso
    errs = run_mutated(lambda m: m["entries"][0].update({"effective_on_iso": "2027-13-45"}))
    assert any("effective_on_iso" in e for e in errs), errs

    # 2. Invalid instrument_status
    errs = run_mutated(lambda m: m["entries"][0].update({"instrument_status": "bogus_status"}))
    assert any("instrument_status" in e for e in errs), errs

    # 3. Dangling paired_instruments target
    errs = run_mutated(
        lambda m: m["entries"][0].update({
            "paired_instruments": [{"document_id": "nonexistent-law", "relation": "implementing_regulation", "note_ar": "test"}]
        })
    )
    assert any("unknown document_id" in e for e in errs), errs

    # 4. Self-pairing forbidden
    errs = run_mutated(
        lambda m: m["entries"][0].update({
            "paired_instruments": [{"document_id": m["entries"][0]["document_id"], "relation": "related", "note_ar": "self"}]
        })
    )
    assert any("must not reference itself" in e for e in errs), errs

    # 5. Bad temporal_routing cutoff_iso & unknown applies_to document
    errs = run_mutated(
        lambda m: m["temporal_routing"].append({
            "rule_id": "bad_rule",
            "title_ar": "قاعدة خاطئة",
            "cutoff_iso": "not-a-date",
            "applies_to": ["ghost-law"],
            "pre_cutoff_documents": ["ghost-law"],
            "post_cutoff_documents": ["ghost-law"],
            "rule_ar": "نص",
        })
    )
    assert any("cutoff_iso" in e for e in errs), errs
    assert any("ghost-law" in e for e in errs), errs


# ── E. Upfront Status Banner Across All 7 Codes + Brief ──────────────────────

def test_status_banner_covers_all_seven_codes_and_sits_on_line_1():
    cases = [
        ("official_operative", lambda: search_legal_provision("مكافأة نهاية الخدمة", "labor-law")),
        ("not_yet_effective", lambda: search_legal_provision("ما مدة حماية شهادة التصميم؟", "designs-law", as_of="2026-12-15")),
        ("amended_base_not_operative", lambda: search_legal_provision("المادة 2", "vat-law")),
        ("canceled_article", lambda: search_legal_provision("المادة 38", "commercial-courts")),
        ("private_rulebook", lambda: search_legal_provision("الاحتراف أوضاع اللاعبين", "sports-law-saff")),
        ("summary_only", lambda: search_legal_provision("المرحلة الأولى الإصدار والحفظ الفوترة الإلكترونية", "zatca-e-invoicing")),
        ("insufficient_evidence", lambda: search_legal_provision("xyzxyzqqq zzzkkk", "zatca-e-invoicing")),
    ]
    seen_codes: set[str] = set()
    for expected_code, fn in cases:
        res = fn()
        banner = res.get("status_banner")
        assert isinstance(banner, dict), (expected_code, res)
        assert banner["code"] == expected_code, (expected_code, banner)
        assert banner["label_ar"]
        assert banner["markdown"].startswith("**الحالة:**")
        seen_codes.add(banner["code"])
        md = res.get("answer_markdown")
        if md:
            first_line = md.splitlines()[0]
            assert first_line == banner["markdown"], (expected_code, first_line, banner["markdown"])

    assert seen_codes == STATUS_BANNER_CODES


def test_build_legal_brief_carries_status_banner_paired_instruments_and_upcoming_gate():
    # Operative brief on commercial-courts: line 1 banner + paired exec-reg guidance.
    brief_cc = build_legal_brief(
        scenario="ما مدة عدم سماع الدعوى التجارية من تاريخ نشوء الحق؟",
        domain="commercial-dispute",
        source_id="commercial-courts",
    )
    assert brief_cc["insufficient_evidence"] is False
    assert brief_cc["status_banner"]["code"] == "official_operative"
    assert (brief_cc["brief"] or "").splitlines()[0] == brief_cc["status_banner"]["markdown"]
    assert any(p["document_id"] == "commercial-courts-exec-reg" for p in brief_cc["related_instruments"])

    # Upcoming brief on designs-law before 2027-05-26: explicitly flagged not_yet_effective.
    brief_up = build_legal_brief(
        scenario="ما مدة حماية شهادة التصميم الصناعي؟",
        domain="intellectual-property-law",
        source_id="designs-law",
        as_of="2026-12-15",
    )
    assert brief_up["not_yet_effective"] is True
    assert brief_up["instrument_status"] == "not_yet_effective"
    assert brief_up["status_banner"]["code"] == "not_yet_effective"
    assert (brief_up["brief"] or "").splitlines()[0] == brief_up["status_banner"]["markdown"]
    assert "2027-05-26" in (brief_up["brief"] or "")
