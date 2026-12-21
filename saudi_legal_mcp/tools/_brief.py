"""
_brief.py — Multi-source legal brief orchestrator (v0.9.0).

Coordinates single-pass scenario parsing (`_query_parser.py`), cached
corpus-first discovery and paired-instrument enrichment, quote-bound
clarifying-question assembly (`_clarify.py`), and bounded Markdown rendering
(`_brief_renderer.py`), reusing scored search results across all stages.
"""
from __future__ import annotations

from typing import Callable, Optional

from saudi_legal_mcp.tools._brief_renderer import (
    _BRIEF_MAX_CHARS, _DEFAULT_SEARCH_LIMIT, _MAX_BRIEF_QUOTES, _QuoteSectionsFn,
    _SearchCache, _build_oos_abstain_response, _build_placeholder_abstain_response,
    _build_statutory_abstain_response, _cached_search, _collect_coverage_gaps, _collect_result_quotes,
    _dedupe_related, _dedupe_temporal, _direct_corpus_result, _filter_operative_quotes,
    _render_brief_response, _source_meta_record,
)
from saudi_legal_mcp.tools._clarify import (
    _CLARIFYING_TEMPLATES, _OUT_OF_SCOPE_CLARIFYING_QUESTION,
    _question_mentions_only_quoted_articles, _select_clarifying_questions,
)
from saudi_legal_mcp.tools._notices import _enrich_related_instruments
from saudi_legal_mcp.tools._query_parser import (
    _DECLARATIVE_INTENT_AXES, _INTERROGATIVE_CLAUSE_MARKERS, _QUESTION_REQUEST_LEADERS,
    ParsedScenario, _clause_is_multi_axis, _cross_source_score, _declarative_clause_axes,
    _extract_scenario_clauses, _has_direct_question_marker, _is_declarative_intent_clause,
    _is_multi_question_scenario, _is_out_of_scope_practice_query, _is_question_like_clause,
    _passes_cross_source_floor, _query_term_profile, _required_substantive_hits_for_query,
    _scenario_has_explicit_amount, _scenario_has_multi_axis_clauses,
    _scenario_mentions_commercial_parties, parse_scenario,
)
from saudi_legal_mcp.tools._summary_search import _extract_relevant_skill_excerpt
from saudi_legal_mcp.tools.catalog import allows_verbatim_quotes, domain_coverage, paired_instruments, temporal_routing_rules
from saudi_legal_mcp.tools.corpus import has_corpus, source_effective_status
from saudi_legal_mcp.tools.provenance import DISCLAIMER, TEXT_ORIGIN_OFFICIAL, truncate_clean_markdown
from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD, find_risks
from saudi_legal_mcp.tools.skills import VALID_DOMAINS, read_skill
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS, suggest_regulation

__all__ = [
    "_BRIEF_MAX_CHARS", "_CLARIFYING_TEMPLATES", "_DECLARATIVE_INTENT_AXES",
    "_INTERROGATIVE_CLAUSE_MARKERS", "_OUT_OF_SCOPE_CLARIFYING_QUESTION",
    "_QUESTION_REQUEST_LEADERS", "ParsedScenario", "_clause_is_multi_axis",
    "_declarative_clause_axes", "_extract_scenario_clauses", "_has_direct_question_marker",
    "_is_declarative_intent_clause", "_is_multi_question_scenario", "_is_out_of_scope_practice_query",
    "_is_question_like_clause", "_passes_cross_source_floor", "_question_mentions_only_quoted_articles",
    "_scenario_has_explicit_amount", "_scenario_has_multi_axis_clauses",
    "_scenario_mentions_commercial_parties", "_select_clarifying_questions",
    "_select_focused_brief_quotes", "assemble_legal_brief", "parse_scenario",
]

_BRIEF_SECONDARY_PRUNE_RATIO = 0.60
_BRIEF_PAIR_KEEP_RATIO = 0.60
_BRIEF_PAIR_BM25_KEEP_RATIO = 0.65
_BRIEF_MULTI_AXIS_KEEP_RATIO = 0.50
_PAIRED_ENRICH_RELATIONS = frozenset({"implementing_regulation", "parent_statute"})


