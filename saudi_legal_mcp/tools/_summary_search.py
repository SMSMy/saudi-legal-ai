"""
_summary_search.py — Hand-written summary parsing, keyword scoring,
article-number hint extraction, and summary response finishing.

Internal module — public callers should import from
`saudi_legal_mcp.tools.reasoning`.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.arabic import (
    normalize_arabic,
    strip_placeholders,
    synonym_variants,
    tokenize_query,
)
from saudi_legal_mcp.tools.article_numbers import parse_arabic_article_number
from saudi_legal_mcp.tools._notices import (
    _insert_before_disclaimer,
    _render_amendment_notices_markdown,
)
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    PROVENANCE_UNLINKED,
    TEXT_ORIGIN_HAND_WRITTEN,
    best_provenance_level,
    build_answer_markdown,
    document_reference,
    provenance_envelope,
    truncate_clean_markdown,
)
from saudi_legal_mcp.tools.schemas import MatchedSection
from saudi_legal_mcp.tools.search import MATCH_CONFIDENCE_THRESHOLD
from saudi_legal_mcp.tools.sources import _extract_links

# Constants
_MAX_CHARS_PER_SECTION = 1500
_MAX_SECTIONS_RETURNED = 3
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


def _article_numbers_in_text(text: str) -> set[str]:
    """Article numbers referenced in a piece of summary text (all hint styles).

    Mirrors the extraction in _extract_article_hints, restricted here to one
    section so a stray number in a lower-ranked section cannot anchor quotes.
    """
    return set(_extract_ordered_article_numbers(text))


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
    *,
    repo_path_fn: Optional[Callable[[], Path]] = None,
    score_section_fn: Optional[Callable[[dict, list[str]], int]] = None,
) -> dict:
    """Raw keyword retrieval over a hand-written summary file."""
    if max_sections <= 0 or max_chars_per_section <= 0:
        return {
            "source_id": source_id,
            "query": query,
            "matched_sections": [],
            "total_matched": 0,
            "insufficient_evidence": True,
            "retrieval_scope": "invalid_request",
            "disclaimer": DISCLAIMER,
        }
    path_fn = repo_path_fn or get_repo_path
    scorer = score_section_fn or _score_section

    source_path = path_fn() / "sources" / f"{source_id}.md"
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
        [(s, scorer(s, query_terms)) for s in sections],
        key=lambda x: x[1],
        reverse=True,
    )
    hits = [(s, score) for s, score in scored if score > 0]

    # Exclude sections whose score comes entirely from [يحتاج تحقق] markers.
    substantive_hits: list[tuple[dict, int]] = []
    for section, score in hits:
        stripped = strip_placeholders(section["body"])
        stripped_score = scorer(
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
        body = truncate_clean_markdown(section["body"], max_chars_per_section)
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


def _extract_article_hints(
    query: str,
    source_id: str,
    *,
    summary_search_fn: Optional[Callable[..., dict]] = None,
) -> list[str]:
    """Resolve a topic through summary article references (grounded hints).

    The summary contains sentences like "المادة 84 من نظام العمل".  We use
    those explicit references only; we never guess an article number.
    """
    searcher = summary_search_fn or _summary_search
    try:
        summary = searcher(query, source_id, max_sections=3)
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


_SUMMARY_SUPPLEMENT_UNVERIFIED_MARKERS = (
    "[يحتاج تحقق]",
    "to_verify",
    "<!--",
    "todo",
    "الأرقام تحتاج تحقق",
)


def summary_section_is_clean(section: dict) -> bool:
    """True when a hand-written summary section carries no pending-verification
    markers (`[يحتاج تحقق]` / `to_verify` / TODO comments)."""
    body = str(section.get("body") or "")
    heading = str(section.get("heading") or "")
    lowered = f"{heading}\n{body}".lower()
    return not any(
        marker.lower() in lowered
        for marker in _SUMMARY_SUPPLEMENT_UNVERIFIED_MARKERS
    )


def summary_supplement_allowed(
    top_section: dict,
    query: str,
    quotes: list[dict],
    explicit_numbers: Optional[set[str]] = None,
) -> bool:
    """Return True when a confident hand-written summary section may ride along
    with verbatim official quotes in `matched_sections`.

    Official corpus quotes are the primary evidence.  A hand-written section is
    attached only when it is clean (no pending-verification markers such as
    `[يحتاج تحقق]` / `to_verify` / TODO comments) AND topically corroborates the
    quoted article(s):
      - explicit article-number queries require the summary to cite at least
        one of those requested numbers;
      - otherwise, if the summary cites article numbers, at least one must
        match an article actually quoted in `quotes[]`.
    This prevents off-topic or unverified summary sections from appearing next
    to official provisions (e.g. a limitation-period or labor-jurisdiction
    summary accompanying a Commercial Courts Art 16 quote).
    """
    body = str(top_section.get("body") or "")
    heading = str(top_section.get("heading") or "")
    summary_text = f"{heading}\n{body}"
    if not summary_section_is_clean(top_section):
        return False

    summary_numbers = _article_numbers_in_text(summary_text)
    if explicit_numbers:
        return bool(summary_numbers & explicit_numbers)

    quoted_numbers = {
        str(q.get("article") or "").strip()
        for q in quotes
        if str(q.get("article") or "").strip()
    }
    if summary_numbers and quoted_numbers:
        return bool(summary_numbers & quoted_numbers)
    return True


def _restrict_explicit_articles(
    articles: list[dict],
    explicit_numbers: Optional[set[str]],
    dropped_numbers: list[str],
) -> tuple[list[dict], list[str]]:
    """When the query explicitly names operative article(s), keep only those
    requested articles in `quotes[]` and record the dropped neighbours in
    `dropped_unanchored_quotes` (preserving C1's audit trail for anchored
    queries such as «المادة 24 خمس سنوات»)."""
    if not explicit_numbers:
        return articles, dropped_numbers
    kept = [
        a for a in articles
        if str(a.get("article", "")).strip() in explicit_numbers
    ]
    if not kept:
        return articles, dropped_numbers
    merged = list(dropped_numbers)
    for a in articles:
        num = str(a.get("article", "")).strip()
        if num and num not in explicit_numbers and num not in merged:
            merged.append(num)
    return kept, merged


def _summary_top_section(
    query: str,
    source_id: str,
    *,
    summary_search_fn: Optional[Callable[..., dict]] = None,
) -> tuple[dict, float]:
    """Top summary section + its confidence (0.0 when the summary cannot answer).

    Phase C: the top-1 section is the topical authority used both to anchor
    verbatim quotes (C1: summary-corroborated verbatim) and as a
    decisive-summary supplement (C2a).  Section dicts are the same
    MatchedSection payloads _summary_search returns, so they can be
    appended verbatim with their honest hand_written_summary label.
    """
    searcher = summary_search_fn or _summary_search
    try:
        summary = searcher(query, source_id, max_sections=1)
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


def _finish_summary_result(
    result: dict,
    *,
    apply_confidence_gate: bool = False,
) -> dict:
    """Shared tail for every summary path (normal + stale fallback)."""
    notices = result.get("amendment_notices") or []
    if result.get("insufficient_evidence"):
        result.setdefault("quotes", [])
        if notices and not result.get("answer_markdown"):
            amend_md = _render_amendment_notices_markdown(notices)
            result["answer_markdown"] = (
                f"## {result.get('source_id')} — تنبيه مادة معدّلة (سجل التعديل الرسمي)\n\n"
                f"{amend_md}\n\n"
                f"**إخلاء المسؤولية:** {DISCLAIMER}"
            )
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
            if dropped > 0:
                result["placeholder_warning"] = (
                    "أفضل الأقسام المطابقة كانت دون عتبة الثقة (0.7) — لا دليل كافٍ."
                )
            if notices:
                amend_md = _render_amendment_notices_markdown(notices)
                result["answer_markdown"] = (
                    f"## {result.get('source_id')} — تنبيه مادة معدّلة (سجل التعديل الرسمي)\n\n"
                    f"{amend_md}\n\n"
                    f"**إخلاء المسؤولية:** {DISCLAIMER}"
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
    answer_md = build_answer_markdown(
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
    if notices:
        amend_md = _render_amendment_notices_markdown(notices)
        answer_md = _insert_before_disclaimer(answer_md, amend_md)
    result["answer_markdown"] = answer_md
    result["quotes"] = []
    result["commentary"] = []
    result["as_of"] = None
    result["disclaimer"] = DISCLAIMER
    return result


def _extract_relevant_skill_excerpt(
    skill_content: str,
    scenario: str,
    budget: int = 400,
    *,
    score_section_fn: Optional[Callable[[dict, list[str]], int]] = None,
) -> str:
    """Phase A (plan 4.1): return the skill section matching the scenario.

    The old code took the first 800 chars (usually the header + warning).
    We score sections against the scenario and return the best match,
    capped at `budget` chars.  Falls back to the head when nothing matches.
    """
    if not skill_content:
        return ""
    scorer = score_section_fn or _score_section
    try:
        sections = _split_into_sections(skill_content)
        query_terms = tokenize_query(scenario)
        if query_terms and len(sections) > 1:
            scored = sorted(
                [(s, scorer(s, query_terms)) for s in sections],
                key=lambda x: x[1],
                reverse=True,
            )
            best, best_score = scored[0]
            if best_score > 0:
                text = f"{best.get('heading', '')}\n{best.get('body', '')}".strip()
                return truncate_clean_markdown(text, budget)
    except Exception:
        pass
    return truncate_clean_markdown(skill_content, budget)
