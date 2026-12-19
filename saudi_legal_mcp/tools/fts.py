"""
fts.py — Zero-dependency local SQLite FTS5 / BM25 search engine for Saudi legal corpora.

Uses Python's built-in `sqlite3` with FTS5 and an optional persistent on-disk
SQLite cache keyed by `(FTS_CACHE_SCHEMA_VERSION, source_id, stems,
content_sha256s, effective_states, as_of_key)` — zero external dependencies,
100% offline, works identically for agents with or without browser access.

Design invariants:
  - Operative index (`operative_fts`) holds ONLY non-canceled, operative rows
    (checked via `_is_operative`). Canceled, stale amended, and deferred
    not-yet-effective texts NEVER enter the operative index.
  - Upcoming index (`upcoming_fts`) holds ONLY non-canceled articles whose
    parent instrument has a future `effective_on_iso`.
  - Stale index (`stale_fts`) holds ONLY non-canceled `base_not_operative` rows
    so Phase A stale-wins detection stays fast and exact.
  - Disk cache uses atomic writes (`tmp` -> `os.replace`) and hydrates into an
    in-memory connection via `sqlite3.Connection.backup()`, holding zero open
    file locks on disk and falling back transparently to `:memory:` on any
    readonly/IO/SQLite error. Set `SAUDI_LEGAL_FTS_CACHE_DIR=memory` to
    disable disk caching explicitly.
  - Every FTS5 query token is safely quoted so arbitrary Arabic/English user
    punctuation can never raise an `OperationalError`.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import tempfile
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Optional

from saudi_legal_mcp.tools.arabic import (
    CONTEXTUAL_QUERY_EXPANSION_INHIBITORS,
    CONTEXTUAL_QUERY_EXPANSION_RULES,
    CONTEXTUAL_QUERY_EXPANSION_SCOPES,
    NON_SUBSTANTIVE_TERMS,
    QUERY_TERM_EXPANSIONS,
    SYNONYM_GROUPS,
    find_unsupported_practice_area_terms,
    has_supported_domain_anchor,
    is_generic_practice_area_term,
    normalize_arabic,
    synonym_variants,
    tokenize_query,
)

FTS_CACHE_SCHEMA_VERSION = "3"
_DISABLE_CACHE_VALUES = frozenset({"memory", "none", "off", "0", "false"})

# v0.8.0 Phase 2B — within-source tail pruning ratio derived from the 66-case
# strict evaluation score distribution (post-2A):
#   rank-2 ratio (2nd/1st): p5 = 0.430, p10 = 0.559
#   rank-3 ratio (3rd/1st): p5 = 0.364, p10 = 0.499
# Candidates below 0.40 of their own source's top candidate are pruned as tail,
# while explicitly requested articles and the top candidate of each distinct
# corpus instrument (protecting paired statute/exec-reg files merged under one
# runtime source such as pdpl + pdpl-exec-regulations) are always preserved.
TAIL_PRUNE_RATIO = 0.40

# v0.8.3 — relative dominance pruning: when the top candidate achieves full
# query-term coverage with strong BM25, lower-coverage followers whose raw
# BM25 falls below DOMINANCE_PRUNE_RATIO of the top candidate are pruned and
# recorded for transparency.  Explicit-article queries and per-corpus-stem
# leaders are always protected.
DOMINANCE_PRUNE_RATIO = 0.55
DOMINANCE_MIN_TOP_BM25 = 4.0
DOMINANCE_MIN_TOP_COVERAGE = 0.75


def resolve_fts_cache_dir() -> Optional[Path]:
    """Return the persistent FTS5 cache directory, or None for pure :memory: mode.

    Controlled by `SAUDI_LEGAL_FTS_CACHE_DIR`:
      - unset / empty -> `<tempdir>/saudi-legal-mcp-fts-cache`
      - 'memory' / 'none' / 'off' / '0' / 'false' -> None (in-memory only)
      - any other path -> that directory (never touches git tree or package dir)
    """
    raw = os.environ.get("SAUDI_LEGAL_FTS_CACHE_DIR", "").strip()
    if raw.lower() in _DISABLE_CACHE_VALUES:
        return None
    if raw:
        return Path(raw)
    return Path(tempfile.gettempdir()) / "saudi-legal-mcp-fts-cache"


def compute_fts_cache_key(
    *,
    source_id: str,
    stems: tuple[str, ...],
    content_hashes: tuple[str, ...],
    effective_states: tuple[str, ...] = (),
    as_of_key: str = "",
) -> Optional[str]:
    """Compute a deterministic cache key from corpus `content_sha256` hashes.

    Returns None when any corpus lacks a `content_sha256` (e.g., synthetic
    in-memory test fixtures) so unhashed fixtures never share a disk file.
    """
    if not content_hashes or any(not h for h in content_hashes):
        return None
    parts = [
        f"v={FTS_CACHE_SCHEMA_VERSION}",
        f"src={source_id}",
        f"stems={','.join(stems)}",
        f"sha={','.join(content_hashes)}",
        f"eff={','.join(effective_states)}",
        f"as_of={as_of_key}",
    ]
    return "|".join(parts)


def _cache_file_for_key(cache_dir: Path, cache_key: str) -> Path:
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]
    return cache_dir / f"fts-{FTS_CACHE_SCHEMA_VERSION}-{digest}.sqlite3"

_SAFE_PREFIXES = ("لل", "وال", "بال", "كال", "فال", "ال")
_PROCLITIC_CHARS = ("و", "ل", "ب", "ف", "ك")
_DOC_PROCLITICS = ("و", "ف", "ب", "ل", "ك")
_WORD_RE = re.compile(r"[\u0621-\u064A]{2,}|[a-zA-Z0-9]{2,}")
_SYNONYM_KEYS: frozenset[str] = (
    frozenset(w for g in SYNONYM_GROUPS for w in g)
    | frozenset(QUERY_TERM_EXPANSIONS.keys())
)
_PRONOUN_SUFFIXES = ("ها", "هم", "هن", "كم", "نا", "ه", "ك")
_DEFINITIONS_HEAD_MARKERS = (
    "يقصد بالالفاظ",
    "يقصد بالتعريفات",
    "يقصد بالكلمات والعبارات",
    "يقصد بالعبارات والمصطلحات",
    "تدل العبارات الاتيه",
    "تدل الكلمات والعبارات",
    "المعاني المبينه",
    "المعاني الموضحه",
    "المعاني المذكوره",
    "المعني الموضح",
    "معانيها المشروحه",
    "التعريفات الاتيه",
    "المصطلحات الاتيه",
)


def is_definitions_article(article: dict) -> bool:
    """True when an article is a statutory Definitions glossary (usually Art 1 or 2)."""
    num = str(article.get("article", "")).strip()
    if num not in ("1", "2"):
        return False
    head = normalize_arabic(str(article.get("text") or "")[:260].lower())
    return any(marker in head for marker in _DEFINITIONS_HEAD_MARKERS)


_DocTokenIndex = tuple[frozenset[str], dict[str, tuple[str, ...]]]
_CompiledTerm = tuple[frozenset[str], tuple[str, ...]]


def _iter_doc_tokens(norm_body: str) -> list[tuple[str, bool]]:
    """Split normalized body into `(token, is_folded_contextual)` pairs.

    Only the adjacent discourse phrase ``بناء علي`` (and its conjunction form
    ``وبناء علي``) is folded into ``بناء_علي`` so it no longer masquerades as
    the legal noun ``بناء`` ("construction").  Standalone ``بناء`` in phrases
    like «عقد البناء» أو «أعمال البناء» remains untouched and substantive.
    """
    raw_tokens = norm_body.split()
    out: list[tuple[str, bool]] = []
    i = 0
    n = len(raw_tokens)
    while i < n:
        tok = raw_tokens[i]
        if (
            i + 1 < n
            and raw_tokens[i + 1] == "علي"
            and tok in ("بناء", "وبناء")
        ):
            out.append(("بناء_علي", True))
            i += 2
            continue
        out.append((tok, False))
        i += 1
    return out


def _is_non_substantive_query_term(term: str) -> bool:
    """True when a query term (after normalization + safe prefix stripping)
    belongs to the closed non-substantive sets (discourse fillers or
    statutory frame words)."""
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return False
    candidates: set[str] = {norm, _strip_safe_prefix(norm)}
    for base in list(candidates):
        if len(base) >= 5 and base[0] in _PROCLITIC_CHARS:
            stem = base[1:]
            candidates.add(stem)
            candidates.add(_strip_safe_prefix(stem))
    return any(c in NON_SUBSTANTIVE_TERMS for c in candidates)


def _build_doc_token_index(norm_body: str) -> _DocTokenIndex:
    """Build (exact_forms, prefix4_buckets) for fast O(1)/O(bucket) token-boundary matching.

    Document tokens >= 5 chars starting with an attached Arabic proclitic
    (و/ف/ب/ل/ك) also index their proclitic-stripped form ("لفتره" -> "فتره").
    Short tokens like "لديه" (len 4) are never stripped, preventing "ديه" from
    matching inside "لديه".

    Contextual ``بناء علي`` is folded to ``بناء_علي`` (exact-match only, never
    entered into prefix buckets) so bare ``بناء`` only matches standalone
    construction usage.
    """
    exact_forms: set[str] = set()
    prefix_lists: dict[str, list[str]] = {}
    for tok, folded in _iter_doc_tokens(norm_body):
        if tok not in exact_forms:
            exact_forms.add(tok)
            if not folded and len(tok) >= 4:
                prefix_lists.setdefault(tok[:4], []).append(tok)
        if not folded and len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
            stripped = tok[1:]
            if stripped not in exact_forms:
                exact_forms.add(stripped)
                if len(stripped) >= 4:
                    prefix_lists.setdefault(stripped[:4], []).append(stripped)
    return frozenset(exact_forms), {k: tuple(v) for k, v in prefix_lists.items()}


def _compile_query_terms(query_terms: list[str]) -> list[_CompiledTerm]:
    """Precompile expanded query terms once per query for fast matching.

    Variants >= 4 chars match prefixes ("تقادم" -> "تقادمه") and ta-marbuta
    construct-state inflection ("خدمه" -> "خدمت..." matching "خدمته").
    """
    compiled: list[_CompiledTerm] = []
    for term in query_terms:
        exact: set[str] = set()
        prefixes: set[str] = set()
        for variant in expand_query_term(term):
            stripped = _strip_safe_prefix(variant)
            for cand in ((variant, stripped) if stripped != variant else (variant,)):
                if not cand:
                    continue
                exact.add(cand)
                if len(cand) >= 4:
                    prefixes.add(cand)
                    if cand.endswith("ه"):
                        cand_t = cand[:-1] + "ت"
                        exact.add(cand_t)
                        prefixes.add(cand_t)
        compiled.append((frozenset(exact), tuple(prefixes)))
    return compiled


def _count_compiled_hits(doc_idx: _DocTokenIndex, compiled_terms: list[_CompiledTerm]) -> int:
    """Count distinct precompiled query terms matching a preindexed document."""
    exact_forms, by_prefix4 = doc_idx
    if not exact_forms:
        return 0
    score = 0
    for exact_set, prefixes in compiled_terms:
        if exact_set and (exact_set & exact_forms):
            score += 1
            continue
        for p in prefixes:
            bucket = by_prefix4.get(p[:4])
            if bucket and any(f.startswith(p) for f in bucket):
                score += 1
                break
    return score


def count_token_term_hits(norm_body: str, query_terms: list[str]) -> int:
    """Count distinct query terms matching `norm_body` at Arabic token boundaries."""
    if not norm_body or not query_terms:
        return 0
    return _count_compiled_hits(_build_doc_token_index(norm_body), _compile_query_terms(query_terms))


def _strip_safe_prefix(word: str) -> str:
    for pref in _SAFE_PREFIXES:
        if word.startswith(pref) and len(word) > len(pref) + 1:
            return word[len(pref):]
    return word


def normalize_for_fts(text: str) -> str:
    """Normalize text for FTS5 indexing (one canonical prefix-stripped token
    per word so BM25 term frequency and IDF remain accurate)."""
    norm = normalize_arabic((text or "").lower())
    out: list[str] = []
    for tok in _WORD_RE.findall(norm):
        out.append(_strip_safe_prefix(tok))
    return " ".join(out)


def _canonical_query_term_key(term: str) -> str:
    """Return one normalized key for deduplicating query terms.

    Natural-language scenarios often repeat the same noun in definite and
    indefinite/proclitic forms (e.g. «مؤسسة» + «المؤسسة», «شركة» + «الشركة»).
    Treating those as separate query terms inflated both term counts and
    BM25-backed hit scores for long boilerplate articles.  This key folds
    orthographic normalization, safe prefixes (ال/بال/...), and a single
    attached proclitic (و/ل/ب/ف) on tokens long enough to keep a real stem.
    """
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return ""
    candidates = {norm, _strip_safe_prefix(norm)}
    for base in list(candidates):
        if len(base) >= 5 and base[0] in _PROCLITIC_CHARS:
            stem = base[1:]
            candidates.add(stem)
            candidates.add(_strip_safe_prefix(stem))
    candidates.discard("")
    return min(candidates, key=lambda s: (len(s), s))


def _dedupe_query_terms(terms: list[str]) -> list[str]:
    """Keep first occurrence of each canonical query term, preserving order."""
    seen: set[str] = set()
    unique: list[str] = []
    for term in terms:
        key = _canonical_query_term_key(term)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(term)
    return unique


def _context_term_variants(term: str) -> set[str]:
    """Normalize a contextual-cue term, stripping safe/attached proclitics,
    attached pronoun suffixes, and folding hamza carriers for lemma-level cue
    matching (e.g. «عملائها» -> «عملاء», «هوياتهم» -> «هويات»)."""
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return set()
    variants = {norm, _strip_safe_prefix(norm)}
    for base in list(variants):
        if base and len(base) >= 4 and base[0] in _PROCLITIC_CHARS:
            stem = base[1:]
            variants.add(stem)
            stripped_stem = _strip_safe_prefix(stem)
            if stripped_stem:
                variants.add(stripped_stem)
    for base in list(variants):
        if len(base) >= 4:
            for suf in _PRONOUN_SUFFIXES:
                if base.endswith(suf) and len(base) - len(suf) >= 3:
                    stem = base[: -len(suf)]
                    variants.add(stem)
                    variants.add(_strip_safe_prefix(stem))
    variants |= {
        v.replace("ئ", "ء").replace("ؤ", "ء")
        for v in variants
        if v
    }
    return {v for v in variants if v}


def _apply_contextual_query_expansions(
    query_terms: list[str],
    *,
    corpus_scope_keys: Optional[frozenset[str]] = None,
) -> list[str]:
    """Append statutory terms for co-occurring legal-intent cues (query-side).

    Optional `corpus_scope_keys` gates corpus-scoped rules (see
    `CONTEXTUAL_QUERY_EXPANSION_SCOPES`) so domain vocabulary is never injected
    into unrelated statutes; rule inhibitors (e.g. penalty intent, specific
    jurisdiction qualifiers) suppress hijacking rules.
    """
    if not query_terms or not CONTEXTUAL_QUERY_EXPANSION_RULES:
        return query_terms
    keys: set[str] = set()
    for term in query_terms:
        for key in _context_term_variants(term):
            keys.add(key)
            keys.update(synonym_variants(key))
    extras: list[str] = []
    for cue_a, cue_b, additions in CONTEXTUAL_QUERY_EXPANSION_RULES:
        if not ((keys & cue_a) and (keys & cue_b)):
            continue
        inhibitors = CONTEXTUAL_QUERY_EXPANSION_INHIBITORS.get(additions)
        if inhibitors and (keys & inhibitors):
            continue
        required_scope = CONTEXTUAL_QUERY_EXPANSION_SCOPES.get(additions)
        if required_scope and corpus_scope_keys is not None:
            if not (corpus_scope_keys & required_scope):
                continue
        for term in additions:
            term_keys = _context_term_variants(term)
            expanded_term_keys = set(term_keys)
            for key in term_keys:
                expanded_term_keys.update(synonym_variants(key))
            if term in query_terms or (expanded_term_keys & keys):
                continue
            extras.append(term)
            keys.update(expanded_term_keys)
    return query_terms + extras if extras else query_terms


def _practice_area_guard_terms(base_query_terms: list[str]) -> list[str]:
    """Return original query terms from an unsupported practice area when the
    query has no explicit supported-domain anchor (fail-closed by default).

    v0.8.6 polarity reversal: any personal-status or criminal-law term keeps
    the guard active regardless of surrounding ordinary Arabic words
    (يحق/يجوز/الزوج/المنظومة/...).  The personal-status collocation «أحوال
    شخصية» activates it only when both words co-occur in the query itself.
    Only an explicit supported anchor (شركة/تاجر/عقد عمل/عامل/بيانات شخصية/
    عقار/إفلاس/تحكيم/متجر...) disables it so legitimate mixed queries stay
    searchable.  Candidates must match at least one of the returned area terms
    (or a personal-status document collocation for «أحوال») or be rejected."""
    if not base_query_terms:
        return []
    area_terms = find_unsupported_practice_area_terms(base_query_terms)
    if not area_terms:
        return []
    if has_supported_domain_anchor(base_query_terms):
        return []
    return area_terms


def _has_personal_status_collocation(norm_body: str) -> bool:
    """True when a normalize_for_fts body contains an adjacent personal-status
    collocation («احوال شخصيه» / reverse).  Generic occurrences such as «في
    الأحوال الآتية» or «الأحوال؛ ... الشخصية الاعتبارية» never qualify."""
    toks = norm_body.split()
    for a, b in zip(toks, toks[1:]):
        if (a == "احوال" and b.startswith("شخصي")) or (
            b == "احوال" and a.startswith("شخصي")
        ):
            return True
    return False


def expand_query_term(term: str) -> list[str]:
    """Expand one query term into normalized FTS5 lookup variants.

    Includes:
      - normalized form + safe prefix-stripped form
      - documented `SYNONYM_GROUPS` variants (bidirectional lexical groups)
      - one-way `QUERY_TERM_EXPANSIONS` for colloquial -> statutory wording
      - conservative attached-pronoun strip ONLY when the stem matches an
        explicit expansion/synonym key (e.g. "أفصله" -> "افصل" -> "انهاء")
    """
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return []
    bases = {norm, _strip_safe_prefix(norm)}

    # Query-side only: single-letter attached Arabic prepositions/conjunctions
    # (لـ، بـ، فـ، و، كـ) when the remaining stem is >= 4 chars (e.g. "لساعات" ->
    # "ساعات", "لاستحقاق" -> "استحقاق", "وتسربت" -> "تسربت", "كاثبات" -> "اثبات").
    # Never discards the original.  Short stems (e.g. «ونشر» -> «نشر») are only
    # stripped when the resulting stem is a documented synonym/expansion key.
    for base in list(bases):
        if len(base) >= 5 and base[0] in _PROCLITIC_CHARS:
            stem = base[1:]
            bases.add(stem)
            stripped_stem = _strip_safe_prefix(stem)
            if stripped_stem and len(stripped_stem) >= 3:
                bases.add(stripped_stem)
        elif (
            len(base) >= 4
            and base[0] in _PROCLITIC_CHARS
            and base[1:] in _SYNONYM_KEYS
        ):
            bases.add(base[1:])

    variants: set[str] = set()
    # v0.8.3 — broken-plural -> singular statutory bridge for «حقوق» -> «حق»
    # applied only when the query itself carries «حقوق» (not when it is a
    # pronoun-stripped stem of «حقوقه», which would otherwise pull in unrelated
    # «حق» tokens from unrelated articles' amendment histories).
    if "حقوق" in bases:
        variants.add("حق")

    # Conservative suffix check strictly against documented synonym keys.
    for base in list(bases):
        for suf in _PRONOUN_SUFFIXES:
            if base.endswith(suf) and len(base) - len(suf) >= 3:
                stem = base[: -len(suf)]
                if stem in _SYNONYM_KEYS:
                    bases.add(stem)

    for base in bases:
        variants.add(base)
        for syn in synonym_variants(base):
            variants.add(syn)
            stripped = _strip_safe_prefix(syn)
            if stripped:
                variants.add(stripped)
        for extra in QUERY_TERM_EXPANSIONS.get(base, frozenset()):
            variants.add(extra)
            stripped = _strip_safe_prefix(extra)
            if stripped:
                variants.add(stripped)

    # v0.8.3 — Arabic nisba/feminine adjective inflection bridge (query-side
    # only): normalized words ending in «ـيه» (e.g. «اليومية» -> «يوميه»,
    # «والأسبوعية» -> «اسبوعيه», «الشخصية» -> «شخصيه», «المرضية» -> «مرضيه»)
    # share the masculine nisba stem «ـي» used by statutory adverbs
    # («يومياً» -> «يوميا», «أسبوعياً» -> «اسبوعيا») and base adjectives.
    for v in list(variants):
        if len(v) >= 5 and v.endswith("يه") and not v.endswith("ايه"):
            stem = v[:-1]
            variants.add(stem)
            stripped_stem = _strip_safe_prefix(stem)
            if stripped_stem and len(stripped_stem) >= 3:
                variants.add(stripped_stem)

    return sorted(v for v in variants if len(v) >= 2)


def _fts_quote(token: str) -> str:
    cleaned = token.replace('"', "").strip()
    if not cleaned:
        return ""
    # Prefix wildcard on >= 4-char Arabic/Latin tokens bridges light inflection
    # (e.g. "يستحق" -> "يستحقون", "تقادم" -> "تقادمه") without aggressive stemming.
    if len(cleaned) >= 4:
        return f'"{cleaned}"*'
    return f'"{cleaned}"'


_LAW_NAME_MODIFIERS = frozenset({"جديد", "جديده", "معدل", "معدله", "قديم", "قديمه"})


def _normalize_law_name_token(token: str) -> str:
    """Normalize a word for instrument-title phrase matching (proclitic-safe)."""
    norm = normalize_arabic((token or "").lower())
    stripped = _strip_safe_prefix(norm)
    if stripped != norm:
        return stripped
    if len(norm) >= 4 and norm[0] in _PROCLITIC_CHARS:
        stem = _strip_safe_prefix(norm[1:])
        if len(stem) >= 2:
            return stem
    return norm


def _normalize_bigram_token(term: str) -> str:
    """Normalize one query token for adjacent-bigram phrase matching."""
    norm = normalize_arabic((term or "").lower())
    stripped = _strip_safe_prefix(norm)
    if stripped != norm:
        return stripped
    if len(norm) >= 5 and norm[0] in _PROCLITIC_CHARS:
        stem = _strip_safe_prefix(norm[1:])
        if len(stem) >= 3:
            return stem
    return norm


def _doc_bigram_set(norm_body: str) -> frozenset[str]:
    """Build a set of adjacent normalized token bigrams for fast phrase
    proximity scoring.  Each document token keeps both its normalized form and
    (when long enough to carry an attached single-letter proclitic) its
    proclitic-stripped form, so «لصاحب البيانات» matches «صاحب بيانات» without
    corrupting lexical words that legitimately start with ب/ل/و/ف/ك."""
    toks = norm_body.split()
    if len(toks) < 2:
        return frozenset()
    variants: list[tuple[str, ...]] = []
    for tok in toks:
        if "_" not in tok and len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
            variants.append((tok, tok[1:]))
        else:
            variants.append((tok,))
    out: set[str] = set()
    for i in range(len(variants) - 1):
        for a in variants[i]:
            for b in variants[i + 1]:
                out.add(f"{a} {b}")
    return frozenset(out)


def extract_law_name_sequences(titles: Iterable[str]) -> tuple[tuple[str, ...], ...]:
    """Derive canonical instrument-name token sequences from corpus titles.

    Titles such as «نظام العمل» or «اللائحة التنفيذية لنظام حماية البيانات
    الشخصية» yield the normalized base statute name («نظام العمل», «نظام حماية
    البيانات الشخصية») so a query that merely names the law does not give
    spurious term-hit credit to articles that happen to repeat law-name
    boilerplate («هذا النظام», «التأمينات الاجتماعية», «عمله الجديد»).
    """
    sequences: set[tuple[str, ...]] = set()
    for title in titles:
        raw = str(title or "").strip()
        if not raw:
            continue
        toks: list[str] = []
        for word in raw.split():
            if re.search(r"[0-9a-zA-Z]", word):
                continue
            parts = re.findall(r"[\u0621-\u064A]+", word)
            if not parts:
                continue
            norm = _normalize_law_name_token(parts[0])
            if len(norm) >= 2:
                toks.append(norm)
        if len(toks) < 2:
            continue
        if "نظام" in toks:
            idx = toks.index("نظام")
            if idx > 0:
                sequences.add(tuple(toks[idx:]))
        if "نظام" in toks or toks[0] in ("لائحه",):
            sequences.add(tuple(toks))
    return tuple(sorted(sequences, key=len, reverse=True))


def strip_law_name_mentions(
    query: str,
    law_names: tuple[tuple[str, ...], ...],
) -> str:
    """Remove explicit mentions of the searched instrument's own law name
    (and an immediate «الجديد/المعدل/القديم» modifier) from `query`.

    Falls back to the original query when nothing substantive would remain.
    """
    if not query or not law_names:
        return query
    raw_words = re.findall(r"\S+", query)
    if not raw_words:
        return query
    word_norms: list[str] = []
    for word in raw_words:
        parts = re.findall(r"[\u0621-\u064A]+", word)
        if not parts:
            word_norms.append("")
            continue
        word_norms.append(_normalize_law_name_token(parts[0]))

    remove_idx: set[int] = set()
    for seq in law_names:
        n = len(seq)
        if n < 2 or len(word_norms) < n:
            continue
        for i in range(len(word_norms) - n + 1):
            if tuple(word_norms[i : i + n]) != seq:
                continue
            if remove_idx & set(range(i, i + n)):
                continue
            span_end = i + n
            if span_end < len(word_norms) and word_norms[span_end] in _LAW_NAME_MODIFIERS:
                span_end += 1
            remove_idx.update(range(i, span_end))
            break
    if not remove_idx:
        return query
    cleaned = " ".join(w for idx, w in enumerate(raw_words) if idx not in remove_idx)
    if not tokenize_query(cleaned):
        return query
    return cleaned


_PARENT_LAW_PRIORITY_BOOST = 0.5


def _query_word_norms(query: str) -> list[str]:
    norms: list[str] = []
    for word in re.findall(r"\S+", query or ""):
        parts = re.findall(r"[\u0621-\u064A]+", word)
        norms.append(
            _normalize_law_name_token(parts[0]) if parts else ""
        )
    return norms


def _named_parent_statute_ids(query: str, pool_rows: list[dict]) -> frozenset[str]:
    """Return corpus `law` ids of parent statutes explicitly named by title in
    `query` (e.g. «نظام حماية البيانات الشخصية») when the pool combines a
    parent statute and its implementing regulation (multi-corpus source)."""
    law_ids: set[str] = set()
    titles_by_law: dict[str, str] = {}
    for article in pool_rows:
        corpus = article.get("_corpus") or {}
        law_id = str(corpus.get("law") or "").strip()
        if not law_id:
            continue
        law_ids.add(law_id)
        if law_id not in titles_by_law:
            titles_by_law[law_id] = str(corpus.get("title_ar") or "").strip()
    if len(law_ids) < 2:
        return frozenset()
    word_norms = _query_word_norms(query)
    if len(word_norms) < 2:
        return frozenset()
    matched: set[str] = set()
    for law_id, title in titles_by_law.items():
        # Only a full statute title starting with «نظام» (not «اللائحة التنفيذية ...»).
        title_toks = [
            t for t in (
                _normalize_law_name_token(
                    (re.findall(r"[\u0621-\u064A]+", word) or [""])[0]
                )
                for word in title.split()
                if not re.search(r"[0-9a-zA-Z]", word)
            )
            if len(t) >= 2
        ]
        if not title_toks or title_toks[0] != "نظام":
            continue
        n = len(title_toks)
        if n < 2 or len(word_norms) < n:
            continue
        seq_t = tuple(title_toks)
        for i in range(len(word_norms) - n + 1):
            if tuple(word_norms[i : i + n]) == seq_t:
                matched.add(law_id)
                break
    return frozenset(matched)


def build_fts_match_query(terms: Iterable[str]) -> str:
    """Build a safe FTS5 MATCH expression (OR across expanded term variants).

    Overlapping prefix clauses are collapsed to the shortest prefix (e.g.
    «يومي*» subsumes «يوميه*»), preventing FTS5 from double-counting a single
    document token in BM25 when nisba/feminine variants co-exist.
    """
    variants: list[str] = []
    seen_variants: set[str] = set()
    for term in terms:
        for variant in expand_query_term(term):
            cleaned = variant.replace('"', "").strip()
            if cleaned and cleaned not in seen_variants:
                seen_variants.add(cleaned)
                variants.append(cleaned)
    # Shortest first so each kept prefix subsumes longer variants starting with it.
    variants.sort(key=lambda v: (len(v), v))
    kept_prefixes: list[str] = []
    clauses: list[str] = []
    for variant in variants:
        if len(variant) >= 4 and any(variant.startswith(p) for p in kept_prefixes):
            continue
        q = _fts_quote(variant)
        if q:
            clauses.append(q)
            if len(variant) >= 4:
                kept_prefixes.append(variant)
    return " OR ".join(clauses)


class CorpusFTSIndex:
    """SQLite FTS5 index for one source_id's corpus files (with optional
    content_sha256-keyed persistent disk cache)."""

    def __init__(
        self,
        articles: list[dict],
        is_operative_fn: Callable[[dict], bool],
        is_upcoming_fn: Optional[Callable[[dict], bool]] = None,
        *,
        cache_key: Optional[str] = None,
        cache_dir: Optional[Path] = None,
    ) -> None:
        self.cache_hit: bool = False
        self.cache_path: Optional[Path] = None
        self.operative_rows: list[dict] = []
        self.operative_haystacks: list[str] = []
        self.operative_norm_bodies: list[str] = []
        self.operative_by_number: dict[str, list[int]] = {}
        self.upcoming_rows: list[dict] = []
        self.upcoming_haystacks: list[str] = []
        self.upcoming_norm_bodies: list[str] = []
        self.upcoming_by_number: dict[str, list[int]] = {}
        self.stale_rows: list[dict] = []
        self.stale_haystacks: list[str] = []
        self.stale_norm_bodies: list[str] = []
        self._op_tok_cache: dict[int, _DocTokenIndex] = {}
        self._up_tok_cache: dict[int, _DocTokenIndex] = {}
        self._st_tok_cache: dict[int, _DocTokenIndex] = {}
        self._law_names_cache: dict[int, tuple[tuple[str, ...], ...]] = {}
        self._bigram_cache: dict[str, dict[int, frozenset[str]]] = {}
        self._scope_keys_cache: dict[int, Optional[frozenset[str]]] = {}

        db_path: Optional[Path] = None
        if cache_key and cache_dir is not None:
            db_path = _cache_file_for_key(cache_dir, cache_key)
            if self._try_load_from_disk(db_path, cache_key, articles):
                self.cache_hit = True
                self.cache_path = db_path
                return

        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._build_in_memory(articles, is_operative_fn, is_upcoming_fn, cache_key=cache_key)
        if db_path is not None and cache_key and cache_dir is not None:
            if self._try_save_to_disk(cache_dir, db_path):
                self.cache_path = db_path

    def _try_load_from_disk(
        self,
        db_path: Path,
        cache_key: str,
        articles: list[dict],
    ) -> bool:
        """Hydrate FTS5 tables + pool arrays from a persisted SQLite cache file."""
        if not db_path.is_file():
            return False
        src_conn: Optional[sqlite3.Connection] = None
        mem_conn: Optional[sqlite3.Connection] = None
        try:
            src_conn = sqlite3.connect(str(db_path))
            meta = dict(src_conn.execute("SELECT key, value FROM cache_meta").fetchall())
            if (
                meta.get("schema_version") != FTS_CACHE_SCHEMA_VERSION
                or meta.get("cache_key") != cache_key
                or meta.get("total_articles") != str(len(articles))
            ):
                return False

            mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            src_conn.backup(mem_conn)
            rows = mem_conn.execute(
                "SELECT pool, row_idx, article_pos, article_num, haystack, norm_body "
                "FROM pool_rows ORDER BY pool, row_idx"
            ).fetchall()

            op_rows: list[dict] = []
            op_hay: list[str] = []
            op_norm: list[str] = []
            op_by_num: dict[str, list[int]] = {}
            up_rows: list[dict] = []
            up_hay: list[str] = []
            up_norm: list[str] = []
            up_by_num: dict[str, list[int]] = {}
            st_rows: list[dict] = []
            st_hay: list[str] = []
            st_norm: list[str] = []

            n_articles = len(articles)
            for pool, row_idx, article_pos, article_num, haystack, norm_body in rows:
                pos = int(article_pos)
                if pos < 0 or pos >= n_articles:
                    mem_conn.close()
                    return False
                article = articles[pos]
                if pool == "operative":
                    idx = len(op_rows)
                    op_rows.append(article)
                    op_hay.append(haystack)
                    op_norm.append(norm_body)
                    if article_num:
                        op_by_num.setdefault(article_num, []).append(idx)
                elif pool == "upcoming":
                    idx = len(up_rows)
                    up_rows.append(article)
                    up_hay.append(haystack)
                    up_norm.append(norm_body)
                    if article_num:
                        up_by_num.setdefault(article_num, []).append(idx)
                elif pool == "stale":
                    st_rows.append(article)
                    st_hay.append(haystack)
                    st_norm.append(norm_body)

            self.conn = mem_conn
            self.operative_rows = op_rows
            self.operative_haystacks = op_hay
            self.operative_norm_bodies = op_norm
            self.operative_by_number = op_by_num
            self.upcoming_rows = up_rows
            self.upcoming_haystacks = up_hay
            self.upcoming_norm_bodies = up_norm
            self.upcoming_by_number = up_by_num
            self.stale_rows = st_rows
            self.stale_haystacks = st_hay
            self.stale_norm_bodies = st_norm
            return True
        except (OSError, sqlite3.Error, ValueError):
            if mem_conn is not None:
                try:
                    mem_conn.close()
                except sqlite3.Error:
                    pass
            return False
        finally:
            if src_conn is not None:
                try:
                    src_conn.close()
                except sqlite3.Error:
                    pass

    def _try_save_to_disk(self, cache_dir: Path, db_path: Path) -> bool:
        """Atomically persist the committed in-memory SQLite DB to disk."""
        tmp_path: Optional[Path] = None
        disk_conn: Optional[sqlite3.Connection] = None
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_dir / f"{db_path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            disk_conn = sqlite3.connect(str(tmp_path))
            self.conn.backup(disk_conn)
            disk_conn.close()
            disk_conn = None
            os.replace(tmp_path, db_path)
            return True
        except (OSError, sqlite3.Error):
            if disk_conn is not None:
                try:
                    disk_conn.close()
                except sqlite3.Error:
                    pass
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return False

    def _build_in_memory(
        self,
        articles: list[dict],
        is_operative_fn: Callable[[dict], bool],
        is_upcoming_fn: Optional[Callable[[dict], bool]],
        *,
        cache_key: Optional[str] = None,
    ) -> None:
        self.conn.execute(
            "CREATE TABLE cache_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self.conn.execute(
            "CREATE TABLE pool_rows ("
            "  pool TEXT NOT NULL,"
            "  row_idx INTEGER NOT NULL,"
            "  article_pos INTEGER NOT NULL,"
            "  article_num TEXT NOT NULL,"
            "  haystack TEXT NOT NULL,"
            "  norm_body TEXT NOT NULL,"
            "  PRIMARY KEY (pool, row_idx)"
            ")"
        )
        for table in ("operative_fts", "upcoming_fts", "stale_fts"):
            self.conn.execute(
                f"CREATE VIRTUAL TABLE {table} USING fts5("
                "  row_idx UNINDEXED,"
                "  article_label,"
                "  chapter,"
                "  body,"
                "  amendment_history,"
                "  tokenize='unicode61'"
                ")"
            )

        op_inserts: list[tuple[int, str, str, str, str]] = []
        upcoming_inserts: list[tuple[int, str, str, str, str]] = []
        stale_inserts: list[tuple[int, str, str, str, str]] = []
        pool_row_inserts: list[tuple[str, int, int, str, str, str]] = []

        for article_pos, article in enumerate(articles):
            if article.get("status") == "canceled":
                continue
            text = article.get("text") or ""
            if not text.strip():
                continue

            label_norm = normalize_for_fts(str(article.get("article_label") or ""))
            chap_norm = normalize_for_fts(str(article.get("chapter") or ""))
            body_norm = normalize_for_fts(text)
            amend_norm = normalize_for_fts(str(article.get("amendment_history") or ""))
            raw_haystack = normalize_arabic(
                " ".join(
                    str(article.get(key, ""))
                    for key in ("article_label", "text", "chapter", "instrument")
                ).lower()
                + " "
                + str(article.get("amendment_history") or "").lower()
            )
            num = str(article.get("article", "")).strip()

            if is_operative_fn(article):
                idx = len(self.operative_rows)
                norm_body = f"{label_norm} {chap_norm} {body_norm}"
                self.operative_rows.append(article)
                self.operative_haystacks.append(raw_haystack)
                self.operative_norm_bodies.append(norm_body)
                if num:
                    self.operative_by_number.setdefault(num, []).append(idx)
                op_inserts.append((idx, label_norm, chap_norm, body_norm, amend_norm))
                pool_row_inserts.append(("operative", idx, article_pos, num, raw_haystack, norm_body))
            elif is_upcoming_fn is not None and is_upcoming_fn(article):
                idx = len(self.upcoming_rows)
                norm_body = f"{label_norm} {chap_norm} {body_norm}"
                self.upcoming_rows.append(article)
                self.upcoming_haystacks.append(raw_haystack)
                self.upcoming_norm_bodies.append(norm_body)
                if num:
                    self.upcoming_by_number.setdefault(num, []).append(idx)
                upcoming_inserts.append((idx, label_norm, chap_norm, body_norm, amend_norm))
                pool_row_inserts.append(("upcoming", idx, article_pos, num, raw_haystack, norm_body))
            elif article.get("text_status") == "base_not_operative":
                idx = len(self.stale_rows)
                stale_norm = f"{label_norm} {chap_norm} {body_norm} {amend_norm}"
                self.stale_rows.append(article)
                self.stale_haystacks.append(raw_haystack)
                self.stale_norm_bodies.append(stale_norm)
                stale_inserts.append((idx, label_norm, chap_norm, body_norm, amend_norm))
                pool_row_inserts.append(("stale", idx, article_pos, num, raw_haystack, stale_norm))

        if op_inserts:
            self.conn.executemany(
                "INSERT INTO operative_fts(row_idx, article_label, chapter, body, amendment_history) "
                "VALUES (?, ?, ?, ?, ?)",
                op_inserts,
            )
        if upcoming_inserts:
            self.conn.executemany(
                "INSERT INTO upcoming_fts(row_idx, article_label, chapter, body, amendment_history) "
                "VALUES (?, ?, ?, ?, ?)",
                upcoming_inserts,
            )
        if stale_inserts:
            self.conn.executemany(
                "INSERT INTO stale_fts(row_idx, article_label, chapter, body, amendment_history) "
                "VALUES (?, ?, ?, ?, ?)",
                stale_inserts,
            )
        if pool_row_inserts:
            self.conn.executemany(
                "INSERT INTO pool_rows(pool, row_idx, article_pos, article_num, haystack, norm_body) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                pool_row_inserts,
            )
        self.conn.executemany(
            "INSERT INTO cache_meta(key, value) VALUES (?, ?)",
            [
                ("schema_version", FTS_CACHE_SCHEMA_VERSION),
                ("cache_key", cache_key or ""),
                ("total_articles", str(len(articles))),
            ],
        )
        self.conn.commit()

    def _term_hits(self, norm_body: str, query_terms: list[str]) -> int:
        return count_token_term_hits(norm_body, query_terms)

    def _doc_token_index(
        self,
        cache: dict[int, _DocTokenIndex],
        idx: int,
        norm_body: str,
    ) -> _DocTokenIndex:
        cached = cache.get(idx)
        if cached is None:
            cached = _build_doc_token_index(norm_body)
            cache[idx] = cached
        return cached

    def _law_names_for_rows(self, pool_rows: list[dict]) -> tuple[tuple[str, ...], ...]:
        key = id(pool_rows)
        cached = self._law_names_cache.get(key)
        if cached is None:
            titles = [
                str((a.get("_corpus") or {}).get("title_ar") or "")
                for a in pool_rows
            ]
            cached = extract_law_name_sequences(titles)
            self._law_names_cache[key] = cached
        return cached

    def _scope_keys_for_rows(
        self, pool_rows: list[dict]
    ) -> Optional[frozenset[str]]:
        """Corpus title/scope keys used to gate corpus-scoped contextual rules
        (None when the pool carries no corpus metadata, e.g. synthetic tests)."""
        key = id(pool_rows)
        if key in self._scope_keys_cache:
            return self._scope_keys_cache[key]
        keys: set[str] = set()
        for article in pool_rows:
            title = str((article.get("_corpus") or {}).get("title_ar") or "")
            if not title:
                continue
            for tok in _WORD_RE.findall(normalize_arabic(title.lower())):
                stripped = _strip_safe_prefix(tok)
                if stripped:
                    keys.add(stripped)
                if len(tok) >= 4 and tok[0] in _PROCLITIC_CHARS:
                    stem = _strip_safe_prefix(tok[1:])
                    if stem:
                        keys.add(stem)
        cached: Optional[frozenset[str]] = frozenset(keys) if keys else None
        self._scope_keys_cache[key] = cached
        return cached

    def _query_pool(
        self,
        *,
        table_name: str,
        pool_rows: list[dict],
        pool_haystacks: list[str],
        pool_norm_bodies: list[str],
        pool_by_number: dict[str, list[int]],
        tok_cache: dict[int, _DocTokenIndex],
        query: str,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
        pruned_out: Optional[list[str]] = None,
    ) -> list[dict]:
        """Rank articles in one FTS5 pool (operative or upcoming) using BM25 +
        term hits + grounded hints."""
        if not pool_rows:
            return []
        scoring_query = strip_law_name_mentions(
            query, self._law_names_for_rows(pool_rows)
        )
        parent_law_ids = _named_parent_statute_ids(query, pool_rows)
        base_query_terms = tokenize_query(scoring_query)
        query_terms = _dedupe_query_terms(
            _apply_contextual_query_expansions(
                base_query_terms,
                corpus_scope_keys=self._scope_keys_for_rows(pool_rows),
            )
        )
        compiled_terms = _compile_query_terms(query_terms) if query_terms else []
        area_guard_terms = _practice_area_guard_terms(base_query_terms)
        area_guard_specific_terms = [
            t for t in area_guard_terms if not is_generic_practice_area_term(t)
        ]
        area_guard_ambiguous_terms = [
            t for t in area_guard_terms if is_generic_practice_area_term(t)
        ]
        area_guard_compiled = (
            _compile_query_terms(area_guard_specific_terms)
            if area_guard_specific_terms
            else []
        )
        area_guard_ambiguous_compiled = (
            _compile_query_terms(area_guard_ambiguous_terms)
            if area_guard_ambiguous_terms
            else []
        )
        hints = hint_numbers or set()
        explicit = explicit_numbers or set()

        bm25_by_idx: dict[int, float] = {}
        match_expr = build_fts_match_query(query_terms) if query_terms else ""
        if match_expr:
            try:
                rows = self.conn.execute(
                    f"SELECT row_idx, bm25({table_name}, 3.0, 2.0, 1.0, 0.5) AS rank "
                    f"FROM {table_name} WHERE {table_name} MATCH ? "
                    "ORDER BY rank LIMIT 80",
                    (match_expr,),
                ).fetchall()
                for row_idx, rank in rows:
                    bm25_by_idx[int(row_idx)] = max(0.0, -float(rank))
            except sqlite3.OperationalError:
                bm25_by_idx = {}

        # Include hinted and explicitly requested article numbers in candidate pool.
        candidate_indices: set[int] = set(bm25_by_idx.keys())
        for num in hints | explicit:
            for idx in pool_by_number.get(num, ()):
                candidate_indices.add(idx)

        # Fallback scan ONLY if FTS5 yielded 0 hits on a non-empty query
        # (protects rare Arabic compounds not matched by FTS5 query).
        if compiled_terms and not candidate_indices:
            for idx, nb in enumerate(pool_norm_bodies):
                if _count_compiled_hits(self._doc_token_index(tok_cache, idx, nb), compiled_terms) > 0:
                    candidate_indices.add(idx)

        def _article_sort_key(number_str: object) -> tuple[int, str]:
            try:
                return (int(str(number_str).strip()), "")
            except (ValueError, TypeError):
                return (10**9, str(number_str))

        # Build normalized adjacent query bigrams for phrase-proximity scoring
        # (e.g. "مدة حماية", "حماية شهادة", "عدم سماع").  Built from the
        # ORIGINAL user tokens only — never from contextual additions — so
        # appended statutory terms cannot synthesize spurious user-term bigrams
        # or create hash-order-dependent phrase bonuses.
        norm_terms = [
            _normalize_bigram_token(t)
            for t in base_query_terms
        ]
        query_bigrams = [
            f"{norm_terms[i]} {norm_terms[i + 1]}"
            for i in range(len(norm_terms) - 1)
            if norm_terms[i] and norm_terms[i + 1]
        ]
        bigram_cache = self._bigram_cache.setdefault(table_name, {})
        n_terms = len(query_terms)
        substantive_compiled_terms = [
            ct for qt, ct in zip(query_terms, compiled_terms)
            if not _is_non_substantive_query_term(qt)
        ]
        scored: list[tuple[float, tuple[int, str], dict, float, float, int, int]] = []
        for idx in candidate_indices:
            article = pool_rows[idx]
            number = str(article.get("article", "")).strip()
            norm_body = pool_norm_bodies[idx]
            doc_idx = self._doc_token_index(tok_cache, idx, norm_body)
            # Practice-area guard: an unsupported-practice query (personal
            # status / criminal law with no supported anchor) only matches
            # candidates that actually contain one of its practice-area terms.
            # Generic «أحوال» alone only counts inside a personal-status
            # collocation («الأحوال الشخصية») so commercial articles using
            # «في الأحوال الآتية» never leak through.
            if (
                (area_guard_compiled or area_guard_ambiguous_compiled)
                and not explicit
            ):
                guard_hit = (
                    bool(area_guard_compiled)
                    and _count_compiled_hits(doc_idx, area_guard_compiled) > 0
                )
                if (
                    not guard_hit
                    and area_guard_ambiguous_compiled
                    and _count_compiled_hits(
                        doc_idx, area_guard_ambiguous_compiled
                    ) > 0
                    and _has_personal_status_collocation(norm_body)
                ):
                    guard_hit = True
                if not guard_hit:
                    continue
            base_score = _count_compiled_hits(doc_idx, compiled_terms) if compiled_terms else 0
            substantive_hits = (
                _count_compiled_hits(doc_idx, substantive_compiled_terms)
                if substantive_compiled_terms
                else 0
            )
            bm25_mag = bm25_by_idx.get(idx, 0.0)
            is_hinted = bool(number and number in hints)
            is_explicit = bool(number and number in explicit)

            doc_bg_set = bigram_cache.get(idx)
            if doc_bg_set is None:
                doc_bg_set = _doc_bigram_set(norm_body)
                bigram_cache[idx] = doc_bg_set
            bigram_hits = sum(1 for bg in query_bigrams if bg in doc_bg_set)
            coverage = (base_score / n_terms) if n_terms else 1.0
            n_substantive_terms = len(substantive_compiled_terms)
            substantive_coverage = (
                (substantive_hits / n_substantive_terms)
                if n_substantive_terms
                else 0.0
            )

            # v0.8.0 Phase 1 unified acceptance gate: for multi-term
            # non-explicit queries, reject any candidate that matched only
            # non-substantive discourse fillers / statutory frame words
            # (e.g. «شروط الكبسة», «شروط وأحكام طبخ الكبسة»).
            if n_terms >= 2 and not explicit and substantive_hits == 0:
                continue

            # v0.8.3 substantive-hit floor: when a query carries >= 3
            # substantive terms (excluding statutory-frame/discourse words
            # such as «شروط»), require at least 2 genuine substantive hits and
            # >= 30% substantive coverage unless an adjacent query bigram
            # matched.  Closes the single-term OR leak seen on out-of-scope
            # queries like «شروط الطلاق وحضانة الأطفال والنفقة الزوجية»
            # (base_score=2 came from «شروط» + one substantive hit).
            if n_substantive_terms >= 3 and not explicit:
                if substantive_hits < 2:
                    continue
                if (
                    substantive_coverage < 0.30
                    and bm25_mag < 4.5
                    and bigram_hits == 0
                ):
                    continue

            # Principled out-of-scope relevance floor (Phase 3): for multi-term
            # non-explicit queries (>= 3 content terms), refuse to emit random
            # articles that matched only 1 generic word (e.g. "أحكام"/"شروط")
            # or had very low term coverage + weak BM25 + zero phrase proximity.
            # v0.8.0 Phase 2A: hints cannot bypass the base_score <= 1 floor.
            if n_terms >= 3 and not explicit:
                if base_score <= 1:
                    continue
                if coverage < 0.25 and bm25_mag < 4.5 and bigram_hits == 0:
                    continue

            # v0.8.0 Phase 2A: hints act only as a bounded tie-breaker
            # (<= 1.2) after passing substantive_hits >= 1 and base_score >= 2.
            hint_boost = 0.0
            if is_hinted:
                if base_score <= 0:
                    if not is_explicit:
                        continue
                elif substantive_hits >= 1 and base_score >= 2:
                    hint_boost = 1.2

            explicit_boost = 4.0 if is_explicit else 0.0
            phrase_bonus = min(bigram_hits * 0.35, 1.05)
            # Bounded BM25 IDF contribution: rewards rare, domain-specific legal
            # terms over boilerplate overlap without overriding explicit hits.
            bm25_bonus = (
                min(bm25_mag * 0.22, 2.8)
                if (base_score > 0 or explicit_boost > 0)
                else 0.0
            )

            total = float(base_score) + hint_boost + explicit_boost + phrase_bonus + bm25_bonus
            if is_definitions_article(article) and not definition_intent and total > 0 and not is_explicit:
                total = max(0.0, total - 2.0)
            if parent_law_ids:
                row_law = str((article.get("_corpus") or {}).get("law") or "")
                if row_law in parent_law_ids:
                    total += _PARENT_LAW_PRIORITY_BOOST
            if total > 0:
                scored.append((total, _article_sort_key(number), article, bm25_mag, coverage, substantive_hits, base_score))

        scored.sort(
            key=lambda item: (-item[0], item[1], str(item[2].get("id") or ""))
        )
        # Explicit article-number queries: guarantee the requested article(s)
        # enter the top-`limit` slice even when generic query words match other
        # articles more strongly (e.g. «المادة 164 من اللائحة التنفيذية...»).
        # Neighbouring candidates stay in the pool so C1 can audit them in
        # `dropped_unanchored_quotes` instead of silently losing evidence.
        if explicit:
            explicit_items = [
                item for item in scored
                if str(item[2].get("article", "")).strip() in explicit
            ]
            non_explicit_items = [
                item for item in scored
                if str(item[2].get("article", "")).strip() not in explicit
            ]
            scored = explicit_items + non_explicit_items
        # v0.8.0 Phase 2B: prune low-confidence tail within this single source,
        # never across sources.  Explicit article queries bypass pruning; top
        # candidate per distinct corpus stem is protected so paired corpus
        # files (e.g. pdpl law + exec regs under source_id=pdpl) survive.
        if scored and not explicit:
            top_total = scored[0][0]
            protected_ids: set[str] = set()
            seen_stems: set[str] = set()
            for item in scored:
                aid = str(item[2].get("id") or "")
                stem = aid.split("/", 1)[0] if "/" in aid else aid
                if stem and stem not in seen_stems:
                    seen_stems.add(stem)
                    protected_ids.add(aid)
            # v0.8.3 — dominance pruning on relative coverage + raw BM25: if
            # the top candidate covers most query terms (>= 0.75) with strong
            # BM25, drop followers with strictly lower coverage whose raw BM25
            # is below DOMINANCE_PRUNE_RATIO of the top candidate's BM25
            # (recorded in `pruned_out` for transparency).  Equal-coverage
            # followers (sibling provisions) are untouched.
            top_cov = float(scored[0][4])
            top_bm25 = float(scored[0][3])
            if (
                len(scored) > 1
                and top_cov >= DOMINANCE_MIN_TOP_COVERAGE - 1e-9
                and top_bm25 >= DOMINANCE_MIN_TOP_BM25
            ):
                dom_cutoff = top_bm25 * DOMINANCE_PRUNE_RATIO
                kept_scored = []
                for item in scored:
                    aid = str(item[2].get("id") or "")
                    if aid in protected_ids:
                        kept_scored.append(item)
                        continue
                    if (
                        float(item[4]) < top_cov - 1e-9
                        and float(item[3]) < dom_cutoff
                    ):
                        if pruned_out is not None:
                            num = str(item[2].get("article", "")).strip()
                            if num and num not in pruned_out:
                                pruned_out.append(num)
                        continue
                    kept_scored.append(item)
                scored = kept_scored
            cutoff_total = top_total * TAIL_PRUNE_RATIO
            scored = [
                item for item in scored
                if item[0] >= cutoff_total or str(item[2].get("id") or "") in protected_ids
            ]
        max_score = scored[0][0] if scored else 1.0
        results: list[dict] = []
        for total, _, article, bm25_mag, coverage, substantive_hits, base_score in scored[:limit]:
            enriched = dict(article)
            enriched["relevance_score"] = round(total / max_score, 2)
            enriched["_bm25_score"] = round(bm25_mag, 3)
            enriched["_term_coverage"] = round(coverage, 3)
            enriched["_substantive_hits"] = int(substantive_hits)
            enriched["_base_score"] = int(base_score)
            results.append(enriched)
        return results

    def query_operative(
        self,
        query: str,
        *,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
        pruned_out: Optional[list[str]] = None,
    ) -> list[dict]:
        """Rank operative (currently in-force) articles via FTS5 BM25."""
        return self._query_pool(
            table_name="operative_fts",
            pool_rows=self.operative_rows,
            pool_haystacks=self.operative_haystacks,
            pool_norm_bodies=self.operative_norm_bodies,
            pool_by_number=self.operative_by_number,
            tok_cache=self._op_tok_cache,
            query=query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
            pruned_out=pruned_out,
        )

    def query_upcoming(
        self,
        query: str,
        *,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
    ) -> list[dict]:
        """Rank published-but-not-yet-effective articles via isolated `upcoming_fts`."""
        return self._query_pool(
            table_name="upcoming_fts",
            pool_rows=self.upcoming_rows,
            pool_haystacks=self.upcoming_haystacks,
            pool_norm_bodies=self.upcoming_norm_bodies,
            pool_by_number=self.upcoming_by_number,
            tok_cache=self._up_tok_cache,
            query=query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
        )

    def query_stale(
        self,
        query: str,
        *,
        limit: int = 2,
        definition_intent: bool = False,
    ) -> list[dict]:
        """Fast FTS5 candidate selection for Phase A stale-wins detection.

        Returns raw integer token-boundary term-hit `relevance_score` plus
        `_bm25_score` so operative-vs-stale comparisons stay apples-to-apples
        and exact integer ties can break by IDF specificity.
        Definitions glossaries (Art 1/2 starting with 'يقصد بالألفاظ...') are
        excluded unless the query carries `definition_intent` so giant glossary
        articles never falsely hijack substantive operative queries.
        """
        terms = tokenize_query(
            strip_law_name_mentions(query, self._law_names_for_rows(self.stale_rows))
        )
        if not terms or not self.stale_rows:
            return []

        compiled_terms = _compile_query_terms(terms)
        substantive_compiled_terms = [
            ct for qt, ct in zip(terms, compiled_terms)
            if not _is_non_substantive_query_term(qt)
        ]
        match_expr = build_fts_match_query(terms)
        bm25_by_idx: dict[int, float] = {}
        if match_expr:
            try:
                rows = self.conn.execute(
                    "SELECT row_idx, bm25(stale_fts, 3.0, 2.0, 1.0, 0.5) AS rank "
                    "FROM stale_fts WHERE stale_fts MATCH ? ORDER BY rank LIMIT 40",
                    (match_expr,),
                ).fetchall()
                for r_idx, rank in rows:
                    bm25_by_idx[int(r_idx)] = max(0.0, -float(rank))
            except sqlite3.OperationalError:
                bm25_by_idx = {}

        candidate_indices: set[int] = set(bm25_by_idx.keys())
        if not candidate_indices:
            candidate_indices = set(range(len(self.stale_rows)))

        scored: list[tuple[int, float, tuple[int, str], dict]] = []
        for idx in candidate_indices:
            article = self.stale_rows[idx]
            if not definition_intent and is_definitions_article(article):
                continue
            norm_body = (
                self.stale_norm_bodies[idx]
                if idx < len(self.stale_norm_bodies)
                else normalize_for_fts(self.stale_haystacks[idx])
            )
            doc_idx = self._doc_token_index(self._st_tok_cache, idx, norm_body)
            score = _count_compiled_hits(doc_idx, compiled_terms)
            if score <= 0:
                continue
            substantive_hits = (
                _count_compiled_hits(doc_idx, substantive_compiled_terms)
                if substantive_compiled_terms
                else 0
            )
            if len(terms) >= 2 and substantive_hits == 0:
                continue
            if len(terms) >= 3 and score <= 1:
                continue
            bm25_mag = bm25_by_idx.get(idx, 0.0)
            number = str(article.get("article", "")).strip()
            try:
                key = (int(number), "")
            except (ValueError, TypeError):
                key = (10**9, number)
            scored.append((score, bm25_mag, key, article))

        scored.sort(key=lambda item: (-item[0], -item[1], item[2], str(item[3].get("id") or "")))
        out: list[dict] = []
        for score, bm25_mag, _, article in scored[:limit]:
            row = dict(article)
            row["relevance_score"] = score
            row["_bm25_score"] = round(bm25_mag, 3)
            out.append(row)
        return out

    def stale_beats_operative_by_idf(
        self,
        query: str,
        operative_articles: list[dict],
        stale_articles: list[dict],
        *,
        margin: float = 0.5,
    ) -> bool:
        """Unified-corpus IDF tie-breaker when stale_best == operative_best.

        Computes term IDF across the single combined instrument (`operative +
        stale`) so both pools share the exact same IDF scale. When both sides
        match the exact same query terms (e.g. EOSB 'مكافأة نهاية الخدمة'),
        their IDF sums are equal (diff == 0) and the operative article wins.
        When a stale article matches much rarer subject terms (e.g. 'فترة' +
        'التجربة') while an operative article only matches boilerplate terms
        ('الحد' + 'الأقصى'), the stale article decisively outscores it.
        """
        terms = tokenize_query(query)
        if not terms or not operative_articles or not stale_articles:
            return False
        compiled = _compile_query_terms(terms)
        total_docs = len(self.operative_norm_bodies) + len(self.stale_norm_bodies)
        if total_docs == 0:
            return False

        term_idfs: list[float] = []
        for ct in compiled:
            df = 0
            for i, nb in enumerate(self.operative_norm_bodies):
                if _count_compiled_hits(self._doc_token_index(self._op_tok_cache, i, nb), [ct]):
                    df += 1
            for i, nb in enumerate(self.stale_norm_bodies):
                if _count_compiled_hits(self._doc_token_index(self._st_tok_cache, i, nb), [ct]):
                    df += 1
            term_idfs.append(math.log((total_docs + 1.0) / (df + 1.0)) + 1.0)

        def _idf_sum(tok_idx: _DocTokenIndex) -> float:
            return sum(
                idf for ct, idf in zip(compiled, term_idfs)
                if _count_compiled_hits(tok_idx, [ct])
            )

        op_ids = {a.get("id") for a in operative_articles if a.get("id")}
        st_ids = {a.get("id") for a in stale_articles if a.get("id")}

        best_op_idf = max(
            (
                _idf_sum(self._doc_token_index(self._op_tok_cache, i, nb))
                for i, nb in enumerate(self.operative_norm_bodies)
                if self.operative_rows[i].get("id") in op_ids
            ),
            default=0.0,
        )
        best_st_idf = max(
            (
                _idf_sum(self._doc_token_index(self._st_tok_cache, i, nb))
                for i, nb in enumerate(self.stale_norm_bodies)
                if self.stale_rows[i].get("id") in st_ids
            ),
            default=0.0,
        )
        return best_st_idf >= best_op_idf + margin


@lru_cache(maxsize=128)
def _cached_index(
    corpus_dir_str: str,
    source_id: str,
    stems: tuple[str, ...],
    corpora_ids: tuple[int, ...],
    articles_loader: Callable[[str], Iterable[dict]],
    is_operative_fn: Callable[..., bool],
    is_upcoming_fn: Optional[Callable[..., bool]] = None,
    as_of_key: str = "",
    content_hashes: tuple[str, ...] = (),
    effective_states: tuple[str, ...] = (),
    cache_dir_str: str = "",
) -> CorpusFTSIndex:
    _ = (corpus_dir_str, stems, corpora_ids)
    op_fn: Callable[[dict], bool]
    up_fn: Optional[Callable[[dict], bool]]
    if as_of_key:
        def _op_fn_as_of(article: dict) -> bool:
            return is_operative_fn(article, as_of=as_of_key)

        def _up_fn_as_of(article: dict) -> bool:
            return (
                is_upcoming_fn(article, as_of=as_of_key)
                if is_upcoming_fn is not None
                else False
            )

        op_fn = _op_fn_as_of
        up_fn = _up_fn_as_of if is_upcoming_fn is not None else None
    else:
        op_fn = is_operative_fn
        up_fn = is_upcoming_fn

    cache_dir = Path(cache_dir_str) if cache_dir_str else None
    cache_key = (
        compute_fts_cache_key(
            source_id=source_id,
            stems=stems,
            content_hashes=content_hashes,
            effective_states=effective_states,
            as_of_key=as_of_key,
        )
        if cache_dir is not None
        else None
    )
    return CorpusFTSIndex(
        list(articles_loader(source_id)),
        op_fn,
        up_fn,
        cache_key=cache_key,
        cache_dir=cache_dir,
    )


def get_fts_index(
    corpus_dir_str: str,
    source_id: str,
    stems: tuple[str, ...],
    corpora_ids: tuple[int, ...],
    articles_loader: Callable[[str], Iterable[dict]],
    is_operative_fn: Callable[..., bool],
    is_upcoming_fn: Optional[Callable[..., bool]] = None,
    as_of_key: str = "",
    content_hashes: tuple[str, ...] = (),
    effective_states: tuple[str, ...] = (),
) -> CorpusFTSIndex:
    cache_dir = resolve_fts_cache_dir()
    cache_dir_str = str(cache_dir) if cache_dir is not None else ""
    return _cached_index(
        corpus_dir_str,
        source_id,
        stems,
        corpora_ids,
        articles_loader,
        is_operative_fn,
        is_upcoming_fn,
        as_of_key,
        content_hashes,
        effective_states,
        cache_dir_str,
    )


def clear_fts_cache() -> None:
    _cached_index.cache_clear()