def _paired_sids(sid: str) -> list[str]:
    return [
        str(p.get("runtime_source_id") or p.get("document_id") or "").strip()
        for p in paired_instruments(sid) if p.get("relation") in _PAIRED_ENRICH_RELATIONS
    ]


def _strong_articles(
    q: str, sid: str, limit: int, *, as_of: Optional[str] = None, cache: Optional[_SearchCache] = None,
    req_subs: Optional[int] = None, n_sub_q: Optional[int] = None, n_frame_q: Optional[int] = None,
) -> list[dict]:
    req = _required_substantive_hits_for_query(q) if req_subs is None else req_subs
    if req >= 999:
        return []
    ns, nf = _query_term_profile(q) if (n_sub_q is None or n_frame_q is None) else (n_sub_q, n_frame_q)
    return [
        a for a in _cached_search(q, sid, limit=limit, as_of=as_of, cache=cache)
        if _passes_cross_source_floor(a, min_substantive=req, n_substantive_query=ns, n_frame_query=nf)
    ]


def _best_quote_cross_scores(
    quotes: list[dict], queries: list[str], *, as_of: Optional[str] = None,
    bm25_out: Optional[dict[str, float]] = None, search_cache: Optional[_SearchCache] = None,
) -> dict[str, float]:
    """Map quote ids to their best cross-source relevance score across queries."""
    scores: dict[str, float] = {}
    by_sid: dict[str, set[str]] = {}
    for q in quotes:
        if q.get("source_id"):
            by_sid.setdefault(str(q["source_id"]), set()).add(str(q.get("id") or ""))
    for sid, wanted in by_sid.items():
        for query in queries:
            for art in (_cached_search(query, sid, limit=_DEFAULT_SEARCH_LIMIT, as_of=as_of, cache=search_cache) if query else ()):
                aid = str(art.get("id") or f"{sid}/art-{art.get('article')}")
                if aid in wanted:
                    scores[aid] = max(scores.get(aid, 0.0), _cross_source_score(art))
                    if bm25_out is not None:
                        bm25_out[aid] = max(bm25_out.get(aid, 0.0), float(art.get("_bm25_score", 0.0) or 0.0))
    return scores


def _find_clause_winners(
    clauses: list[str] | tuple[str, ...], sids: list[str], *, top_score: float,
    as_of: Optional[str] = None, search_cache: Optional[_SearchCache] = None,
) -> tuple[set[str], set[str]]:
    """Return `(clause_winning_sids, clause_winner_ids)` for eligible clauses."""
    if not clauses or not sids or top_score <= 0:
        return set(), set()
    q_clauses = [c for c in clauses if _is_question_like_clause(c)]
    eligible = q_clauses + [c for c in clauses if _is_declarative_intent_clause(c) and c not in q_clauses]
    min_score = top_score * 0.25
    winning_sids: set[str] = set()
    winner_ids: set[str] = set()
    for clause in eligible:
        req = _required_substantive_hits_for_query(clause)
        if req >= 999:
            continue
        ns, nf = _query_term_profile(clause)
        src_sc: list[tuple[float, str]] = []
        art_sc: list[tuple[float, str]] = []
        for sid in sids:
            if strong := _strong_articles(clause, sid, 3, as_of=as_of, cache=search_cache, req_subs=req, n_sub_q=ns, n_frame_q=nf):
                best = max(strong, key=_cross_source_score)
                sc = _cross_source_score(best)
                src_sc.append((sc, sid))
                art_sc.append((sc, str(best.get("id") or f"{sid}/art-{best.get('article')}")))
        src_sc.sort(key=lambda x: (-x[0], x[1]))
        art_sc.sort(key=lambda x: (-x[0], x[1]))
        if _clause_is_multi_axis(clause):
            for items, target in ((src_sc, winning_sids), (art_sc, winner_ids)):
                if items and items[0][0] >= min_score:
                    floor = max(min_score, items[0][0] * _BRIEF_MULTI_AXIS_KEEP_RATIO)
                    target.update(ident for sc, ident in items if sc >= floor)
            continue
        if src_sc and src_sc[0][0] >= min_score and (len(src_sc) == 1 or src_sc[0][0] > src_sc[1][0]):
            winning_sids.add(src_sc[0][1])
        if art_sc and art_sc[0][0] >= min_score:
            winner_ids.add(art_sc[0][1])
    return winning_sids, winner_ids


