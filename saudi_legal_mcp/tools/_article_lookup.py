"""
_article_lookup.py — Deterministic O(1) direct article lookup (`get_legal_article`).

Bypasses FTS ranking and truncation so callers can retrieve exact full verbatim
text for up to 10 specified articles per `source_id`, while enforcing the same
zero-tolerance isolation rules as `search_legal_provision`:
  - operative articles -> `quotes[]` (`is_operative: True`, full uncapped text)
  - canceled / repealed articles -> `canceled_notices[]` (never in `quotes[]`)
  - non-consolidated BOE amendments (`base_not_operative`) -> `amendment_notices[]`
    (never in `quotes[]`)
  - deferred `not_yet_effective` instruments with `require_in_force=True` ->
    fail closed (`insufficient_evidence: True`, `not_yet_effective: True`, `quotes: []`)
  - missing numbers -> `not_found_articles[]`
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Optional, Union

from saudi_legal_mcp.tools._notices import (
    _amendment_notice,
    _build_canceled_notices,
    _finalize_provision_response,
    _insert_before_disclaimer,
    _render_amendment_notices_markdown,
)
from saudi_legal_mcp.tools.catalog import (
    allows_verbatim_quotes,
    browser_optional_guidance,
)
from saudi_legal_mcp.tools.change_detection import is_repealed_by_latest_amendment
from saudi_legal_mcp.tools.corpus import (
    _is_operative,
    _is_upcoming_article,
    article_record,
    corpus_envelope,
    has_corpus,
    lookup_articles_by_number,
    source_effective_status,
)
from saudi_legal_mcp.tools.provenance import DISCLAIMER, TEXT_ORIGIN_OFFICIAL
from saudi_legal_mcp.tools.schemas import MatchedSection
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS, suggest_regulation
from saudi_legal_mcp.tools.xrefs import related_articles_for

_MAX_ARTICLES_PER_CALL = 10


def _empty_error_response(
    *,
    error: str,
    source_id: str,
    retrieval_scope: str = "error",
    extra: Optional[dict] = None,
) -> dict:
    payload: dict = {
        "error": error,
        "source_id": source_id,
        "quotes": [],
        "matched_sections": [],
        "total_matched": 0,
        "canceled_notices": [],
        "amendment_notices": [],
        "not_found_articles": [],
        "related_articles": [],
        "insufficient_evidence": True,
        "retrieval_scope": retrieval_scope,
        "disclaimer": DISCLAIMER,
    }
    if extra:
        payload.update(extra)
    return payload


def _dedupe_rows_by_id(rows: list[dict]) -> list[dict]:
    """Deduplicate BOE duplicate rows sharing the same article `id`.

    Keeps the last non-canceled record when duplicate entries share an exact
    `id`, while preserving corpus order across distinct IDs (e.g. merged
    `pdpl` + `pdpl-exec-regulations`).
    """
    chosen: dict[str, dict] = {}
    order: list[str] = []
    for row in rows:
        rid = str(row.get("id") or "")
        if not rid:
            order.append("")
            chosen[f"__anon_{len(order)}"] = row
            continue
        if rid not in chosen:
            order.append(rid)
            chosen[rid] = row
        else:
            prev = chosen[rid]
            if row.get("status") != "canceled" or prev.get("status") == "canceled":
                chosen[rid] = row
    result: list[dict] = []
    anon_idx = 0
    for key in order:
        if key == "":
            anon_idx += 1
            result.append(chosen[f"__anon_{anon_idx}"])
        else:
            result.append(chosen[key])
    return result


def get_legal_article(
    source_id: str,
    articles: Union[str, int, Sequence[Union[str, int]]],
    *,
    as_of: Optional[str] = None,
    require_in_force: bool = True,
    include_amendments: bool = True,
    include_related: bool = True,
) -> dict:
    """Fetch exact full verbatim article text by article number(s) in O(1)."""
    if source_id not in VALID_REGULATIONS:
        return _empty_error_response(
            error=f"Unknown source_id '{source_id}'.",
            source_id=source_id,
            extra={
                "did_you_mean": suggest_regulation(source_id or ""),
                "valid_options": sorted(VALID_REGULATIONS),
            },
        )

    if not (has_corpus(source_id) and allows_verbatim_quotes(source_id)):
        return _empty_error_response(
            error=(
                f"Source '{source_id}' has no verbatim local corpus for direct "
                "article lookup. Use `get_regulation_source` or "
                "`search_legal_provision` instead."
            ),
            source_id=source_id,
            retrieval_scope="no_verbatim_corpus",
        )

    raw_items: list[Union[str, int]]
    if articles is None or isinstance(articles, bool) or isinstance(articles, (bytes, bytearray)):
        return _empty_error_response(
            error="articles must be a string, integer, or sequence of article identifiers (not null/bool).",
            source_id=source_id,
            retrieval_scope="invalid_request",
        )
    if isinstance(articles, (str, int)):
        raw_items = [articles] if str(articles).strip() else []
    elif isinstance(articles, Sequence):
        raw_items = []
        for item in articles:
            if item is None or isinstance(item, bool) or not isinstance(item, (str, int)):
                return _empty_error_response(
                    error="Each article identifier must be a non-bool string or integer.",
                    source_id=source_id,
                    retrieval_scope="invalid_request",
                )
            if str(item).strip():
                raw_items.append(item)
    else:
        return _empty_error_response(
            error="articles must be a string, integer, or sequence of article identifiers.",
            source_id=source_id,
            retrieval_scope="invalid_request",
        )

    if not raw_items:
        return _empty_error_response(
            error="At least one article number must be provided.",
            source_id=source_id,
            retrieval_scope="invalid_request",
        )

    if len(raw_items) > _MAX_ARTICLES_PER_CALL:
        return _empty_error_response(
            error=f"At most {_MAX_ARTICLES_PER_CALL} articles may be requested per call.",
            source_id=source_id,
            retrieval_scope="invalid_request",
            extra={
                "max_articles": _MAX_ARTICLES_PER_CALL,
                "requested_count": len(raw_items),
            },
        )

    raw_labels = [str(item).strip() for item in raw_items]
    inst_status = source_effective_status(source_id, as_of=as_of)
    eff_iso = inst_status["effective_on_iso"]
    eff_note = inst_status.get("effective_note") or ""

    if inst_status["not_yet_effective"] and require_in_force:
        env = corpus_envelope(source_id, [], as_of=as_of)
        doc = env.get("source_document")
        doc_line = (
            f"\n\n**المصدر الرسمي:** [{doc['label']}]({doc['url']})"
            if doc and doc.get("url")
            else ""
        )
        blocked = {
            "source_id": source_id,
            "requested_articles": raw_labels,
            "matched_sections": [],
            "total_matched": 0,
            "insufficient_evidence": True,
            "placeholder_warning": None,
            "placeholder_dominated": False,
            "citation_note": None,
            "excluded_low_confidence_count": 0,
            "retrieval_scope": "not_yet_effective_blocked",
            "dropped_unanchored_quotes": [],
            "summary_supplement": False,
            "canceled_notices": [],
            "amendment_notices": [],
            "not_found_articles": [],
            "related_articles": [],
            **env,
            "answer_markdown": (
                f"## تنبيه نفاذ مؤجّل — {source_id}\n\n"
                f"هذا النظام منشور رسميًا لكنه لم يدخل حيّز النفاذ بعد "
                f"(تاريخ النفاذ المتوقع: {eff_iso or 'غير محدد'})، وقد طُلب الاقتصار على "
                f"النصوص النافذة حاليًا (`require_in_force=True`)."
                + (f"\n\n{eff_note}" if eff_note else "")
                + f"{doc_line}\n\n**إخلاء المسؤولية:** {DISCLAIMER}"
            ),
            "agent_retrieval_mode": browser_optional_guidance(
                source_id,
                has_verbatim_quotes=False,
                insufficient_evidence=True,
                stale_fallback=False,
                not_yet_effective=True,
                effective_on_iso=eff_iso,
            ),
        }
        return _finalize_provision_response(blocked, source_id)

    seen_norm_keys: set[str] = set()
    operative_rows: list[dict] = []
    upcoming_rows: list[dict] = []
    canceled_rows: list[dict] = []
    stale_rows: list[dict] = []
    not_found_articles: list[str] = []

    for raw_tok in raw_labels:
        norm_key, matched = lookup_articles_by_number(source_id, raw_tok)
        dedupe_key = norm_key or raw_tok
        if dedupe_key in seen_norm_keys:
            continue
        seen_norm_keys.add(dedupe_key)
        if not matched:
            not_found_articles.append(dedupe_key)
            continue

        resolved_any = False
        for art in _dedupe_rows_by_id(matched):
            if art.get("status") == "canceled" or is_repealed_by_latest_amendment(art):
                canceled_rows.append(art)
                resolved_any = True
            elif _is_operative(art, as_of=as_of):
                operative_rows.append(art)
                resolved_any = True
            elif not require_in_force and _is_upcoming_article(art, as_of=as_of):
                upcoming_rows.append(art)
                resolved_any = True
            elif art.get("text_status") == "base_not_operative":
                stale_rows.append(art)
                resolved_any = True
        if not resolved_any:
            not_found_articles.append(dedupe_key)

    quote_articles = operative_rows + upcoming_rows
    quotes: list[dict] = []
    for art in quote_articles:
        rec = article_record(art, as_of=as_of)
        rec["source_id"] = str((art.get("_corpus") or {}).get("law") or source_id)
        if not include_amendments:
            rec.pop("amendment_history", None)
        quotes.append(rec)

    matched_sections = [
        asdict(MatchedSection(
            heading=f"## {q.get('article_label') or 'المادة ' + str(q.get('article'))}",
            body=q.get("text") or "",
            match_score=100,
            match_confidence=1.0,
            citations=q.get("citations", []),
            text_origin=TEXT_ORIGIN_OFFICIAL,
            provenance_level=str(q.get("provenance_level") or "unlinked"),
            fetched_at=q.get("fetched_at"),
            article=q.get("article"),
            article_id=q.get("id"),
        ))
        for q in quotes
    ]

    canceled_notices = _build_canceled_notices(canceled_rows)
    amendment_notices = [_amendment_notice(a) for a in stale_rows]
    quoted_ids = [str(q.get("id") or "") for q in quotes if q.get("id")]
    related_articles: list[dict] = (
        related_articles_for(quoted_ids, limit=10, exclude_ids=set(quoted_ids))
        if (include_related and quoted_ids)
        else []
    )

    if operative_rows:
        retrieval_scope = "direct_article_lookup"
    elif upcoming_rows:
        retrieval_scope = "upcoming_not_yet_effective"
    elif canceled_rows and not stale_rows:
        retrieval_scope = "canceled_article_notice"
    elif stale_rows:
        retrieval_scope = "direct_article_amended_not_operative"
    else:
        retrieval_scope = "article_not_found"

    insufficient_evidence = len(quotes) == 0
    env = corpus_envelope(source_id, quotes, as_of=as_of)

    extra_blocks: list[str] = []
    if canceled_notices:
        canc_lines = ["### مواد ملغاة (معزولة عن الاقتباس النافذ)"]
        for n in canceled_notices:
            canc_lines.append(f"- ⚠️ {n['warning']} (`{n.get('article_id')}`)")
        extra_blocks.append("\n".join(canc_lines))
    if amendment_notices:
        extra_blocks.append(_render_amendment_notices_markdown(amendment_notices))
    if not_found_articles:
        extra_blocks.append(
            "### مواد غير موجودة في المتن المسحوب\n"
            + "\n".join(f"- المادة `{num}` غير موجودة في `{source_id}`." for num in not_found_articles)
        )

    if quotes:
        md = str(env.get("answer_markdown") or "")
        for blk in extra_blocks:
            if blk:
                md = _insert_before_disclaimer(md, blk)
        env["answer_markdown"] = md
    else:
        doc = env.get("source_document")
        doc_line = (
            f"**المصدر الرسمي:** [{doc['label']}]({doc['url']})"
            if doc and doc.get("url")
            else ""
        )
        parts = [f"## نتيجة جلب مباشر — {source_id}"]
        parts.extend(b for b in extra_blocks if b)
        if doc_line:
            parts.append(doc_line)
        parts.append(f"**إخلاء المسؤولية:** {DISCLAIMER}")
        env["answer_markdown"] = "\n\n".join(parts)

    result = {
        "source_id": source_id,
        "requested_articles": raw_labels,
        "matched_sections": matched_sections,
        "total_matched": len(quotes),
        "insufficient_evidence": insufficient_evidence,
        "placeholder_warning": None,
        "placeholder_dominated": False,
        "citation_note": None,
        "excluded_low_confidence_count": 0,
        "retrieval_scope": retrieval_scope,
        "dropped_unanchored_quotes": [],
        "summary_supplement": False,
        "canceled_notices": canceled_notices,
        "amendment_notices": amendment_notices,
        "not_found_articles": not_found_articles,
        "related_articles": related_articles,
        **env,
    }
    result["agent_retrieval_mode"] = browser_optional_guidance(
        source_id,
        has_verbatim_quotes=bool(quotes),
        insufficient_evidence=insufficient_evidence,
        stale_fallback=bool(stale_rows),
        not_yet_effective=bool(upcoming_rows),
        effective_on_iso=eff_iso if upcoming_rows else None,
    )
    return _finalize_provision_response(result, source_id)
