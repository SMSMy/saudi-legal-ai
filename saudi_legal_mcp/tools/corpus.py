"""
corpus.py — verbatim article records and article-level retrieval.

The corpus is the only place where `text_origin: official_verbatim` is produced.
Hand-written summaries in `sources/` are complementary commentary and are never
returned as quotes.

Storage layout (one JSON file per instrument):

    saudi_legal_mcp/data/corpus/labor-law.json
    saudi_legal_mcp/data/corpus/civil-transactions-law.json
    saudi_legal_mcp/data/corpus/pdpl.json
    saudi_legal_mcp/data/corpus/pdpl-exec-regulations.json

Each file carries its own `document_url`, `fetched_at`, `fetched_by`,
`source_sha256`, and `articles[]`.  Per-article records carry a hash of the
article text, their own provenance level, and an optional BOE Viewer URL.

No network access happens here.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.arabic import normalize_arabic, synonym_variants, tokenize_query
from saudi_legal_mcp.tools.article_numbers import parse_arabic_article_number
from saudi_legal_mcp.tools.fts import clear_fts_cache, expand_query_term, get_fts_index
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    LINK_ARTICLE,
    LINK_DOCUMENT,
    PROVENANCE_ARTICLE_LEVEL,
    PROVENANCE_FETCHED_OFFICIAL,
    RESEARCH_NOTICE,
    TEXT_ORIGIN_OFFICIAL,
    article_link_citation,
    best_provenance_level,
    build_answer_markdown,
    citation,
    provenance_envelope,
)

# Source IDs whose primary content is a verbatim corpus.  The hand-written
# summary remains available for commentary/topic lookup, but is not used as a
# quote when the corpus answers.
CORPUS_FILES: dict[str, tuple[str, ...]] = {
    "labor-law": ("labor-law",),
    "civil-transactions-law": ("civil-transactions-law",),
    "pdpl": ("pdpl", "pdpl-exec-regulations"),
    "commercial-courts": ("commercial-courts",),
    "commercial-courts-exec-reg": ("commercial-courts-exec-reg",),
    "companies-law": ("companies-law",),
    "arbitration-law": ("arbitration-law",),
    "e-commerce-law": ("e-commerce-law",),
    "evidence-law": ("evidence-law",),
    "bankruptcy-law": ("bankruptcy-law",),
    "whistleblower-protection": ("whistleblower-protection",),
    "enforcement-law": ("enforcement-law",),
    "enforcement-exec-reg": ("enforcement-exec-reg",),
    "pleadings-law": ("pleadings-law",),
    "pleadings-exec-reg": ("pleadings-exec-reg",),
    "judicial-costs-law": ("judicial-costs-law",),
    "judicial-costs-exec-reg": ("judicial-costs-exec-reg",),
    "labor-exec-reg": ("labor-exec-reg",),
    "labor-inspection-reg": ("labor-inspection-reg",),
    "gosi-law": ("gosi-law",),
    "gosi-exec-reg": ("gosi-exec-reg",),
    "gosi-law-1421": ("gosi-law-1421",),
    "saned-law": ("saned-law",),
    "real-estate-registration-law": ("real-estate-registration-law",),
    "real-estate-registration-exec-reg": ("real-estate-registration-exec-reg",),
    "unit-ownership-law": ("unit-ownership-law",),
    "unit-ownership-exec-reg": ("unit-ownership-exec-reg",),
    "real-estate-brokerage-law": ("real-estate-brokerage-law",),
    "off-plan-sales-law": ("off-plan-sales-law",),
    "non-saudi-property-law": ("non-saudi-property-law",),
    "vat-law": ("vat-law",),
    "rett-law": ("rett-law",),
    "copyright-law": ("copyright-law",),
    "trademarks-law": ("trademarks-law",),
    "patents-law-1425": ("patents-law-1425",),
    "patents-utility-models-law": ("patents-utility-models-law",),
    "designs-law": ("designs-law",),
    "plant-varieties-law": ("plant-varieties-law",),
    "commercial-agency-law": ("commercial-agency-law",),
    "e-transactions-law": ("e-transactions-law",),
    "competition-law": ("competition-law",),
    "legal-profession-law": ("legal-profession-law",),
    "legal-profession-exec-reg": ("legal-profession-exec-reg",),
    "sports-law": ("sports-law",),
    "aml-law": ("aml-law",),
}

_EXPLICIT_ART_ID_PART = (
    r"[0-9٠-٩]{1,4}"
    r"(?:\s*/\s*[0-9٠-٩]{1,4})?"
    r"(?:\s+مكرر(?:\s*\(\s*[0-9٠-٩]{1,2}(?![0-9٠-٩])\s*\)|\s+[0-9٠-٩]{1,2}(?![0-9٠-٩]))?)?"
)
_EXPLICIT_ART_NUM_RE = re.compile(
    r"(?:^|(?<=[\s(«\"وبفك]))(?:"
    rf"(?:المادة|للمادة|مادة)\s*(?:رقم\s*)?\(?\s*({_EXPLICIT_ART_ID_PART})\s*\)?"
    r"|(?:اللائحة|لائحة|الفقرة|فقرة)\s*(?:رقم\s*)?\(?\s*([0-9٠-٩]{1,4}\s*/\s*[0-9٠-٩]{1,4})\s*\)?"
    r")"
)
_EXPLICIT_MULTI_ART_RE = re.compile(
    r"(?:^|(?<=[\s(«\"وبفك]))(?:المادتان|المادتين|للمادتين|المواد)\s*(?:رقم\s*)?"
    rf"((?:[`(]?\s*{_EXPLICIT_ART_ID_PART}\s*[`)]?(?:\s*(?:[،,]\s*و|[،,و]|[–—-])\s*[`(]?\s*{_EXPLICIT_ART_ID_PART}\s*[`)]?)+))"
)
_EXPLICIT_SINGLE_ID_RE = re.compile(rf"({_EXPLICIT_ART_ID_PART})")
_EXPLICIT_RANGE_RE = re.compile(r"(\d{1,4})\s*[–—-]\s*(\d{1,4})")
_EXPLICIT_ART_PREFIX_RE = re.compile(
    r"(?:^|(?<=[\s(«\"وبفك]))(?:المادة|للمادة|مادة)\s+"
)
_CLAUSE_STOP_RE = re.compile(r"[،.,؛؟!\n]")


def _normalize_article_id_token(raw_val: str) -> str:
    """Canonicalize Arabic-Indic digits, slash spacing, and مكرر suffixes:
    e.g. '١٦ مكرر (١)' -> '16 مكرر 1', '٥ / ١٧' -> '5/17'."""
    val = raw_val.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    val = re.sub(r"\s*/\s*", "/", val)
    val = re.sub(r"مكرر\s*\(\s*(\d+)\s*\)", r"مكرر \1", val)
    return re.sub(r"\s+", " ", val).strip()


def _explicit_article_numbers(query: str) -> set[str]:
    """Extract article numbers explicitly named by the user in a query.

    Supports numeric references (`المادة 35`, `للمادة 212`, `المادة رقم ١٠١`),
    compound implementing-regulation references (`المادة 1/163`, `الفقرة ٥/١٧`),
    `مكرر` references (`المادة 22 مكرر`, `المادة 16 مكرر 1`),
    and Arabic ordinal word forms of arbitrary magnitude (`المادة الأولى`,
    `المادة الحادية عشرة`, `المادة الثانية عشرة بعد المائتين`, `المادة الأولى
    بعد الثلاثمائة`), using longest-valid-prefix matching against the closed
    Arabic number vocabulary in `parse_arabic_article_number` so trailing
    conjunctions (`وتعديلاتها`, `والفقرة (ب)`, `والنظام التجاري`, `والمادة ...`)
    never swallow or break the article number.
    """
    text = query or ""
    found: set[str] = set()
    for match in _EXPLICIT_ART_NUM_RE.finditer(text):
        raw_val = match.group(1) or match.group(2) or ""
        val = _normalize_article_id_token(raw_val)
        if val:
            found.add(val)

    for match in _EXPLICIT_MULTI_ART_RE.finditer(text):
        chunk = match.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
        for rmatch in _EXPLICIT_RANGE_RE.finditer(chunk):
            start, end = int(rmatch.group(1)), int(rmatch.group(2))
            if 0 < end - start <= 10:
                for n in range(start, end + 1):
                    found.add(str(n))
        for imatch in _EXPLICIT_SINGLE_ID_RE.finditer(chunk):
            val = _normalize_article_id_token(imatch.group(1))
            if val:
                found.add(val)

    for match in _EXPLICIT_ART_PREFIX_RE.finditer(text):
        tail = text[match.end():match.end() + 100]
        # Stop at clause/sentence punctuation so we don't bleed across clauses.
        clause = _CLAUSE_STOP_RE.split(tail, maxsplit=1)[0]
        raw_tokens = clause.split()[:7]
        if not raw_tokens:
            continue
        # Strip outer parens/quotes on individual tokens for matching, but skip
        # pure digit or compound-digit tokens (already handled above).
        tokens = [t.strip("()«»\"'[]-:") for t in raw_tokens]
        first_ascii = tokens[0].translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
        if not first_ascii or re.fullmatch(r"\d+(?:/\d+)?", first_ascii):
            continue
        for k in range(len(tokens), 0, -1):
            candidate = " ".join(tokens[:k]).strip()
            if not candidate:
                continue
            num = parse_arabic_article_number(candidate)
            if num is not None:
                found.add(str(num))
                break
    return found


def clear_corpus_caches() -> None:
    load_corpus_file.cache_clear()
    clear_fts_cache()


def corpus_dir() -> Path:
    return get_repo_path() / "corpus"


@lru_cache(maxsize=32)
def load_corpus_file(stem: str) -> Optional[dict]:
    """Load one corpus JSON file, or None when absent/invalid."""
    path = corpus_dir() / f"{stem}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        return None
    return data


def available_corpus_sources() -> list[str]:
    """Return source IDs that currently have at least one corpus file."""
    return sorted(
        source_id
        for source_id in CORPUS_FILES
        if any(load_corpus_file(stem) for stem in CORPUS_FILES[source_id])
    )


def has_corpus(source_id: str) -> bool:
    return source_id in CORPUS_FILES and any(
        load_corpus_file(stem) for stem in CORPUS_FILES[source_id]
    )


def load_source_corpora(source_id: str) -> list[dict]:
    """Return all corpus instruments for a source ID, in declared order."""
    return [
        corpus
        for stem in CORPUS_FILES.get(source_id, ())
        if (corpus := load_corpus_file(stem)) is not None
    ]


def iter_articles(source_id: str) -> Iterable[dict]:
    """Yield article dicts, each annotated with its parent corpus metadata."""
    for corpus in load_source_corpora(source_id):
        for article in corpus.get("articles", []):
            yield {**article, "_corpus": corpus}


def _article_number(article: dict) -> Optional[str]:
    value = article.get("article")
    if value is None:
        return None
    return str(value).strip()


def get_article(source_id: str, article_number: str | int) -> Optional[dict]:
    """Return one article record by number, preferring in-force text.

    Duplicate numbers are possible on BOE pages when an article was added or
    renumbered.  Records carry `status`/`duplicate`; the last in-force record
    wins.  The earlier one remains available in the corpus file.
    """
    wanted = _normalize_article_id_token(str(article_number))
    found: Optional[dict] = None
    for article in iter_articles(source_id):
        if _article_number(article) != wanted:
            continue
        if article.get("status") == "canceled":
            continue
        found = article
    return found


def _is_operative(article: dict) -> bool:
    """Phase A + M0 gate: neither a canceled article nor a stale base text
    predating a later amendment may ever be quoted as an in-force rule.

    Defense in depth (D-025): `status == "canceled"` ALWAYS fails closed here
    even if a legacy corpus file still carries `text_status == "operative"`
    (e.g., commercial-courts arts 38–39 prior to M0).
    """
    if article.get("status") == "canceled":
        return False
    status = article.get("text_status")
    if status in ("base_not_operative", "canceled", "historical_only"):
        return False
    if status == "operative":
        return True
    # Fail closed for legacy files without the tag.
    return article.get("status") not in ("amended", "canceled")


def _score_article(article: dict, query_terms: list[str]) -> int:
    """Keyword score over label + text + chapter + amendment quoted text."""
    amendment_text = article.get("amendment_history") or ""
    haystack = normalize_arabic(
        " ".join(
            str(article.get(key, ""))
            for key in ("article_label", "text", "chapter", "instrument")
        ).lower()
        + " "
        + str(amendment_text).lower()
    )
    score = 0
    for term in query_terms:
        matched = False
        for variant in expand_query_term(term):
            if variant and variant in haystack:
                matched = True
                break
            if len(variant) > 2 and variant.startswith("ال") and variant[2:] in haystack:
                matched = True
                break
            if len(variant) >= 2 and ("ال" + variant) in haystack:
                matched = True
                break
        if matched:
            score += 1
    return score


def _fts_index_for(source_id: str):
    corpora = load_source_corpora(source_id)
    stems = CORPUS_FILES.get(source_id, ())
    corpora_ids = tuple(id(c) for c in corpora)
    return get_fts_index(
        str(corpus_dir()),
        source_id,
        stems,
        corpora_ids,
        iter_articles,
        _is_operative,
    )


def search_articles(
    query: str,
    source_id: str,
    *,
    limit: int = 3,
    article_hints: Optional[Iterable[str]] = None,
) -> list[dict]:
    """Return the best verbatim articles for a query via local SQLite FTS5/BM25.

    Uses an in-memory SQLite FTS5 index (zero external dependencies, 100%
    offline) combining BM25 IDF weighting, Arabic normalization/synonyms,
    direct article-number routing, and Phase A grounded hints.
    Canceled and stale base articles never enter the operative index.
    """
    if not has_corpus(source_id):
        return []

    hint_numbers: set[str] = set()
    if article_hints:
        for number in article_hints:
            hint_numbers.add(str(number).strip())

    explicit_numbers = _explicit_article_numbers(query)

    # Definition intent: only then do Articles 1-2 keep full weight.
    _DEF_MARKERS = ("تعريف", "معنى", "مصطلح", "يقصد", "عرف", "مفهوم", "يقصدب")
    norm_query = normalize_arabic(query.lower())
    definition_intent = any(m in norm_query for m in _DEF_MARKERS)

    index = _fts_index_for(source_id)
    return index.query_operative(
        query,
        limit=limit,
        hint_numbers=hint_numbers,
        explicit_numbers=explicit_numbers,
        definition_intent=definition_intent,
    )


def stale_matches(
    query: str,
    source_id: str,
    *,
    limit: int = 2,
) -> list[dict]:
    """Best base-scored stale rows (for the Phase A fallback gate).

    Pure detection: raw keyword score via cached stale FTS5 index, no hint
    boost, no limit games. Returns at most `limit` rows ordered by
    (score desc, article asc).
    """
    if not has_corpus(source_id):
        return []
    index = _fts_index_for(source_id)
    return index.query_stale(query, limit=limit)


def _find_corpus(source_id: str, article: dict) -> Optional[dict]:
    for corpus in load_source_corpora(source_id):
        for candidate in corpus.get("articles", []):
            if candidate is article or candidate.get("id") == article.get("id"):
                return corpus
    return None


def article_citations(article: dict, corpus: Optional[dict] = None) -> list[dict]:
    """Build honest citations for an article record."""
    corpus = corpus or article.get("_corpus") or {}
    links: list[dict] = []
    seen: set[str] = set()

    article_url = article.get("article_url")
    if article_url and article_url not in seen:
        links.append(article_link_citation(article_url))
        seen.add(article_url)

    document_url = article.get("document_url") or corpus.get("document_url")
    if document_url and document_url not in seen:
        links.append(citation(document_url))
        seen.add(document_url)

    return links


def article_record(article: dict) -> dict:
    """Convert a corpus article into a quote record with provenance."""
    corpus = article.get("_corpus") or {}
    citations = article_citations(article, corpus)
    provenance_level = article.get("provenance_level") or (
        PROVENANCE_ARTICLE_LEVEL
        if any(c["link_type"] == LINK_ARTICLE for c in citations)
        else PROVENANCE_FETCHED_OFFICIAL
    )
    fetched_at = article.get("fetched_at") or corpus.get("fetched_at")
    is_canceled = article.get("status") == "canceled"
    operative = _is_operative(article)
    effective_text_status = (
        "canceled"
        if is_canceled
        else article.get("text_status", "operative")
    )
    quote_policy = (
        "historical_only"
        if is_canceled
        else ("allow_verbatim" if operative else "stale_base_not_quotable")
    )
    return {
        "id": article.get("id"),
        "article_key": article.get("article_key") or article.get("id"),
        "article": article.get("article"),
        "article_label": article.get("article_label"),
        "text": article.get("text"),
        "text_origin": TEXT_ORIGIN_OFFICIAL,
        "text_status": effective_text_status,
        "is_operative": operative,
        "quote_policy": quote_policy,
        "provenance_level": provenance_level,
        "status": article.get("status", "in_force"),
        "chapter": article.get("chapter"),
        "instrument": article.get("instrument") or corpus.get("instrument"),
        "amendment_history": article.get("amendment_history"),
        # Structured ops (plan §2.2) ride along for transparency; the
        # composed text itself is NEVER attached to a quote in v1 —
        # needs_review candidates live only on the direct record
        # (get_article) pending licensed review.
        "amendments": article.get("amendments", []),
        "consolidation_status": article.get("consolidation_status", "not_required"),
        "consolidation_method": article.get("consolidation_method"),
        "display_text": article.get("display_text"),
        "display_note": article.get("display_note"),
        "document_url": article.get("document_url") or corpus.get("document_url"),
        "article_url": article.get("article_url"),
        "fetched_at": fetched_at,
        "fetched_by": article.get("fetched_by") or corpus.get("fetched_by"),
        "sha256": article.get("sha256"),
        "citations": citations,
    }


def corpus_answer_markdown(quotes: list[dict], source_title: str) -> str:
    """Build the ready-to-paste answer for verbatim quotes."""
    if not quotes:
        return ""
    parts: list[str] = [f"## اقتباس رسمي — {source_title}"]
    for quote in quotes:
        parts.append(
            build_answer_markdown(
                title=quote.get("article_label") or f"المادة {quote.get('article')}",
                content=quote.get("text"),
                citations=quote.get("citations", []),
                text_origin=TEXT_ORIGIN_OFFICIAL,
                provenance_level=quote.get("provenance_level", ""),
                fetched_at=quote.get("fetched_at"),
                article_label=None,
                include_disclaimer=False,
            )
        )
    parts.append(f"**إخلاء المسؤولية:** {DISCLAIMER} {RESEARCH_NOTICE}")
    return "\n\n".join(parts)


def _derive_corpus_freshness(corpus: dict, has_quotes: bool) -> str:
    """Derive freshness honestly (M0 / §8.5): never claim `synced` merely
    because a local quote exists without a recorded content check."""
    if not has_quotes:
        return "unverified"
    if corpus.get("drift_detected") is True:
        return "drift_detected"
    if corpus.get("last_content_check_at"):
        return "current_by_content_check"
    return "unmonitored"


def corpus_envelope(
    source_id: str,
    quotes: list[dict],
    *,
    citation_note: Optional[str] = None,
) -> dict:
    """Return the common fields for a corpus-backed response."""
    corpora = load_source_corpora(source_id)
    first = corpora[0] if corpora else {}
    all_citations = [c for q in quotes for c in q.get("citations", [])]
    fetched_at = first.get("fetched_at")
    return {
        "as_of": (fetched_at or "")[:10] or None,
        "insufficient_evidence": not bool(quotes),
        "quotes": quotes,
        "commentary": [],
        "provenance": provenance_envelope(
            all_citations,
            fetched_at=fetched_at,
            sha256=first.get("source_sha256"),
            freshness=_derive_corpus_freshness(first, bool(quotes)),
            citation_note=citation_note,
        ),
        "answer_markdown": corpus_answer_markdown(
            quotes,
            first.get("title_ar") or source_id,
        ),
        "text_origin": TEXT_ORIGIN_OFFICIAL,
        # Response-level level is only article_level when every quote has a
        # real article link; otherwise the honest level is fetched_official.
        "provenance_level": (
            PROVENANCE_ARTICLE_LEVEL
            if quotes and all(
                q.get("provenance_level") == PROVENANCE_ARTICLE_LEVEL for q in quotes
            )
            else (PROVENANCE_FETCHED_OFFICIAL if quotes else "unlinked")
        ),
        "fetched_at": fetched_at,
        "source_document": (
            {"url": first.get("document_url"), **citation(first["document_url"])}
            if first.get("document_url")
            else None
        ),
        "disclaimer": DISCLAIMER,
    }


def _article_status_counts(articles: list[dict]) -> dict:
    """Separate article counts by legal status (M0 / D-025).

    `article_count` is total stored records (including canceled) and is never
    presented as the count of in-force articles.
    """
    in_force = sum(1 for a in articles if a.get("status", "in_force") == "in_force")
    amended = sum(1 for a in articles if a.get("status") == "amended")
    added = sum(1 for a in articles if a.get("status") == "added")
    canceled = sum(1 for a in articles if a.get("status") == "canceled")
    active = sum(1 for a in articles if a.get("status") != "canceled")
    operative = sum(1 for a in articles if _is_operative(a))
    return {
        "article_count": len(articles),
        "active_count": active,
        "in_force_count": in_force,
        "amended_count": amended,
        "added_count": added,
        "canceled_count": canceled,
        "operative_count": operative,
        "status_breakdown": {
            "in_force": in_force,
            "amended": amended,
            "added": added,
            "canceled": canceled,
        },
    }


def corpus_file_stats(stem: str) -> dict:
    """Counts for one corpus file (no merging). Used to avoid the ambiguous
    pdpl=81 single number: pdpl-law is 43, pdpl-exec-regulations is 38."""
    corpus = load_corpus_file(stem)
    if not corpus:
        return {}
    articles = corpus.get("articles", [])
    return {
        "stem": stem,
        **_article_status_counts(articles),
        "verbatim_count": sum(
            1 for a in articles if a.get("text_origin") == TEXT_ORIGIN_OFFICIAL
        ),
        "article_url_count": sum(1 for a in articles if a.get("article_url")),
        "fetched_at": corpus.get("fetched_at"),
        "document_url": corpus.get("document_url"),
    }


def corpus_stats(source_id: str) -> dict:
    """Counts used by list_legal_domains and tests."""
    corpora = load_source_corpora(source_id)
    if not corpora:
        return {}
    articles = [a for c in corpora for a in c.get("articles", [])]
    return {
        "instrument_count": len(corpora),
        **_article_status_counts(articles),
        "verbatim_count": sum(
            1 for a in articles if a.get("text_origin") == TEXT_ORIGIN_OFFICIAL
        ),
        "article_url_count": sum(1 for a in articles if a.get("article_url")),
        "fetched_at": max((c.get("fetched_at") or "" for c in corpora), default=None),
    }


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
