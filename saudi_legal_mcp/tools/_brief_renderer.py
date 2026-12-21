"""
_brief_renderer.py — Quote shaping, corpus reuse, and bounded Markdown rendering.

Handles request-scoped cached corpus lookups, quote metadata stamping,
4000-char Markdown assembly, abstention payloads, and final response shaping.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Callable, Optional

from saudi_legal_mcp.tools._clarify import _OUT_OF_SCOPE_CLARIFYING_QUESTION
from saudi_legal_mcp.tools._notices import _render_context_guidance_markdown
from saudi_legal_mcp.tools.catalog import coverage_gaps_for_source, get_catalog_entry, paired_instruments, source_authority_type, temporal_routing_rules
from saudi_legal_mcp.tools.corpus import (
    _explicit_article_numbers, _fts_index_for, _is_operative, article_record,
    corpus_stats, has_corpus, search_articles, stale_matches, strip_source_law_names,
)
from saudi_legal_mcp.tools.manifests import get_verification_status
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER, PROVENANCE_LINKED_DOCUMENT, PROVENANCE_UNLINKED,
    TEXT_ORIGIN_HAND_WRITTEN, TEXT_ORIGIN_OFFICIAL,
    build_freshness_summary, build_status_banner, build_trust_signals,
    review_status_label_ar, sanitize_user_facing_text,
    truncate_clean_markdown as _truncate_clean_markdown,
)
from saudi_legal_mcp.tools.schemas import LegalBriefResponse

_BRIEF_MAX_CHARS = 4000
_MAX_BRIEF_QUOTES = 4
_DEFAULT_SEARCH_LIMIT = 10
_SearchCache = dict[tuple[str, str], list[dict]]
_QuoteSectionsFn = Optional[Callable[[list[dict], list[dict]], list[dict]]]
_COMPACT_DISTINCTION_NOTE_AR = (
    "توضيح: «نص رسمي نافذ» يصف مصدر النص المسحوب من البوابة الرسمية وتاريخه، "
    "بينما «المراجعة القانونية» تعكس مراجعة محامٍ مرخّص بشرياً؛ "
    "وتفاوت تواريخ السحب بين الصكوك لا يعني عدم نفاذ الأقدم."
)


def _cached_search(
    query: str, sid: str, *, limit: int, as_of: Optional[str] = None,
    cache: Optional[_SearchCache] = None, eff_query: Optional[str] = None,
) -> list[dict]:
    """Fetch articles for `(eff_query, sid)` at most once per brief request."""
    key_q = eff_query if eff_query is not None else strip_source_law_names(query, sid)
    if cache is None:
        return search_articles(key_q, sid, limit=limit, as_of=as_of)
    key = (key_q, sid)
    cached = cache.get(key)
    if cached is None:
        cached = search_articles(key_q, sid, limit=max(limit, _DEFAULT_SEARCH_LIMIT), as_of=as_of)
        cache[key] = cached
    return cached[:limit]


def _direct_corpus_result(
    query: str, sid: str, *, max_sections: int, as_of: Optional[str],
    require_in_force: Optional[bool], search_fn: Callable[..., dict],
    cache: _SearchCache, quote_matched_sections_fn: _QuoteSectionsFn = None,
) -> dict:
    """Build a verbatim corpus result from cached articles without re-running FTS."""
    eff_query = strip_source_law_names(query, sid)
    if _explicit_article_numbers(query) or (
        _fts_index_for(sid, as_of=as_of).stale_rows and stale_matches(eff_query, sid, limit=2, as_of=as_of)
    ):
        return search_fn(query, sid, max_sections=max_sections, apply_confidence_gate=False, prefer_corpus=True, as_of=as_of, require_in_force=require_in_force)
    arts = _cached_search(query, sid, limit=_DEFAULT_SEARCH_LIMIT, as_of=as_of, cache=cache, eff_query=eff_query)
    operative = [a for a in arts[:max_sections] if a.get("status") != "canceled" and _is_operative(a, as_of=as_of)]
    base = {
        "source_id": sid, "query": query, "not_yet_effective": False, "instrument_status": "in_force",
        "amendment_notices": [], "related_instruments": paired_instruments(sid), "temporal_routing": temporal_routing_rules(sid),
    }
    if not operative:
        return {**base, "matched_sections": [], "quotes": [], "total_matched": 0, "insufficient_evidence": True, "retrieval_scope": "verbatim_corpus_no_match"}
    quotes = [article_record(a, as_of=as_of) for a in operative]
    matched = quote_matched_sections_fn(quotes, operative) if quote_matched_sections_fn else []
    return {
        **base, "matched_sections": matched, "quotes": quotes, "total_matched": len(quotes),
        "insufficient_evidence": False, "retrieval_scope": "verbatim_corpus",
        "text_origin": TEXT_ORIGIN_OFFICIAL, "fetched_at": quotes[0].get("fetched_at"),
        "source_document": {"url": quotes[0].get("document_url")},
    }


def _collect_result_quotes(res: dict, sid: str, seen_ids: set[str], *, cap: Optional[int] = None) -> tuple[list[dict], list[dict]]:
    added: list[dict] = []
    for oq in _filter_operative_quotes(list(res.get("quotes") or []), sid):
        qid = str(oq.get("id") or f"{sid}/art-{oq.get('article')}")
        if qid not in seen_ids:
            seen_ids.add(qid)
            added.append(oq)
            if cap is not None and len(added) >= cap:
                break
    return added, [ms for ms in (res.get("matched_sections") or []) if ms.get("text_origin") == TEXT_ORIGIN_OFFICIAL]


def _source_meta_record(
    sid: str, *, quotes_count: int, text_origin: str, fetched_at: Optional[str],
    instrument_status: Optional[str], document_url: Optional[str],
) -> dict:
    entry, v_status = get_catalog_entry(sid) or {}, get_verification_status(sid)
    eff_fetched = fetched_at or (corpus_stats(sid).get("fetched_at") if has_corpus(sid) else None)
    return {
        "source_id": sid, "title_ar": entry.get("title_ar") or sid, "text_origin": text_origin,
        "instrument_status": instrument_status or "in_force", "fetched_at": eff_fetched,
        "fetched_date": (str(eff_fetched)[:10] if eff_fetched else None) or None,
        "verification_status": v_status, "review_status_label_ar": review_status_label_ar(v_status),
        "quotes_count": quotes_count, "document_url": document_url,
    }


def _filter_operative_quotes(raw_quotes: list[dict], source_id: str) -> list[dict]:
    """Keep strictly operative, non-canceled, non-upcoming quotes and stamp metadata."""
    v_status = get_verification_status(source_id)
    review_label, title_ar = review_status_label_ar(v_status), (get_catalog_entry(source_id) or {}).get("title_ar") or source_id
    out: list[dict] = []
    for q in raw_quotes:
        if q.get("status") != "canceled" and q.get("text_status", "operative") == "operative" and q.get("is_operative", True) is not False and not q.get("not_yet_effective"):
            item = dict(q)
            item.setdefault("source_id", source_id)
            item.setdefault("source_title_ar", title_ar)
            item.setdefault("verification_status", v_status)
            item.setdefault("review_status_label_ar", review_label)
            fa = item.get("fetched_at")
            item.setdefault("fetched_date", (str(fa)[:10] if fa else None) or None)
            out.append(item)
    return out


def _dedupe_related(items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for it in items:
        key = (str(it.get("document_id") or ""), str(it.get("relation") or ""))
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def _dedupe_temporal(items: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for it in items:
        rid = str(it.get("rule_id") or "")
        if not rid or rid not in seen:
            if rid:
                seen.add(rid)
            out.append(it)
    return out


def _collect_coverage_gaps(source_id: Optional[str], sources_consulted: list[dict]) -> list[dict]:
    """Collect deduplicated catalog coverage gaps for all consulted sources."""
    sids: list[str] = []
    for raw in ([source_id] if source_id else []) + [str(s.get("source_id") or "") for s in sources_consulted]:
        sid = raw.strip()
        if sid and sid not in sids:
            sids.append(sid)
    seen_gaps: set[str] = set()
    out: list[dict] = []
    for sid in sids:
        for gap in coverage_gaps_for_source(sid):
            gid = str(gap.get("gap_id") or "")
            if gid and gid not in seen_gaps:
                seen_gaps.add(gid)
                out.append(gap)
    return out


_ARTICLE_STATUS_LABELS_AR: dict[str, str] = {
    "in_force": "نافذ",
    "amended": "معدّل (نص موحّد)",
    "added": "مضاف نافذ",
    "canceled": "ملغى",
}


def _format_quote_block(q: dict, *, max_text_chars: int = 340) -> str:
    art_label = q.get("article_label") or f"المادة {q.get('article')}"
    src_title = q.get("source_title_ar") or q.get("source_id") or ""
    fetched_date = q.get("fetched_date") or (str(q.get("fetched_at") or "")[:10])
    review_label = q.get("review_status_label_ar") or ""
    cits = [c for c in (q.get("citations") or []) if c.get("url")]
    link_md = f" — [{'رابط المادة' if cits[0].get('is_deep_link') else 'وثيقة النظام'}]({cits[0]['url']})" if cits else ""
    raw_status = str(q.get("status") or "in_force")
    status_ar = _ARTICLE_STATUS_LABELS_AR.get(raw_status, raw_status)
    meta = " | ".join(p for p in (f"الحالة: {status_ar}", f"السحب: {fetched_date}" if fetched_date else "", f"المراجعة: {review_label}" if review_label else "") if p)
    raw_lines = (q.get("text") or "").strip().splitlines()
    lines_truncated = len(raw_lines) > 8
    raw_text = "\n".join(raw_lines[:8]).strip()
    if len(raw_text) > max_text_chars:
        raw_text = _truncate_clean_markdown(raw_text, max_text_chars)
    else:
        raw_text = _truncate_clean_markdown(raw_text, max(1, len(raw_text)))
        if lines_truncated and raw_text and not raw_text.endswith("…"):
            raw_text = raw_text.rstrip(" ،,;؛:-—–") + "…"
    body_lines = "\n".join(f"> {line}" for line in raw_text.splitlines())
    return f"\n> **{art_label}**{f' ({src_title})' if src_title else ''} — اقتباس رسمي حرفي.\n> ({meta}){link_md}\n{body_lines}\n"


def _render_compact_freshness_footer(freshness: dict) -> str:
    per_source = freshness.get("per_source") or []
    if not per_source:
        return ""
    lines = ["### حداثة المصادر والمراجعة القانونية"] + [
        f"- **{s['title_ar']}** (`{s['source_id']}`): السحب {s.get('fetched_date') or 'غير مؤرخ'} | المراجعة: {s['review_status_label_ar']}"
        for s in per_source
    ]
    lines.append(f"*{_COMPACT_DISTINCTION_NOTE_AR}*")
    return "\n".join(lines) + "\n"


def _assemble_bounded_brief_markdown(
    *, banner_md: str, scenario: str, sections_text: str, quotes: list[dict],
    upcoming_text: str, notice_text: str, freshness: dict, guidance_block: str,
    domain: str, skill_text: str, risks_text: str, sources_block: str,
    evidence_count: int, max_chars: int = _BRIEF_MAX_CHARS,
) -> str:
    display_scenario = _truncate_clean_markdown(scenario, 350)
    header = f"{banner_md}\n\n## مذكرة قانونية مختصرة\n**السيناريو:** {display_scenario}\n\n"
    footer_parts = [p for p in (_render_compact_freshness_footer(freshness), (sources_block.strip() + "\n") if sources_block else "") if p]
    footer_parts.append(f"*الأدلة المستخدمة: {evidence_count} مصدر(اً)*")
    footer = "\n" + "\n".join(footer_parts)
    remaining = max_chars - len(header) - len(footer) - 2
    if remaining < 300:
        display_scenario = _truncate_clean_markdown(scenario, 160)
        header = f"{banner_md}\n\n## مذكرة قانونية مختصرة\n**السيناريو:** {display_scenario}\n\n"
        remaining = max_chars - len(header) - len(footer) - 2
    if remaining < 300:
        avail_hdr = max(0, max_chars - len(footer) - 2)
        tight_hdr = _truncate_clean_markdown(header.rstrip(), avail_hdr) if avail_hdr >= 80 else ""
        tight_foot = _truncate_clean_markdown(footer.strip(), max_chars)
        rendered = sanitize_user_facing_text(f"{tight_hdr}\n{footer.strip()}" if tight_hdr else tight_foot)
        return rendered if len(rendered) <= max_chars else _truncate_clean_markdown(rendered, max_chars)

    body_chunks: list[str] = []
    if quotes:
        quote_budget, q_slice = max(1200, int(remaining * 0.88)), quotes[:_MAX_BRIEF_QUOTES]
        dyn_text = max(210, min(440, (quote_budget // max(len(q_slice), 1)) - 210))
        q_blocks = ["### النصوص النظامية الرسمية ذات الصلة"]
        used = len(q_blocks[0])
        for q in q_slice:
            blk = _format_quote_block(q, max_text_chars=dyn_text)
            if used + len(blk) > quote_budget and len(q_blocks) > 1:
                blk_short = _format_quote_block(q, max_text_chars=165)
                if used + len(blk_short) <= quote_budget:
                    q_blocks.append(blk_short)
                    used += len(blk_short)
                continue
            q_blocks.append(blk)
            used += len(blk)
        body_chunks.append("".join(q_blocks))
    elif sections_text or upcoming_text or notice_text:
        body_chunks.append(f"### النصوص النظامية ذات الصلة\n{sections_text}{upcoming_text}{notice_text}")
    for cond, text in ((guidance_block, guidance_block.strip()), (risks_text, f"### المخاطر التعاقدية\n{risks_text.strip()}"), (skill_text, f"### السياق المجالي ({domain})\n{_truncate_clean_markdown(skill_text, 280)}")):
        if cond:
            body_chunks.append(text)

    assembled = ""
    for chunk in body_chunks:
        piece = (chunk.strip() + "\n\n") if chunk.strip() else ""
        if not piece:
            continue
        if len(assembled) + len(piece) <= remaining:
            assembled += piece
        else:
            avail = remaining - len(assembled)
            if avail >= 120:
                assembled += _truncate_clean_markdown(piece.rstrip(), avail - 1) + "\n"
            break
    rendered = sanitize_user_facing_text(f"{header}{assembled.rstrip()}\n{footer}")
    return rendered if len(rendered) <= max_chars else _truncate_clean_markdown(rendered, max_chars)


def _base_abstain_response(
    *, scenario: str, domain: str, contract_type: Optional[str], source_id: Optional[str],
    sources_consulted: list[dict], abstention_reason: str, clarification_needed: bool,
    clarifying_questions: list[str], banner_code: str, disclaimer: str,
    effective_on_iso: Optional[str] = None, verification_status: Optional[str] = None, extra: Optional[dict] = None,
) -> dict:
    resp: dict = {
        "scenario": scenario, "domain": domain, "contract_type": contract_type, "source_id": source_id,
        "insufficient_evidence": True, "brief": None, "quotes": [], "sources_consulted": sources_consulted,
        "abstention_reason": abstention_reason, "clarification_needed": clarification_needed,
        "clarifying_questions": clarifying_questions,
        "status_banner": build_status_banner(code=banner_code, effective_on_iso=effective_on_iso, verification_status=verification_status),
        "disclaimer": disclaimer,
    }
    if extra:
        resp.update(extra)
    return resp


def _build_oos_abstain_response(*, scenario: str, domain: str, contract_type: Optional[str], source_id: Optional[str]) -> dict:
    return _base_abstain_response(
        scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id,
        sources_consulted=[], abstention_reason="out_of_scope_no_legal_relevance", clarification_needed=True,
        clarifying_questions=[_OUT_OF_SCOPE_CLARIFYING_QUESTION], banner_code="insufficient_evidence",
        extra={"evidence_count": 0}, disclaimer="لا يوجد دليل كافٍ لإصدار مذكرة قانونية. يرجى الاستعانة بمحامٍ مرخّص.",
    )


def _build_placeholder_abstain_response(
    *, scenario: str, domain: str, contract_type: Optional[str], source_id: Optional[str],
    sources_consulted: list[dict], placeholder_warning: Optional[str],
) -> dict:
    return _base_abstain_response(
        scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id,
        sources_consulted=sources_consulted, abstention_reason="placeholder_dominated",
        clarification_needed=False, clarifying_questions=[], banner_code="insufficient_evidence",
        verification_status=get_verification_status(source_id) if source_id else None, extra={"placeholder_warning": placeholder_warning},
        disclaimer="جميع النصوص النظامية المسترجعة تحتوي على علامات [يحتاج تحقق] تشير إلى معلومات غير مكتملة. لا يمكن إصدار مذكرة قانونية بهذا الدليل. يرجى الاستعانة بمحامٍ مرخّص.",
    )


def _build_statutory_abstain_response(
    *, scenario: str, domain: str, contract_type: Optional[str], source_id: Optional[str],
    sources_consulted: list[dict], prov_meta: dict, amendment_notices: list[dict],
    related_instruments: list[dict], temporal_routing: list[dict],
    coverage_gaps: Optional[list[dict]] = None,
) -> dict:
    not_yet, scope = bool(prov_meta.get("not_yet_effective")), str(prov_meta.get("retrieval_scope") or "")
    code = "not_yet_effective" if not_yet else ("canceled_article" if scope == "canceled_article_notice" else ("amended_base_not_operative" if amendment_notices else "insufficient_evidence"))
    is_generic = code == "insufficient_evidence"
    gaps = _collect_coverage_gaps(source_id, sources_consulted) if coverage_gaps is None else coverage_gaps
    extra: dict = {"instrument_status": prov_meta.get("instrument_status") or "in_force", "not_yet_effective": not_yet, "effective_on_iso": prov_meta.get("effective_on_iso"), "placeholder_warning": prov_meta.get("placeholder_warning")}
    for k, val in (("amendment_notices", amendment_notices), ("related_instruments", related_instruments), ("temporal_routing", temporal_routing), ("coverage_gaps", gaps)):
        if val:
            extra[k] = val
    return _base_abstain_response(
        scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id,
        sources_consulted=sources_consulted, abstention_reason="out_of_scope_no_legal_relevance" if is_generic else code,
        clarification_needed=is_generic, clarifying_questions=[_OUT_OF_SCOPE_CLARIFYING_QUESTION] if is_generic else [],
        banner_code=code, effective_on_iso=prov_meta.get("effective_on_iso"),
        verification_status=get_verification_status(source_id) if source_id else None, extra=extra,
        disclaimer="لا يوجد دليل نظامي كافٍ للحكم المطلوب في المصادر المحددة — وجود دليل استرشادي عام (مهارة) لا يغني عن النص النظامي. يرجى الاستعانة بمحامٍ مرخّص.",
    )


def _render_brief_response(
    *, scenario: str, domain: str, contract_type: Optional[str], source_id: Optional[str],
    evidence_count: int, quotes: list[dict], upcoming_quotes: list[dict], provisions: list[dict],
    risks: list[dict], amendment_notices: list[dict], sources_consulted: list[dict],
    related_instruments: list[dict], temporal_routing: list[dict], prov_meta: dict,
    skill_text: str, clarifying_questions: list[str], coverage_gaps: Optional[list[dict]] = None,
) -> dict:
    """Render all Markdown blocks, trust/freshness signals, and final brief dict."""
    gaps = _collect_coverage_gaps(source_id, sources_consulted) if coverage_gaps is None else coverage_gaps
    eff_iso, eff_note = prov_meta.get("effective_on_iso"), prov_meta.get("effective_note")
    not_yet, scope = bool(prov_meta.get("not_yet_effective")), str(prov_meta.get("retrieval_scope") or "")
    inst_status, placeholder_warning = prov_meta.get("instrument_status") or "in_force", prov_meta.get("placeholder_warning")
    sections_text = "".join(f"\n**{p.get('heading', '').lstrip('#').strip()}**\n{_truncate_clean_markdown(p.get('body') or '', 400)}\n" for p in provisions[:3]) if (not quotes and not upcoming_quotes) else ""
    upcoming_text = ""
    if upcoming_quotes and not quotes:
        eff_suffix = f" (ينفذ في {eff_iso})" if eff_iso else ""
        upcoming_text = f"\n**تنبيه نفاذ مؤجّل{eff_suffix}:** هذا النظام منشور رسميًا لكنه لم يدخل حيّز النفاذ بعد — لا يُستشهد بنصوصه كحكم نافذ حاليًا.\n" + (f"{eff_note}\n" if eff_note else "")
        for q in upcoming_quotes[:2]:
            lbl = q.get("article_label") or ("المادة " + str(q.get("article")))
            upcoming_text += f"\n> **{lbl}** (نص منشور غير نافذ بعد{eff_suffix}):\n" + "\n".join(f"> {ln}" for ln in (q.get("text") or "").splitlines()[:8]) + "\n"
    risks_text = "".join(f"- [{r.get('risk_level', '').upper()}] {_truncate_clean_markdown(r.get('risk_reason') or '', 200)}\n" for r in risks)
    notice_text = ""
    if amendment_notices and not quotes:
        for n in amendment_notices[:2]:
            instruments = ", ".join(f"{i.get('instrument')} ({i.get('date')})" for i in n.get("instruments", []))
            operation, effective = n.get("operation") or "", n.get("effective_on_iso") or n.get("effective_on_hijri") or ""
            cand, hist = n.get("quoted_amendment_candidate") or "", n.get("latest_history_excerpt") or n.get("official_amendment_history") or ""
            notice_text += (
                f"\n**تنبيه تعديل — المادة {n.get('article')} ({n.get('article_label') or ''}) — سجل تعديل رسمي (ليس نصًا موحّدًا):**\n{n.get('warning', '')}\n"
                + (f"العملية الأخيرة: {operation}\n" if operation else "") + (f"النفاذ: {effective}\n" if effective else "")
                + (f"الأدوات: {instruments}\n" if instruments else "") + (f"نص التعديل المرشّح (غير موحّد):\n> {_truncate_clean_markdown(cand, 600)}\n" if cand else (f"> {_truncate_clean_markdown(hist, 600)}\n" if hist else ""))
            )
    sources_text, seen_sources = "", set()
    for item in (quotes or provisions):
        for c in item.get("citations", []):
            url = c.get("url", "")
            if url and url not in seen_sources:
                seen_sources.add(url)
                sources_text += f"- [{c.get('label') or url}]({url})\n"
    if not sources_text:
        for r in risks[:3]:
            reg = r.get("related_regulation", "")
            if reg and reg not in seen_sources:
                seen_sources.add(reg)
                sources_text += f"- {reg}\n"
    sources_block = f"### المصادر والروابط\n{sources_text}" if sources_text else ""
    guidance_md = _render_context_guidance_markdown(related_instruments, temporal_routing, gaps) if (related_instruments or temporal_routing or gaps) else ""
    auth_type = source_authority_type(source_id) if source_id else None
    code = "not_yet_effective" if not_yet else ("canceled_article" if scope == "canceled_article_notice" else ("amended_base_not_operative" if (amendment_notices and not quotes) else ("private_rulebook" if auth_type in ("private_rulebook", "institutional_rules") else ("official_operative" if quotes else "summary_only"))))
    freshness = build_freshness_summary(sources_consulted)
    agg_v = ("verified" if freshness["all_legally_reviewed"] else ("unverified" if any(s["verification_status"] == "unverified" for s in sources_consulted) else sources_consulted[0]["verification_status"])) if sources_consulted else (get_verification_status(source_id) if source_id else "unverified")
    brief_fetched = quotes[0].get("fetched_at") if quotes else (upcoming_quotes[0].get("fetched_at") if upcoming_quotes else None)
    banner_note = f"اقتباس حرفي رسمي من النصوص النافذة (تواريخ السحب: {freshness['oldest_fetched_date']} إلى {freshness['newest_fetched_date']})" if (code == "official_operative" and freshness["oldest_fetched_date"] and freshness["newest_fetched_date"] and not freshness["dates_uniform"]) else None
    banner = build_status_banner(code=code, effective_on_iso=eff_iso, fetched_at=brief_fetched, note_ar=banner_note, verification_status=agg_v)
    trust = build_trust_signals(
        statutory_status_code=banner["code"], statutory_status_label_ar=banner["label_ar"],
        text_origin=TEXT_ORIGIN_OFFICIAL if (quotes or upcoming_quotes) else TEXT_ORIGIN_HAND_WRITTEN,
        verification_status=agg_v, fetched_at=brief_fetched, effective_on_iso=eff_iso, instrument_status=inst_status,
        source_id=source_id or (sources_consulted[0]["source_id"] if sources_consulted else None),
    )
    brief = _assemble_bounded_brief_markdown(
        banner_md=banner["markdown"], scenario=scenario, sections_text=sections_text, quotes=quotes, upcoming_text=upcoming_text,
        notice_text=notice_text, freshness=freshness, guidance_block=f"\n{guidance_md}\n" if guidance_md else "",
        domain=domain, skill_text=skill_text, risks_text=risks_text, sources_block=sources_block, evidence_count=evidence_count, max_chars=_BRIEF_MAX_CHARS,
    )
    response = asdict(LegalBriefResponse(
        scenario=scenario, domain=domain, contract_type=contract_type, source_id=source_id,
        evidence_count=evidence_count, brief=brief, insufficient_evidence=False, quotes=quotes,
        sources_consulted=sources_consulted, freshness_summary=freshness, trust_signals=trust,
        abstention_reason=None, clarification_needed=bool(clarifying_questions), clarifying_questions=clarifying_questions,
    ))
    response.update({"status_banner": banner, "verification_status": agg_v, "review_status_label_ar": review_status_label_ar(agg_v), "coverage_gaps": gaps})
    if source_id or sources_consulted:
        response.update({"instrument_status": inst_status, "not_yet_effective": not_yet, "effective_on_iso": eff_iso, "related_instruments": related_instruments, "temporal_routing": temporal_routing})
    if placeholder_warning:
        response["placeholder_warning"] = placeholder_warning
    if amendment_notices:
        response["amendment_notices"] = amendment_notices
    primary_q = quotes[0] if quotes else (upcoming_quotes[0] if upcoming_quotes else None)
    if primary_q is not None:
        response.update({"text_origin": TEXT_ORIGIN_OFFICIAL, "provenance_level": primary_q.get("provenance_level"), "fetched_at": primary_q.get("fetched_at")})
    else:
        response.update({"text_origin": TEXT_ORIGIN_HAND_WRITTEN, "provenance_level": PROVENANCE_LINKED_DOCUMENT if any(p.get("citations") for p in provisions) else PROVENANCE_UNLINKED, "fetched_at": None})
    response["disclaimer"] = DISCLAIMER
    return response
