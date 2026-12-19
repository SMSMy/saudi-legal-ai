"""
reasoning.py — Slim public façade for provision retrieval and legal briefs.

Canonical public functions:
  - `search_legal_provision`: corpus-first verbatim article search with
    instrument-level effective-date gating, Phase A stale-base protection,
    D-025 cancellation notices, and summary fallback.
  - `find_legal_provision`: legacy raw-summary alias (no corpus, no gate),
    kept for `evals/` and backwards-compatible callers.
  - `build_legal_brief`: multi-source legal brief orchestrator (skill +
    provisions + contract risks).

Implementation is modularized across focused internal helpers:
  - `_summary_search.py`: hand-written summary parsing, keyword scoring,
    article-number hints, and summary tail assembly.
  - `_notices.py`: Phase 1 status banners, D-025 cancellation notices,
    non-consolidated BOE amendment records, and paired/temporal callouts.
  - `_brief.py`: multi-source brief assembly (`assemble_legal_brief`).

All historical symbols remain re-exported here for backwards compatibility.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools._brief import _BRIEF_MAX_CHARS, assemble_legal_brief
from saudi_legal_mcp.tools._notices import (
    _AMENDMENT_NON_CONSOLIDATED_LABEL, _QUOTED_CANDIDATE_NOTE, _amendment_notice,
    _attach_explicit_notices, _build_article_not_found_response,
    _build_canceled_article_response, _build_canceled_notices,
    _derive_provision_status_banner, _finalize_provision_response,
    _insert_before_disclaimer, _render_amendment_notices_markdown,
    _render_context_guidance_markdown,
)
from saudi_legal_mcp.tools._summary_search import (
    _ANCHOR_MIN_CONFIDENCE, _MAX_CHARS_PER_SECTION, _MAX_SECTIONS_RETURNED,
    _article_numbers_in_text, _canonicalize_art_hint,
    _extract_article_hints as _extract_article_hints_impl,
    _extract_ordered_article_numbers,
    _extract_relevant_skill_excerpt as _extract_relevant_skill_excerpt_impl,
    _finish_summary_result, _is_arabic, _score_section, _split_into_sections,
    _summary_search as _summary_search_impl,
    _summary_top_section as _summary_top_section_impl, _restrict_explicit_articles,
    summary_section_is_clean, summary_supplement_allowed,
)
from saudi_legal_mcp.tools.arabic import (
    ARABIC_STOPWORDS, SYNONYM_GROUPS, normalize_arabic, normalize_phrase,
    requests_current_in_force, strip_diacritics, strip_placeholders,
    synonym_variants, tokenize_query,
)
from saudi_legal_mcp.tools.catalog import (
    allows_verbatim_quotes, browser_optional_guidance,
)
from saudi_legal_mcp.tools.change_detection import is_repealed_by_latest_amendment
from saudi_legal_mcp.tools.corpus import (
    _explicit_article_numbers, _is_operative, _is_upcoming_article,
    _score_article, article_record, corpus_envelope, has_corpus, iter_articles,
    search_articles, search_articles_with_meta, source_effective_status,
    stale_matches, stale_wins_tie, strip_source_law_names,
)
from saudi_legal_mcp.tools.provenance import DISCLAIMER, TEXT_ORIGIN_OFFICIAL
from saudi_legal_mcp.tools.schemas import MatchedSection
from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS, _extract_links, suggest_regulation

# Backwards-compatible module-level aliases (tests and third-party callers
# imported these private helpers before modularization).
_normalize_arabic = normalize_arabic
_strip_diacritics = strip_diacritics
_tokenize_query = tokenize_query
_synonym_variants = synonym_variants
_strip_placeholders = strip_placeholders


def _summary_search(
    query: str,
    source_id: str,
    max_sections: int = _MAX_SECTIONS_RETURNED,
    max_chars_per_section: int = _MAX_CHARS_PER_SECTION,
) -> dict:
    """Delegate to `_summary_search._summary_search` while respecting module-level
    monkeypatches on `reasoning.get_repo_path` and `reasoning._score_section`."""
    return _summary_search_impl(
        query,
        source_id,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
        repo_path_fn=get_repo_path,
        score_section_fn=_score_section,
    )


def _extract_article_hints(query: str, source_id: str) -> list[str]:
    return _extract_article_hints_impl(
        query, source_id, summary_search_fn=_summary_search
    )


def _summary_top_section(query: str, source_id: str) -> tuple[dict, float]:
    return _summary_top_section_impl(
        query, source_id, summary_search_fn=_summary_search
    )


def _extract_relevant_skill_excerpt(
    skill_content: str, scenario: str, budget: int = 400
) -> str:
    return _extract_relevant_skill_excerpt_impl(
        skill_content, scenario, budget=budget, score_section_fn=_score_section
    )


def _quote_matched_sections(quotes: list[dict], articles: list[dict]) -> list[dict]:
    """Convert verbatim quote dicts into `MatchedSection` entries."""
    matched: list[dict] = []
    for quote in quotes:
        relevance = next(
            (
                a.get("relevance_score")
                for a in articles
                if a.get("id") == quote.get("id")
            ),
            None,
        )
        matched.append(asdict(MatchedSection(
            heading=f"## {quote.get('article_label') or 'المادة ' + str(quote.get('article'))}",
            body=quote.get("text") or "",
            match_score=max(1, int(round((relevance or 1.0) * 100))),
            match_confidence=float(relevance if relevance is not None else 1.0),
            citations=quote.get("citations", []),
            text_origin=TEXT_ORIGIN_OFFICIAL,
            provenance_level=str(quote.get("provenance_level") or "unlinked"),
            fetched_at=quote.get("fetched_at"),
            article=quote.get("article"),
            article_id=quote.get("id"),
        )))
    return matched


def _handle_not_yet_effective(
    *,
    query: str,
    source_id: str,
    max_sections: int,
    as_of: Optional[str],
    require_in_force: bool,
    inst_status: dict,
) -> Optional[dict]:
    """Handle queries targeting an instrument whose `effective_on_iso` is in the future."""
    eff_iso = inst_status["effective_on_iso"]
    eff_note = inst_status.get("effective_note") or ""
    if require_in_force:
        env = corpus_envelope(source_id, [], as_of=as_of)
        doc = env.get("source_document")
        doc_line = (
            f"\n\n**المصدر الرسمي:** [{doc['label']}]({doc['url']})"
            if doc and doc.get("url")
            else ""
        )
        blocked_res = {
            "source_id": source_id,
            "query": query,
            "matched_sections": [],
            "total_matched": 0,
            "insufficient_evidence": True,
            "placeholder_warning": None,
            "placeholder_dominated": False,
            "citation_note": None,
            "excluded_low_confidence_count": 0,
            "retrieval_scope": "not_yet_effective_blocked",
            "amendment_notices": [],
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
        return _finalize_provision_response(blocked_res, source_id)

    effective_query = strip_source_law_names(query, source_id)
    hints = _extract_article_hints(effective_query, source_id)
    upcoming_articles = [
        a for a in search_articles(
            effective_query,
            source_id,
            limit=max_sections,
            article_hints=hints,
            include_upcoming=True,
            as_of=as_of,
        )
        if _is_upcoming_article(a, as_of=as_of)
    ]
    dropped_unanchored_up: list[str] = []
    top_section_up, top_confidence_up = _summary_top_section(effective_query, source_id)
    if (
        top_section_up
        and summary_section_is_clean(top_section_up)
        and top_confidence_up >= _ANCHOR_MIN_CONFIDENCE
    ):
        anchor_nums = _article_numbers_in_text(
            f"{top_section_up.get('heading', '')}\n{top_section_up.get('body', '')}"
        ) | _explicit_article_numbers(query)
        if anchor_nums:
            kept_up = [
                a for a in upcoming_articles
                if str(a.get("article", "")).strip() in anchor_nums
            ]
            if kept_up:
                dropped_unanchored_up = [
                    str(a.get("article", "")).strip()
                    for a in upcoming_articles
                    if str(a.get("article", "")).strip() not in anchor_nums
                ]
                upcoming_articles = kept_up

    if not upcoming_articles:
        return None

    quotes = [article_record(a, as_of=as_of) for a in upcoming_articles]
    result_up = {
        "source_id": source_id,
        "query": query,
        "matched_sections": _quote_matched_sections(quotes, upcoming_articles),
        "total_matched": len(quotes),
        "insufficient_evidence": False,
        "placeholder_warning": None,
        "placeholder_dominated": False,
        "citation_note": None,
        "excluded_low_confidence_count": 0,
        "retrieval_scope": "upcoming_not_yet_effective",
        "dropped_unanchored_quotes": dropped_unanchored_up,
        "summary_supplement": False,
    }
    result_up.update(corpus_envelope(source_id, quotes, as_of=as_of))
    result_up["agent_retrieval_mode"] = browser_optional_guidance(
        source_id,
        has_verbatim_quotes=True,
        insufficient_evidence=False,
        stale_fallback=False,
        not_yet_effective=True,
        effective_on_iso=eff_iso,
    )
    return _finalize_provision_response(result_up, source_id)


def _stale_fallback_response(
    *,
    query: str,
    source_id: str,
    max_sections: int,
    max_chars_per_section: int,
    inst_status: dict,
    stale_articles: list[dict],
    canceled_articles: Optional[list[dict]] = None,
) -> dict:
    """Build a non-operative amendment notice + summary fallback response."""
    summary_result = _summary_search(
        query,
        source_id,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
    )
    summary_result["retrieval_scope"] = "summary_after_stale_fallback"
    summary_result["instrument_status"] = inst_status["instrument_status"]
    summary_result["not_yet_effective"] = inst_status["not_yet_effective"]
    summary_result["effective_on_iso"] = inst_status["effective_on_iso"]
    summary_result["amendment_notices"] = [
        _amendment_notice(a) for a in stale_articles
    ]
    canceled_notices = (
        _build_canceled_notices(canceled_articles) if canceled_articles else []
    )
    if canceled_notices:
        summary_result["canceled_notices"] = canceled_notices
    summary_result["quotes"] = []
    finished = _finish_summary_result(summary_result)
    if canceled_notices and finished.get("answer_markdown"):
        extra_warn = "\n".join(
            f"- ⚠️ {n['warning']} ({n.get('article_id')})"
            for n in canceled_notices
        )
        finished["answer_markdown"] = (
            f"{extra_warn}\n\n{finished['answer_markdown']}"
        )
    finished["agent_retrieval_mode"] = browser_optional_guidance(
        source_id,
        has_verbatim_quotes=False,
        insufficient_evidence=bool(finished.get("insufficient_evidence")),
        stale_fallback=True,
    )
    return _finalize_provision_response(finished, source_id)


def search_legal_provision(
    query: str,
    source_id: str,
    max_sections: int = _MAX_SECTIONS_RETURNED,
    max_chars_per_section: int = _MAX_CHARS_PER_SECTION,
    *,
    apply_confidence_gate: bool = False,
    prefer_corpus: bool = True,
    as_of: Optional[str] = None,
    require_in_force: Optional[bool] = None,
) -> dict:
    """Search a source for the best legal provisions.

    Corpus-first: when a verbatim corpus exists, results carry
    `text_origin: "official_verbatim"` and a real document/article URL.
    Otherwise the hand-written summary is searched and explicitly marked.

    Instrument-level effective-date gate (Phase 1): if the target instrument
    has a future `effective_on_iso` (relative to `as_of` or today), it is
    excluded from the operative index. With `require_in_force=True` the tool
    fails closed (`insufficient_evidence: True`); otherwise explicit queries
    return published upcoming articles clearly marked `not_yet_effective: True`,
    `instrument_status: "not_yet_effective"`, and `is_operative: False`.
    When `require_in_force` is omitted (`None`), queries carrying an explicit
    current-time cue («الآن»، «حاليًا»، «النافذة»، «السارية») fail closed;
    the MCP server tool defaults to `require_in_force=True` entirely.

    `apply_confidence_gate` applies the legacy 0.7 relative-score gate to
    SUMMARY sections only.  It is not applied to verbatim articles: a verbatim
    article with one matching term is still a real quote, not a probability.
    """
    if source_id not in VALID_REGULATIONS:
        return {
            "error": f"Unknown source_id '{source_id}'.",
            "did_you_mean": suggest_regulation(source_id or ""),
            "valid_options": sorted(VALID_REGULATIONS),
            "disclaimer": DISCLAIMER,
        }

    if require_in_force is None:
        require_in_force = requests_current_in_force(query)

    source_path = get_repo_path() / "sources" / f"{source_id}.md"
    if not source_path.exists():
        return {
            "error": f"Source file not found: {source_path.name}",
            "source_id": source_id,
            "disclaimer": DISCLAIMER,
        }

    inst_status = source_effective_status(source_id, as_of=as_of)
    effective_query = strip_source_law_names(query, source_id)

    if prefer_corpus and has_corpus(source_id) and allows_verbatim_quotes(source_id):
        if inst_status["not_yet_effective"]:
            upcoming_resp = _handle_not_yet_effective(
                query=query,
                source_id=source_id,
                max_sections=max_sections,
                as_of=as_of,
                require_in_force=require_in_force,
                inst_status=inst_status,
            )
            if upcoming_resp is not None:
                return upcoming_resp

        # Resolve explicitly named article numbers BEFORE FTS search so a direct
        # request for a canceled or stale amended article never leaks an
        # unrelated operative or compound-numbered article.
        explicit_numbers = _explicit_article_numbers(query)
        explicit_operative: list[dict] = []
        explicit_stale: list[dict] = []
        explicit_canceled: list[dict] = []
        if explicit_numbers:
            total_in_corpus = 0
            for art in iter_articles(source_id):
                total_in_corpus += 1
                if str(art.get("article", "")).strip() not in explicit_numbers:
                    continue
                if art.get("status") == "canceled" or is_repealed_by_latest_amendment(art):
                    explicit_canceled.append(art)
                elif _is_operative(art, as_of=as_of):
                    explicit_operative.append(art)
                elif art.get("text_status") == "base_not_operative":
                    explicit_stale.append(art)

            if not (explicit_operative or explicit_stale or explicit_canceled):
                return _build_article_not_found_response(
                    source_id=source_id, query=query,
                    requested_numbers=sorted(explicit_numbers),
                    total_articles=total_in_corpus,
                    env=corpus_envelope(source_id, [], as_of=as_of),
                )
            if explicit_canceled and not explicit_operative and not explicit_stale:
                return _build_canceled_article_response(
                    source_id=source_id, query=query,
                    canceled_articles=explicit_canceled,
                    env=corpus_envelope(source_id, [], as_of=as_of),
                )
            if explicit_stale and not explicit_operative:
                return _stale_fallback_response(
                    query=query, source_id=source_id,
                    max_sections=max_sections, max_chars_per_section=max_chars_per_section,
                    inst_status=inst_status, stale_articles=explicit_stale,
                    canceled_articles=explicit_canceled,
                )

        hints = _extract_article_hints(effective_query, source_id)
        raw_articles, dominance_pruned = search_articles_with_meta(
            effective_query,
            source_id,
            limit=max_sections,
            article_hints=hints,
            as_of=as_of,
        )
        articles = [
            a for a in raw_articles
            if a.get("status") != "canceled" and _is_operative(a, as_of=as_of)
        ]

        dropped_unanchored: list[str] = [
            num for num in dominance_pruned if num not in explicit_numbers
        ]
        summary_supplement = False
        stale = (
            []
            if explicit_operative
            else stale_matches(effective_query, source_id, limit=2, as_of=as_of)
        )
        if stale:
            q_terms = tokenize_query(effective_query)
            stale_best = max(a.get("relevance_score", 0) for a in stale)
            operative_best = (
                max(_score_article(a, q_terms) for a in articles) if articles else 0
            )
            stale_wins = stale_best > operative_best or (
                stale_best == operative_best
                and stale_best > 0
                and stale_wins_tie(effective_query, source_id, articles, stale, as_of=as_of)
            )
            if stale_wins:
                return _stale_fallback_response(
                    query=effective_query,
                    source_id=source_id,
                    max_sections=max_sections,
                    max_chars_per_section=max_chars_per_section,
                    inst_status=inst_status,
                    stale_articles=stale,
                )

        top_section, top_confidence = _summary_top_section(effective_query, source_id)
        strong_corpus_lead = bool(
            articles and not explicit_numbers
            and float(articles[0].get("_bm25_score", 0.0)) >= 8.0
            and float(articles[0].get("_term_coverage", 0.0)) >= 0.50
        )
        if (
            top_section
            and summary_section_is_clean(top_section)
            and top_confidence >= _ANCHOR_MIN_CONFIDENCE
            and not strong_corpus_lead
        ):
            anchor_numbers = _article_numbers_in_text(
                f"{top_section.get('heading', '')}\n{top_section.get('body', '')}"
            ) | _explicit_article_numbers(query)
            if anchor_numbers:
                kept = [
                    a for a in articles
                    if str(a.get("article", "")).strip() in anchor_numbers
                ]
                # v0.8.3 — never wipe valid corpus hits when the summary anchor
                # matches none of them (e.g. off-topic limitation anchor on a
                # monetary-threshold query); only anchor on a non-empty subset.
                if kept:
                    for a in articles:
                        num = str(a.get("article", "")).strip()
                        if num not in anchor_numbers and num not in dropped_unanchored:
                            dropped_unanchored.append(num)
                    articles = kept

        articles, dropped_unanchored = _restrict_explicit_articles(articles, explicit_numbers, dropped_unanchored)
        if articles:
            quotes = [article_record(article, as_of=as_of) for article in articles]
            matched_sections = _quote_matched_sections(quotes, articles)
            if (
                top_confidence >= MATCH_CONFIDENCE_THRESHOLD
                and top_section
                and str(top_section.get("body", "")).strip()
                and summary_supplement_allowed(top_section, effective_query, quotes, explicit_numbers)
            ):
                matched_sections.append(dict(top_section))
                summary_supplement = True

            result = {
                "source_id": source_id,
                "query": query,
                "matched_sections": matched_sections,
                "total_matched": len(quotes),
                "insufficient_evidence": False,
                "placeholder_warning": None,
                "placeholder_dominated": False,
                "citation_note": None,
                "excluded_low_confidence_count": 0,
                "retrieval_scope": "verbatim_corpus",
                "dropped_unanchored_quotes": dropped_unanchored,
                "summary_supplement": summary_supplement,
            }
            result.update(corpus_envelope(source_id, quotes, as_of=as_of))
            _attach_explicit_notices(
                result,
                quotes=quotes,
                explicit_canceled=explicit_canceled,
                explicit_stale=explicit_stale,
            )
            result["agent_retrieval_mode"] = browser_optional_guidance(
                source_id,
                has_verbatim_quotes=True,
                insufficient_evidence=False,
                stale_fallback=bool(explicit_stale),
            )
            return _finalize_provision_response(result, source_id)

    # ── Summary fallback ────────────────────────────────────────────────────
    effective_confidence_gate = apply_confidence_gate or (
        prefer_corpus and has_corpus(source_id) and allows_verbatim_quotes(source_id)
    )
    result = _summary_search(
        query,
        source_id,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
    )
    result["instrument_status"] = inst_status["instrument_status"]
    result["not_yet_effective"] = inst_status["not_yet_effective"]
    result["effective_on_iso"] = inst_status["effective_on_iso"]
    finished = _finish_summary_result(
        result, apply_confidence_gate=effective_confidence_gate
    )
    finished["agent_retrieval_mode"] = browser_optional_guidance(
        source_id,
        has_verbatim_quotes=False,
        insufficient_evidence=bool(finished.get("insufficient_evidence")),
        stale_fallback=False,
        not_yet_effective=inst_status["not_yet_effective"],
        effective_on_iso=inst_status["effective_on_iso"],
    )
    return _finalize_provision_response(finished, source_id)


def find_legal_provision(
    query: str,
    source_id: str,
    max_sections: int = _MAX_SECTIONS_RETURNED,
    max_chars_per_section: int = _MAX_CHARS_PER_SECTION,
) -> dict:
    """Legacy raw-summary alias (no corpus, no confidence gate).

    Kept for `evals/`, internal brief assembly, and third-party callers.  New
    code should call `search_legal_provision`.
    """
    return search_legal_provision(
        query=query,
        source_id=source_id,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
        apply_confidence_gate=False,
        prefer_corpus=False,
    )


def build_legal_brief(
    scenario: str,
    domain: str,
    contract_type: Optional[str] = None,
    source_id: Optional[str] = None,
    *,
    as_of: Optional[str] = None,
) -> dict:
    """Orchestrate a brief from skill + provisions + risks."""
    return assemble_legal_brief(
        scenario=scenario,
        domain=domain,
        contract_type=contract_type,
        source_id=source_id,
        as_of=as_of,
        search_fn=search_legal_provision,
        score_section_fn=_score_section,
    )