def _select_focused_brief_quotes(
    scored_quotes: list[tuple[float, int, dict]], *, primary_pair_sids: set[str],
    is_multi_question: bool, clause_winning_sids: set[str], clause_winner_ids: set[str],
    quote_bm25: Optional[dict[str, float]] = None, required_source_id: Optional[str] = None,
) -> list[tuple[float, int, dict]]:
    """Select focused verbatim quotes honoring paired and multi-question caps."""
    if not scored_quotes:
        return []
    scored_quotes = sorted(scored_quotes, key=lambda x: (-x[0], x[1]))
    top_score, top_sid = scored_quotes[0][0], str(scored_quotes[0][2].get("source_id") or "")
    paired = len(primary_pair_sids) >= 2
    pair_floor, sec_floor = top_score * _BRIEF_PAIR_KEEP_RATIO, top_score * _BRIEF_SECONDARY_PRUNE_RATIO
    top_per_src: dict[str, tuple[float, int, dict]] = {}
    for item in scored_quotes:
        sid = str(item[2].get("source_id") or "")
        if sid and sid not in top_per_src:
            top_per_src[sid] = item
    picked: list[tuple[float, int, dict]] = []
    picked_ids: set[str] = set()
    picked_sids: set[str] = set()

    def _add(item: tuple[float, int, dict]) -> None:
        qid = str(item[2].get("id") or "")
        if not qid or qid not in picked_ids:
            picked.append(item)
            if qid:
                picked_ids.add(qid)
            picked_sids.add(str(item[2].get("source_id") or ""))

    _add(scored_quotes[0])
    if paired:
        top_bm25 = float(quote_bm25.get(str(scored_quotes[0][2].get("id") or ""), 0.0)) if quote_bm25 else 0.0
        for sid in sorted(primary_pair_sids, key=lambda s: (0 if s == required_source_id else 1, s)):
            p_item = top_per_src.get(sid) if sid != top_sid else None
            if p_item is None:
                continue
            ok = p_item[0] >= pair_floor
            if ok and quote_bm25 and top_bm25 > 0.0:
                p_bm25 = float(quote_bm25.get(str(p_item[2].get("id") or ""), 0.0))
                ok = not (0.0 < p_bm25 < top_bm25 * _BRIEF_PAIR_BM25_KEEP_RATIO)
            if ok or sid in clause_winning_sids or sid == required_source_id:
                _add(p_item)
    else:
        cap = _MAX_BRIEF_QUOTES if is_multi_question else 3
        for item in scored_quotes:
            if len(picked) >= cap:
                break
            sid = str(item[2].get("source_id") or "")
            if sid and sid not in picked_sids:
                _add(item)
    if is_multi_question:
        for item in scored_quotes:
            if len(picked) >= _MAX_BRIEF_QUOTES:
                break
            qid = str(item[2].get("id") or "")
            if qid not in picked_ids and item[0] >= sec_floor and qid in clause_winner_ids:
                _add(item)
    return picked[:2] if (not is_multi_question and paired) else picked


def _select_and_recount(
    scored: list[tuple[float, int, dict]], *, primary_pair_sids: set[str],
    parsed: ParsedScenario, quote_bm25: dict[str, float], sources_consulted: list[dict],
    as_of: Optional[str], search_cache: _SearchCache, required_source_id: Optional[str] = None,
) -> tuple[list[dict], dict[str, float], list[dict]]:
    sids = sorted({str(q.get("source_id") or "") for _, _, q in scored if q.get("source_id")})
    cw_sids, cw_ids = _find_clause_winners(parsed.winning_clauses, sids, top_score=max((x[0] for x in scored), default=0.0), as_of=as_of, search_cache=search_cache)
    picked = _select_focused_brief_quotes(list(scored), primary_pair_sids=primary_pair_sids, is_multi_question=parsed.is_multi_question, clause_winning_sids=cw_sids, clause_winner_ids=cw_ids, quote_bm25=quote_bm25, required_source_id=required_source_id)
    quotes = [x[2] for x in picked]
    for rec in sources_consulted:
        rec["quotes_count"] = sum(1 for q in quotes if q.get("source_id") == rec["source_id"])
    return quotes, {str(x[2].get("id") or ""): x[0] for x in picked}, [s for s in sources_consulted if s["quotes_count"] > 0]


