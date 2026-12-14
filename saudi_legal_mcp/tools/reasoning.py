"""
reasoning.py — section retrieval, article-level retrieval, and legal briefs.

Canonical public function: `search_legal_provision`.
Legacy raw-summary alias: `find_legal_provision` (kept for internal callers and
existing evals; it is a thin preset over the same implementation).

Resolution order:
  1. If a verbatim corpus exists for the source, search it and return
     `quotes` with `text_origin: official_verbatim`.
  2. If the corpus does not answer, use the hand-written summary.  Summary
     sections are explicitly marked `text_origin: hand_written_summary` and are
     never presented as official quotes.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.arabic import (
    ARABIC_STOPWORDS,
    SYNONYM_GROUPS,
    normalize_arabic,
    normalize_phrase,
    strip_diacritics,
    strip_placeholders,
    synonym_variants,
    tokenize_query,
)
from saudi_legal_mcp.tools.article_numbers import parse_arabic_article_number
from saudi_legal_mcp.tools.catalog import (
    allows_verbatim_quotes,
    browser_optional_guidance,
)
from saudi_legal_mcp.tools.change_detection import is_repealed_by_latest_amendment
from saudi_legal_mcp.tools.corpus import (
    _explicit_article_numbers,
    _is_operative,
    _score_article,
    article_record,
    corpus_envelope,
    has_corpus,
    iter_articles,
    search_articles,
    stale_matches,
)
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    PROVENANCE_LINKED_DOCUMENT,
    PROVENANCE_LINKED_PORTAL,
    PROVENANCE_UNLINKED,
    TEXT_ORIGIN_HAND_WRITTEN,
    TEXT_ORIGIN_OFFICIAL,
    best_provenance_level,
    build_answer_markdown,
    document_reference,
    provenance_envelope,
)
from saudi_legal_mcp.tools.schemas import LegalBriefResponse, MatchedSection, ProvisionResponse
from saudi_legal_mcp.tools.skills import read_skill
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS, _extract_links, suggest_regulation
from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD, find_risks

# Backwards-compatible module-level aliases (tests and third-party callers
# imported these private helpers before the arabic.py extraction).
_normalize_arabic = normalize_arabic
_strip_diacritics = strip_diacritics
_tokenize_query = tokenize_query
_synonym_variants = synonym_variants
_strip_placeholders = strip_placeholders

# Constants
_MAX_CHARS_PER_SECTION = 1500
_MAX_SECTIONS_RETURNED = 3
_BRIEF_MAX_CHARS = 4000
# Phase C anchor floor: the summary top-1 section arbitrates verbatim quotes
# only when it matches a MAJORITY of query terms.  Calibrated: a dedicated
# topical section scores 0.67+ (commercial limitation), a generic preamble
# scores 0.45 (civil golden query) and must NOT arbitrate.
_ANCHOR_MIN_CONFIDENCE = 0.5

_ARABIC_ART_ID_PART = (
    r"[0-9\u0660-\u0669]{1,4}"
    r"(?:\s*/\s*[0-9\u0660-\u0669]{1,4})?"
    r"(?:\s+مكرر(?:\s*\(\s*[0-9\u0660-\u0669]{1,2}(?![0-9\u0660-\u0669])\s*\)|\s+[0-9\u0660-\u0669]{1,2}(?![0-9\u0660-\u0669]))?)?"
)
_ARABIC_NUMBER_HINT_RE = re.compile(
    rf"المادة\s*(?:رقم\s*)?\(?\s*({_ARABIC_ART_ID_PART})\s*\)?"
)
_ARABIC_MULTI_HINT_RE = re.compile(
    rf"(?:المادتان|المادتين|المواد)\s*(?:رقم\s*)?"
    rf"((?:[`(]?\s*{_ARABIC_ART_ID_PART}\s*[`)]?(?:\s*(?:[،,]\s*و|[،,و]|[–—-])\s*[`(]?\s*{_ARABIC_ART_ID_PART}\s*[`)]?)+))"
)
_ARABIC_SINGLE_ID_RE = re.compile(rf"({_ARABIC_ART_ID_PART})")
_ARABIC_RANGE_RE = re.compile(r"(\d{1,4})\s*[–—-]\s*(\d{1,4})")
_ARABIC_WORD_HINT_RE = re.compile(r"المادة\s+([^\n|،.:]{2,40})")


def _canonicalize_art_hint(raw: str) -> str:
    val = raw.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    val = re.sub(r"\s*/\s*", "/", val)
    val = re.sub(r"مكرر\s*\(\s*(\d+)\s*\)", r"مكرر \1", val)
    return re.sub(r"\s+", " ", val).strip()


def _extract_ordered_article_numbers(text: str) -> list[str]:
    """Extract ordered, deduplicated article numbers from Arabic summary text.

    Supports singular (`المادة 14`, `المادة 1/66`, `المادة 22 مكرر`),
    dual (`المادتان 18 و19`, `المادتين 2 و3`), plural lists (`المواد 15 مكرر،
    16 مكرر 1، 16 مكرر 2` and `المواد 1، 2، و3`), short plural ranges
    (`المواد 13–15`, `المواد 109–122`, span <= 25), and Arabic ordinal words
    (`المادة الرابعة عشرة`).
    """
    found: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        clean = _canonicalize_art_hint(val)
        if clean and clean not in seen:
            seen.add(clean)
            found.append(clean)

    body = text or ""
    for match in _ARABIC_NUMBER_HINT_RE.finditer(body):
        _add(match.group(1))
    for match in _ARABIC_MULTI_HINT_RE.finditer(body):
        chunk = match.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
        for rmatch in _ARABIC_RANGE_RE.finditer(chunk):
            start, end = int(rmatch.group(1)), int(rmatch.group(2))
            if 0 < end - start <= 25:
                for n in range(start, end + 1):
                    _add(str(n))
        for imatch in _ARABIC_SINGLE_ID_RE.finditer(chunk):
            _add(imatch.group(1))
    for match in _ARABIC_WORD_HINT_RE.finditer(body):
        number = parse_arabic_article_number(match.group(1))
        if number is not None:
            _add(str(number))
    return found


def _split_into_sections(text: str) -> list[dict]:
    """Split markdown text into sections by heading level (## or ###)."""
    lines = text.splitlines()
    sections: list[dict] = []
    current_heading = "(preamble)"
    current_level = 0
    current_body: list[str] = []

    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("#"):
            if current_body or current_heading != "(preamble)":
                sections.append({
                    "heading": current_heading,
                    "body": "\n".join(current_body).strip(),
                    "level": current_level,
                })
            j = 0
            while j < len(line) and line[j] == "#":
                j += 1
            current_level = j
            current_heading = line.strip()
            current_body = []
        else:
            current_body.append(line)

    if current_body or current_heading != "(preamble)":
        sections.append({
            "heading": current_heading,
            "body": "\n".join(current_body).strip(),
            "level": current_level,
        })

    return sections


def _score_section(section: dict, query_terms: list[str]) -> int:
    """Return hit count of query_terms found in section heading + body."""
    haystack = normalize_arabic(
        (section["heading"] + " " + section["body"]).lower()
    )
    score = 0
    for term in query_terms:
        t = normalize_arabic(term.lower())
        matched = False
        for variant in synonym_variants(t):
            if variant in haystack:
                matched = True
                break
            if len(variant) > 2 and variant[:2] == "ال" and variant[2:] in haystack:
                matched = True
                break
            if len(variant) >= 2 and ("ال" + variant) in haystack:
                matched = True
                break
        if matched:
            score += 1
    return score


def _is_arabic(s: str) -> bool:
    """True if string consists entirely of Arabic-script characters."""
    return bool(re.fullmatch(r"[\u0600-\u06ff]+", s))


def _summary_search(
    query: str,
    source_id: str,
    max_sections: int = _MAX_SECTIONS_RETURNED,
    max_chars_per_section: int = _MAX_CHARS_PER_SECTION,
) -> dict:
    """Raw keyword retrieval over a hand-written summary file."""
    source_path = get_repo_path() / "sources" / f"{source_id}.md"
    full_text = source_path.read_text(encoding="utf-8")
    document = document_reference(full_text)
    sections = _split_into_sections(full_text)

    query_terms = tokenize_query(query)
    if not query_terms:
        return {
            "source_id": source_id,
            "query": query,
            "matched_sections": [],
            "total_matched": 0,
            "insufficient_evidence": True,
            "disclaimer": DISCLAIMER,
        }

    scored = sorted(
        [(s, _score_section(s, query_terms)) for s in sections],
        key=lambda x: x[1],
        reverse=True,
    )
    hits = [(s, score) for s, score in scored if score > 0]

    # Exclude sections whose score comes entirely from [يحتاج تحقق] markers.
    substantive_hits: list[tuple[dict, int]] = []
    for section, score in hits:
        stripped = strip_placeholders(section["body"])
        stripped_score = _score_section(
            {"heading": section["heading"], "body": stripped},
            query_terms,
        )
        if stripped_score == 0:
            continue
        substantive_hits.append((section, score))

    if not substantive_hits:
        return {
            "source_id": source_id,
            "query": query,
            "matched_sections": [],
            "total_matched": 0,
            "insufficient_evidence": True,
            "disclaimer": DISCLAIMER,
        }

    top = substantive_hits[:max_sections]
    matched: list[dict] = []
    any_placeholder = False
    all_placeholder = len(top) > 0

    for section, score in top:
        has_marker = "يحتاج تحقق" in section["body"]
        if has_marker:
            any_placeholder = True
        else:
            all_placeholder = False
        body = section["body"][:max_chars_per_section]
        confidence = round(score / max(len(query_terms), 1), 2)
        citations = _extract_links(section["body"], document=document)
        matched.append(asdict(MatchedSection(
            heading=section["heading"],
            body=body,
            match_score=score,
            match_confidence=confidence,
            citations=citations,
            text_origin=TEXT_ORIGIN_HAND_WRITTEN,
            provenance_level=best_provenance_level(citations),
        )))

    placeholder_warning: Optional[str] = None
    if all_placeholder:
        placeholder_warning = (
            "جميع الأقسام المسترجعة تحتوي على علامات [يحتاج تحقق] "
            "تشير إلى معلومات غير مكتملة أو لم تُراجع بعد. "
            "هذه الأدلة غير كافية للإجابة."
        )
    elif any_placeholder:
        placeholder_warning = (
            "بعض الأقسام المسترجعة تحتوي على علامات [يحتاج تحقق] "
            "تشير إلى معلومات غير مكتملة أو لم تُراجع بعد."
        )

    citation_note: Optional[str] = None
    if matched and not any(s.get("citations") for s in matched):
        citation_note = (
            "لا رابط مباشر متاح للأقسام المسترجعة تحديداً — تحقق من النص "
            "الرسمي عبر بوابة هيئة الخبراء (boe.gov.sa) بنفسك."
        )

    return {
        "source_id": source_id,
        "query": query,
        "matched_sections": matched,
        "total_matched": len(hits),
        "insufficient_evidence": False,
        "placeholder_warning": placeholder_warning,
        "citation_note": citation_note,
        "placeholder_dominated": all_placeholder,
        "text_origin": TEXT_ORIGIN_HAND_WRITTEN,
        "provenance_level": best_provenance_level(
            [c for s in matched for c in s.get("citations", [])]
        ),
        "fetched_at": None,
    }


def _extract_article_hints(query: str, source_id: str) -> list[str]:
    """Resolve a topic through summary article references (grounded hints).

    The summary contains sentences like "المادة 84 من نظام العمل".  We use
    those explicit references only; we never guess an article number.
    """
    try:
        summary = _summary_search(query, source_id, max_sections=3)
    except Exception:
        return []
    if summary.get("insufficient_evidence"):
        return []

    hints: list[str] = []
    for section in summary.get("matched_sections", []):
        haystack = f"{section.get('heading', '')}\n{section.get('body', '')}"
        for value in _extract_ordered_article_numbers(haystack):
            if value not in hints:
                hints.append(value)
    return hints[:3]


def _summary_top_section(query: str, source_id: str) -> tuple[dict, float]:
    """Top summary section + its confidence (0.0 when the summary cannot answer).

    Phase C: the top-1 section is the topical authority used both to anchor
    verbatim quotes (C1: summary-corroborated verbatim) and as a
    decisive-summary supplement (C2a).  Section dicts are the same
    MatchedSection payloads _summary_search returns, so they can be
    appended verbatim with their honest hand_written_summary label.
    """
    try:
        summary = _summary_search(query, source_id, max_sections=1)
    except Exception:
        return {}, 0.0
    if summary.get("insufficient_evidence"):
        return {}, 0.0
    sections = summary.get("matched_sections", [])
    if not sections:
        return {}, 0.0
    top = sections[0]
    try:
        confidence = float(top.get("match_confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return top, confidence


def _article_numbers_in_text(text: str) -> set[str]:
    """Article numbers referenced in a piece of summary text (all hint styles).

    Mirrors the extraction in _extract_article_hints, restricted here to one
    section so a stray number in a lower-ranked section cannot anchor quotes.
    """
    return set(_extract_ordered_article_numbers(text))


def search_legal_provision(
    query: str,
    source_id: str,
    max_sections: int = _MAX_SECTIONS_RETURNED,
    max_chars_per_section: int = _MAX_CHARS_PER_SECTION,
    *,
    apply_confidence_gate: bool = False,
    prefer_corpus: bool = True,
) -> dict:
    """Search a source for the best legal provisions.

    Corpus-first: when a verbatim corpus exists, results carry
    `text_origin: "official_verbatim"` and a real document/article URL.
    Otherwise the hand-written summary is searched and explicitly marked.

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

    source_path = get_repo_path() / "sources" / f"{source_id}.md"
    if not source_path.exists():
        return {
            "error": f"Source file not found: {source_path.name}",
            "source_id": source_id,
            "disclaimer": DISCLAIMER,
        }

    if prefer_corpus and has_corpus(source_id) and allows_verbatim_quotes(source_id):
        # Resolve explicitly named article numbers BEFORE FTS search so a direct
        # request for a canceled article (e.g. commercial-courts "المادة 38") or
        # a stale amended article (e.g. labor "المادة 53" / "المادة الثالثة والخمسون",
        # bankruptcy "المادة 46" / "المادة السادسة والأربعون") never leaks an
        # unrelated operative or compound-numbered article (153/146/24).
        explicit_numbers = _explicit_article_numbers(query)
        explicit_operative: list[dict] = []
        explicit_stale: list[dict] = []
        explicit_canceled: list[dict] = []
        if explicit_numbers:
            for art in iter_articles(source_id):
                art_num = str(art.get("article", "")).strip()
                if art_num not in explicit_numbers:
                    continue
                if art.get("status") == "canceled" or is_repealed_by_latest_amendment(art):
                    explicit_canceled.append(art)
                elif _is_operative(art):
                    explicit_operative.append(art)
                elif art.get("text_status") == "base_not_operative":
                    explicit_stale.append(art)

            if explicit_canceled and not explicit_operative and not explicit_stale:
                canceled_notices = _build_canceled_notices(explicit_canceled)
                env = corpus_envelope(source_id, [])
                notice_lines = "\n".join(f"- {n['warning']}" for n in canceled_notices)
                doc = env.get("source_document")
                doc_line = (
                    f"\n\n**المصدر الرسمي:** [{doc['label']}]({doc['url']})"
                    if doc and doc.get("url")
                    else ""
                )
                return {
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

            if explicit_stale and not explicit_operative:
                summary_result = _summary_search(
                    query, source_id,
                    max_sections=max_sections,
                    max_chars_per_section=max_chars_per_section,
                )
                summary_result["retrieval_scope"] = "summary_after_stale_fallback"
                summary_result["amendment_notices"] = [
                    _amendment_notice(a) for a in explicit_stale
                ]
                canceled_notices = _build_canceled_notices(explicit_canceled) if explicit_canceled else []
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
                return finished

        hints = _extract_article_hints(query, source_id)
        articles = search_articles(
            query,
            source_id,
            limit=max_sections,
            article_hints=hints,
        )
        # P0 safety (Phase A + M0): neither canceled articles nor stale base
        # texts are ever quoted as in-force — enforced even if a legacy file
        # carries text_status="operative" on a canceled row.
        operative_articles: list[dict] = []
        for a in articles:
            if a.get("status") == "canceled":
                continue
            if not _is_operative(a):
                continue
            operative_articles.append(a)
        articles = operative_articles
        dropped_unanchored: list[str] = []
        summary_supplement = False
        # Phase A stale-wins gate (plan §1.4/§2.3): when the best stale row
        # outscores every quotable row, the corpus cannot answer — fall back
        # to the hand-written summary (the record) with an amendment notice
        # instead of filling the answer with weak operative excerpts.
        # No consolidation happens here (that is Phase B); nothing is
        # presented under a "النص النافذ" headline.
        # When the caller explicitly named ONLY verified operative article(s)
        # (and zero stale articles), unrelated stale rows whose history text
        # shares generic law-title tokens must not hijack the operative quote.
        stale = (
            []
            if (explicit_operative and not explicit_stale)
            else stale_matches(query, source_id, limit=2)
        )
        if stale:
            stale_best = max(a.get("relevance_score", 0) for a in stale)
            operative_best = 0
            if articles:
                query_terms = tokenize_query(query)
                operative_best = max(
                    _score_article(a, query_terms) for a in articles
                )
            if stale_best > operative_best:
                summary_result = _summary_search(
                    query, source_id,
                    max_sections=max_sections,
                    max_chars_per_section=max_chars_per_section,
                )
                summary_result["retrieval_scope"] = "summary_after_stale_fallback"
                summary_result["amendment_notices"] = [
                    _amendment_notice(a) for a in stale
                ]
                summary_result["quotes"] = []
                finished = _finish_summary_result(summary_result)
                finished["agent_retrieval_mode"] = browser_optional_guidance(
                    source_id,
                    has_verbatim_quotes=False,
                    insufficient_evidence=bool(finished.get("insufficient_evidence")),
                    stale_fallback=True,
                )
                return finished
        # Phase C relevance gate: summary-corroborated verbatim (plan §3).
        # Runs AFTER the stale gate on purpose: the stale comparison above
        # keeps Phase A semantics (raw max over the full quotable set), and
        # this filter only ever narrows what is quoted.  The summary top-1
        # section is human-written topical prose; an article number named
        # there corroborates topicality that raw keyword overlap cannot prove
        # (e.g. arts 85/11/13 outscoring the correct-but-terse art-24 on
        # shared generic terms).  Quotes whose article is NOT named in that
        # section are dropped — unless the summary itself has no topical
        # authority (top-1 confidence < 0.5, i.e. no majority of query terms
        # matched, e.g. a generic preamble), in which case keyword recall is
        # preserved unchanged.  Nothing is ever invented: only retrieved
        # operative quotes are filtered, and an emptied pool falls through
        # to the plain summary path below (honest abstention or record).
        top_section, top_confidence = _summary_top_section(query, source_id)
        if top_section and top_confidence >= _ANCHOR_MIN_CONFIDENCE:
            anchor_numbers = _article_numbers_in_text(
                f"{top_section.get('heading', '')}\n{top_section.get('body', '')}"
            )
            # Never drop an operative article number the user explicitly asked for
            # (e.g. "المادة 84") when the summary's first matching section names
            # different articles on the generic token "المادة".
            anchor_numbers |= _explicit_article_numbers(query)
            if anchor_numbers:
                kept = [
                    a for a in articles
                    if str(a.get("article", "")).strip() in anchor_numbers
                ]
                dropped_unanchored = [
                    str(a.get("article", "")).strip() for a in articles
                    if str(a.get("article", "")).strip() not in anchor_numbers
                ]
                articles = kept
        if articles:
            quotes = [article_record(article) for article in articles]
            matched_sections: list[dict] = []
            for quote in quotes:
                relevance = next(
                    (
                        article.get("relevance_score")
                        for article in articles
                        if article.get("id") == quote.get("id")
                    ),
                    None,
                )
                matched_sections.append(asdict(MatchedSection(
                    heading=f"## {quote.get('article_label') or 'المادة ' + str(quote.get('article'))}",
                    body=quote.get("text") or "",
                    match_score=max(1, int(round((relevance or 1.0) * 100))),
                    match_confidence=float(relevance if relevance is not None else 1.0),
                    citations=quote.get("citations", []),
                    text_origin=TEXT_ORIGIN_OFFICIAL,
                    provenance_level=quote.get("provenance_level"),
                    fetched_at=quote.get("fetched_at"),
                    article=quote.get("article"),
                    article_id=quote.get("id"),
                )))

            # Phase C merge rule (plan §4): a decisive human-written summary
            # rides along.  When the summary top-1 section is confident, it is
            # appended AFTER the quotes (never instead of them): a direct
            # prose answer plus partial quotes beats partial quotes alone
            # (reported Q7 displacement, where art-156 alone never says
            # "no minimum").  Both origins stay explicitly labeled.
            if (top_confidence >= MATCH_CONFIDENCE_THRESHOLD and top_section
                    and str(top_section.get("body", "")).strip()):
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
            result.update(corpus_envelope(source_id, quotes))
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
                    result["answer_markdown"] = (
                        f"{extra_warn}\n\n{result['answer_markdown']}"
                    )
            if explicit_stale:
                amendment_notices = [_amendment_notice(a) for a in explicit_stale]
                result["amendment_notices"] = amendment_notices
                extra_warn = "\n".join(f"- ⚠️ {n['warning']} ({n.get('article_id') or n.get('article')})" for n in amendment_notices)
                if result.get("answer_markdown"):
                    result["answer_markdown"] = (
                        f"{extra_warn}\n\n{result['answer_markdown']}"
                    )
            result["agent_retrieval_mode"] = browser_optional_guidance(
                source_id,
                has_verbatim_quotes=True,
                insufficient_evidence=False,
                stale_fallback=bool(explicit_stale),
            )
            return result

    # ── Summary fallback ────────────────────────────────────────────────────
    result = _summary_search(
        query,
        source_id,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
    )
    finished = _finish_summary_result(
        result, apply_confidence_gate=apply_confidence_gate
    )
    finished["agent_retrieval_mode"] = browser_optional_guidance(
        source_id,
        has_verbatim_quotes=False,
        insufficient_evidence=bool(finished.get("insufficient_evidence")),
        stale_fallback=False,
    )
    return finished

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
    """Phase A notice for a stale row (no consolidation — Phase B).

    Points at the record (latest operation + instruments + effective dates)
    instead of quoting the old text as operative.  The full history is never
    pasted; only the latest operation excerpt (≤600 chars) is shown.
    When structured amendments[] exist (B1), the notice cites the latest
    op (instrument/effective/summary) rather than raw text parsing.
    """
    history = article.get("amendment_history") or ""
    segments = re.split(r"(?=المادة\s+\S+\s*[:-])", history)
    latest = segments[-1].strip() if segments else history.strip()
    if len(latest) > 600:
        latest = latest[:600] + "…"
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
            f"المادة {number} معدّلة وسجل تعديلها أحدث من النص المسحوب — "
            "النص القديم لا يُقتبس كنافذ. القاعدة الحالية في الملخص البشري، "
            "والنص النافذ الموحّد بانتظار مراجعة مرخّص (مؤقت — المرحلة أ)."
        )

    return {
        "article": number,
        "article_id": article.get("id"),
        "article_label": article.get("article_label"),
        "status": article.get("status"),
        "text_status": article.get("text_status"),
        "is_repealed": repealed_by_popup,
        "instruments": article.get("amendment_instruments", []),
        "operation": operation,
        "instrument": instrument,
        "effective_on_hijri": effective_hijri,
        "effective_on_iso": effective_iso,
        "latest_history_excerpt": latest,
        "warning": warning,
    }


def _finish_summary_result(
    result: dict,
    *,
    apply_confidence_gate: bool = False,
) -> dict:
    """Shared tail for every summary path (normal + stale fallback)."""
    if result.get("insufficient_evidence"):
        return result

    sections = result.get("matched_sections", [])
    if apply_confidence_gate:
        strong = [
            s for s in sections
            if s.get("match_confidence", 0.0) >= MATCH_CONFIDENCE_THRESHOLD
        ]
        dropped = len(sections) - len(strong)
        result["excluded_low_confidence_count"] = dropped
        if not strong:
            result["matched_sections"] = []
            result["total_matched"] = 0
            result["insufficient_evidence"] = True
            result.setdefault("quotes", [])
            result["placeholder_warning"] = (
                "أفضل الأقسام المطابقة كانت دون عتبة الثقة (0.7) — لا دليل كافٍ."
            )
            return result
        result["matched_sections"] = strong
        sections = strong
    else:
        result["excluded_low_confidence_count"] = 0

    all_citations = [c for s in sections for c in s.get("citations", [])]
    result["provenance"] = provenance_envelope(
        all_citations,
        fetched_at=None,
        sha256=None,
        freshness="unverified",
        citation_note=result.get("citation_note"),
    )
    result["answer_markdown"] = build_answer_markdown(
        title=f"{result.get('source_id')} — نتائج البحث",
        content="\n\n".join(
            f"{s.get('heading', '')}\n{s.get('body', '')}" for s in sections
        ),
        citations=all_citations,
        text_origin=TEXT_ORIGIN_HAND_WRITTEN,
        provenance_level=result.get("provenance_level", PROVENANCE_UNLINKED),
        fetched_at=None,
        citation_note=result.get("citation_note"),
    )
    result["quotes"] = []
    result["commentary"] = []
    result["as_of"] = None
    result["disclaimer"] = DISCLAIMER
    return result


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


def _extract_relevant_skill_excerpt(skill_content: str, scenario: str, budget: int = 400) -> str:
    """Phase A (plan 4.1): return the skill section matching the scenario.

    The old code took the first 800 chars (usually the header + warning).
    We score sections against the scenario and return the best match,
    capped at `budget` chars.  Falls back to the head when nothing matches.
    """
    if not skill_content:
        return ""
    try:
        sections = _split_into_sections(skill_content)
        query_terms = tokenize_query(scenario)
        if query_terms and len(sections) > 1:
            scored = sorted(
                [(s, _score_section(s, query_terms)) for s in sections],
                key=lambda x: x[1],
                reverse=True,
            )
            best, best_score = scored[0]
            if best_score > 0:
                text = f"{best.get('heading', '')}\n{best.get('body', '')}".strip()
                return text[:budget]
    except Exception:
        pass
    return skill_content[:budget]


def build_legal_brief(
    scenario: str,
    domain: str,
    contract_type: Optional[str] = None,
    source_id: Optional[str] = None,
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
        skill_excerpt = _extract_relevant_skill_excerpt(full_skill, scenario, budget=400)
        skill_summary = full_skill[:800]
        if skill_excerpt or skill_summary:
            evidence_parts.append(f"[skill:{domain}]")

    provisions: list[dict] = []
    quotes: list[dict] = []
    amendment_notices: list[dict] = []
    prov_placeholder_warning: Optional[str] = None
    prov_placeholder_dominated: bool = False
    prov_raw_count: int = 0
    prov_insufficient: bool = False
    if source_id:
        prov_result = search_legal_provision(
            scenario,
            source_id,
            apply_confidence_gate=False,
            prefer_corpus=True,
        )
        if prov_result.get("insufficient_evidence"):
            prov_insufficient = True
        # Amendment notices ride along (summary or stale-fallback paths).
        amendment_notices = list(prov_result.get("amendment_notices", []))
        if not prov_result.get("insufficient_evidence"):
            raw_sections = prov_result.get("matched_sections", [])
            prov_raw_count = len(raw_sections)
            provisions = list(raw_sections)
            # Defense in depth: drop any stale base text that slipped through.
            raw_quotes = list(prov_result.get("quotes", []))
            quotes = [
                q for q in raw_quotes
                if q.get("status") != "canceled"
                and q.get("text_status", "operative") == "operative"
                and q.get("is_operative", True) is not False
            ]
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
    # Corpus operative quotes that were filtered as stale count as no data.
    if source_id and (prov_insufficient or (prov_raw_count > 0 and not quotes and not provisions)) and not risks:
        # prov_raw_count>0 with only stale quotes filtered => no usable data.
        # Note: summary provisions (non-quote path) DO count as data via
        # `provisions`; this gate fires only when there is truly nothing.
        if prov_insufficient or not provisions:
            return {
                "scenario": scenario,
                "domain": domain,
                "contract_type": contract_type,
                "source_id": source_id,
                "insufficient_evidence": True,
                "brief": None,
                "placeholder_warning": prov_placeholder_warning,
                "disclaimer": (
                    "لا يوجد دليل نظامي كافٍ للحكم المطلوب في المصدر المحدد — "
                    "وجود دليل استرشادي عام (مهارة) لا يغني عن النص النظامي. "
                    "يرجى الاستعانة بمحامٍ مرخّص."
                ),
            }

    sections_text = ""
    if not quotes:
        # Plan 4.1: per-section budget instead of one long concatenation.
        for p in provisions[:3]:
            clean_heading = p.get("heading", "").lstrip("#").strip()
            sections_text += f"\n**{clean_heading}**\n{p.get('body','')[:400]}\n"

    quotes_text = ""
    if quotes:
        # Plan 4.1: operative quote first, with status/source/effective date.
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

    # Phase A stale notice (plan §2.3, no "النص النافذ" headline): the
    # summary above is the record; the operative text is pending review.
    notice_text = ""
    if amendment_notices and not quotes:
        for n in amendment_notices[:2]:
            instruments = ", ".join(
                f"{i.get('instrument')} ({i.get('date')})"
                for i in n.get("instruments", [])
            )
            operation = n.get("operation") or ""
            effective = n.get("effective_on_iso") or n.get("effective_on_hijri") or ""
            notice_text += (
                f"\n**تنبيه تعديل — المادة {n.get('article')} "
                f"({n.get('article_label') or ''}):**\n"
                f"{n.get('warning', '')}\n"
                + (f"العملية الأخيرة: {operation}\n" if operation else "")
                + (f"النفاذ: {effective}\n" if effective else "")
                + (f"الأدوات: {instruments}\n" if instruments else "")
                + (f"> {n.get('latest_history_excerpt', '')[:300]}\n" if n.get("latest_history_excerpt") else "")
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

    brief = (
        f"## مذكرة قانونية مختصرة\n"
        f"**السيناريو:** {scenario}\n\n"
        f"### النصوص النظامية ذات الصلة\n{sections_text}\n"
        f"{quotes_text}"
        f"{notice_text}"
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
    if prov_placeholder_warning:
        response["placeholder_warning"] = prov_placeholder_warning
    if amendment_notices:
        response["amendment_notices"] = amendment_notices
    if quotes:
        response["text_origin"] = TEXT_ORIGIN_OFFICIAL
        response["provenance_level"] = quotes[0].get("provenance_level")
        response["fetched_at"] = quotes[0].get("fetched_at")
    else:
        response["text_origin"] = TEXT_ORIGIN_HAND_WRITTEN
        response["provenance_level"] = PROVENANCE_LINKED_DOCUMENT if any(
            p.get("citations") for p in provisions
        ) else PROVENANCE_UNLINKED
        response["fetched_at"] = None
    response["disclaimer"] = DISCLAIMER
    return response
