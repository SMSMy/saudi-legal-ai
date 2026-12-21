"""
_global_search.py — Cross-law operative retrieval helper for `reasoning.py`.

Delegates to `corpus.search_global_articles` (`GlobalFTSIndex`) when
`search_legal_provision(..., source_id=None)` is invoked, stamps every
returned quote with its canonical `source_id`, and aggregates paired
instruments, temporal routing, freshness, trust signals, and Markdown output.
"""
from __future__ import annotations

from typing import Callable, Optional

from saudi_legal_mcp.tools._notices import (
    _enrich_related_instruments,
    _insert_before_disclaimer,
    _render_context_guidance_markdown,
)
from saudi_legal_mcp.tools._summary_search import _MAX_SECTIONS_RETURNED
from saudi_legal_mcp.tools.catalog import (
    coverage_gaps_for_source,
    get_catalog_entry,
    paired_instruments,
    temporal_routing_rules,
)
from saudi_legal_mcp.tools.corpus import (
    _is_operative,
    _resolve_as_of_iso,
    article_record,
    search_global_articles,
)
from saudi_legal_mcp.tools.manifests import get_verification_status
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    PROVENANCE_ARTICLE_LEVEL,
    PROVENANCE_FETCHED_OFFICIAL,
    RESEARCH_NOTICE,
    TEXT_ORIGIN_OFFICIAL,
    build_answer_markdown,
    build_freshness_summary,
    build_status_banner,
    build_trust_signals,
    provenance_envelope,
    review_status_label_ar,
    sanitize_user_facing_text,
)
from saudi_legal_mcp.tools.schemas import human_status
from saudi_legal_mcp.tools.skills import VALID_DOMAINS
from saudi_legal_mcp.tools.xrefs import related_articles_for