def _discover_domain_candidates(
    scenario: str, clauses: list[str] | tuple[str, ...], domain: str, *,
    as_of: Optional[str] = None, max_sources: int = 3,
    metrics_out: Optional[dict[str, float]] = None, search_cache: Optional[_SearchCache] = None,
) -> tuple[list[tuple[str, list[str], dict[str, float]]], set[str]]:
    verbatim_sids = [
        sid for sid in ((domain_coverage(domain).get("coverage") or {}).get("verbatim_instruments") or [])
        if has_corpus(sid) and allows_verbatim_quotes(sid) and not source_effective_status(sid, as_of=as_of).get("not_yet_effective")
    ]
    if not verbatim_sids:
        return [], set()
    best_src: dict[str, float] = {}
    src_qs: dict[str, list[tuple[float, str]]] = {}
    src_scores: dict[str, dict[str, float]] = {}
    q_winners: list[tuple[float, str, str]] = []
    for q in [scenario] + list(clauses):
        req = _required_substantive_hits_for_query(q)
        if req >= 999:
            continue
        ns, nf = _query_term_profile(q)
        q_hits: list[tuple[float, str]] = []
        for sid in verbatim_sids:
            if not (strong := _strong_articles(q, sid, 8, as_of=as_of, cache=search_cache, req_subs=req, n_sub_q=ns, n_frame_q=nf)):
                continue
            top_sc = max(_cross_source_score(a) for a in strong)
            q_hits.append((top_sc, sid))
            best_src[sid] = max(best_src.get(sid, 0.0), top_sc)
            src_qs.setdefault(sid, []).append((top_sc, q))
            amap = src_scores.setdefault(sid, {})
            for a in strong:
                aid = str(a.get("id") or f"{sid}/art-{a.get('article')}")
                amap[aid] = max(amap.get(aid, 0.0), _cross_source_score(a))
                if metrics_out is not None:
                    metrics_out[aid] = max(metrics_out.get(aid, 0.0), float(a.get("_bm25_score", 0.0) or 0.0))
        if q_hits:
            q_winners.extend((sc, sid, q) for sc, sid in sorted(q_hits, reverse=True)[:2])
    if not best_src:
        return [], set()
    ranked = sorted(best_src.items(), key=lambda kv: (-kv[1], kv[0]))
    selected, primary_pair, paired_scope = [ranked[0][0]], {ranked[0][0]}, False
    for psid in _paired_sids(selected[0]):
        paired_scope = paired_scope or (psid in verbatim_sids)
        if psid in best_src and psid not in selected and len(selected) < max_sources:
            selected.append(psid)
            primary_pair.add(psid)
    floor, eff_max = (best_src.get(selected[0], 0.0) * 0.55 if paired_scope else 0.0), (2 if len(selected) >= 2 else max_sources)
    for sid, sc in [(s, v) for v, s, _ in sorted(q_winners, key=lambda x: -x[0])] + ranked:
        if (not paired_scope or sc >= floor) and sid not in selected and len(selected) < eff_max:
            selected.append(sid)
    return [(sid, list(dict.fromkeys(q for _, q in sorted(src_qs.get(sid, []), key=lambda x: -x[0])))[:3], src_scores.get(sid, {})) for sid in selected], primary_pair


