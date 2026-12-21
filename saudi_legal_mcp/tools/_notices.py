"""
_notices.py — Phase 1 status banners, cancellation notices, BOE amendment
records (explicitly labeled non-consolidated), and paired/temporal guidance
callouts for `reasoning.py` and `_brief.py`.

Internal module — public callers should import from
`saudi_legal_mcp.tools.reasoning`.
"""
from __future__ import annotations

import re
from typing import Optional

from saudi_legal_mcp.tools.catalog import (
    browser_optional_guidance,
    coverage_gaps_for_source,
    get_catalog_entry,
    paired_instruments,
    source_authority_type,
    temporal_routing_rules,
)
from saudi_legal_mcp.tools.change_detection import is_repealed_by_latest_amendment
from saudi_legal_mcp.tools.manifests import get_verification_status
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    TEXT_ORIGIN_HAND_WRITTEN,
    TEXT_ORIGIN_OFFICIAL,
    build_freshness_summary,
    build_status_banner,
    build_trust_signals,
    review_status_label_ar,
    sanitize_user_facing_text,
    truncate_clean_markdown,
)
from saudi_legal_mcp.tools.schemas import human_status

_AMENDMENT_NON_CONSOLIDATED_LABEL = "سجل تعديل رسمي (هيئة الخبراء) — ليس نصًا موحّدًا"
_CONSOLIDATION_STATUS_LABELS_AR: dict[str, str] = {
    "needs_review": "بانتظار المراجعة البشرية",
    "failed": "تعذّر الدمج الآلي",
    "not_required": "لا يتطلب دمجًا",
}
_QUOTED_CANDIDATE_NOTE = (
    "نص تعديل مستخرج آليًا بين علامتي اقتباس من سجل هيئة الخبراء — "
    "مرشّح للمراجعة البشرية وليس نصًا موحّدًا معتمدًا للاقتباس الرسمي."
)
# Split multi-amendment BOE histories on article-heading boundaries, including
# compound ordinal labels such as «المادة الثالثة والخمسون : - صدر...» (which
# a single-token `\S+` pattern misses, causing the latest excerpt to start
# from an older superseded decree).
_HISTORY_SEGMENT_SPLIT_RE = re.compile(
    r"(?=المادة\s+(?![^.:\n]{0,60}?(?:على النحو|النص الآتي|بهذه|بهذا))"
    r"[^:\-\n]{1,60}?\s*[:\-]\s*"
    r"(?:-|تم|صدر|عُ|عد|أض|أع|إض|إح|جر|كما|ألغ|حُ|تعديل|إضافة|حذف))"
)


def _enrich_related_instruments(related: list[dict]) -> list[dict]:
    """Attach live freshness (`fetched_date`) and legal-review status labels
    to each paired instrument so multi-instrument comparisons stay uniform."""
    if not related:
        return []
    from saudi_legal_mcp.tools.corpus import corpus_stats, source_effective_status

    enriched: list[dict] = []
    for item in related:
        row = dict(item)
        sid = str(row.get("runtime_source_id") or row.get("document_id") or "").strip()
        if sid:
            stats = corpus_stats(sid)
            eff = source_effective_status(sid)
            v_status = get_verification_status(sid)
            fa = stats.get("fetched_at")
            row["fetched_at"] = fa
            row["fetched_date"] = (str(fa)[:10] if fa else None) or None
            row["instrument_status"] = row.get("instrument_status") or eff.get("instrument_status")
            row["verification_status"] = v_status
            row["review_status_label_ar"] = review_status_label_ar(v_status)
        enriched.append(row)
    return enriched


