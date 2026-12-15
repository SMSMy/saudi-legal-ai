"""
_brief.py — Multi-source legal brief orchestrator (skill + provisions + risks).

Internal module — public callers should import `build_legal_brief` from
`saudi_legal_mcp.tools.reasoning`.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Callable, Optional

from saudi_legal_mcp.tools._notices import _render_context_guidance_markdown
from saudi_legal_mcp.tools._summary_search import _extract_relevant_skill_excerpt
from saudi_legal_mcp.tools.catalog import (
    paired_instruments,
    source_authority_type,
    temporal_routing_rules,
)
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    PROVENANCE_LINKED_DOCUMENT,
    PROVENANCE_UNLINKED,
    TEXT_ORIGIN_HAND_WRITTEN,
    TEXT_ORIGIN_OFFICIAL,
    build_status_banner,
)
from saudi_legal_mcp.tools.schemas import LegalBriefResponse
from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD, find_risks
from saudi_legal_mcp.tools.skills import read_skill

_BRIEF_MAX_CHARS = 4000


def assemble_legal_brief(
    scenario: str,
    domain: str,
    contract_type: Optional[str] = None,
    source_id: Optional[str] = None,
    *,
    as_of: Optional[str] = None,
    search_fn: Callable[..., dict],
    score_section_fn: Optional[Callable[[dict, list[str]], int]] = None,
) -> dict:
    """Orchestrate a brief from skill + provisions + risks.

    When a verbatim corpus answers, the brief carries the official quote and
    its link; the summary is not substituted for the quote.
    """
    evidence_parts: list[str] = []

    skill_result = read_skill(domain, include_content=True)
    skill_summary: str = ""
    skill_excerpt: str = ""
    if isinstance(skill_result, dict) and not skill_result.get("error"):
        full_skill = skill_result.get("content") or ""
        # Plan 4.1: relevant section, not the first 800 chars of header.
        skill_excerpt = _extract_relevant_skill_excerpt(
            full_skill, scenario, budget=400, score_section_fn=score_section_fn
        )
        skill_summary = full_skill[:800]
        if skill_excerpt or skill_summary:
            evidence_parts.append(f"[skill:{domain}]")

    provisions: list[dict] = []
    quotes: list[dict] = []
    upcoming_quotes: list[dict] = []
    amendment_notices: list[dict] = []
    prov_placeholder_warning: Optional[str] = None
    prov_placeholder_dominated: bool = False
    prov_raw_count: int = 0
    prov_insufficient: bool = False
    prov_not_yet_effective: bool = False
    prov_instrument_status: Optional[str] = None
    prov_effective_on_iso: Optional[str] = None
    prov_effective_note: Optional[str] = None
    prov_retrieval_scope: str = ""
    related_instruments: list[dict] = paired_instruments(source_id) if source_id else []
    temporal_routing: list[dict] = temporal_routing_rules(source_id) if source_id else []
    if source_id:
        prov_result = search_fn(
            scenario,
            source_id,
            apply_confidence_gate=False,
            prefer_corpus=True,
            as_of=as_of,
        )
        prov_not_yet_effective = bool(prov_result.get("not_yet_effective"))
        prov_instrument_status = prov_result.get("instrument_status")
        prov_effective_on_iso = prov_result.get("effective_on_iso")
        prov_effective_note = prov_result.get("effective_note")
        prov_retrieval_scope = str(prov_result.get("retrieval_scope") or "")
        if prov_result.get("insufficient_evidence"):
            prov_insufficient = True
        # Amendment notices ride along (summary or stale-fallback paths).
        amendment_notices = list(prov_result.get("amendment_notices", []))
        if not prov_result.get("insufficient_evidence"):
            raw_sections = prov_result.get("matched_sections", [])
            prov_raw_count = len(raw_sections)
            provisions = list(raw_sections)
            # Defense in depth: drop any stale base text or not-yet-effective
            # quote from operative `quotes`.
            raw_quotes = list(prov_result.get("quotes", []))
            quotes = [
                q for q in raw_quotes
                if q.get("status") != "canceled"
                and q.get("text_status", "operative") == "operative"
                and q.get("is_operative", True) is not False
                and not q.get("not_yet_effective")
            ]
            upcoming_quotes = [q for q in raw_quotes if q.get("not_yet_effective")]
            prov_placeholder_warning = prov_result.get("placeholder_warning")
            prov_placeholder_dominated = prov_result.get("placeholder_dominated", False)
            for p in provisions:
                evidence_parts.append(f"[provision:{source_id}:{p.get('heading','')}]")

    risks: list[dict] = []
    if contract_type:
        risk_result = find_risks(contract_type=contract_type)
        raw_risks = risk_result.get("risks", [])
        resp_confidence = risk_result.get("match_confidence")
        confidence_ok = (
            resp_confidence is None
            or resp_confidence >= MATCH_CONFIDENCE_THRESHOLD
        )
        if confidence_ok:
            for r in raw_risks[:3]:
                reg = r.get("related_regulation", "")
                if reg:
                    evidence_parts.append(f"[risk:{contract_type}]")
            risks = raw_risks[:3]

    if not evidence_parts:
        return {
            "scenario": scenario,
            "domain": domain,
            "insufficient_evidence": True,
            "brief": None,
            "status_banner": build_status_banner(code="insufficient_evidence"),
            "disclaimer": "لا يوجد دليل كافٍ لإصدار مذكرة قانونية. يرجى الاستعانة بمحامٍ مرخّص.",
        }

    has_data = prov_raw_count > 0 or bool(risks)
    data_all_placeholder = (
        prov_raw_count > 0
        and prov_placeholder_dominated
        and not bool(risks)
    )
    if has_data and data_all_placeholder:
        return {
            "scenario": scenario,
            "domain": domain,
            "contract_type": contract_type,
            "source_id": source_id,
            "insufficient_evidence": True,
            "brief": None,
            "status_banner": build_status_banner(code="insufficient_evidence"),
            "placeholder_warning": prov_placeholder_warning,
            "disclaimer": (
                "جميع النصوص النظامية المسترجعة تحتوي على علامات [يحتاج تحقق] "
                "تشير إلى معلومات غير مكتملة. لا يمكن إصدار مذكرة قانونية بهذا "
                "الدليل. يرجى الاستعانة بمحامٍ مرخّص."
            ),
        }

    # Plan 4.2 abstention gate: a skill alone never cancels a statutory
    # insufficient_evidence.  When a source was requested but yielded no
    # usable provisions/quotes and there are no risks, abstain explicitly
    # instead of filling the brief with generic skill text.
    if source_id and (prov_insufficient or (prov_raw_count > 0 and not quotes and not provisions)) and not risks:
        if prov_insufficient or not provisions:
            abstain_code = (
                "not_yet_effective"
                if prov_not_yet_effective
                else (
                    "canceled_article"
                    if prov_retrieval_scope == "canceled_article_notice"
                    else (
                        "amended_base_not_operative"
                        if amendment_notices
                        else "insufficient_evidence"
                    )
                )
            )
            abstain_resp = {
                "scenario": scenario,
                "domain": domain,
                "contract_type": contract_type,
                "source_id": source_id,
                "insufficient_evidence": True,
                "brief": None,
                "instrument_status": prov_instrument_status or "in_force",
                "not_yet_effective": prov_not_yet_effective,
                "effective_on_iso": prov_effective_on_iso,
                "status_banner": build_status_banner(
                    code=abstain_code,
                    effective_on_iso=prov_effective_on_iso,
                ),
                "placeholder_warning": prov_placeholder_warning,
                "disclaimer": (
                    "لا يوجد دليل نظامي كافٍ للحكم المطلوب في المصدر المحدد — "
                    "وجود دليل استرشادي عام (مهارة) لا يغني عن النص النظامي. "
                    "يرجى الاستعانة بمحامٍ مرخّص."
                ),
            }
            if amendment_notices:
                abstain_resp["amendment_notices"] = amendment_notices
            if related_instruments:
                abstain_resp["related_instruments"] = related_instruments
            if temporal_routing:
                abstain_resp["temporal_routing"] = temporal_routing
            return abstain_resp

    sections_text = ""
    if not quotes and not upcoming_quotes:
        for p in provisions[:3]:
            clean_heading = p.get("heading", "").lstrip("#").strip()
            sections_text += f"\n**{clean_heading}**\n{p.get('body','')[:400]}\n"

    upcoming_text = ""
    if upcoming_quotes and not quotes:
        eff_suffix = f" (ينفذ في {prov_effective_on_iso})" if prov_effective_on_iso else ""
        upcoming_text += (
            f"\n**تنبيه نفاذ مؤجّل{eff_suffix}:** هذا النظام منشور رسميًا لكنه لم يدخل "
            f"حيّز النفاذ بعد — لا يُستشهد بنصوصه كحكم نافذ حاليًا.\n"
        )
        if prov_effective_note:
            upcoming_text += f"{prov_effective_note}\n"
        for q in upcoming_quotes[:2]:
            upcoming_text += (
                f"\n> **{q.get('article_label') or 'المادة ' + str(q.get('article'))}** "
                f"(نص منشور غير نافذ بعد{eff_suffix}):\n"
                + "\n".join(f"> {line}" for line in (q.get("text") or "").splitlines()[:8])
                + "\n"
            )

    quotes_text = ""
    if quotes:
        for q in quotes[:3]:
            sources = "، ".join(
                f"[{c['label']}]({c['url']})" for c in q.get("citations", [])
            )
            status = q.get("status", "in_force")
            instrument = q.get("instrument") or ""
            fetched = q.get("fetched_at") or ""
            meta = " | ".join(part for part in [
                f"الحالة: {status}",
                f"الأداة: {instrument}" if instrument else "",
                f"السريان/السحب: {fetched[:10]}" if fetched else "",
            ] if part)
            quotes_text += (
                f"\n> **{q.get('article_label') or 'المادة ' + str(q.get('article'))}** — "
                f"اقتباس رسمي حرفي.\n"
                f"> ({meta})\n>\n"
                + "\n".join(f"> {line}" for line in (q.get("text") or "").splitlines()[:12])
                + f"\n>\n> {sources}\n"
            )

    risks_text = ""
    for r in risks:
        risks_text += f"- [{r.get('risk_level','').upper()}] {r.get('risk_reason','')[:200]}\n"

    notice_text = ""
    if amendment_notices and not quotes:
        for n in amendment_notices[:2]:
            instruments = ", ".join(
                f"{i.get('instrument')} ({i.get('date')})"
                for i in n.get("instruments", [])
            )
            operation = n.get("operation") or ""
            effective = n.get("effective_on_iso") or n.get("effective_on_hijri") or ""
            candidate = n.get("quoted_amendment_candidate") or ""
            hist_text = n.get("official_amendment_history") or n.get("latest_history_excerpt") or ""
            notice_text += (
                f"\n**تنبيه تعديل — المادة {n.get('article')} "
                f"({n.get('article_label') or ''}) — سجل تعديل رسمي (ليس نصًا موحّدًا):**\n"
                f"{n.get('warning', '')}\n"
                + (f"العملية الأخيرة: {operation}\n" if operation else "")
                + (f"النفاذ: {effective}\n" if effective else "")
                + (f"الأدوات: {instruments}\n" if instruments else "")
                + (
                    f"نص التعديل المرشّح (غير موحّد):\n> {candidate[:600]}\n"
                    if candidate
                    else (f"> {hist_text[:600]}\n" if hist_text else "")
                )
            )

    sources_text = ""
    seen_sources: set[str] = set()
    for p in provisions:
        for c in p.get("citations", []):
            url = c.get("url", "")
            if url and url not in seen_sources:
                seen_sources.add(url)
                label = c.get("label") or url
                sources_text += f"- [{label}]({url})\n"
    if not sources_text:
        for r in risks[:3]:
            reg = r.get("related_regulation", "")
            if reg and reg not in seen_sources:
                seen_sources.add(reg)
                sources_text += f"- {reg}\n"

    sources_block = ""
    if sources_text:
        sources_block = f"\n### المصادر والروابط\n{sources_text}\n"

    guidance_block = ""
    if related_instruments or temporal_routing:
        guidance_md = _render_context_guidance_markdown(related_instruments, temporal_routing)
        if guidance_md:
            guidance_block = f"\n{guidance_md}\n"

    brief_auth_type = source_authority_type(source_id) if source_id else None
    if prov_not_yet_effective:
        brief_banner_code = "not_yet_effective"
    elif prov_retrieval_scope == "canceled_article_notice":
        brief_banner_code = "canceled_article"
    elif amendment_notices and not quotes:
        brief_banner_code = "amended_base_not_operative"
    elif brief_auth_type in ("private_rulebook", "institutional_rules"):
        brief_banner_code = "private_rulebook"
    elif quotes:
        brief_banner_code = "official_operative"
    else:
        brief_banner_code = "summary_only"

    brief_fetched = (
        quotes[0].get("fetched_at")
        if quotes
        else (upcoming_quotes[0].get("fetched_at") if upcoming_quotes else None)
    )
    brief_banner = build_status_banner(
        code=brief_banner_code,
        effective_on_iso=prov_effective_on_iso,
        fetched_at=brief_fetched,
    )

    brief = (
        f"{brief_banner['markdown']}\n\n"
        f"## مذكرة قانونية مختصرة\n"
        f"**السيناريو:** {scenario}\n\n"
        f"### النصوص النظامية ذات الصلة\n{sections_text}\n"
        f"{quotes_text}"
        f"{upcoming_text}"
        f"{notice_text}"
        f"{guidance_block}"
        f"### السياق المجالي ({domain})\n{(skill_excerpt or skill_summary)[:400]}\n\n"
        f"### المخاطر التعاقدية\n{risks_text}\n"
        f"{sources_block}"
        f"\n*الأدلة المستخدمة: {len(evidence_parts)} مصدر(اً)*"
    )[:_BRIEF_MAX_CHARS]

    response = asdict(LegalBriefResponse(
        scenario=scenario,
        domain=domain,
        contract_type=contract_type,
        source_id=source_id,
        evidence_count=len(evidence_parts),
        brief=brief,
        insufficient_evidence=False,
    ))
    response["status_banner"] = brief_banner
    if source_id:
        response["instrument_status"] = prov_instrument_status or "in_force"
        response["not_yet_effective"] = prov_not_yet_effective
        response["effective_on_iso"] = prov_effective_on_iso
        response["related_instruments"] = related_instruments
        response["temporal_routing"] = temporal_routing
    if prov_placeholder_warning:
        response["placeholder_warning"] = prov_placeholder_warning
    if amendment_notices:
        response["amendment_notices"] = amendment_notices
    if quotes:
        response["text_origin"] = TEXT_ORIGIN_OFFICIAL
        response["provenance_level"] = quotes[0].get("provenance_level")
        response["fetched_at"] = quotes[0].get("fetched_at")
    elif upcoming_quotes:
        response["text_origin"] = TEXT_ORIGIN_OFFICIAL
        response["provenance_level"] = upcoming_quotes[0].get("provenance_level")
        response["fetched_at"] = upcoming_quotes[0].get("fetched_at")
    else:
        response["text_origin"] = TEXT_ORIGIN_HAND_WRITTEN
        response["provenance_level"] = PROVENANCE_LINKED_DOCUMENT if any(
            p.get("citations") for p in provisions
        ) else PROVENANCE_UNLINKED
        response["fetched_at"] = None
    response["disclaimer"] = DISCLAIMER
    return response
