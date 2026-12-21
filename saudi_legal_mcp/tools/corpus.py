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
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.arabic import normalize_arabic
from saudi_legal_mcp.tools.article_numbers import parse_arabic_article_number
from saudi_legal_mcp.tools.catalog import (
    catalog_entries,
    domain_coverage,
    instrument_effective_date,
)
from saudi_legal_mcp.tools.fts import (
    clear_fts_cache,
    count_token_term_hits,
    extract_law_name_sequences,
    get_fts_index,
    get_global_fts_index,
    normalize_for_fts,
    strip_law_name_mentions,
)
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    LINK_ARTICLE,
    PROVENANCE_ARTICLE_LEVEL,
    PROVENANCE_FETCHED_OFFICIAL,
    RESEARCH_NOTICE,
    TEXT_ORIGIN_OFFICIAL,
    article_link_citation,
    build_answer_markdown,
    citation,
    provenance_envelope,
)

# Source IDs whose primary content is a verbatim corpus, derived dynamically
# from `catalog.json` (single source of truth).  `pdpl` keeps its merged view
# over both the statute and its implementing regulation while
# `pdpl-exec-regulations` is also directly queryable as its own source_id.
_MULTI_STEM_OVERRIDES: dict[str, tuple[str, ...]] = {
    "pdpl": ("pdpl", "pdpl-exec-regulations"),
}


def _build_corpus_files() -> dict[str, tuple[str, ...]]:
    mapping: dict[str, tuple[str, ...]] = {}
    for entry in catalog_entries():
        if entry.get("content_status") != "official_verbatim_local":
            continue
        stem = str(entry.get("corpus_stem") or "").strip()
        if not stem:
            continue
        runtime_id = str(
            entry.get("runtime_source_id") or entry.get("document_id") or ""
        ).strip()
        if not runtime_id:
            continue
        existing = mapping.get(runtime_id, ())
        if stem not in existing:
            mapping[runtime_id] = existing + (stem,)
    for runtime_id, stems in _MULTI_STEM_OVERRIDES.items():
        if runtime_id in mapping or any(stems):
            merged: list[str] = []
            for st in stems:
                if st not in merged:
                    merged.append(st)
            for st in mapping.get(runtime_id, ()):
                if st not in merged:
                    merged.append(st)
            mapping[runtime_id] = tuple(merged)
    return dict(sorted(mapping.items()))


CORPUS_FILES: dict[str, tuple[str, ...]] = _build_corpus_files()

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


_REQ_ART_PREFIX_RE = re.compile(
    r"^(?:المادة|للمادة|مادة|اللائحة|لائحة|الفقرة|فقرة)\s*(?:رقم\s*)?"
)
_REQ_ART_MUKARRAR_TAIL_RE = re.compile(r"\s+(مكرر(?:\s+\d+)?)$")