def _render_context_guidance_markdown(
    related: list[dict],
    temporal: list[dict],
    coverage_gaps: Optional[list[dict]] = None,
) -> str:
    """Render concise Markdown callouts for paired instruments, temporal routing, and coverage gaps."""
    blocks: list[str] = []
    if related:
        lines = ["### صكوك مقترنة (يُراجع النظام مع لائحته/مقابلاته)"]
        for item in related:
            sid = item.get("runtime_source_id") or item.get("document_id")
            title = item.get("title_ar") or sid
            note = (item.get("note_ar") or "").strip()
            meta_parts: list[str] = []
            if item.get("fetched_date"):
                meta_parts.append(f"تاريخ السحب: {item['fetched_date']}")
            if item.get("review_status_label_ar"):
                meta_parts.append(f"المراجعة القانونية: {item['review_status_label_ar']}")
            meta_suffix = f" ({' | '.join(meta_parts)})" if meta_parts else ""
            lines.append(
                f"- **{title}** (`{sid}`){meta_suffix}: {note}"
                if note
                else f"- **{title}** (`{sid}`){meta_suffix}"
            )
        blocks.append("\n".join(lines))
    if temporal:
        lines = ["### التوجيه الزمني (سريان النظام)"]
        for rule in temporal:
            title = rule.get("title_ar") or rule.get("rule_id")
            cutoff = rule.get("cutoff_iso") or ""
            rule_ar = (rule.get("rule_ar") or "").strip()
            prefix = f"**{title}** (حد الفصل: {cutoff}): " if cutoff else f"**{title}**: "
            lines.append(f"- {prefix}{rule_ar}")
        blocks.append("\n".join(lines))
    if coverage_gaps:
        lines = ["### فجوات التغطية المعروفة (نصوص مرتبطة غير مسحوبة محليًا)"]
        for gap in coverage_gaps:
            gid = gap.get("gap_id") or ""
            title = gap.get("title_ar") or gid
            note = (gap.get("note") or "").strip()
            lines.append(
                f"- **{title}** (`{gid}`): {note}" if note else f"- **{title}** (`{gid}`)"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _insert_before_disclaimer(markdown: str, addition: str) -> str:
    """Insert a Markdown section right before the final disclaimer line."""
    if not addition:
        return markdown
    marker = "**إخلاء المسؤولية:**"
    idx = markdown.rfind(marker)
    if idx != -1:
        head = markdown[:idx].rstrip()
        tail = markdown[idx:]
        return f"{head}\n\n{addition}\n\n{tail}"
    return f"{markdown.rstrip()}\n\n{addition}"


def _derive_provision_status_banner(response: dict, source_id: str) -> dict:
    """Derive the upfront Phase 1 `status_banner` for a provision search result,
    surfacing BOTH statutory text status and human legal review status."""
    scope = response.get("retrieval_scope") or ""
    eff_iso = response.get("effective_on_iso")
    fetched_at = response.get("fetched_at")
    auth_type = source_authority_type(source_id)
    v_status = get_verification_status(source_id)

    if response.get("not_yet_effective") or scope in (
        "upcoming_not_yet_effective",
        "not_yet_effective_blocked",
    ):
        note = (
            f"طُلب الاقتصار على النصوص النافذة حاليًا (require_in_force=True)؛ "
            f"ينفذ هذا النظام في {eff_iso or 'تاريخ لاحق'}"
            if scope == "not_yet_effective_blocked"
            else None
        )
        return build_status_banner(
            code="not_yet_effective",
            effective_on_iso=eff_iso,
            fetched_at=fetched_at,
            note_ar=note,
            verification_status=v_status,
        )
    if scope == "canceled_article_notice":
        return build_status_banner(
            code="canceled_article",
            effective_on_iso=eff_iso,
            fetched_at=fetched_at,
            verification_status=v_status,
        )
    if scope in ("summary_after_stale_fallback", "direct_article_amended_not_operative"):
        return build_status_banner(
            code="amended_base_not_operative",
            effective_on_iso=eff_iso,
            fetched_at=fetched_at,
            verification_status=v_status,
        )
    if response.get("insufficient_evidence"):
        return build_status_banner(
            code="insufficient_evidence",
            effective_on_iso=eff_iso,
            fetched_at=fetched_at,
            verification_status=v_status,
        )
    if auth_type in ("private_rulebook", "institutional_rules"):
        return build_status_banner(
            code="private_rulebook",
            effective_on_iso=eff_iso,
            fetched_at=fetched_at,
            verification_status=v_status,
        )
    quotes = response.get("quotes") or []
    if quotes and response.get("text_origin") == TEXT_ORIGIN_OFFICIAL:
        extra_note = None
        if response.get("amendment_notices") or response.get("canceled_notices"):
            day = (fetched_at or "")[:10]
            day_str = f" (تاريخ السحب: {day})" if day else ""
            extra_note = (
                f"اقتباس حرفي رسمي من النص النافذ{day_str}، مع تنبيه مصاحب "
                "لمادة معدّلة أو ملغاة ضمن نفس الاستعلام"
            )
        return build_status_banner(
            code="official_operative",
            effective_on_iso=eff_iso,
            fetched_at=fetched_at,
            note_ar=extra_note,
            verification_status=v_status,
        )
    return build_status_banner(
        code="summary_only",
        effective_on_iso=eff_iso,
        fetched_at=fetched_at,
        verification_status=v_status,
    )


def _finalize_provision_response(response: dict, source_id: str) -> dict:
    """Attach structured catalog guidance (`related_instruments`,
    `temporal_routing`), unified `trust_signals` & `freshness_summary`, and
    upfront `status_banner` to every `search_legal_provision` response."""
    related = _enrich_related_instruments(paired_instruments(source_id))
    temporal = temporal_routing_rules(source_id)
    coverage_gaps = coverage_gaps_for_source(source_id)
    banner = _derive_provision_status_banner(response, source_id)
    v_status = get_verification_status(source_id)
    text_origin = response.get("text_origin") or TEXT_ORIGIN_HAND_WRITTEN
    fetched_at = response.get("fetched_at")
    eff_iso = response.get("effective_on_iso")
    inst_status = response.get("instrument_status") or "in_force"

    trust = build_trust_signals(
        statutory_status_code=banner["code"],
        statutory_status_label_ar=banner["label_ar"],
        text_origin=text_origin,
        verification_status=v_status,
        fetched_at=fetched_at,
        effective_on_iso=eff_iso,
        instrument_status=inst_status,
        source_id=source_id,
    )
    entry = get_catalog_entry(source_id) or {}
    doc_ref = response.get("source_document") or {}
    freshness = build_freshness_summary([
        {
            "source_id": source_id,
            "title_ar": entry.get("title_ar") or source_id,
            "text_origin": text_origin,
            "instrument_status": inst_status,
            "fetched_at": fetched_at,
            "verification_status": v_status,
            "quotes_count": len(response.get("quotes") or []),
            "document_url": doc_ref.get("url"),
        }
    ])

    response["status_banner"] = banner
    response["verification_status"] = v_status
    response["verification_status_explanation"] = human_status(v_status)
    response["review_status_label_ar"] = review_status_label_ar(v_status)
    response["trust_signals"] = trust
    response["freshness_summary"] = freshness
    response["related_instruments"] = related
    response["temporal_routing"] = temporal
    response["coverage_gaps"] = coverage_gaps

    md = response.get("answer_markdown")
    if isinstance(md, str) and md.strip():
        guidance_md = _render_context_guidance_markdown(related, temporal, coverage_gaps)
        if guidance_md:
            md = _insert_before_disclaimer(md, guidance_md)
        md = _insert_before_disclaimer(md, trust["summary_markdown"])
        response["answer_markdown"] = sanitize_user_facing_text(
            f"{banner['markdown']}\n\n{md}"
        )
    return response


def _build_canceled_notices(articles: list[dict]) -> list[dict]:
    """Build structured D-025 cancellation notices for both CSS-canceled and
    popup-repealed articles, including `article_id` for multi-file sources
    (e.g. `pdpl/art-32` canceled while `pdpl-exec-regulations/art-32` is operative)."""
    notices: list[dict] = []
    for a in articles:
        num = str(a.get("article", ""))
        art_id = a.get("id")
        if a.get("status") == "canceled":
            notices.append({
                "article": num,
                "article_id": art_id,
                "article_label": a.get("article_label"),
                "status": "canceled",
                "text_status": "canceled",
                "quote_policy": "historical_only",
                "cancellation_signal": "css_or_inline_status",
                "warning": (
                    f"المادة {num} ملغاة في النص الرسمي المسحوب "
                    "ولا تُقتبس كحكم نافذ (D-025)."
                ),
            })
        else:
            meta_notice = _amendment_notice(a)
            inst = meta_notice.get("instrument") or ""
            eff = meta_notice.get("effective_on_hijri") or ""
            inst_clause = f" بموجب ({inst})" if inst else ""
            eff_clause = f" بتاريخ {eff}هـ" if eff else ""
            notices.append({
                "article": num,
                "article_id": art_id,
                "article_label": a.get("article_label"),
                "status": "canceled",
                "raw_status": a.get("status"),
                "text_status": a.get("text_status"),
                "quote_policy": "historical_only",
                "cancellation_signal": "popup_repeal",
                "instrument": inst,
                "effective_on_hijri": eff,
                "effective_on_iso": meta_notice.get("effective_on_iso") or "",
                "latest_history_excerpt": meta_notice.get("latest_history_excerpt"),
                "warning": (
                    f"المادة {num} أُلغيت/حُذفت{inst_clause}{eff_clause} "
                    "وفق سجل تعديلات هيئة الخبراء ولا تُقتبس كحكم نافذ (D-025)."
                ),
            })
    return notices


def _amendment_notice(article: dict) -> dict:
    """Phase 1 transparent notice for a stale BOE row (`base_not_operative`).

    Never quotes the old base text as operative.  Instead, surfaces:
      - structured latest operation metadata (`operation`, `instrument`, dates)
      - the FULL official BOE `amendment_history` text (`official_amendment_history`)
        explicitly labeled non-consolidated (`is_consolidated: False`)
      - any validated article-scope replacement candidate (`quoted_amendment_candidate`)
        strictly inside `amendment_notices[]` (NEVER in `quotes[]`)
      - official BOE source/article URLs for verification.
    """
    history = (article.get("amendment_history") or "").strip()
    segments = [
        part.strip()
        for part in _HISTORY_SEGMENT_SPLIT_RE.split(history)
        if part.strip()
    ]
    latest = segments[-1] if segments else history
    latest = truncate_clean_markdown(latest, 600)
    number = str(article.get("article", ""))

    operation: Optional[str] = None
    instrument = ""
    effective_hijri = ""
    effective_iso = ""
    ops = [o for o in (article.get("amendments") or []) if o.get("op_id")]
    if ops:
        try:
            from saudi_legal_mcp.tools.amendments import sort_key as _op_sort
            from saudi_legal_mcp.tools.amendments import summarize_operation as _op_summary
        except ImportError:  # pragma: no cover - same package, defensive
            _op_sort = None  # type: ignore[assignment]
            _op_summary = None  # type: ignore[assignment]
        if _op_sort is not None and _op_summary is not None:
            latest_op = sorted(ops, key=_op_sort)[-1]
            operation = _op_summary(latest_op)
            instrument = latest_op.get("instrument") or ""
            effective_hijri = latest_op.get("effective_on_hijri") or ""
            effective_iso = latest_op.get("effective_on_iso") or ""

    repealed_by_popup = is_repealed_by_latest_amendment(article)
    if repealed_by_popup:
        inst_clause = f" بموجب ({instrument})" if instrument else ""
        eff_clause = f" بتاريخ {effective_hijri}هـ" if effective_hijri else ""
        warning = (
            f"المادة {number} أُلغيت/حُذفت{inst_clause}{eff_clause} وفق سجل "
            "تعديلات هيئة الخبراء — النص القديم لا يُقتبس كحكم نافذ (D-025)."
        )
    else:
        warning = (
            f"المادة {number} معدّلة وسجل تعديلها أحدث من النص الأساسي المسحوب — "
            "النص القديم لا يُقتبس كنافذ. يُعرض أدناه سجل التعديل الرسمي من "
            "هيئة الخبراء (ليس نصًا موحّدًا) مع الإشارة إلى الملخص البشري."
        )

    corpus = article.get("_corpus") or {}
    candidate = (article.get("consolidated_text") or "").strip() or None

    return {
        "article": number,
        "article_id": article.get("id"),
        "article_label": article.get("article_label"),
        "status": article.get("status"),
        "text_status": article.get("text_status"),
        "is_repealed": repealed_by_popup,
        "is_consolidated": False,
        "amendment_text_label": _AMENDMENT_NON_CONSOLIDATED_LABEL,
        "consolidation_status": article.get("consolidation_status") or "needs_review",
        "consolidation_method": article.get("consolidation_method"),
        "instruments": article.get("amendment_instruments", []),
        "operation": operation,
        "instrument": instrument,
        "effective_on_hijri": effective_hijri,
        "effective_on_iso": effective_iso,
        "latest_history_excerpt": latest,
        "official_amendment_history": history,
        "quoted_amendment_candidate": candidate,
        "quoted_amendment_note": _QUOTED_CANDIDATE_NOTE if candidate else None,
        "source_document_url": article.get("document_url") or corpus.get("document_url"),
        "article_url": article.get("article_url"),
        "warning": warning,
    }


def _render_amendment_notices_markdown(notices: list[dict]) -> str:
    """Render official BOE amendment records cleanly labeled non-consolidated.

    v0.8.6: only the latest amendment (`quoted_amendment_candidate` and/or
    `latest_history_excerpt`) is rendered in `answer_markdown` so superseded
    older texts (e.g. Labor Art 53 M/46 «تسعين يوماً» before M/44 «مائة
    وثمانين يوماً») never confuse readers; the full raw history remains in
    the structured `official_amendment_history` JSON field only."""
    if not notices:
        return ""
    blocks: list[str] = ["### سجل التعديل الرسمي (ليس نصًا موحّدًا)"]
    for n in notices:
        art_label = n.get("article_label") or f"المادة {n.get('article')}"
        label = n.get("amendment_text_label") or _AMENDMENT_NON_CONSOLIDATED_LABEL
        lines = [f"#### {art_label} — {label}"]
        if n.get("warning"):
            lines.append(str(n["warning"]))
        meta_parts: list[str] = []
        if n.get("operation"):
            meta_parts.append(f"العملية الأخيرة: {n['operation']}")
        if n.get("instrument"):
            meta_parts.append(f"الأداة: {n['instrument']}")
        eff = n.get("effective_on_iso") or n.get("effective_on_hijri")
        if eff:
            meta_parts.append(f"النفاذ: {eff}")
        if meta_parts:
            lines.append("**" + " | ".join(meta_parts) + "**")
        candidate = n.get("quoted_amendment_candidate")
        if candidate:
            cons_status = str(n.get("consolidation_status") or "needs_review")
            cons_label = _CONSOLIDATION_STATUS_LABELS_AR.get(
                cons_status, "بانتظار المراجعة البشرية"
            )
            lines.append(
                f"**نص التعديل المقتبس (مرشّح غير موحّد — {cons_label}):**\n"
                + "\n".join(f"> {ln}" if ln else ">" for ln in candidate.splitlines())
                + f"\n*{n.get('quoted_amendment_note') or _QUOTED_CANDIDATE_NOTE}*"
            )
        latest_hist = (
            n.get("latest_history_excerpt")
            or n.get("official_amendment_history")
            or ""
        ).strip()
        if latest_hist:
            lines.append(
                "**التعديل الأحدث في سجل هيئة الخبراء (ليس نصًا موحّدًا):**\n"
                + "\n".join(f"> {ln}" if ln else ">" for ln in latest_hist.splitlines())
            )
        links: list[str] = []
        if n.get("article_url"):
            links.append(f"- [رابط المادة في هيئة الخبراء]({n['article_url']})")
        if n.get("source_document_url"):
            links.append(f"- [وثيقة النظام الرسمية]({n['source_document_url']})")
        if links:
            lines.append("\n".join(links))
        blocks.append("\n\n".join(p for p in lines if p))
    return "\n\n".join(blocks)


def _build_canceled_article_response(
    *,
    source_id: str,
    query: str,
    canceled_articles: list[dict],
    env: dict,
) -> dict:
    """Build a fail-closed response when an explicit query hits ONLY canceled articles."""
    canceled_notices = _build_canceled_notices(canceled_articles)
    notice_lines = "\n".join(f"- {n['warning']}" for n in canceled_notices)
    doc = env.get("source_document")
    doc_line = (
        f"\n\n**المصدر الرسمي:** [{doc['label']}]({doc['url']})"
        if doc and doc.get("url")
        else ""
    )
    canceled_res = {
        "source_id": source_id,
        "query": query,
        "matched_sections": [],
        "total_matched": 0,
        "insufficient_evidence": True,
        "placeholder_warning": None,
        "placeholder_dominated": False,
        "citation_note": None,
        "excluded_low_confidence_count": 0,
        "retrieval_scope": "canceled_article_notice",
        "canceled_notices": canceled_notices,
        "amendment_notices": [],
        **env,
        "answer_markdown": (
            f"## تنبيه مادة ملغاة — {source_id}\n\n"
            f"{notice_lines}{doc_line}\n\n"
            f"**إخلاء المسؤولية:** {DISCLAIMER}"
        ),
        "agent_retrieval_mode": browser_optional_guidance(
            source_id,
            has_verbatim_quotes=False,
            insufficient_evidence=True,
            stale_fallback=False,
        ),
    }
    return _finalize_provision_response(canceled_res, source_id)


def _build_article_not_found_response(
    *,
    source_id: str,
    query: str,
    requested_numbers: list[str],
    total_articles: int,
    env: dict,
) -> dict:
    """Fail closed when the user explicitly requests article number(s) that do
    not exist anywhere in the local official corpus for `source_id`."""
    nums_display = "، ".join(requested_numbers)
    doc = env.get("source_document")
    doc_line = (
        f"\n\n**المصدر الرسمي:** [{doc['label']}]({doc['url']})"
        if doc and doc.get("url")
        else ""
    )
    not_found_res = {
        "source_id": source_id,
        "query": query,
        "matched_sections": [],
        "total_matched": 0,
        "insufficient_evidence": True,
        "placeholder_warning": None,
        "placeholder_dominated": False,
        "citation_note": None,
        "excluded_low_confidence_count": 0,
        "retrieval_scope": "article_not_found",
        "requested_articles": requested_numbers,
        "amendment_notices": [],
        **env,
        "answer_markdown": (
            f"## تنبيه: رقم المادة غير موجود — {source_id}\n\n"
            f"المادة المطلوبة ({nums_display}) غير موجودة في المتن الرسمي المحلي "
            f"لمصدر `{source_id}` (إجمالي المواد المسحوبة: {total_articles} مادة). "
            f"تحقّق من رقم المادة أو من الصك النظامي الصحيح قبل الاستشهاد."
            f"{doc_line}\n\n**إخلاء المسؤولية:** {DISCLAIMER}"
        ),
        "agent_retrieval_mode": browser_optional_guidance(
            source_id,
            has_verbatim_quotes=False,
            insufficient_evidence=True,
            stale_fallback=False,
        ),
    }
    return _finalize_provision_response(not_found_res, source_id)


def _attach_explicit_notices(
    result: dict,
    *,
    quotes: list[dict],
    explicit_canceled: list[dict],
    explicit_stale: list[dict],
) -> None:
    """Attach accompanying canceled/amended notices alongside operative quotes."""
    if explicit_canceled:
        canceled_notices = _build_canceled_notices(explicit_canceled)
        result["canceled_notices"] = canceled_notices
        quoted_stems_by_num = {
            str(q.get("article") or ""): str(q.get("id") or "").split("/", 1)[0]
            for q in quotes
        }
        warn_lines = []
        for n in canceled_notices:
            art_id = str(n.get("article_id") or "")
            art_num = str(n.get("article") or "")
            stem = art_id.split("/", 1)[0]
            if quoted_stems_by_num.get(art_num) == stem and stem:
                warn_lines.append(
                    f"- ⚠️ تنبيه (تعدّد نسخ لنفس الرقم): أُلغيت نسخة سابقة برقم "
                    f"{art_num} ({art_id})، والاقتباس المعروض أدناه هو النسخة النافذة البديلة."
                )
            else:
                warn_lines.append(f"- ⚠️ {n['warning']} ({art_id})")
        extra_warn = "\n".join(warn_lines)
        if result.get("answer_markdown"):
            result["answer_markdown"] = f"{extra_warn}\n\n{result['answer_markdown']}"

    if explicit_stale:
        amendment_notices = [_amendment_notice(a) for a in explicit_stale]
        result["amendment_notices"] = amendment_notices
        extra_warn = "\n".join(
            f"- ⚠️ {n['warning']} ({n.get('article_id') or n.get('article')})"
            for n in amendment_notices
        )
        amend_md = _render_amendment_notices_markdown(amendment_notices)
        if result.get("answer_markdown"):
            result["answer_markdown"] = _insert_before_disclaimer(
                f"{extra_warn}\n\n{result['answer_markdown']}",
                amend_md,
            )
        elif amend_md:
            result["answer_markdown"] = f"{extra_warn}\n\n{amend_md}"
