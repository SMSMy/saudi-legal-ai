"""Tests for corpus-first `get_legal_brief`, orthogonal trust signals, and
unified multi-source freshness/review indicators.

Verifies the three field-test findings:
  1. `get_legal_brief` (both with `source_id=None` and explicit `source_id`)
     retrieves and renders the same official operative articles found by
     `search_legal_provision` (including paired implementing regulations),
     without ever weakening primary abstention/upcoming/amended gates.
  2. Statutory text status (`official_verbatim` / operative / fetch date) and
     human licensed-lawyer review status (`verification_status`) are separated
     and explained clearly in ONE place across all 4 core tools, with zero
     leakage of raw internal identifiers such as `field_tested`.
  3. Multi-source freshness dates and review statuses are surfaced uniformly
     via `freshness_summary`, `sources_consulted`, and enriched
     `related_instruments`.
"""
from __future__ import annotations

from saudi_legal_mcp.server import (
    get_legal_brief,
    get_regulation_source,
    get_source_status,
    search_legal_provision,
)
from saudi_legal_mcp.tools.reasoning import build_legal_brief

USER_COMMERCIAL_SCENARIO = (
    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
    "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية. "
    "وفازت المؤسسة على الشركة. "
    "السؤال: علماً أن المبلغ 5600 ريال. "
    "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟"
)


# ── 1. Gap between search_legal_provision and get_legal_brief ────────────────


def test_brief_without_source_id_retrieves_and_renders_verbatim_articles():
    res = get_legal_brief(USER_COMMERCIAL_SCENARIO, domain="commercial-dispute")

    assert res["insufficient_evidence"] is False
    assert res["text_origin"] == "official_verbatim"
    assert res["status_banner"]["code"] == "official_operative"
    assert isinstance(res["brief"], str)
    assert len(res["brief"]) <= 4000
    assert res["brief"].splitlines()[0] == res["status_banner"]["markdown"]

    quote_pairs = {(q["source_id"], str(q["article"])) for q in res["quotes"]}
    assert ("commercial-courts", "16") in quote_pairs
    assert ("commercial-courts-exec-reg", "164") in quote_pairs
    # v0.8.3 — single-axis secondary article Art 6 (claim-value calculation
    # rule) is pruned so the shipment brief stays focused on the two governing
    # articles (jurisdiction criteria + compensation/attorney fees).
    assert ("commercial-courts-exec-reg", "6") not in quote_pairs
    assert len(res["quotes"]) == 2

    # Both governing articles MUST actually appear inside the rendered Markdown brief.
    brief = res["brief"]
    assert "المادة السادسة عشر" in brief
    assert "المادة الرابعة والستون بعد المائة" in brief
    assert "### حداثة المصادر والمراجعة القانونية" in brief
    assert "### المصادر والروابط" in brief


def test_brief_with_explicit_source_id_enriches_with_paired_exec_reg():
    res = get_legal_brief(
        USER_COMMERCIAL_SCENARIO,
        domain="commercial-dispute",
        source_id="commercial-courts",
    )

    assert res["insufficient_evidence"] is False
    assert res["text_origin"] == "official_verbatim"
    assert res["status_banner"]["code"] == "official_operative"
    assert len(res["brief"]) <= 4000

    quote_pairs = {(q["source_id"], str(q["article"])) for q in res["quotes"]}
    assert ("commercial-courts", "16") in quote_pairs
    assert ("commercial-courts-exec-reg", "164") in quote_pairs

    assert "المادة السادسة عشر" in res["brief"]
    assert "المادة الرابعة والستون بعد المائة" in res["brief"]

    consulted = {s["source_id"]: s for s in res["sources_consulted"]}
    assert "commercial-courts" in consulted
    assert "commercial-courts-exec-reg" in consulted
    assert consulted["commercial-courts"]["fetched_date"] == "2026-12-15"
    assert consulted["commercial-courts-exec-reg"]["fetched_date"] == "2026-12-13"