def search_global_provision(
    query: str,
    *,
    domain: Optional[str] = None,
    max_sections: int = _MAX_SECTIONS_RETURNED,
    as_of: Optional[str] = None,
    quote_matched_sections_fn: Callable[[list[dict], list[dict]], list[dict]],
) -> dict:
    """Cross-law operative search via `GlobalFTSIndex` (`source_id=None`)."""
    if domain is not None and domain not in VALID_DOMAINS:
        return {
            "error": f"Unknown domain '{domain}'.",
            "valid_options": sorted(VALID_DOMAINS),
            "disclaimer": DISCLAIMER,
        }

    as_of_iso = _resolve_as_of_iso(as_of)

    articles = [
        a for a in search_global_articles(
            query, domain=domain, limit=max_sections, as_of=as_of
        )
        if a.get("status") != "canceled" and _is_operative(a, as_of=as_of)
    ]

    quotes: list[dict] = []
    sources_consulted: list[str] = []
    seen_sids: set[str] = set()
    for art in articles:
        sid = str(
            art.get("_source_id")
            or (art.get("_corpus") or {}).get("law")
            or ""
        ).strip()
        rec = article_record(art, as_of=as_of)
        rec["source_id"] = sid
        quotes.append(rec)
        if sid and sid not in seen_sids:
            seen_sids.add(sid)
            sources_consulted.append(sid)

    related: list[dict] = []
    seen_rel_ids: set[str] = set()
    temporal: list[dict] = []
    seen_rule_ids: set[str] = set()
    coverage_gaps: list[dict] = []
    seen_gap_ids: set[str] = set()
    freshness_rows: list[dict] = []
    all_citations: list[dict] = []
    for sid in sources_consulted:
        for item in _enrich_related_instruments(paired_instruments(sid)):
            rid = str(item.get("runtime_source_id") or item.get("document_id") or "")
            if rid and rid not in seen_rel_ids:
                seen_rel_ids.add(rid)
                related.append(item)
        for rule in temporal_routing_rules(sid):
            rule_id = str(rule.get("rule_id") or "")
            if rule_id and rule_id not in seen_rule_ids:
                seen_rule_ids.add(rule_id)
                temporal.append(rule)
        for gap in coverage_gaps_for_source(sid):
            gid = str(gap.get("gap_id") or "")
            if gid and gid not in seen_gap_ids:
                seen_gap_ids.add(gid)
                coverage_gaps.append(gap)
        entry = get_catalog_entry(sid) or {}
        sid_quotes = [q for q in quotes if q.get("source_id") == sid]
        first_q = sid_quotes[0] if sid_quotes else {}
        freshness_rows.append({
            "source_id": sid,
            "title_ar": entry.get("title_ar") or sid,
            "text_origin": TEXT_ORIGIN_OFFICIAL,
            "instrument_status": first_q.get("instrument_status") or "in_force",
            "fetched_at": first_q.get("fetched_at"),
            "verification_status": get_verification_status(sid),
            "quotes_count": len(sid_quotes),
            "document_url": first_q.get("document_url"),
        })
    for q in quotes:
        all_citations.extend(q.get("citations") or [])

    if not quotes:
        banner = build_status_banner(
            code="insufficient_evidence",
            verification_status="unverified",
        )
        trust = build_trust_signals(
            statutory_status_code=banner["code"],
            statutory_status_label_ar=banner["label_ar"],
            text_origin=TEXT_ORIGIN_OFFICIAL,
            verification_status="unverified",
            instrument_status="in_force",
        )
        return {
            "source_id": None,
            "domain": domain,
            "query": query,
            "as_of": as_of_iso,
            "matched_sections": [],
            "total_matched": 0,
            "insufficient_evidence": True,
            "placeholder_warning": None,
            "placeholder_dominated": False,
            "citation_note": None,
            "excluded_low_confidence_count": 0,
            "retrieval_scope": "global_corpus_no_match",
            "dropped_unanchored_quotes": [],
            "summary_supplement": False,
            "amendment_notices": [],
            "quotes": [],
            "commentary": [],
            "sources_consulted": [],
            "related_instruments": [],
            "related_articles": [],
            "temporal_routing": [],
            "coverage_gaps": [],
            "freshness_summary": build_freshness_summary([]),
            "status_banner": banner,
            "verification_status": "unverified",
            "verification_status_explanation": human_status("unverified"),
            "review_status_label_ar": review_status_label_ar("unverified"),
            "trust_signals": trust,
            "text_origin": TEXT_ORIGIN_OFFICIAL,
            "provenance_level": "unlinked",
            "provenance": provenance_envelope([], freshness="unverified"),
            "answer_markdown": "",
            "disclaimer": DISCLAIMER,
        }

    primary_sid = sources_consulted[0]
    primary_v = get_verification_status(primary_sid)
    all_v = {get_verification_status(s) for s in sources_consulted}
    overall_v = "unverified" if "unverified" in all_v else (
        "field_tested" if "field_tested" in all_v else primary_v
    )
    banner = build_status_banner(
        code="official_operative",
        fetched_at=quotes[0].get("fetched_at"),
        verification_status=overall_v,
    )
    trust = build_trust_signals(
        statutory_status_code=banner["code"],
        statutory_status_label_ar=banner["label_ar"],
        text_origin=TEXT_ORIGIN_OFFICIAL,
        verification_status=overall_v,
        fetched_at=quotes[0].get("fetched_at"),
        instrument_status="in_force",
    )
    parts: list[str] = ["## اقتباسات رسمية (بحث عابر للأنظمة)"]
    for q in quotes:
        sid = q.get("source_id") or ""
        title_ar = (get_catalog_entry(sid) or {}).get("title_ar") or sid
        art_label = q.get("article_label") or f"المادة {q.get('article')}"
        parts.append(
            build_answer_markdown(
                title=f"{title_ar} — {art_label}",
                content=q.get("text"),
                citations=q.get("citations", []),
                text_origin=TEXT_ORIGIN_OFFICIAL,
                provenance_level=q.get("provenance_level", ""),
                fetched_at=q.get("fetched_at"),
                article_label=None,
                include_disclaimer=False,
            )
        )
    parts.append(f"**إخلاء المسؤولية:** {DISCLAIMER} {RESEARCH_NOTICE}")
    md = "\n\n".join(parts)
    guidance_md = _render_context_guidance_markdown(related, temporal, coverage_gaps)
    if guidance_md:
        md = _insert_before_disclaimer(md, guidance_md)
    md = _insert_before_disclaimer(md, trust["summary_markdown"])
    md = sanitize_user_facing_text(f"{banner['markdown']}\n\n{md}")

    prov_level = (
        PROVENANCE_ARTICLE_LEVEL
        if all(q.get("provenance_level") == PROVENANCE_ARTICLE_LEVEL for q in quotes)
        else PROVENANCE_FETCHED_OFFICIAL
    )
    return {
        "source_id": None,
        "domain": domain,
        "query": query,
        "as_of": as_of_iso,
        "matched_sections": quote_matched_sections_fn(quotes, articles),
        "total_matched": len(quotes),
        "insufficient_evidence": False,
        "placeholder_warning": None,
        "placeholder_dominated": False,
        "citation_note": None,
        "excluded_low_confidence_count": 0,
        "retrieval_scope": "global_verbatim_corpus",
        "dropped_unanchored_quotes": [],
        "summary_supplement": False,
        "amendment_notices": [],
        "quotes": quotes,
        "commentary": [],
        "sources_consulted": sources_consulted,
        "related_instruments": related,
        "related_articles": related_articles_for(
            [str(q.get("id") or "") for q in quotes if q.get("id")],
            limit=10,
            exclude_ids={str(q.get("id") or "") for q in quotes if q.get("id")},
        ),
        "temporal_routing": temporal,
        "coverage_gaps": coverage_gaps,
        "freshness_summary": build_freshness_summary(freshness_rows),
        "status_banner": banner,
        "verification_status": overall_v,
        "verification_status_explanation": human_status(overall_v),
        "review_status_label_ar": review_status_label_ar(overall_v),
        "trust_signals": trust,
        "text_origin": TEXT_ORIGIN_OFFICIAL,
        "provenance_level": prov_level,
        "provenance": provenance_envelope(
            all_citations,
            fetched_at=quotes[0].get("fetched_at"),
            freshness="unmonitored",
        ),
        "answer_markdown": md,
        "disclaimer": DISCLAIMER,
    }