def _collect_paired_quotes(
    *, primary_source_id: str, scenario: str, clauses: list[str] | tuple[str, ...],
    as_of: Optional[str], fetch_fn: Callable[..., dict], seen_ids: set[str],
    search_cache: _SearchCache, max_paired_quotes: int = 2,
) -> tuple[list[dict], list[dict], list[dict]]:
    extra_q: list[dict] = []
    extra_p: list[dict] = []
    extra_s: list[dict] = []
    for psid in _paired_sids(primary_source_id):
        if not psid or psid == primary_source_id or not (has_corpus(psid) and allows_verbatim_quotes(psid)):
            continue
        p_eff = source_effective_status(psid, as_of=as_of)
        if p_eff.get("not_yet_effective"):
            continue
        cand_qs = sorted(((max(_cross_source_score(a) for a in s), q) for q in [scenario] + list(clauses) if (s := _strong_articles(q, psid, 3, as_of=as_of, cache=search_cache))), reverse=True)
        added: list[dict] = []
        for q in list(dict.fromkeys(q for _, q in cand_qs))[:2]:
            if len(added) >= max_paired_quotes:
                break
            pres = fetch_fn(q, psid, 2)
            if pres.get("insufficient_evidence") or pres.get("not_yet_effective") or pres.get("retrieval_scope") != "verbatim_corpus":
                continue
            nq, np = _collect_result_quotes(pres, psid, seen_ids, cap=max_paired_quotes - len(added))
            added.extend(nq)
            extra_p.extend(np)
        if added:
            extra_q.extend(added)
            extra_s.append(_source_meta_record(psid, quotes_count=len(added), text_origin=TEXT_ORIGIN_OFFICIAL, fetched_at=added[0].get("fetched_at"), instrument_status=p_eff.get("instrument_status"), document_url=added[0].get("document_url")))
    return extra_q, extra_p, extra_s