def test_brief_preserves_fail_closed_abstention_gates():
    # Explicit source_id gibberish must abstain — paired enrichment must not bypass it.
    r1 = get_legal_brief(
        "xyzxyz123 zzz غير موجود مطلقا",
        domain="commercial-dispute",
        source_id="commercial-courts",
    )
    assert r1["insufficient_evidence"] is True
    assert r1["brief"] is None
    assert r1["quotes"] == []

    # Domain-wide gibberish (source_id=None) must also abstain; skill alone is not enough.
    r2 = get_legal_brief(
        "xyzxyz123 zzz qqqqq9999",
        domain="commercial-dispute",
    )
    assert r2["insufficient_evidence"] is True
    assert r2["brief"] is None
    assert r2["quotes"] == []


def test_brief_preserves_deferred_and_amended_gates():
    # Deferred 2027 law must remain blocked from operative quotes.
    r_def = build_legal_brief(
        "حماية التصميم الصناعي وتسجيله",
        domain="intellectual-property-law",
        source_id="designs-law",
        as_of="2026-12-15",
    )
    assert r_def["not_yet_effective"] is True
    assert r_def["status_banner"]["code"] == "not_yet_effective"
    assert r_def["quotes"] == []

    # Domain-wide IP search as_of 2026-12-15 must NEVER leak deferred 2027 laws into quotes.
    r_ip = build_legal_brief(
        "حماية التصميم الصناعي وبراءة الاختراع والأصناف النباتية",
        domain="intellectual-property-law",
        as_of="2026-12-15",
    )
    deferred_ids = {"designs-law", "patents-utility-models-law", "plant-varieties-law"}
    for q in r_ip.get("quotes") or []:
        assert q.get("source_id") not in deferred_ids
        assert not q.get("not_yet_effective")

    # Amended base_not_operative article (GOSI 1421 Art 38) must never be bypassed by paired enrichment.
    r_am = get_legal_brief(
        "معاش التقاعد المادة 38",
        domain="labor-law-analysis",
        source_id="gosi-law-1421",
    )
    assert r_am["insufficient_evidence"] is True
    assert r_am["brief"] is None
    assert r_am["quotes"] == []
    assert r_am["abstention_reason"] == "amended_base_not_operative"
    assert r_am["status_banner"]["code"] == "amended_base_not_operative"
    assert "38" in [n.get("article") for n in r_am.get("amendment_notices", [])]


# ── 2. Orthogonal trust signals (statutory status vs. human legal review) ────


def test_orthogonal_trust_signals_consistent_across_all_four_tools():
    prov = search_legal_provision(
        "أتعاب المحاماة ومصاريف التقاضي", "commercial-courts-exec-reg"
    )
    brief = get_legal_brief(USER_COMMERCIAL_SCENARIO, domain="commercial-dispute")
    reg = get_regulation_source("commercial-courts-exec-reg")
    status = get_source_status("commercial-courts-exec-reg")

    # All four tools expose structured `trust_signals` separating the two axes.
    for name, resp in [
        ("search_legal_provision", prov),
        ("get_legal_brief", brief),
        ("get_regulation_source", reg),
        ("get_source_status", status),
    ]:
        ts = resp.get("trust_signals")
        assert isinstance(ts, dict), f"{name} missing trust_signals"
        assert ts["statutory_text"]["code"] == "official_operative", name
        assert ts["statutory_text"]["text_origin"] == "official_verbatim", name
        assert ts["legal_review"]["status"] == "unverified", name
        assert ts["legal_review"]["is_legally_reviewed"] is False, name
        assert ts["freshness"]["fetched_date"] == "2026-12-13", name
        assert "حالة النص النظامية" in ts["distinction_note_ar"], name
        assert "حالة المراجعة القانونية" in ts["distinction_note_ar"], name
        assert "إشارات الثقة والحداثة" in ts["summary_markdown"], name

    # Single-line banner with BOTH statutory status & legal review status.
    for resp in (prov, reg):
        banner_md = resp["status_banner"]["markdown"]
        assert "\n" not in banner_md
        assert "✅ نص رسمي نافذ" in banner_md
        assert "المراجعة القانونية:" in banner_md
        assert resp["answer_markdown"].splitlines()[0] == banner_md
        assert resp["trust_signals"]["distinction_note_ar"] in resp["answer_markdown"]

    # `get_regulation_source` merges `get_source_status` fields cleanly.
    assert reg["text_origin"] == "corpus_metadata_generated"
    assert reg["fetched_date"] == "2026-12-13"
    assert "review_due_at" in reg
    assert reg["statutory_status_label_ar"]
    assert "لا تستخدمه في إجابة جازمة" not in (reg["warning"] or "")
    assert "مسحوب حرفياً من المصدر الرسمي" in (reg["warning"] or "")
    assert "حالة النص النظامية مستقلة" in (reg["warning"] or "")
    assert status["warning"] == reg["warning"]