def normalize_requested_article(raw: str | int) -> str:
    """Normalize a directly requested article reference into canonical corpus key.

    Handles digits, Arabic-Indic numerals, compound slash numbering (`1/163`),
    `مكرر` variants (`16-مكرر-1`, `16 مكرر (1)`, `22-مكرر`), optional prefixes
    (`المادة 84`), and Arabic ordinal words (`الرابعة والثمانون`).
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    text = re.sub(r"مكرر\s*\(\s*(\d+)\s*\)", r"مكرر \1", text)
    text = text.strip("()[]«»\"'`").strip()
    text = _REQ_ART_PREFIX_RE.sub("", text).strip().strip("()[]«»\"'`").strip()
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s*-\s*مكرر\s*-\s*(\d+)", r" مكرر \1", text)
    text = re.sub(r"\s*-\s*مكرر\b", " مكرر", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    if re.fullmatch(r"\d+(?:/\d+)?(?:\s+مكرر(?:\s+\d+)?)?", text):
        return text
    suffix = ""
    head = text
    m_tail = _REQ_ART_MUKARRAR_TAIL_RE.search(text)
    if m_tail:
        suffix = m_tail.group(1)
        head = text[: m_tail.start()].strip()
    parsed = parse_arabic_article_number(head)
    if parsed is not None:
        return f"{parsed} {suffix}" if suffix else str(parsed)
    return text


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
    _article_lookup_map.cache_clear()
    _corpus_file_stats_cached.cache_clear()
    _corpus_stats_cached.cache_clear()
    clear_fts_cache()
    from saudi_legal_mcp.tools.xrefs import clear_xrefs_cache

    clear_xrefs_cache()


def corpus_dir() -> Path:
    return get_repo_path() / "corpus"


@lru_cache(maxsize=128)
def load_corpus_file(stem: str) -> Optional[dict]:
    """Load one corpus JSON file, or None when absent/invalid."""
    if (
        not isinstance(stem, str)
        or not stem.strip()
        or ".." in stem
        or "/" in stem
        or "\\" in stem
    ):
        return None
    base_dir = corpus_dir().resolve()
    path = (base_dir / f"{stem}.json").resolve()
    if path.parent != base_dir or not path.exists():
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


@lru_cache(maxsize=64)
def _article_lookup_map(source_id: str) -> dict[str, tuple[dict, ...]]:
    """Build an O(1) normalized-number -> articles map for one `source_id`."""
    buckets: dict[str, list[dict]] = {}
    for article in iter_articles(source_id):
        raw_num = str(article.get("article") or "").strip()
        if not raw_num:
            continue
        k1 = _normalize_article_id_token(raw_num)
        if k1:
            buckets.setdefault(k1, []).append(article)
        k2 = normalize_requested_article(raw_num)
        if k2 and k2 != k1:
            buckets.setdefault(k2, []).append(article)
    return {k: tuple(v) for k, v in buckets.items()}


def lookup_articles_by_number(
    source_id: str,
    raw_article: str | int,
) -> tuple[str, list[dict]]:
    """O(1) direct article lookup returning `(normalized_key, matched_rows)`."""
    key = normalize_requested_article(raw_article)
    if not key:
        return "", []
    return key, list(_article_lookup_map(source_id).get(key, ()))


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


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _resolve_as_of_iso(as_of: Optional[str] = None) -> str:
    """Resolve an ISO date string (YYYY-MM-DD) for effective-date gating."""
    if as_of:
        candidate = str(as_of).strip()[:10]
        if _ISO_DATE_RE.match(candidate):
            return candidate
    return date.today().isoformat()


def instrument_effective_status(
    corpus: Optional[dict],
    *,
    as_of: Optional[str] = None,
) -> dict:
    """Evaluate instrument-level effective status dynamically as of `as_of`
    (defaults to today's ISO date).

    Returns:
        {
          "instrument_status": "in_force" | "not_yet_effective" | "superseded",
          "not_yet_effective": bool,
          "superseded": bool,
          "is_operative_now": bool,
          "effective_on_iso": Optional[str],
          "as_of": str,
          "published_at": Optional[str],
          "effective_note": Optional[str],
        }
    """
    ref_iso = _resolve_as_of_iso(as_of)
    meta = corpus or {}
    law_key = str(meta.get("law") or "").strip()
    eff_iso = meta.get("effective_on_iso") or (
        instrument_effective_date(law_key) if law_key else None
    )
    if eff_iso is not None:
        eff_iso = str(eff_iso).strip()[:10]
        if not _ISO_DATE_RE.match(eff_iso):
            eff_iso = None

    explicit_status = str(
        meta.get("instrument_status")
        or (meta.get("law_metadata") or {}).get("law_status")
        or meta.get("law_status")
        or ""
    ).strip().lower()

    if explicit_status in ("superseded", "canceled", "repealed"):
        status = "superseded"
    elif eff_iso and ref_iso < eff_iso:
        status = "not_yet_effective"
    else:
        status = "in_force"

    return {
        "instrument_status": status,
        "not_yet_effective": status == "not_yet_effective",
        "superseded": status == "superseded",
        "is_operative_now": status == "in_force",
        "effective_on_iso": eff_iso,
        "as_of": ref_iso,
        "published_at": meta.get("published_at"),
        "effective_note": meta.get("effective_note"),
    }


def source_effective_status(
    source_id: str,
    *,
    as_of: Optional[str] = None,
) -> dict:
    """Evaluate instrument-level effective status for a runtime `source_id`."""
    corpora = load_source_corpora(source_id)
    if corpora:
        return instrument_effective_status(corpora[0], as_of=as_of)
    return instrument_effective_status({"law": source_id}, as_of=as_of)


def _is_article_text_operative(article: dict) -> bool:
    """Article-level check (independent of parent instrument effective date).

    Defense in depth (D-025): `status == "canceled"` ALWAYS fails closed here
    even if a legacy corpus file still carries `text_status == "operative"`.
    """
    if article.get("status") == "canceled":
        return False
    status = article.get("text_status")
    if status in (
        "base_not_operative",
        "canceled",
        "historical_only",
        "not_yet_effective",
        "superseded",
    ):
        return False
    if status == "operative":
        return True
    # Fail closed for legacy files without the tag.
    return article.get("status") not in ("amended", "canceled")


def _is_operative(article: dict, *, as_of: Optional[str] = None) -> bool:
    """Phase A + M0 + Phase 1 gate: neither a canceled article, nor a stale
    base text predating a later amendment, nor an article from a deferred
    instrument whose `effective_on_iso` has not yet arrived may be quoted as
    an in-force operative rule."""
    if not _is_article_text_operative(article):
        return False
    parent = article.get("_corpus")
    if parent is not None:
        inst = instrument_effective_status(parent, as_of=as_of)
        if not inst["is_operative_now"]:
            return False
    return True


def _is_upcoming_article(article: dict, *, as_of: Optional[str] = None) -> bool:
    """True for non-canceled operative-wording articles belonging to a
    published instrument that has NOT YET entered into force as of `as_of`."""
    if not _is_article_text_operative(article):
        return False
    parent = article.get("_corpus")
    if parent is None:
        return False
    return instrument_effective_status(parent, as_of=as_of)["not_yet_effective"]


_DEF_MARKERS = ("تعريف", "معنى", "مصطلح", "يقصد", "عرف", "مفهوم", "يقصدب")


def _has_definition_intent(query: str) -> bool:
    norm_query = normalize_arabic((query or "").lower())
    return any(m in norm_query for m in _DEF_MARKERS)


def _score_article(article: dict, query_terms: list[str]) -> int:
    """Token-boundary keyword score over label + text + chapter + amendment text.

    Shares `count_token_term_hits` with `CorpusFTSIndex._term_hits` so
    operative-vs-stale comparisons stay strictly apples-to-apples.
    """
    amendment_text = article.get("amendment_history") or ""
    norm_body = normalize_for_fts(
        " ".join(
            str(article.get(key, ""))
            for key in ("article_label", "text", "chapter", "instrument")
        )
        + " "
        + str(amendment_text)
    )
    return count_token_term_hits(norm_body, query_terms)


def strip_source_law_names(query: str, source_id: str) -> str:
    """Strip explicit mentions of `source_id`'s own instrument title from a
    query so query-scoring matches reconcile between FTS, stale comparison and
    summary anchoring."""
    corpora = load_source_corpora(source_id)
    if not corpora:
        return query
    titles = [str(c.get("title_ar") or "") for c in corpora]
    return strip_law_name_mentions(query, extract_law_name_sequences(titles))


def _fts_index_for(source_id: str, *, as_of: Optional[str] = None):
    corpora = load_source_corpora(source_id)
    stems = CORPUS_FILES.get(source_id, ())
    corpora_ids = tuple(id(c) for c in corpora)
    as_of_key = _resolve_as_of_iso(as_of)
    content_hashes = tuple(str(c.get("content_sha256") or "") for c in corpora)
    effective_states = tuple(
        f"{c.get('law') or ''}:{instrument_effective_status(c, as_of=as_of_key)['instrument_status']}"
        for c in corpora
    )
    return get_fts_index(
        str(corpus_dir()),
        source_id,
        stems,
        corpora_ids,
        iter_articles,
        _is_operative,
        _is_upcoming_article,
        as_of_key,
        content_hashes,
        effective_states,
    )


def search_articles_with_meta(
    query: str,
    source_id: str,
    *,
    limit: int = 3,
    article_hints: Optional[Iterable[str]] = None,
    include_upcoming: bool = False,
    as_of: Optional[str] = None,
) -> tuple[list[dict], list[str]]:
    """Like `search_articles`, also returning dominance-pruned article numbers
    so callers can expose them in `dropped_unanchored_quotes`."""
    if not has_corpus(source_id):
        return [], []

    hint_numbers: set[str] = set()
    if article_hints:
        for number in article_hints:
            hint_numbers.add(str(number).strip())

    explicit_numbers = _explicit_article_numbers(query)
    definition_intent = _has_definition_intent(query)

    index = _fts_index_for(source_id, as_of=as_of)
    pruned: list[str] = []
    results = index.query_operative(
        query,
        limit=limit,
        hint_numbers=hint_numbers,
        explicit_numbers=explicit_numbers,
        definition_intent=definition_intent,
        pruned_out=pruned,
    )
    if not results and include_upcoming:
        results = index.query_upcoming(
            query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
        )
    return results, pruned


def _unique_corpus_stem_sources() -> list[tuple[str, str]]:
    """Return sorted deduplicated `(corpus_stem, canonical_source_id)` pairs
    so multi-stem aliases (e.g. `pdpl` -> `pdpl-exec-regulations`) never
    double-index any corpus JSON file inside `GlobalFTSIndex`."""
    by_stem: dict[str, str] = {}
    for entry in catalog_entries():
        if entry.get("content_status") != "official_verbatim_local":
            continue
        stem = str(entry.get("corpus_stem") or "").strip()
        if not stem or stem in by_stem:
            continue
        sid = str(entry.get("runtime_source_id") or entry.get("document_id") or stem).strip()
        by_stem[stem] = sid
    return sorted(by_stem.items())


def _global_entries_for_as_of(as_of_key: str) -> list[tuple[str, dict]]:
    """Load strictly operative `(source_id, article)` pairs across unique stems."""
    entries: list[tuple[str, dict]] = []
    for stem, sid in _unique_corpus_stem_sources():
        corpus = load_corpus_file(stem)
        if not corpus:
            continue
        for article in corpus.get("articles", []):
            annotated = {**article, "_corpus": corpus}
            if _is_operative(annotated, as_of=as_of_key):
                entries.append((sid, annotated))
    return entries


def _global_fts_index(*, as_of: Optional[str] = None):
    as_of_key = _resolve_as_of_iso(as_of)
    stem_pairs = _unique_corpus_stem_sources()
    stems: list[str] = []
    content_hashes: list[str] = []
    effective_states: list[str] = []
    for stem, _sid in stem_pairs:
        corpus = load_corpus_file(stem)
        if not corpus:
            continue
        stems.append(stem)
        content_hashes.append(str(corpus.get("content_sha256") or ""))
        eff = instrument_effective_status(corpus, as_of=as_of_key)["instrument_status"]
        effective_states.append(f"{stem}:{eff}")
    return get_global_fts_index(
        str(corpus_dir()),
        tuple(stems),
        tuple(content_hashes),
        tuple(effective_states),
        as_of_key,
        _global_entries_for_as_of,
    )


def _allowed_sources_for_domain(domain: Optional[str]) -> Optional[frozenset[str]]:
    if not domain:
        return None
    cov = domain_coverage(domain).get("coverage") or {}
    raw_ids = list(cov.get("verbatim_instruments") or [])
    if not raw_ids:
        return frozenset()
    allowed: set[str] = set()
    by_doc = {
        str(e.get("document_id") or "").strip(): e
        for e in catalog_entries()
    }
    for doc_id in raw_ids:
        entry = by_doc.get(doc_id)
        if entry:
            sid = str(entry.get("runtime_source_id") or doc_id).strip()
            stem = str(entry.get("corpus_stem") or "").strip()
            if sid:
                allowed.add(sid)
            if stem:
                allowed.add(stem)
            for extra_stem in CORPUS_FILES.get(sid, ()):
                allowed.add(extra_stem)
        else:
            allowed.add(doc_id)
            for extra_stem in CORPUS_FILES.get(doc_id, ()):
                allowed.add(extra_stem)
    return frozenset(allowed)


def search_global_articles(
    query: str,
    *,
    domain: Optional[str] = None,
    limit: int = 3,
    as_of: Optional[str] = None,
) -> list[dict]:
    """Search strictly operative articles across all deduplicated corpora
    (or narrowed to `domain`'s verbatim instruments)."""
    allowed = _allowed_sources_for_domain(domain)
    if allowed is not None and not allowed:
        return []
    index = _global_fts_index(as_of=as_of)
    return index.query(
        query,
        limit=limit,
        allowed_sources=allowed,
        definition_intent=_has_definition_intent(query),
    )


def search_articles(
    query: str,
    source_id: str,
    *,
    limit: int = 3,
    article_hints: Optional[Iterable[str]] = None,
    include_upcoming: bool = False,
    as_of: Optional[str] = None,
) -> list[dict]:
    """Return the best verbatim articles for a query via local SQLite FTS5/BM25.

    Uses an in-memory SQLite FTS5 index (zero external dependencies, 100%
    offline) combining BM25 IDF weighting, Arabic normalization/synonyms,
    direct article-number routing, and Phase A grounded hints.
    Canceled, stale base, and not-yet-effective articles NEVER enter the
    default operative index (`include_upcoming=False`).
    """
    results, _ = search_articles_with_meta(
        query,
        source_id,
        limit=limit,
        article_hints=article_hints,
        include_upcoming=include_upcoming,
        as_of=as_of,
    )
    return results


def stale_matches(
    query: str,
    source_id: str,
    *,
    limit: int = 2,
    as_of: Optional[str] = None,
) -> list[dict]:
    """Best base-scored stale rows (for the Phase A fallback gate).

    Pure detection: raw keyword score via cached stale FTS5 index, no hint
    boost, no limit games. Returns at most `limit` rows ordered by
    (score desc, article asc).
    """
    if not has_corpus(source_id):
        return []
    index = _fts_index_for(source_id, as_of=as_of)
    return index.query_stale(
        query,
        limit=limit,
        definition_intent=_has_definition_intent(query),
    )


def stale_wins_tie(
    query: str,
    source_id: str,
    operative_articles: list[dict],
    stale_articles: list[dict],
    *,
    as_of: Optional[str] = None,
) -> bool:
    """Unified-IDF tie-breaker when stale_best == operative_best."""
    if not has_corpus(source_id):
        return False
    return _fts_index_for(source_id, as_of=as_of).stale_beats_operative_by_idf(
        query, operative_articles, stale_articles
    )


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


def article_record(article: dict, *, as_of: Optional[str] = None) -> dict:
    """Convert a corpus article into a quote record with provenance."""
    corpus = article.get("_corpus") or {}
    citations = article_citations(article, corpus)
    provenance_level = article.get("provenance_level") or (
        PROVENANCE_ARTICLE_LEVEL
        if any(c["link_type"] == LINK_ARTICLE for c in citations)
        else PROVENANCE_FETCHED_OFFICIAL
    )
    fetched_at = article.get("fetched_at") or corpus.get("fetched_at")
    inst_status = instrument_effective_status(corpus, as_of=as_of)
    is_canceled = article.get("status") == "canceled"
    not_yet_effective = inst_status["not_yet_effective"]
    superseded = inst_status["superseded"]
    if is_canceled:
        operative = False
        effective_text_status = "canceled"
        quote_policy = "historical_only"
    elif not_yet_effective:
        operative = False
        effective_text_status = "not_yet_effective"
        quote_policy = "not_yet_effective_notice"
    elif superseded:
        operative = False
        effective_text_status = "superseded"
        quote_policy = "historical_only"
    else:
        operative = _is_operative(article, as_of=as_of)
        effective_text_status = article.get("text_status", "operative")
        quote_policy = "allow_verbatim" if operative else "stale_base_not_quotable"
    return {
        "id": article.get("id"),
        "article_key": article.get("article_key") or article.get("id"),
        "article": article.get("article"),
        "article_label": article.get("article_label"),
        "text": article.get("text"),
        "text_origin": TEXT_ORIGIN_OFFICIAL,
        "text_status": effective_text_status,
        "is_operative": operative,
        "instrument_status": inst_status["instrument_status"],
        "not_yet_effective": not_yet_effective,
        "effective_on_iso": inst_status["effective_on_iso"],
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


def corpus_answer_markdown(
    quotes: list[dict],
    source_title: str,
    *,
    not_yet_effective: bool = False,
    effective_on_iso: Optional[str] = None,
) -> str:
    """Build the ready-to-paste answer for verbatim quotes."""
    if not quotes:
        return ""
    if not_yet_effective:
        eff_suffix = f" — ينفذ في {effective_on_iso}" if effective_on_iso else ""
        parts: list[str] = [
            f"## نص رسمي منشور (غير نافذ بعد{eff_suffix}) — {source_title}",
            (
                f"**تنبيه نفاذ مؤجّل:** هذا النظام منشور في الجريدة الرسمية لكنه لم يدخل "
                f"حيّز النفاذ بعد{eff_suffix}. لا يُستشهد به كحكم نافذ على الوقائع القائمة حاليًا."
            ),
        ]
    else:
        parts = [f"## اقتباس رسمي — {source_title}"]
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
    as_of: Optional[str] = None,
) -> dict:
    """Return the common fields for a corpus-backed response."""
    corpora = load_source_corpora(source_id)
    first = corpora[0] if corpora else {}
    inst_status = instrument_effective_status(first, as_of=as_of)
    all_citations = [c for q in quotes for c in q.get("citations", [])]
    fetched_at = first.get("fetched_at")
    return {
        "as_of": inst_status["as_of"],
        "instrument_status": inst_status["instrument_status"],
        "not_yet_effective": inst_status["not_yet_effective"],
        "effective_on_iso": inst_status["effective_on_iso"],
        "effective_note": inst_status["effective_note"],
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
            not_yet_effective=inst_status["not_yet_effective"],
            effective_on_iso=inst_status["effective_on_iso"],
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


def _article_status_counts(
    articles: list[dict],
    *,
    corpus: Optional[dict] = None,
    as_of: Optional[str] = None,
) -> dict:
    """Separate article counts by legal status (M0 / D-025 + Phase 1 effective gate).

    `article_count` is total stored records (including canceled) and is never
    presented as the count of in-force articles.
    """
    annotated = (
        [{**a, "_corpus": corpus} if "_corpus" not in a else a for a in articles]
        if corpus is not None
        else articles
    )
    in_force = sum(1 for a in annotated if a.get("status", "in_force") == "in_force")
    amended = sum(1 for a in annotated if a.get("status") == "amended")
    added = sum(1 for a in annotated if a.get("status") == "added")
    canceled = sum(1 for a in annotated if a.get("status") == "canceled")
    active = sum(1 for a in annotated if a.get("status") != "canceled")
    operative = sum(1 for a in annotated if _is_operative(a, as_of=as_of))
    upcoming = sum(1 for a in annotated if _is_upcoming_article(a, as_of=as_of))
    return {
        "article_count": len(annotated),
        "active_count": active,
        "in_force_count": in_force,
        "amended_count": amended,
        "added_count": added,
        "canceled_count": canceled,
        "operative_count": operative,
        "upcoming_count": upcoming,
        "status_breakdown": {
            "in_force": in_force,
            "amended": amended,
            "added": added,
            "canceled": canceled,
        },
    }


@lru_cache(maxsize=256)
def _corpus_file_stats_cached(
    corpus_dir_str: str,
    stem: str,
    as_of_iso: str,
) -> dict:
    corpus = load_corpus_file(stem)
    if not corpus:
        return {}
    articles = corpus.get("articles", [])
    inst_status = instrument_effective_status(corpus, as_of=as_of_iso)
    return {
        "stem": stem,
        "instrument_status": inst_status["instrument_status"],
        "not_yet_effective": inst_status["not_yet_effective"],
        "effective_on_iso": inst_status["effective_on_iso"],
        **_article_status_counts(articles, corpus=corpus, as_of=as_of_iso),
        "verbatim_count": sum(
            1 for a in articles if a.get("text_origin") == TEXT_ORIGIN_OFFICIAL
        ),
        "article_url_count": sum(1 for a in articles if a.get("article_url")),
        "fetched_at": corpus.get("fetched_at"),
        "document_url": corpus.get("document_url"),
    }


def corpus_file_stats(stem: str, *, as_of: Optional[str] = None) -> dict:
    """Counts for one corpus file (no merging). Used to avoid the ambiguous
    pdpl=81 single number: pdpl-law is 43, pdpl-exec-regulations is 38."""
    cached = _corpus_file_stats_cached(
        str(corpus_dir()), stem, _resolve_as_of_iso(as_of)
    )
    if not cached:
        return {}
    return {
        **cached,
        "status_breakdown": dict(cached.get("status_breakdown") or {}),
    }


@lru_cache(maxsize=256)
def _corpus_stats_cached(
    corpus_dir_str: str,
    source_id: str,
    as_of_iso: str,
) -> dict:
    corpora = load_source_corpora(source_id)
    if not corpora:
        return {}
    articles = [{**a, "_corpus": c} for c in corpora for a in c.get("articles", [])]
    inst_status = instrument_effective_status(corpora[0], as_of=as_of_iso)
    return {
        "instrument_count": len(corpora),
        "instrument_status": inst_status["instrument_status"],
        "not_yet_effective": inst_status["not_yet_effective"],
        "effective_on_iso": inst_status["effective_on_iso"],
        **_article_status_counts(articles, as_of=as_of_iso),
        "verbatim_count": sum(
            1 for a in articles if a.get("text_origin") == TEXT_ORIGIN_OFFICIAL
        ),
        "article_url_count": sum(1 for a in articles if a.get("article_url")),
        "fetched_at": max((c.get("fetched_at") or "" for c in corpora), default=None),
    }


def corpus_stats(source_id: str, *, as_of: Optional[str] = None) -> dict:
    """Counts used by list_legal_domains and tests."""
    cached = _corpus_stats_cached(
        str(corpus_dir()), source_id, _resolve_as_of_iso(as_of)
    )
    if not cached:
        return {}
    return {
        **cached,
        "status_breakdown": dict(cached.get("status_breakdown") or {}),
    }


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