def assemble_legal_brief(
    scenario: str, domain: str, contract_type: Optional[str] = None, source_id: Optional[str] = None,
    *, as_of: Optional[str] = None, require_in_force: Optional[bool] = None,
    search_fn: Callable[..., dict], score_section_fn: Optional[Callable[[dict, list[str]], int]] = None,
    quote_matched_sections_fn: _QuoteSectionsFn = None, _allow_cached_corpus_reuse: bool = False,
) -> dict:
    """Orchestrate a corpus-first brief from skill + provisions + risks."""
    if domain not in VALID_DOMAINS:
        return {"error": f"Unknown domain '{domain}'.", "valid_options": sorted(VALID_DOMAINS), "insufficient_evidence": True, "brief": None, "quotes": [], "disclaimer": DISCLAIMER}
    if source_id is not None and source_id not in VALID_REGULATIONS:
        return {"error": f"Unknown source_id '{source_id}'.", "did_you_mean": suggest_regulation(source_id), "valid_options": sorted(VALID_REGULATIONS), "insufficient_evidence": True, "brief": None, "quotes": [], "disclaimer": DISCLAIMER}
    parsed = parse_scenario(scenario)
    if source_id is None and parsed.is_oos_practice:
        return _build_oos_abstain_response(scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id)

    search_cache: _SearchCache = {}
    def _fetch(q: str, sid: str, max_s: int, *, allow_direct: bool = True) -> dict:
        if _allow_cached_corpus_reuse and allow_direct:
            return _direct_corpus_result(q, sid, max_sections=max_s, as_of=as_of, require_in_force=require_in_force, search_fn=search_fn, cache=search_cache, quote_matched_sections_fn=quote_matched_sections_fn)
        return search_fn(q, sid, max_sections=max_s, apply_confidence_gate=False, prefer_corpus=True, as_of=as_of, require_in_force=require_in_force)

    evidence_parts: list[str] = []
    skill_res = read_skill(domain, include_content=True)
    skill_text = ""
    if isinstance(skill_res, dict) and not skill_res.get("error"):
        full_skill = skill_res.get("content") or ""
        skill_text = _extract_relevant_skill_excerpt(full_skill, scenario, budget=400, score_section_fn=score_section_fn) or truncate_clean_markdown(full_skill, 800)
        if skill_text:
            evidence_parts.append(f"[skill:{domain}]")

    provisions: list[dict] = []
    quotes: list[dict] = []
    upcoming_quotes: list[dict] = []
    amendment_notices: list[dict] = []
    sources_consulted: list[dict] = []
    final_scores: dict[str, float] = {}
    quote_bm25: dict[str, float] = {}
    prov_meta: dict = {"not_yet_effective": False, "retrieval_scope": "", "instrument_status": None, "effective_on_iso": None, "effective_note": None, "placeholder_warning": None}
    prov_placeholder_dominated = prov_insufficient = auto_domain_searched = False
    prov_raw_count = 0
    related = _enrich_related_instruments(paired_instruments(source_id)) if source_id else []
    temporal = temporal_routing_rules(source_id) if source_id else []

    if source_id:
        can_reuse = _allow_cached_corpus_reuse and has_corpus(source_id) and allows_verbatim_quotes(source_id) and not source_effective_status(source_id, as_of=as_of).get("not_yet_effective")
        pres = _fetch(scenario, source_id, 3, allow_direct=can_reuse)
        prov_meta = {k: pres.get(k) for k in ("not_yet_effective", "instrument_status", "effective_on_iso", "effective_note", "placeholder_warning")}
        prov_meta["retrieval_scope"] = str(pres.get("retrieval_scope") or "")
        prov_insufficient, amendment_notices = bool(pres.get("insufficient_evidence")), list(pres.get("amendment_notices", []))
        if not prov_insufficient:
            provisions, prov_raw_count = list(pres.get("matched_sections", [])), len(pres.get("matched_sections", []))
            raw_q = list(pres.get("quotes", []))
            quotes, upcoming_quotes = _filter_operative_quotes(raw_q, source_id), [q for q in raw_q if q.get("not_yet_effective")]
            prov_placeholder_dominated = bool(pres.get("placeholder_dominated", False))
            evidence_parts.extend(f"[provision:{source_id}:{p.get('heading', '')}]" for p in provisions)
        sources_consulted.append(_source_meta_record(source_id, quotes_count=len(quotes) or len(upcoming_quotes), text_origin=pres.get("text_origin") or (TEXT_ORIGIN_OFFICIAL if (quotes or upcoming_quotes) else "hand_written_summary"), fetched_at=pres.get("fetched_at"), instrument_status=prov_meta["instrument_status"], document_url=(pres.get("source_document") or {}).get("url") or (quotes[0].get("document_url") if quotes else None)))
        if quotes and prov_meta["retrieval_scope"] == "verbatim_corpus" and not prov_meta["not_yet_effective"] and not prov_placeholder_dominated:
            seen_ids = {str(q.get("id") or f"{source_id}/art-{q.get('article')}") for q in quotes}
            for clause in parsed.clauses:
                if len(quotes) >= 3:
                    break
                cres = _fetch(clause, source_id, 2)
                if cres.get("retrieval_scope") == "verbatim_corpus" and not cres.get("insufficient_evidence"):
                    nq, np = _collect_result_quotes(cres, source_id, seen_ids, cap=3 - len(quotes))
                    quotes.extend(nq)
                    provisions.extend(np)
                    evidence_parts.extend(f"[provision:{source_id}:art-{cq.get('article')}]" for cq in nq)
            pq, pp, ps = _collect_paired_quotes(primary_source_id=source_id, scenario=scenario, clauses=parsed.clauses, as_of=as_of, fetch_fn=_fetch, seen_ids=seen_ids, search_cache=search_cache)
            if pq:
                quotes.extend(pq)
                provisions.extend(pp)
                sources_consulted.extend(ps)
                evidence_parts.extend(f"[provision:{q.get('source_id')}:art-{q.get('article')}]" for q in pq)
                sources_consulted[0]["quotes_count"] = sum(1 for q in quotes if q.get("source_id") == source_id)
    elif (domain_coverage(domain).get("coverage") or {}).get("verbatim_instruments"):
        auto_domain_searched = True
        candidates, primary_pair = _discover_domain_candidates(scenario, parsed.clauses, domain, as_of=as_of, max_sources=3, metrics_out=quote_bm25, search_cache=search_cache)
        seen_ids = set()
        scored_q: list[tuple[float, int, dict]] = []
        c_rel: list[dict] = []
        c_tmp: list[dict] = []
        for cand_sid, cand_qs, art_scores in candidates:
            sid_q: list[dict] = []
            sid_status: Optional[str] = None
            for q_text in cand_qs:
                res = _fetch(q_text, cand_sid, 2)
                if res.get("not_yet_effective"):
                    continue
                sid_status = sid_status or res.get("instrument_status")
                amendment_notices.extend(res.get("amendment_notices") or [])
                if res.get("insufficient_evidence") or res.get("retrieval_scope") != "verbatim_corpus":
                    continue
                nq, np = _collect_result_quotes(res, cand_sid, seen_ids)
                for oq in nq:
                    scored_q.append((art_scores.get(str(oq.get("id") or f"{cand_sid}/art-{oq.get('article')}"), 1.0), len(scored_q), oq))
                sid_q.extend(nq)
                provisions.extend(np)
                c_rel.extend(res.get("related_instruments") or [])
                c_tmp.extend(res.get("temporal_routing") or [])
            if sid_q:
                sources_consulted.append(_source_meta_record(cand_sid, quotes_count=len(sid_q), text_origin=TEXT_ORIGIN_OFFICIAL, fetched_at=sid_q[0].get("fetched_at"), instrument_status=sid_status, document_url=sid_q[0].get("document_url")))
                evidence_parts.extend(f"[provision:{cand_sid}:art-{sq.get('article')}]" for sq in sid_q)
        if scored_q:
            quotes, final_scores, sources_consulted = _select_and_recount(scored_q, primary_pair_sids=primary_pair, parsed=parsed, quote_bm25=quote_bm25, sources_consulted=sources_consulted, as_of=as_of, search_cache=search_cache)
            prov_raw_count, prov_meta["retrieval_scope"], prov_meta["instrument_status"] = len(quotes), "verbatim_corpus", "in_force"
            related, temporal = _enrich_related_instruments(_dedupe_related(c_rel)), _dedupe_temporal(c_tmp)
        else:
            prov_insufficient = True

    if source_id and len(quotes) > 1:
        qs = _best_quote_cross_scores(quotes, [scenario] + list(parsed.clauses), as_of=as_of, bm25_out=quote_bm25, search_cache=search_cache)
        q_sids = {str(q.get("source_id") or "") for q in quotes if q.get("source_id")}
        quotes, final_scores, sources_consulted = _select_and_recount([(qs.get(str(q.get("id") or ""), 0.0), i, q) for i, q in enumerate(quotes)], primary_pair_sids={source_id} | (q_sids & set(_paired_sids(source_id))), parsed=parsed, quote_bm25=quote_bm25, sources_consulted=sources_consulted, as_of=as_of, search_cache=search_cache, required_source_id=source_id)
    elif quotes and not final_scores:
        final_scores = {str(q.get("id") or ""): 1.0 for q in quotes if q.get("id")}
    quotes = quotes[:_MAX_BRIEF_QUOTES]

    risks: list[dict] = []
    if contract_type:
        rr = find_risks(contract_type=contract_type)
        if rr.get("match_confidence") is None or rr["match_confidence"] >= MATCH_CONFIDENCE_THRESHOLD:
            risks = rr.get("risks", [])[:3]
            evidence_parts.extend(f"[risk:{contract_type}]" for r in risks if r.get("related_regulation"))

    coverage_gaps = _collect_coverage_gaps(source_id, sources_consulted)
    if (source_id or auto_domain_searched) and (prov_insufficient or (prov_raw_count > 0 and not quotes and not provisions)) and not risks and (prov_insufficient or not provisions):
        return _build_statutory_abstain_response(scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id, sources_consulted=sources_consulted, prov_meta=prov_meta, amendment_notices=amendment_notices, related_instruments=related, temporal_routing=temporal, coverage_gaps=coverage_gaps)
    if not evidence_parts:
        return _build_oos_abstain_response(scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id)
    if prov_raw_count > 0 and prov_placeholder_dominated and not risks:
        return _build_placeholder_abstain_response(scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id, sources_consulted=sources_consulted, placeholder_warning=prov_meta.get("placeholder_warning"))
    clarifying = _select_clarifying_questions(domain, scenario, quotes, is_multi_question=parsed.is_multi_question, quote_scores=final_scores or None, parsed=parsed)
    return _render_brief_response(scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id, evidence_count=len(evidence_parts), quotes=quotes, upcoming_quotes=upcoming_quotes, provisions=provisions, risks=risks, amendment_notices=amendment_notices, sources_consulted=sources_consulted, related_instruments=related, temporal_routing=temporal, prov_meta=prov_meta, skill_text=skill_text, clarifying_questions=clarifying, coverage_gaps=coverage_gaps)