def test_no_raw_field_tested_jargon_in_user_facing_outputs():
    prov = search_legal_provision("اختصاص المحكمة التجارية", "commercial-courts")
    brief = get_legal_brief(
        USER_COMMERCIAL_SCENARIO,
        domain="commercial-dispute",
        source_id="commercial-courts",
    )
    reg = get_regulation_source("commercial-courts")
    status = get_source_status("commercial-courts")

    user_facing_strings = [
        prov["status_banner"]["markdown"],
        prov["review_status_label_ar"],
        prov["trust_signals"]["summary_markdown"],
        prov["trust_signals"]["legal_review"]["label_ar"],
        prov["answer_markdown"],
        brief["status_banner"]["markdown"],
        brief["review_status_label_ar"],
        brief["trust_signals"]["summary_markdown"],
        brief["brief"],
        reg["status_banner"]["markdown"],
        reg["review_status_label_ar"],
        reg["trust_signals"]["summary_markdown"],
        reg["warning"] or "",
        reg["statutory_status_label_ar"],
        reg["answer_markdown"],
        status["verification_status_explanation"],
        status["review_status_label_ar"],
        status["warning"] or "",
        status["trust_signals"]["summary_markdown"],
    ]
    for txt in user_facing_strings:
        assert "field_tested" not in txt, f"Raw jargon leaked into: {txt[:120]!r}"


# ── 3. Unified freshness & review visibility across heterogeneous sources ────


def test_multi_source_freshness_summary_reports_varying_dates_uniformly():
    brief = get_legal_brief(USER_COMMERCIAL_SCENARIO, domain="commercial-dispute")
    fs = brief["freshness_summary"]

    assert fs["source_count"] == 2
    assert fs["dates_uniform"] is False
    assert fs["oldest_fetched_date"] == "2026-12-13"
    assert fs["newest_fetched_date"] == "2026-12-15"
    assert fs["all_legally_reviewed"] is False

    by_sid = {s["source_id"]: s for s in fs["per_source"]}
    assert by_sid["commercial-courts"]["fetched_date"] == "2026-12-15"
    assert by_sid["commercial-courts"]["verification_status"] == "field_tested"
    assert by_sid["commercial-courts-exec-reg"]["fetched_date"] == "2026-12-13"
    assert by_sid["commercial-courts-exec-reg"]["verification_status"] == "unverified"

    # Banner & markdown brief both make the differing fetch dates explicit.
    assert "2026-12-13" in brief["status_banner"]["markdown"]
    assert "2026-12-15" in brief["status_banner"]["markdown"]
    assert "2026-12-13" in brief["brief"]
    assert "2026-12-15" in brief["brief"]

    # Single-source search also exposes `freshness_summary` + enriched `related_instruments`.
    prov = search_legal_provision("اختصاص المحكمة التجارية", "commercial-courts")
    p_fs = prov["freshness_summary"]
    assert p_fs["source_count"] == 1
    assert p_fs["dates_uniform"] is True
    assert p_fs["newest_fetched_date"] == "2026-12-15"

    related = {r["document_id"]: r for r in prov["related_instruments"]}
    assert "commercial-courts-exec-reg" in related
    assert related["commercial-courts-exec-reg"]["fetched_date"] == "2026-12-13"
    assert related["commercial-courts-exec-reg"]["verification_status"] == "unverified"
    assert related["commercial-courts-exec-reg"]["review_status_label_ar"]


# ── 4. Attorney fees & procrastination synonym retrieval ─────────────────────


def test_attorney_fees_and_procrastination_queries_retrieve_art_164():
    for query in (
        "هل يحق المطالبة بالتعويض أو أتعاب المحاماة؟",
        "ما هي شروط التعويض عند مماطلة الخصم؟",
    ):
        res = search_legal_provision(query, "commercial-courts-exec-reg")
        assert res["insufficient_evidence"] is False
        art_ids = [q["id"] for q in res["quotes"]]
        assert "commercial-courts-exec-reg/art-164" in art_ids, (
            f"Query {query!r} missed art-164; got {art_ids}"
        )
