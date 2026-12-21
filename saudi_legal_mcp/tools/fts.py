"""
fts.py — Zero-dependency Gen-2 local SQLite FTS5 / BM25 retrieval engine.

Uses Python's built-in `sqlite3` with FTS5 and an optional persistent on-disk
SQLite cache keyed by `(FTS_CACHE_SCHEMA_VERSION, source_id, stems,
content_sha256s, effective_states, as_of_key)` — zero external dependencies,
100% offline, works identically for agents with or without browser access.

Gen-2 upgrades (v0.9.0 / Slice 2):
  - Dual-channel FTS5 tables (`exact` + `stem` via `arabic_stem.py`):
    `(row_idx UNINDEXED, article_label, chapter, body, label_stem,
      chapter_stem, body_stem, amendment_history, tokenize='unicode61')`.
  - O(1) cached DF/IDF maps per pool with strictly positive smoothed IDF and
    symmetric blended BM25 (`0.45 * sqlite_bm25 + 0.55 * py_bm25`, fallback
    `py_bm25` when `sqlite_bm25 <= 1.5`) so small/dense statutes never clamp
    negative SQLite FTS5 IDF to 0.0.
  - IDF-First ranking (`idf_coverage * 6.0 + bm25_mag * 0.35 + phrase_bonus`)
    with both exact and stemmed adjacent-bigram proximity.
  - OOV-resilient acceptance gate computed over `in_vocab_substantive_terms`
    while keeping all zero-tolerance OOS and practice-area guards closed.
  - `GlobalFTSIndex` across deduplicated operative corpus stems (with optional
    domain filtering via `allowed_sources`).
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import tempfile
import uuid
import warnings
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Optional

from saudi_legal_mcp.tools.arabic import (
    CONTEXTUAL_QUERY_EXPANSION_INHIBITORS,
    CONTEXTUAL_QUERY_EXPANSION_RULES,
    CONTEXTUAL_QUERY_EXPANSION_SCOPES,
    CONTEXTUAL_TERM_ALIASES,
    NON_SUBSTANTIVE_TERMS,
    QUERY_TERM_EXPANSIONS,
    SYNONYM_GROUPS,
    find_unsupported_practice_area_terms,
    find_unsupported_practice_collocations,
    has_supported_domain_anchor,
    is_generic_practice_area_term,
    normalize_arabic,
    strip_diacritics,
    synonym_variants,
    tokenize_query,
)
from saudi_legal_mcp.tools.arabic_stem import (
    light_stem_arabic,
    normalize_for_fts_stem,
    proclitic_stem_variants,
)
from saudi_legal_mcp.tools.reranker import (
    NoOpReranker,
    RERANK_TOP_K,
    RerankerProtocol,
    get_active_reranker,
    get_rrf_config,
    rrf_fuse_ranks,
)

FTS_CACHE_SCHEMA_VERSION = "4"
_DISABLE_CACHE_VALUES = frozenset({"memory", "none", "off", "0", "false"})

TAIL_PRUNE_RATIO = 0.40
DOMINANCE_PRUNE_RATIO = 0.55
DOMINANCE_MIN_TOP_BM25 = 4.0
DOMINANCE_MIN_TOP_COVERAGE = 0.75
SECONDARY_STEM_PROTECT_RATIO = 0.65

_PARENT_LAW_PRIORITY_BOOST = 0.8
_GLOBAL_NAMED_LAW_BOOST = 2.0
_BM25_K1 = 1.2
_BM25_B = 0.75
_BM25_WEIGHTS_SQL = "0.0, 2.2, 1.4, 0.75, 1.1, 0.7, 0.35, 0.3"


def resolve_fts_cache_dir() -> Optional[Path]:
    """Return the persistent FTS5 cache directory, or None for pure :memory: mode."""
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
    """Compute a deterministic cache key from corpus `content_sha256` hashes."""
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
_WORD_RE = re.compile(r"[\u0621-\u064A]{2,}|\d+\.\d+|[a-zA-Z0-9]{2,}")
_SYNONYM_KEYS: frozenset[str] = (
    frozenset(w for g in SYNONYM_GROUPS for w in g)
    | frozenset(QUERY_TERM_EXPANSIONS.keys())
)
_PRONOUN_SUFFIXES = ("ها", "هم", "هن", "كم", "نا", "ني", "ه", "ك")
_NI_NOMINAL_GUARDS: frozenset[str] = frozenset({
    "مدني", "مهني", "وطني", "زمني", "بدني", "تقني",
    "ذهني", "سني", "ضمني", "علني", "فني", "معني", "مبني",
    "عيني", "ديني", "يمني",
})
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
_DualCompiledTerm = tuple[_CompiledTerm, frozenset[str]]


class _PoolIDFStats:
    """Cached O(1) document-frequency and average-length stats for one pool."""

    __slots__ = (
        "total_docs",
        "exact_df",
        "stem_df",
        "exact_prefix4",
        "avg_exact_len",
        "avg_stem_len",
    )

    def __init__(
        self,
        total_docs: int,
        exact_df: dict[str, int],
        stem_df: dict[str, int],
        exact_prefix4: dict[str, tuple[str, ...]],
        avg_exact_len: float,
        avg_stem_len: float,
    ) -> None:
        self.total_docs = total_docs
        self.exact_df = exact_df
        self.stem_df = stem_df
        self.exact_prefix4 = exact_prefix4
        self.avg_exact_len = avg_exact_len
        self.avg_stem_len = avg_stem_len


def _smooth_idf(df: int, n_docs: int) -> float:
    return math.log((n_docs + 1.0) / (df + 1.0)) + 1.0


def _positive_rsj_idf(df: int, n_docs: int) -> float:
    return math.log(((n_docs - df + 0.5) / (df + 0.5)) + 1.0)


def _iter_doc_tokens(norm_body: str) -> list[tuple[str, bool]]:
    """Split normalized body into `(token, is_folded_contextual)` pairs."""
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
    """True when a query term belongs to closed discourse/frame sets."""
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
    """Build (exact_forms, prefix4_buckets) for fast O(1)/O(bucket) matching."""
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


def _build_stem_token_set(stem_body: str) -> frozenset[str]:
    """Build a set of canonical stems plus safe proclitic-stripped variants."""
    toks = stem_body.split()
    if not toks:
        return frozenset()
    forms: set[str] = set(toks)
    for tok in toks:
        if len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
            forms.add(tok[1:])
    return frozenset(forms)


def _build_pool_idf_stats(
    norm_bodies: list[str],
    stem_bodies: list[str],
) -> _PoolIDFStats:
    """Build cached exact/stem DF maps and average lengths in one linear pass."""
    n_docs = len(norm_bodies)
    exact_df: dict[str, int] = {}
    stem_df: dict[str, int] = {}
    prefix4_sets: dict[str, set[str]] = {}
    total_exact_len = 0
    total_stem_len = 0

    for i, nb in enumerate(norm_bodies):
        toks = _iter_doc_tokens(nb)
        total_exact_len += len(toks)
        seen_exact: set[str] = set()
        for tok, folded in toks:
            if tok not in seen_exact:
                seen_exact.add(tok)
                if not folded and len(tok) >= 4:
                    prefix4_sets.setdefault(tok[:4], set()).add(tok)
            if not folded and len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
                stripped = tok[1:]
                if stripped not in seen_exact:
                    seen_exact.add(stripped)
                    if len(stripped) >= 4:
                        prefix4_sets.setdefault(stripped[:4], set()).add(stripped)
        for t in seen_exact:
            exact_df[t] = exact_df.get(t, 0) + 1

        sb = stem_bodies[i] if i < len(stem_bodies) else ""
        stoks = sb.split()
        total_stem_len += len(stoks)
        seen_stem: set[str] = set()
        for s in stoks:
            seen_stem.add(s)
            if len(s) >= 5 and s[0] in _DOC_PROCLITICS:
                seen_stem.add(s[1:])
        for s in seen_stem:
            stem_df[s] = stem_df.get(s, 0) + 1

    prefix4_tuples = {k: tuple(sorted(v)) for k, v in prefix4_sets.items()}
    return _PoolIDFStats(
        total_docs=n_docs,
        exact_df=exact_df,
        stem_df=stem_df,
        exact_prefix4=prefix4_tuples,
        avg_exact_len=(total_exact_len / n_docs) if n_docs else 1.0,
        avg_stem_len=(total_stem_len / n_docs) if n_docs else 1.0,
    )


@lru_cache(maxsize=4096)
def _compile_single_term(term: str) -> _CompiledTerm:
    exact: set[str] = set()
    prefixes: set[str] = set()
    for variant in _expand_query_term_cached(term):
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
    return (frozenset(exact), tuple(prefixes))


def _compile_query_terms(query_terms: list[str]) -> list[_CompiledTerm]:
    """Precompile expanded exact query terms once per query."""
    return [_compile_single_term(term) for term in query_terms]


_SHORT_PROCLITIC_EXCLUDES: frozenset[str] = frozenset({
    "لديه", "وكيل", "وجود", "وقوع", "وفاه", "وفاء", "وصول",
    "لجنه", "فتره", "بيان", "بناء", "براء", "بدل",
})


def _safe_4char_proclitic_stem(base: str) -> Optional[str]:
    """Query-side only: strip single-letter proclitic (`ل/ب/و/ف`) from a
    4-char Arabic token (e.g. «لرأس» -> «رأس», «بعقد» -> «عقد», «بأجر» -> «أجر»)
    without eroding common roots or matching «ديه» inside «لديه»."""
    if (
        len(base) == 4
        and base[0] in ("ل", "ب", "و", "ف")
        and base not in _SHORT_PROCLITIC_EXCLUDES
        and base[1:] != "ديه"
    ):
        return base[1:]
    return None


@lru_cache(maxsize=4096)
def _compile_stem_variants(term: str) -> frozenset[str]:
    """Compile symmetric stem variants (plus expanded semantic-bridge stems)."""
    stems: set[str] = set()
    for v in proclitic_stem_variants(term):
        if len(v) >= 2:
            stems.add(v)
    norm = normalize_arabic((term or "").lower())
    alt4 = _safe_4char_proclitic_stem(norm)
    if alt4:
        sv4 = light_stem_arabic(alt4)
        if len(sv4) >= 3:
            stems.add(sv4)
    for var in expand_query_term(term):
        sv = light_stem_arabic(var)
        if len(sv) >= 3:
            stems.add(sv)
    return frozenset(stems)


def _compile_dual_query_terms(query_terms: list[str]) -> list[_DualCompiledTerm]:
    exact_list = _compile_query_terms(query_terms)
    return [
        (ct, _compile_stem_variants(qt))
        for qt, ct in zip(query_terms, exact_list)
    ]


def _active_contextual_term_aliases(query_terms: list[str]) -> dict[str, frozenset[str]]:
    """Return active `{target_key: aliases}` when a contextual cue co-occurs."""
    if not query_terms or not CONTEXTUAL_TERM_ALIASES:
        return {}
    qkeys: set[str] = set()
    for term in query_terms:
        qkeys.update(_context_term_variants(term))
    active: dict[str, frozenset[str]] = {}
    for target_key, cues, aliases in CONTEXTUAL_TERM_ALIASES:
        if qkeys & cues:
            active[target_key] = active.get(target_key, frozenset()) | aliases
    return active


_DUAL_OBLIQUE_TI_GUARDS: frozenset[str] = frozenset({"مائتي", "مئتي"})
_NISBA_ADJECTIVE_GUARDS: frozenset[str] = frozenset({
    "دولي", "مالي", "مكاني", "يومي", "شهري", "عملي", "مهني", "مدني",
    "وطني", "زمني", "وظيفي", "بيتي", "وقتي", "ذاتي", "جزائي", "جنائي",
    "تجاري", "اداري", "قضائي", "نظامي", "شرعي", "قانوني", "طبيعي", "اعتباري",
    "معنوي", "اساسي", "اصلي", "فرعي", "فعلي", "شكلي", "موضوعي", "حكومي",
    "اهلي", "عيني", "شخصي", "اجنبي", "سعودي", "صناعي", "زراعي", "صحي",
    "تعليمي", "بيئي", "تقني", "رقمي", "الكتروني", "منزلي", "سكني", "عقاري",
    "بحري", "جوي", "بري", "مصرفي", "تعاقدي", "اتفاقي", "تعسفي", "ودي",
    "تحكيمي", "تنفيذي", "ابتدائي", "نهائي", "قطعي", "استئنافي", "نوعي",
    "مستعجل", "تحفظي", "احترازي",
})
_POSSESSIVE_PROCLITIC_ROOT_GUARDS: frozenset[str] = frozenset({
    "فريق", "فريقي", "وظيف", "وظيفي", "بلاد", "بلادي", "وكيل", "وكيلي",
    "وزير", "وزيري", "كفيل", "كفيلي", "بديل", "بديلي", "بريد", "بريدي",
    "بند", "بندي", "بنك", "بنكي", "بلد", "بلدي", "كلام", "كلامي",
    "فصل", "فصلي", "فرع", "فرعي",
})
_DEFINITE_POSSESSIVE_PREFIXES = (
    "ال", "وال", "بال", "كال", "فال", "لل",
    "وبال", "وكال", "ولل", "فبال", "فكال", "فلل",
)


def _possessive_ya_base(term: str) -> Optional[str]:
    """Return the bare noun stem for an indefinite 1st-person possessive `-ي`
    query term (e.g. «عقدي» -> «عقد», «تعويضي» -> «تعويض», «إجازتي» -> «اجازه»).

    Checked on raw diacritic-stripped text BEFORE `ى -> ي` folding so words
    ending in alif maqsura («انهى», «مضى», «دعوى») are never stripped. Definite
    forms (including after `و`/`ف`), dual-oblique «مائتي»/«مئتي», common
    indefinite nisba adjectives, and proclitic-initial roots are guarded."""
    raw = strip_diacritics((term or "").strip().lower())
    if len(raw) < 4 or not raw.endswith("ي") or raw.endswith("يي"):
        return None
    norm = normalize_arabic(raw)
    if norm.startswith(_DEFINITE_POSSESSIVE_PREFIXES):
        return None
    guarded = _DUAL_OBLIQUE_TI_GUARDS | _NISBA_ADJECTIVE_GUARDS
    if norm in guarded:
        return None
    if (
        len(norm) >= 5
        and norm[0] in _PROCLITIC_CHARS
        and norm not in _POSSESSIVE_PROCLITIC_ROOT_GUARDS
        and norm[:-1] not in _POSSESSIVE_PROCLITIC_ROOT_GUARDS
    ):
        base = norm[1:]
    else:
        base = norm
    if base in guarded:
        return None
    if base.endswith("تي"):
        return (base[:-2] + "ه") if len(base) >= 4 else None
    stem = base[:-1]
    return stem if len(stem) >= 3 else None


def _augment_possessive_ya_dual_terms(
    query_terms: list[str],
    dual_terms: list[_DualCompiledTerm],
    stats: _PoolIDFStats,
    *,
    is_global: bool,
    area_guard_terms: list[str],
) -> tuple[list[_DualCompiledTerm], list[str]]:
    """Query-side corpus-stats-gated fallback for indefinite 1st-person
    possessive `-ي` nouns (e.g. colloquial «عقدي»/«شغلي»/«تعويضي»)."""
    guard_set = set(area_guard_terms)
    augmented: list[_DualCompiledTerm] = []
    poss_match_terms: list[str] = []
    for qt, dt in zip(query_terms, dual_terms):
        pbase = None if qt in guard_set else _possessive_ya_base(qt)
        if pbase:
            raw_df = _term_doc_freq(stats, dt)
            p_dt: _DualCompiledTerm = (
                _compile_single_term(pbase),
                _compile_stem_variants(pbase),
            )
            alt_df = _term_doc_freq(stats, p_dt)
            activate = (
                (raw_df <= 10 and alt_df >= max(20, 8 * max(1, raw_df)))
                if is_global
                else ((raw_df == 0 and alt_df >= 2) or (raw_df <= 1 and alt_df >= 8))
            )
            if activate:
                dt = (
                    (
                        dt[0][0] | p_dt[0][0],
                        tuple(dict.fromkeys(dt[0][1] + p_dt[0][1])),
                    ),
                    dt[1] | p_dt[1],
                )
                poss_match_terms.append(pbase)
        augmented.append(dt)
    return augmented, poss_match_terms


def _augment_contextual_dual_terms(
    query_terms: list[str],
    dual_terms: list[_DualCompiledTerm],
) -> tuple[list[_DualCompiledTerm], list[str]]:
    """Attach active contextual aliases directly to matching query terms."""
    active = _active_contextual_term_aliases(query_terms)
    if not active:
        return dual_terms, []
    augmented: list[_DualCompiledTerm] = []
    match_extras: set[str] = set()
    for qt, ((ex_set, prefixes), stem_vars) in zip(query_terms, dual_terms):
        qvars = _context_term_variants(qt)
        extra: set[str] = set()
        for target_key, aliases in active.items():
            if target_key in qvars:
                extra.update(aliases)
        if extra:
            extra_fs = frozenset(extra)
            match_extras.update(extra)
            augmented.append(((ex_set | extra_fs, prefixes), stem_vars | extra_fs))
        else:
            augmented.append(((ex_set, prefixes), stem_vars))
    return augmented, sorted(match_extras)


def _term_hit_tier(doc_idx: _DocTokenIndex, ct: _CompiledTerm) -> int:
    """Return 2 for direct token match, 1 for prefix-only match, else 0."""
    exact_forms, by_prefix4 = doc_idx
    if not exact_forms:
        return 0
    exact_set, prefixes = ct
    if exact_set and (exact_set & exact_forms):
        return 2
    for p in prefixes:
        bucket = by_prefix4.get(p[:4])
        if bucket and any(f.startswith(p) for f in bucket):
            return 1
    return 0


def _term_hits_exact(doc_idx: _DocTokenIndex, ct: _CompiledTerm) -> bool:
    return _term_hit_tier(doc_idx, ct) > 0


def _count_compiled_hits(doc_idx: _DocTokenIndex, compiled_terms: list[_CompiledTerm]) -> int:
    """Count distinct precompiled query terms matching a preindexed document."""
    exact_forms, _ = doc_idx
    if not exact_forms:
        return 0
    return sum(1 for ct in compiled_terms if _term_hits_exact(doc_idx, ct))


def _term_doc_freq(stats: _PoolIDFStats, dual_ct: _DualCompiledTerm) -> int:
    """Return O(1)/O(bucket) concept DF across exact and stem channels."""
    (exact_set, prefixes), stem_variants = dual_ct
    df_exact = max((stats.exact_df.get(v, 0) for v in exact_set), default=0)
    df_stem = max((stats.stem_df.get(s, 0) for s in stem_variants), default=0)
    if df_exact == 0 and df_stem == 0 and prefixes:
        matched_toks: set[str] = set()
        for p in prefixes:
            bucket = stats.exact_prefix4.get(p[:4])
            if not bucket:
                continue
            for tok in bucket:
                if tok.startswith(p):
                    matched_toks.add(tok)
        if matched_toks:
            df_exact = max(stats.exact_df.get(t, 0) for t in matched_toks)
    return min(stats.total_docs, max(df_exact, df_stem))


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
    """Normalize text for FTS5 exact indexing (one prefix-stripped token per word)."""
    norm = normalize_arabic((text or "").lower())
    return " ".join(_strip_safe_prefix(tok) for tok in _WORD_RE.findall(norm))


def _build_fts_stem_column(raw_text: str) -> tuple[str, str]:
    """Return `(canon_stem_1tok_per_word, fts_stem_with_proclitic_extras)`.

    Folds the discourse phrase «بناء على» / «وبناء على» -> «بناء_علي»
    symmetrically with `_iter_doc_tokens` so it never collides with the
    construction noun «بناء» in the stem channel."""
    if not raw_text:
        return "", ""
    raw_tokens = _WORD_RE.findall(raw_text)
    canon_tokens: list[str] = []
    extras: list[str] = []
    i = 0
    n = len(raw_tokens)
    while i < n:
        tok = raw_tokens[i]
        norm_tok = normalize_arabic(tok.lower())
        if (
            i + 1 < n
            and norm_tok in ("بناء", "وبناء")
            and normalize_arabic(raw_tokens[i + 1].lower()) == "علي"
        ):
            canon_tokens.append("بناء_علي")
            i += 2
            continue
        variants = proclitic_stem_variants(tok)
        if variants:
            canon_tokens.append(variants[0])
            if len(variants) > 1:
                extras.append(variants[1])
        i += 1
    canon_set = set(canon_tokens)
    seen_extra: set[str] = set()
    unique_extras: list[str] = []
    for e in extras:
        if e not in canon_set and e not in seen_extra:
            seen_extra.add(e)
            unique_extras.append(e)
    canon_str = " ".join(canon_tokens)
    fts_str = f"{canon_str} {' '.join(unique_extras)}" if unique_extras else canon_str
    return canon_str, fts_str


def _canonical_query_term_key(term: str) -> str:
    """Return one normalized key for deduplicating query terms."""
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
    """Normalize a contextual-cue term with proclitic/pronoun/hamza folding."""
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
                if suf == "ني" and (
                    base.endswith("وني") or base in _NI_NOMINAL_GUARDS
                ):
                    continue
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
    """Append statutory terms for co-occurring legal-intent cues (query-side)."""
    if not query_terms or not CONTEXTUAL_QUERY_EXPANSION_RULES:
        return query_terms
    keys: set[str] = set()
    for term in query_terms:
        for key in _context_term_variants(term):
            keys.add(key)
            keys.update(synonym_variants(key))
    base_keys = frozenset(keys)
    extras: list[str] = []
    for cue_a, cue_b, additions in CONTEXTUAL_QUERY_EXPANSION_RULES:
        if not ((base_keys & cue_a) and (base_keys & cue_b)):
            continue
        inhibitors = CONTEXTUAL_QUERY_EXPANSION_INHIBITORS.get(additions)
        if inhibitors and (base_keys & inhibitors):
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
    """Return unsupported practice-area terms when no supported anchor exists."""
    if not base_query_terms:
        return []
    area_terms = find_unsupported_practice_area_terms(base_query_terms)
    if not area_terms:
        return []
    if has_supported_domain_anchor(base_query_terms):
        return []
    return area_terms


def _has_personal_status_collocation(norm_body: str) -> bool:
    """True when a normalized body contains «احوال شخصيه» / reverse."""
    toks = norm_body.split()
    for a, b in zip(toks, toks[1:]):
        if (a == "احوال" and b.startswith("شخصي")) or (
            b == "احوال" and a.startswith("شخصي")
        ):
            return True
    return False


def _has_unsupported_collocation_in_body(
    norm_body: str,
    collocations: list[tuple[str, str]],
) -> bool:
    """True when `norm_body` contains any active unsupported practice-area
    collocation pair adjacently (in either order)."""
    if not collocations:
        return False
    toks = norm_body.split()
    for head, mod_prefix in collocations:
        if head == "احوال" and mod_prefix == "شخصي":
            if _has_personal_status_collocation(norm_body):
                return True
            continue
        for a, b in zip(toks, toks[1:]):
            a_head = a.startswith(head) if head == "معلوماتي" else a == head
            b_head = b.startswith(head) if head == "معلوماتي" else b == head
            if (a_head and b.startswith(mod_prefix)) or (
                b_head and a.startswith(mod_prefix)
            ):
                return True
    return False


@lru_cache(maxsize=4096)
def _expand_query_term_cached(term: str) -> tuple[str, ...]:
    """Expand one query term into cached, sorted FTS5 exact lookup variants."""
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return ()
    bases = {norm, _strip_safe_prefix(norm)}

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
        else:
            alt4 = _safe_4char_proclitic_stem(base)
            if alt4:
                bases.add(alt4)

    variants: set[str] = set()
    if "حقوق" in bases:
        variants.add("حق")

    for base in list(bases):
        for suf in _PRONOUN_SUFFIXES:
            if suf == "ني" and (
                base.endswith("وني") or base in _NI_NOMINAL_GUARDS
            ):
                continue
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

    for v in list(variants):
        if len(v) >= 5 and v.endswith("يه") and not v.endswith("ايه"):
            stem = v[:-1]
            variants.add(stem)
            stripped_stem = _strip_safe_prefix(stem)
            if stripped_stem and len(stripped_stem) >= 3:
                variants.add(stripped_stem)

    return tuple(sorted(v for v in variants if len(v) >= 2))


def expand_query_term(term: str) -> list[str]:
    """Expand one query term into normalized FTS5 exact lookup variants."""
    return list(_expand_query_term_cached(term))


def _fts_quote(token: str) -> str:
    cleaned = token.replace('"', "").strip()
    if not cleaned:
        return ""
    if len(cleaned) >= 4:
        return f'"{cleaned}"*'
    return f'"{cleaned}"'


_LAW_NAME_MODIFIERS = frozenset({"جديد", "جديده", "معدل", "معدله", "قديم", "قديمه"})


def _normalize_law_name_token(token: str) -> str:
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
    if not query or not law_names:
        return query
    raw_words = re.findall(r"\S+", query)
    if not raw_words:
        return query
    word_norms: list[str] = []
    for word in raw_words:
        parts = re.findall(r"[\u0621-\u064A]+", word)
        word_norms.append(_normalize_law_name_token(parts[0]) if parts else "")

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


def _query_word_norms(query: str) -> list[str]:
    norms: list[str] = []
    for word in re.findall(r"\S+", query or ""):
        parts = re.findall(r"[\u0621-\u064A]+", word)
        norms.append(_normalize_law_name_token(parts[0]) if parts else "")
    return norms


def _named_parent_statute_ids(
    query: str,
    pool_rows: list[dict],
    *,
    allow_regulations: bool = False,
    titles_by_law: Optional[dict[str, str]] = None,
) -> frozenset[str]:
    """Return corpus `law` ids explicitly named by title in `query`."""
    if titles_by_law is None:
        titles_by_law = {}
        for article in pool_rows:
            corpus = article.get("_corpus") or {}
            law_id = str(corpus.get("law") or "").strip()
            if not law_id or law_id in titles_by_law:
                continue
            titles_by_law[law_id] = str(corpus.get("title_ar") or "").strip()
    if len(titles_by_law) < 2:
        return frozenset()
    word_norms = _query_word_norms(query)
    if len(word_norms) < 2:
        return frozenset()
    matched: set[str] = set()
    for law_id, title in titles_by_law.items():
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
        if not title_toks:
            continue
        if not allow_regulations and title_toks[0] != "نظام":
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


def _collapse_or_clauses(raw_variants: Iterable[str], *, min_prefix_len: int = 4) -> str:
    unique: list[str] = []
    seen: set[str] = set()
    for variant in raw_variants:
        cleaned = variant.replace('"', "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique.append(cleaned)
    unique.sort(key=lambda v: (len(v), v))
    kept_prefixes: list[str] = []
    clauses: list[str] = []
    for variant in unique:
        if len(variant) >= min_prefix_len and any(
            variant.startswith(p) for p in kept_prefixes
        ):
            continue
        q = _fts_quote(variant)
        if q:
            clauses.append(q)
            if len(variant) >= min_prefix_len:
                kept_prefixes.append(variant)
    return " OR ".join(clauses)


def build_fts_match_query(terms: Iterable[str]) -> str:
    """Build a safe exact-channel FTS5 MATCH expression."""
    variants: list[str] = []
    for term in terms:
        variants.extend(expand_query_term(term))
    return _collapse_or_clauses(variants, min_prefix_len=4)


def build_dual_fts_match_query(terms: Iterable[str]) -> str:
    """Build a safe dual-channel FTS5 MATCH expression querying both exact
    normalized columns and light-stemmed columns."""
    term_list = list(terms)
    exact_expr = build_fts_match_query(term_list)
    stem_variants: list[str] = []
    for term in term_list:
        stem_variants.extend(_compile_stem_variants(term))
    stem_expr = _collapse_or_clauses(stem_variants, min_prefix_len=4)
    parts: list[str] = []
    if exact_expr:
        parts.append(f"{{article_label chapter body amendment_history}} : ({exact_expr})")
    if stem_expr:
        parts.append(f"{{label_stem chapter_stem body_stem}} : ({stem_expr})")
    return " OR ".join(parts)


def _compute_py_okapi_bm25(
    *,
    dual_terms: list[_DualCompiledTerm],
    rsj_idfs: list[float],
    exact_tf: Counter[str],
    exact_prefix4: dict[str, tuple[str, ...]],
    stem_tf: Counter[str],
    exact_doc_len: int,
    stem_doc_len: int,
    avg_exact_len: float,
    avg_stem_len: float,
    chapter_exact_tokens: frozenset[str] = frozenset(),
    chapter_stem_tokens: frozenset[str] = frozenset(),
    matched_indices: Optional[list[int]] = None,
) -> float:
    """Positive Okapi BM25 over both exact and stem channels (never negative).

    Uses `max` across variants for each query term (never `sum` across
    synonym/expansion lists) so expansion breadth cannot inflate BM25.
    Applies a gentle `1.15x` TF boost for `chapter`-only matches."""
    score = 0.0
    ex_denom_base = _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (exact_doc_len / max(avg_exact_len, 1.0)))
    st_denom_base = _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (stem_doc_len / max(avg_stem_len, 1.0)))
    indices = matched_indices if matched_indices is not None else range(len(dual_terms))
    for ti in indices:
        idf = rsj_idfs[ti]
        if idf <= 0.0:
            continue
        (exact_set, prefixes), stem_vars = dual_terms[ti]
        tf_ex = max((exact_tf.get(v, 0) for v in exact_set), default=0)
        in_chap_ex = bool(chapter_exact_tokens and (exact_set & chapter_exact_tokens))
        if tf_ex == 0 and prefixes:
            for p in prefixes:
                bucket = exact_prefix4.get(p[:4])
                if not bucket:
                    continue
                for tok in bucket:
                    if tok.startswith(p):
                        cnt = exact_tf.get(tok, 0)
                        if cnt > tf_ex:
                            tf_ex = cnt
                        if not in_chap_ex and tok in chapter_exact_tokens:
                            in_chap_ex = True
        tf_st = max((stem_tf.get(s, 0) for s in stem_vars), default=0)
        if tf_ex > 0:
            tf_eff = tf_ex * (1.15 if in_chap_ex else 1.0)
            tf_c = (tf_eff * (_BM25_K1 + 1.0)) / (tf_eff + ex_denom_base)
            score += idf * tf_c
        elif tf_st > 0:
            in_chap_st = bool(chapter_stem_tokens and (stem_vars & chapter_stem_tokens))
            tf_eff = tf_st * (1.15 if in_chap_st else 1.0)
            tf_c = (tf_eff * (_BM25_K1 + 1.0)) / (tf_eff + st_denom_base)
            score += 0.85 * idf * tf_c
    return score


class _BaseFTSIndex:
    """Shared dual-channel FTS5 scoring, caching, and IDF-First ranking core."""

    def __init__(self) -> None:
        self.cache_hit: bool = False
        self.cache_path: Optional[Path] = None
        self.conn: sqlite3.Connection
        self._law_names_cache: dict[int, tuple[tuple[str, ...], ...]] = {}
        self._bigram_cache: dict[str, dict[int, frozenset[str]]] = {}
        self._stem_bigram_cache: dict[str, dict[int, frozenset[str]]] = {}
        self._scope_keys_cache: dict[int, Optional[frozenset[str]]] = {}
        self._idf_stats_cache: dict[str, _PoolIDFStats] = {}
        self._tf_exact_cache: dict[str, dict[int, tuple[Counter[str], int]]] = {}
        self._tf_stem_cache: dict[str, dict[int, tuple[Counter[str], int]]] = {}
        self._chapter_tok_cache: dict[str, dict[int, tuple[frozenset[str], frozenset[str]]]] = {}
        self._named_laws_cache: dict[int, dict[str, frozenset[str]]] = {}
        self._titles_by_law_cache: dict[int, dict[str, str]] = {}

    def _create_meta_and_pool_tables(self) -> None:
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
            "  stem_body TEXT NOT NULL,"
            "  PRIMARY KEY (pool, row_idx)"
            ")"
        )

    def _create_fts_table(self, table: str) -> None:
        self.conn.execute(
            f"CREATE VIRTUAL TABLE {table} USING fts5("
            "  row_idx UNINDEXED,"
            "  article_label,"
            "  chapter,"
            "  body,"
            "  label_stem,"
            "  chapter_stem,"
            "  body_stem,"
            "  amendment_history,"
            "  tokenize='unicode61'"
            ")"
        )

    def _try_save_to_disk(self, cache_dir: Path, db_path: Path) -> bool:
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

    def _doc_stem_set(
        self,
        cache: dict[int, frozenset[str]],
        idx: int,
        stem_body: str,
    ) -> frozenset[str]:
        cached = cache.get(idx)
        if cached is None:
            cached = _build_stem_token_set(stem_body)
            cache[idx] = cached
        return cached

    def _pool_idf_stats(
        self,
        table_name: str,
        norm_bodies: list[str],
        stem_bodies: list[str],
    ) -> _PoolIDFStats:
        stats = self._idf_stats_cache.get(table_name)
        if stats is None:
            stats = _build_pool_idf_stats(norm_bodies, stem_bodies)
            self._idf_stats_cache[table_name] = stats
        return stats

    def _doc_exact_tf(
        self,
        table_name: str,
        idx: int,
        norm_body: str,
    ) -> tuple[Counter[str], int]:
        bucket = self._tf_exact_cache.setdefault(table_name, {})
        cached = bucket.get(idx)
        if cached is None:
            toks = _iter_doc_tokens(norm_body)
            ctr: Counter[str] = Counter()
            for tok, folded in toks:
                ctr[tok] += 1
                if not folded and len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
                    ctr[tok[1:]] += 1
            cached = (ctr, len(toks))
            bucket[idx] = cached
        return cached

    def _doc_stem_tf(
        self,
        table_name: str,
        idx: int,
        stem_body: str,
    ) -> tuple[Counter[str], int]:
        bucket = self._tf_stem_cache.setdefault(table_name, {})
        cached = bucket.get(idx)
        if cached is None:
            toks = stem_body.split()
            ctr: Counter[str] = Counter()
            for tok in toks:
                ctr[tok] += 1
                if len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
                    ctr[tok[1:]] += 1
            cached = (ctr, len(toks))
            bucket[idx] = cached
        return cached

    def _doc_chapter_tokens(
        self,
        table_name: str,
        idx: int,
        article: dict,
    ) -> tuple[frozenset[str], frozenset[str]]:
        bucket = self._chapter_tok_cache.setdefault(table_name, {})
        cached = bucket.get(idx)
        if cached is None:
            chap_raw = str(article.get("chapter") or "")
            if not chap_raw:
                cached = (frozenset(), frozenset())
            else:
                ex_toks = set(normalize_for_fts(chap_raw).split())
                for tok in list(ex_toks):
                    if len(tok) >= 5 and tok[0] in _DOC_PROCLITICS:
                        ex_toks.add(tok[1:])
                st_canon, _ = _build_fts_stem_column(chap_raw)
                st_toks = _build_stem_token_set(st_canon)
                cached = (frozenset(ex_toks), st_toks)
            bucket[idx] = cached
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

    def _titles_by_law(self, pool_rows: list[dict]) -> dict[str, str]:
        key = id(pool_rows)
        cached = self._titles_by_law_cache.get(key)
        if cached is None:
            cached = {}
            for article in pool_rows:
                corpus = article.get("_corpus") or {}
                law_id = str(corpus.get("law") or "").strip()
                if not law_id or law_id in cached:
                    continue
                cached[law_id] = str(corpus.get("title_ar") or "").strip()
            self._titles_by_law_cache[key] = cached
        return cached

    def _query_pool(
        self,
        *,
        table_name: str,
        pool_rows: list[dict],
        pool_norm_bodies: list[str],
        pool_stem_bodies: list[str],
        pool_by_number: dict[str, list[int]],
        tok_cache: dict[int, _DocTokenIndex],
        stem_cache: dict[int, frozenset[str]],
        query: str,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
        pruned_out: Optional[list[str]] = None,
        is_global: bool = False,
        allowed_idx_set: Optional[frozenset[int]] = None,
        source_ids_by_idx: Optional[list[str]] = None,
        allow_rerank: bool = False,
        reranker: Optional[RerankerProtocol] = None,
        rrf_k: Optional[int] = None,
        lexical_weight: Optional[float] = None,
        semantic_weight: Optional[float] = None,
    ) -> list[dict]:
        """Rank articles via dual-channel FTS5 + IDF-First scoring + OOV-resilient gate."""
        if not pool_rows:
            return []
        titles_by_law = self._titles_by_law(pool_rows)
        if is_global:
            scoring_query = query
            scope_keys: Optional[frozenset[str]] = frozenset()
            named_law_ids = _named_parent_statute_ids(
                query, pool_rows, allow_regulations=True, titles_by_law=titles_by_law
            )
        else:
            scoring_query = strip_law_name_mentions(
                query, self._law_names_for_rows(pool_rows)
            )
            scope_keys = self._scope_keys_for_rows(pool_rows)
            named_law_ids = _named_parent_statute_ids(
                query, pool_rows, allow_regulations=False, titles_by_law=titles_by_law
            )

        base_query_terms = tokenize_query(scoring_query)
        query_terms = _dedupe_query_terms(
            _apply_contextual_query_expansions(
                base_query_terms,
                corpus_scope_keys=scope_keys,
            )
        )
        if query_terms:
            dual_terms, alias_match_terms = _augment_contextual_dual_terms(
                query_terms, _compile_dual_query_terms(query_terms)
            )
        else:
            dual_terms, alias_match_terms = [], []

        area_guard_terms = _practice_area_guard_terms(base_query_terms)
        # Global cross-law search must fail closed immediately on unsupported
        # practice areas (personal status / criminal law without an anchor),
        # because civil-procedure statutes mention those terms in court-routing
        # lists even though those areas are out of scope for this server.
        if is_global and area_guard_terms:
            return []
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
        area_guard_collocations = (
            find_unsupported_practice_collocations(base_query_terms)
            if area_guard_ambiguous_terms
            else []
        )
        hints = hint_numbers or set()
        explicit = explicit_numbers or set()

        stats = self._pool_idf_stats(table_name, pool_norm_bodies, pool_stem_bodies)
        poss_match_terms: list[str] = []
        if dual_terms:
            dual_terms, poss_match_terms = _augment_possessive_ya_dual_terms(
                query_terms,
                dual_terms,
                stats,
                is_global=is_global,
                area_guard_terms=area_guard_terms,
            )

        sql_bm25_by_idx: dict[int, float] = {}
        match_failed = False
        raw_fts_count = 0
        match_expr = (
            build_dual_fts_match_query(query_terms + alias_match_terms + poss_match_terms)
            if query_terms
            else ""
        )
        if match_expr:
            try:
                if is_global:
                    rows = self.conn.execute(
                        f"SELECT row_idx, bm25({table_name}, {_BM25_WEIGHTS_SQL}) AS rank "
                        f"FROM {table_name} WHERE {table_name} MATCH ? "
                        "ORDER BY rank LIMIT 250",
                        (match_expr,),
                    ).fetchall()
                else:
                    # Single-law: never cap with `ORDER BY bm25() LIMIT 80` because
                    # SQLite's unsmoothed BM25 goes negative on `df > N/2` and
                    # silently drops top governing articles in statutes > 80 rows.
                    rows = self.conn.execute(
                        f"SELECT row_idx, bm25({table_name}, {_BM25_WEIGHTS_SQL}) AS rank "
                        f"FROM {table_name} WHERE {table_name} MATCH ?",
                        (match_expr,),
                    ).fetchall()
                raw_fts_count = len(rows)
                for row_idx, rank in rows:
                    ri = int(row_idx)
                    if allowed_idx_set is not None and ri not in allowed_idx_set:
                        continue
                    sql_bm25_by_idx[ri] = max(0.0, -float(rank))
            except sqlite3.OperationalError:
                sql_bm25_by_idx = {}
                match_failed = True

        candidate_indices: set[int] = set(sql_bm25_by_idx.keys())

        if not is_global:
            for num in hints | explicit:
                for idx in pool_by_number.get(num, ()):
                    candidate_indices.add(idx)

        # Fallback scan only when FTS5 failed or global top-250 crowded out a domain filter.
        if (
            dual_terms
            and not candidate_indices
            and (match_failed or (is_global and allowed_idx_set is not None and raw_fts_count >= 250))
        ):
            scan_indices: Iterable[int] = (
                allowed_idx_set if allowed_idx_set is not None else range(len(pool_norm_bodies))
            )
            for idx in scan_indices:
                nb = pool_norm_bodies[idx]
                sb = pool_stem_bodies[idx] if idx < len(pool_stem_bodies) else ""
                doc_idx = self._doc_token_index(tok_cache, idx, nb)
                doc_stems = self._doc_stem_set(stem_cache, idx, sb)
                if any(
                    _term_hits_exact(doc_idx, ct) or bool(sv & doc_stems)
                    for ct, sv in dual_terms
                ):
                    candidate_indices.add(idx)

        if not candidate_indices:
            return []

        def _article_sort_key(number_str: object) -> tuple[int, str]:
            try:
                return (int(str(number_str).strip()), "")
            except (ValueError, TypeError):
                return (10**9, str(number_str))

        norm_terms = [_normalize_bigram_token(t) for t in base_query_terms]
        query_bigrams = [
            f"{norm_terms[i]} {norm_terms[i + 1]}"
            for i in range(len(norm_terms) - 1)
            if norm_terms[i] and norm_terms[i + 1]
        ]
        stem_bg_terms = [light_stem_arabic(t) for t in base_query_terms]
        query_stem_bigrams = [
            f"{stem_bg_terms[i]} {stem_bg_terms[i + 1]}"
            for i in range(len(stem_bg_terms) - 1)
            if stem_bg_terms[i] and stem_bg_terms[i + 1]
        ]
        bigram_cache = self._bigram_cache.setdefault(table_name, {})
        stem_bigram_cache = self._stem_bigram_cache.setdefault(table_name, {})

        term_dfs = [_term_doc_freq(stats, dt) for dt in dual_terms]
        term_idfs = [_smooth_idf(df, stats.total_docs) for df in term_dfs]
        term_rsj_idfs = [_positive_rsj_idf(df, stats.total_docs) for df in term_dfs]
        in_vocab_flags = [df > 0 for df in term_dfs]
        is_non_sub = [_is_non_substantive_query_term(qt) for qt in query_terms]
        # On GlobalFTSIndex (4,000+ articles), an OOV substantive noun is genuine
        # out-of-scope evidence and counts at max IDF in `idf_total`.
        if is_global:
            oov_max_idf = _smooth_idf(0, stats.total_docs)
            idf_total = sum(
                idf if iv else (0.0 if non_sub else oov_max_idf)
                for idf, iv, non_sub in zip(term_idfs, in_vocab_flags, is_non_sub)
            ) or 1.0
        else:
            idf_total = sum(idf for idf, iv in zip(term_idfs, in_vocab_flags) if iv) or 1.0

        n_terms = len(query_terms)
        n_sub_terms = sum(1 for non_sub in is_non_sub if not non_sub)
        n_in_vocab_sub = sum(
            1 for non_sub, iv in zip(is_non_sub, in_vocab_flags) if not non_sub and iv
        )
        in_vocab_frac = (n_in_vocab_sub / n_sub_terms) if n_sub_terms else 1.0

        # (total, idf_cov, art_sort_key, article, bm25_mag, raw_cov, sub_hits, base_score, sid, bigram_hits, direct_idf_cov)
        scored: list[tuple[float, float, tuple[int, str], dict, float, float, int, int, str, int, float]] = []
        for idx in candidate_indices:
            article = pool_rows[idx]
            number = str(article.get("article", "")).strip()
            norm_body = pool_norm_bodies[idx]
            stem_body = pool_stem_bodies[idx] if idx < len(pool_stem_bodies) else ""
            doc_idx = self._doc_token_index(tok_cache, idx, norm_body)
            doc_stems = self._doc_stem_set(stem_cache, idx, stem_body)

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
                    and _count_compiled_hits(doc_idx, area_guard_ambiguous_compiled) > 0
                    and _has_unsupported_collocation_in_body(norm_body, area_guard_collocations)
                ):
                    guard_hit = True
                if not guard_hit:
                    continue

            base_score = 0
            substantive_hits = 0
            idf_matched = 0.0
            direct_idf_matched = 0.0
            matched_indices: list[int] = []
            for ti, ((ct, sv), idf, non_sub) in enumerate(zip(dual_terms, term_idfs, is_non_sub)):
                hit_tier = _term_hit_tier(doc_idx, ct)
                hit_exact = hit_tier > 0
                hit_stem = bool(sv & doc_stems) if not hit_exact else False
                if hit_exact or hit_stem:
                    base_score += 1
                    matched_indices.append(ti)
                    if not non_sub:
                        substantive_hits += 1
                    idf_matched += idf if hit_exact else (0.78 * idf)
                    if hit_tier == 2:
                        direct_idf_matched += idf

            idf_coverage = min(1.0, idf_matched / idf_total) if dual_terms else 1.0
            direct_idf_coverage = min(1.0, direct_idf_matched / idf_total) if dual_terms else 1.0
            raw_coverage = (base_score / n_terms) if n_terms else 1.0
            is_hinted = bool(not is_global and number and number in hints)
            is_explicit = bool(not is_global and number and number in explicit)

            # Fast O(1) pure-count/IDF acceptance guards before BM25 and bigrams.
            if n_terms >= 2 and not is_explicit and substantive_hits == 0:
                continue
            if n_sub_terms >= 3 and not is_explicit and substantive_hits < 2:
                continue
            if n_sub_terms < 3 and n_in_vocab_sub >= 2 and not is_explicit and substantive_hits < 2:
                continue
            if n_terms >= 3 and not is_explicit and base_score <= 1:
                continue
            if is_global:
                allow_long_global_pre = (
                    n_sub_terms >= 6
                    and substantive_hits >= 4
                    and (
                        (idf_matched >= 22.0 and idf_coverage >= 0.38)
                        or (
                            n_sub_terms >= 8
                            and in_vocab_frac >= 0.70
                            and idf_matched >= 15.5
                            and idf_coverage >= 0.27
                        )
                    )
                )
                if not allow_long_global_pre and idf_coverage < 0.45:
                    continue
            if is_hinted and base_score <= 0 and not is_explicit:
                continue

            sql_mag = sql_bm25_by_idx.get(idx, 0.0)
            if dual_terms and (base_score > 0 or is_explicit):
                ex_tf, ex_len = self._doc_exact_tf(table_name, idx, norm_body)
                st_tf, st_len = self._doc_stem_tf(table_name, idx, stem_body)
                chap_ex, chap_st = self._doc_chapter_tokens(table_name, idx, article)
                py_mag = _compute_py_okapi_bm25(
                    dual_terms=dual_terms,
                    rsj_idfs=term_rsj_idfs,
                    exact_tf=ex_tf,
                    exact_prefix4=doc_idx[1],
                    stem_tf=st_tf,
                    exact_doc_len=ex_len,
                    stem_doc_len=st_len,
                    avg_exact_len=stats.avg_exact_len,
                    avg_stem_len=stats.avg_stem_len,
                    chapter_exact_tokens=chap_ex,
                    chapter_stem_tokens=chap_st,
                    matched_indices=matched_indices,
                )
                bm25_mag = py_mag if sql_mag <= 1.5 else (0.45 * sql_mag + 0.55 * py_mag)
            else:
                bm25_mag = sql_mag

            doc_bg_set = bigram_cache.get(idx)
            if doc_bg_set is None:
                doc_bg_set = _doc_bigram_set(norm_body)
                bigram_cache[idx] = doc_bg_set
            doc_st_bg_set = stem_bigram_cache.get(idx)
            if doc_st_bg_set is None:
                doc_st_bg_set = _doc_bigram_set(stem_body)
                stem_bigram_cache[idx] = doc_st_bg_set
            exact_bigram_hits = sum(1 for bg in query_bigrams if bg in doc_bg_set)
            bigram_hits = sum(
                1
                for bg, sbg in zip(query_bigrams, query_stem_bigrams)
                if bg in doc_bg_set or sbg in doc_st_bg_set
            )
            if len(query_bigrams) > len(query_stem_bigrams):
                bigram_hits += sum(
                    1 for bg in query_bigrams[len(query_stem_bigrams):] if bg in doc_bg_set
                )

            raw_sub_cov = (substantive_hits / n_sub_terms) if n_sub_terms else 0.0

            # OOV-resilient acceptance gate (strict zero-tolerance OOS closure).
            if n_terms >= 2 and not is_explicit and substantive_hits == 0:
                continue
            if (
                n_sub_terms >= 4
                and not is_explicit
                and substantive_hits <= 2
                and in_vocab_frac < 0.35
                and bigram_hits == 0
            ):
                continue
            if n_sub_terms >= 3 and not is_explicit:
                if substantive_hits < 2:
                    continue
                if raw_sub_cov < 0.30 and bm25_mag < 4.5 and bigram_hits == 0:
                    continue
            elif n_in_vocab_sub >= 2 and not is_explicit and substantive_hits < 2:
                continue
            if n_terms >= 3 and not is_explicit and base_score <= 1:
                continue
            if is_global:
                long_strong = (
                    n_sub_terms >= 6
                    and substantive_hits >= 4
                    and idf_matched >= 24.0
                    and bm25_mag >= 24.0
                    and raw_sub_cov >= 0.38
                    and idf_coverage >= 0.38
                )
                long_phrase_strong = (
                    n_sub_terms >= 8
                    and substantive_hits >= 4
                    and exact_bigram_hits >= 1
                    and in_vocab_frac >= 0.70
                    and raw_sub_cov >= 0.35
                    and idf_matched >= 16.0
                    and idf_coverage >= 0.28
                    and bm25_mag >= 18.0
                )
                if not (long_strong or long_phrase_strong):
                    if n_sub_terms >= 3:
                        if bigram_hits >= 1 and raw_sub_cov < 0.40:
                            continue
                        if bigram_hits == 0:
                            if n_sub_terms >= 4 and (raw_sub_cov < 0.55 or idf_coverage < 0.55):
                                continue
                            if raw_sub_cov < 0.45:
                                continue
                    if idf_coverage < 0.45:
                        continue

            hint_boost = 0.0
            if is_hinted:
                if base_score <= 0:
                    if not is_explicit:
                        continue
                elif substantive_hits >= 1 and base_score >= 2:
                    hint_boost = 1.2

            explicit_boost = 4.0 if is_explicit else 0.0
            phrase_bonus = min(bigram_hits * 0.15, 0.45)
            # IDF-First ranking: normalized IDF coverage + symmetric blended BM25.
            bm25_contrib = min(bm25_mag, 15.0) * 0.35 + max(0.0, bm25_mag - 15.0) * 0.08
            total = (
                (idf_coverage * 6.0)
                + bm25_contrib
                + phrase_bonus
                + hint_boost
                + explicit_boost
            )
            if (
                is_definitions_article(article)
                and not definition_intent
                and total > 0
                and not is_explicit
            ):
                total = max(0.0, total - 2.5)
            if named_law_ids:
                row_law = str((article.get("_corpus") or {}).get("law") or "")
                if row_law in named_law_ids:
                    total += _GLOBAL_NAMED_LAW_BOOST if is_global else _PARENT_LAW_PRIORITY_BOOST
            if total > 0:
                sid = (
                    source_ids_by_idx[idx]
                    if source_ids_by_idx is not None and idx < len(source_ids_by_idx)
                    else ""
                )
                scored.append((
                    total,
                    idf_coverage,
                    _article_sort_key(number),
                    article,
                    bm25_mag,
                    raw_coverage,
                    substantive_hits,
                    base_score,
                    sid,
                    bigram_hits,
                    direct_idf_coverage,
                ))

        scored.sort(
            key=lambda item: (-item[0], item[2], str(item[3].get("id") or ""))
        )
        if explicit and not is_global:
            explicit_items = [
                item for item in scored
                if str(item[3].get("article", "")).strip() in explicit
            ]
            non_explicit_items = [
                item for item in scored
                if str(item[3].get("article", "")).strip() not in explicit
            ]
            scored = explicit_items + non_explicit_items

        if scored and not explicit:
            top_total = scored[0][0]
            protected_ids: set[str] = set()
            seen_stems: set[str] = set()
            for item in scored:
                aid = str(item[3].get("id") or "")
                stem = aid.split("/", 1)[0] if "/" in aid else aid
                if stem and stem not in seen_stems:
                    seen_stems.add(stem)
                    if not protected_ids or item[0] >= top_total * SECONDARY_STEM_PROTECT_RATIO:
                        protected_ids.add(aid)

            top_raw_cov = float(scored[0][5])
            top_idf_cov = float(scored[0][1])
            top_bm25 = float(scored[0][4])
            top_bigrams = int(scored[0][9])
            top_direct_idf = float(scored[0][10])
            top_is_def = is_definitions_article(scored[0][3]) and not definition_intent
            if (
                not is_global
                and not top_is_def
                and len(scored) > 1
                and (
                    (top_raw_cov >= DOMINANCE_MIN_TOP_COVERAGE - 1e-9 and top_bm25 >= DOMINANCE_MIN_TOP_BM25)
                    or (top_idf_cov >= 0.60 - 1e-9 and top_bm25 >= 15.0)
                )
            ):
                dom_cutoff = top_bm25 * DOMINANCE_PRUNE_RATIO
                short_complete = (
                    2 <= n_terms <= 3
                    and top_raw_cov >= 1.0 - 1e-9
                    and top_bm25 >= DOMINANCE_MIN_TOP_BM25
                )
                phrase_dominant = (
                    top_direct_idf >= 0.75 - 1e-9
                    and top_bm25 >= 6.0
                    and top_bigrams >= 1
                )
                kept_scored = []
                for rank_i, item in enumerate(scored):
                    aid = str(item[3].get("id") or "")
                    if aid in protected_ids:
                        kept_scored.append(item)
                        continue
                    item_total = float(item[0])
                    item_bm25 = float(item[4])
                    item_raw = float(item[5])
                    item_bg = int(item[9])
                    item_direct_idf = float(item[10])
                    drop = (
                        (item_raw < top_raw_cov - 1e-9 and item_bm25 < dom_cutoff)
                        or (
                            short_complete
                            and item_raw <= 0.50 + 1e-9
                            and item_total < top_total * 0.75
                        )
                        or (
                            phrase_dominant
                            and item_bg == 0
                            and item_direct_idf < top_direct_idf - 0.10
                            and item_bm25 < top_bm25 * 0.92
                            and item_total < top_total * 0.92
                        )
                    )
                    if drop:
                        if pruned_out is not None and rank_i < 10:
                            num = str(item[3].get("article", "")).strip()
                            if num and num not in pruned_out:
                                pruned_out.append(num)
                        continue
                    kept_scored.append(item)
                scored = kept_scored

            cutoff_total = top_total * TAIL_PRUNE_RATIO
            if is_global:
                scored = [item for item in scored if item[0] >= cutoff_total]
            else:
                scored = [
                    item for item in scored
                    if item[0] >= cutoff_total or str(item[3].get("id") or "") in protected_ids
                ]

        fused_scores_by_pos: Optional[list[float]] = None
        reranker_name: Optional[str] = None
        max_lex_score = scored[0][0] if scored else 1.0
        active_rr = reranker if reranker is not None else get_active_reranker()
        if (
            allow_rerank
            and not explicit
            and len(scored) > 1
            and not isinstance(active_rr, NoOpReranker)
        ):
            pool_n = min(RERANK_TOP_K, len(scored))
            pool_items = scored[:pool_n]
            cand_dicts = [
                {
                    "id": str(item[3].get("id") or ""),
                    "article": str(item[3].get("article") or ""),
                    "article_label": str(item[3].get("article_label") or ""),
                    "chapter": str(item[3].get("chapter") or ""),
                    "text": str(item[3].get("text") or ""),
                    "source_id": item[8] or str((item[3].get("_corpus") or {}).get("law") or ""),
                    "_lexical_rank": pos + 1,
                    "_lexical_score": round(item[0] / max_lex_score, 4) if max_lex_score else 0.0,
                }
                for pos, item in enumerate(pool_items)
            ]
            try:
                rr_out = active_rr.rerank(query, cand_dicts, top_k=pool_n)
                if not getattr(active_rr, "load_error", None):
                    def_k, def_lw, def_sw = get_rrf_config()
                    fused = rrf_fuse_ranks(
                        pool_n,
                        rr_out,
                        k=def_k if rrf_k is None else rrf_k,
                        lexical_weight=def_lw if lexical_weight is None else lexical_weight,
                        semantic_weight=def_sw if semantic_weight is None else semantic_weight,
                    )
                    scored = [pool_items[idx] for idx, _ in fused] + scored[pool_n:]
                    fused_scores_by_pos = [score for _, score in fused]
                    reranker_name = str(getattr(active_rr, "name", "custom"))
            except Exception as exc:  # pragma: no cover - defensive fallback
                warnings.warn(
                    f"Reranker '{getattr(active_rr, 'name', 'unknown')}' failed ({exc}); "
                    "falling back to lexical order.",
                    RuntimeWarning,
                    stacklevel=2,
                )

        max_score = scored[0][0] if scored else 1.0
        max_fused = fused_scores_by_pos[0] if fused_scores_by_pos else 1.0
        results: list[dict] = []
        for pos, (total, idf_cov, _, article, bm25_mag, raw_cov, substantive_hits, base_score, sid, _bg, _didf) in enumerate(scored[:limit]):
            enriched = dict(article)
            if fused_scores_by_pos is not None:
                if pos < len(fused_scores_by_pos):
                    enriched["relevance_score"] = min(1.0, round(fused_scores_by_pos[pos] / max_fused, 2))
                    enriched["_rrf_score"] = round(fused_scores_by_pos[pos], 6)
                else:
                    enriched["relevance_score"] = min(1.0, round(total / max_lex_score, 2))
                enriched["_lexical_score"] = round(total / max_lex_score, 2)
                enriched["_reranker"] = reranker_name
            else:
                enriched["relevance_score"] = round(total / max_score, 2)
            enriched["_bm25_score"] = round(bm25_mag, 3)
            enriched["_term_coverage"] = round(raw_cov, 3)
            enriched["_idf_coverage"] = round(idf_cov, 3)
            enriched["_raw_coverage"] = round(raw_cov, 3)
            enriched["_substantive_hits"] = int(substantive_hits)
            enriched["_base_score"] = int(base_score)
            enriched["_in_vocab_frac"] = round(in_vocab_frac, 3)
            if sid:
                enriched["_source_id"] = sid
            results.append(enriched)
        return results


class CorpusFTSIndex(_BaseFTSIndex):
    """Dual-channel SQLite FTS5 index for one runtime `source_id`."""

    def __init__(
        self,
        articles: list[dict],
        is_operative_fn: Callable[[dict], bool],
        is_upcoming_fn: Optional[Callable[[dict], bool]] = None,
        *,
        cache_key: Optional[str] = None,
        cache_dir: Optional[Path] = None,
    ) -> None:
        super().__init__()
        self.operative_rows: list[dict] = []
        self.operative_haystacks: list[str] = []
        self.operative_norm_bodies: list[str] = []
        self.operative_stem_bodies: list[str] = []
        self.operative_by_number: dict[str, list[int]] = {}
        self.upcoming_rows: list[dict] = []
        self.upcoming_haystacks: list[str] = []
        self.upcoming_norm_bodies: list[str] = []
        self.upcoming_stem_bodies: list[str] = []
        self.upcoming_by_number: dict[str, list[int]] = {}
        self.stale_rows: list[dict] = []
        self.stale_haystacks: list[str] = []
        self.stale_norm_bodies: list[str] = []
        self.stale_stem_bodies: list[str] = []
        self._op_tok_cache: dict[int, _DocTokenIndex] = {}
        self._up_tok_cache: dict[int, _DocTokenIndex] = {}
        self._st_tok_cache: dict[int, _DocTokenIndex] = {}
        self._op_stem_cache: dict[int, frozenset[str]] = {}
        self._up_stem_cache: dict[int, frozenset[str]] = {}
        self._st_stem_cache: dict[int, frozenset[str]] = {}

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
                "SELECT pool, row_idx, article_pos, article_num, haystack, norm_body, stem_body "
                "FROM pool_rows ORDER BY pool, row_idx"
            ).fetchall()

            op_rows: list[dict] = []
            op_hay: list[str] = []
            op_norm: list[str] = []
            op_stem: list[str] = []
            op_by_num: dict[str, list[int]] = {}
            up_rows: list[dict] = []
            up_hay: list[str] = []
            up_norm: list[str] = []
            up_stem: list[str] = []
            up_by_num: dict[str, list[int]] = {}
            st_rows: list[dict] = []
            st_hay: list[str] = []
            st_norm: list[str] = []
            st_stem: list[str] = []

            n_articles = len(articles)
            for pool, _row_idx, article_pos, article_num, haystack, norm_body, stem_body in rows:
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
                    op_stem.append(stem_body)
                    if article_num:
                        op_by_num.setdefault(article_num, []).append(idx)
                elif pool == "upcoming":
                    idx = len(up_rows)
                    up_rows.append(article)
                    up_hay.append(haystack)
                    up_norm.append(norm_body)
                    up_stem.append(stem_body)
                    if article_num:
                        up_by_num.setdefault(article_num, []).append(idx)
                elif pool == "stale":
                    st_rows.append(article)
                    st_hay.append(haystack)
                    st_norm.append(norm_body)
                    st_stem.append(stem_body)

            self.conn = mem_conn
            self.operative_rows = op_rows
            self.operative_haystacks = op_hay
            self.operative_norm_bodies = op_norm
            self.operative_stem_bodies = op_stem
            self.operative_by_number = op_by_num
            self.upcoming_rows = up_rows
            self.upcoming_haystacks = up_hay
            self.upcoming_norm_bodies = up_norm
            self.upcoming_stem_bodies = up_stem
            self.upcoming_by_number = up_by_num
            self.stale_rows = st_rows
            self.stale_haystacks = st_hay
            self.stale_norm_bodies = st_norm
            self.stale_stem_bodies = st_stem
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

    def _build_in_memory(
        self,
        articles: list[dict],
        is_operative_fn: Callable[[dict], bool],
        is_upcoming_fn: Optional[Callable[[dict], bool]],
        *,
        cache_key: Optional[str] = None,
    ) -> None:
        self._create_meta_and_pool_tables()
        for table in ("operative_fts", "upcoming_fts", "stale_fts"):
            self._create_fts_table(table)

        op_inserts: list[tuple[int, str, str, str, str, str, str, str]] = []
        upcoming_inserts: list[tuple[int, str, str, str, str, str, str, str]] = []
        stale_inserts: list[tuple[int, str, str, str, str, str, str, str]] = []
        pool_row_inserts: list[tuple[str, int, int, str, str, str, str]] = []

        for article_pos, article in enumerate(articles):
            if article.get("status") == "canceled":
                continue
            text = article.get("text") or ""
            if not text.strip():
                continue

            raw_label = str(article.get("article_label") or "")
            raw_chap = str(article.get("chapter") or "")
            raw_amend = str(article.get("amendment_history") or "")

            label_norm = normalize_for_fts(raw_label)
            chap_norm = normalize_for_fts(raw_chap)
            body_norm = normalize_for_fts(text)
            amend_norm = normalize_for_fts(raw_amend)

            label_stem_c, label_stem_f = _build_fts_stem_column(raw_label)
            chap_stem_c, chap_stem_f = _build_fts_stem_column(raw_chap)
            body_stem_c, body_stem_f = _build_fts_stem_column(text)
            amend_stem_c = normalize_for_fts_stem(raw_amend)

            raw_haystack = normalize_arabic(
                " ".join(
                    str(article.get(key, ""))
                    for key in ("article_label", "text", "chapter", "instrument")
                ).lower()
                + " "
                + raw_amend.lower()
            )
            num = str(article.get("article", "")).strip()

            if is_operative_fn(article):
                idx = len(self.operative_rows)
                norm_body = f"{label_norm} {chap_norm} {body_norm}"
                stem_body = f"{label_stem_c} {chap_stem_c} {body_stem_c}".strip()
                self.operative_rows.append(article)
                self.operative_haystacks.append(raw_haystack)
                self.operative_norm_bodies.append(norm_body)
                self.operative_stem_bodies.append(stem_body)
                if num:
                    self.operative_by_number.setdefault(num, []).append(idx)
                op_inserts.append((idx, label_norm, chap_norm, body_norm, label_stem_f, chap_stem_f, body_stem_f, amend_norm))
                pool_row_inserts.append(("operative", idx, article_pos, num, raw_haystack, norm_body, stem_body))
            elif is_upcoming_fn is not None and is_upcoming_fn(article):
                idx = len(self.upcoming_rows)
                norm_body = f"{label_norm} {chap_norm} {body_norm}"
                stem_body = f"{label_stem_c} {chap_stem_c} {body_stem_c}".strip()
                self.upcoming_rows.append(article)
                self.upcoming_haystacks.append(raw_haystack)
                self.upcoming_norm_bodies.append(norm_body)
                self.upcoming_stem_bodies.append(stem_body)
                if num:
                    self.upcoming_by_number.setdefault(num, []).append(idx)
                upcoming_inserts.append((idx, label_norm, chap_norm, body_norm, label_stem_f, chap_stem_f, body_stem_f, amend_norm))
                pool_row_inserts.append(("upcoming", idx, article_pos, num, raw_haystack, norm_body, stem_body))
            elif article.get("text_status") == "base_not_operative":
                idx = len(self.stale_rows)
                stale_norm = f"{label_norm} {chap_norm} {body_norm} {amend_norm}"
                stale_stem = f"{label_stem_c} {chap_stem_c} {body_stem_c} {amend_stem_c}".strip()
                self.stale_rows.append(article)
                self.stale_haystacks.append(raw_haystack)
                self.stale_norm_bodies.append(stale_norm)
                self.stale_stem_bodies.append(stale_stem)
                stale_inserts.append((idx, label_norm, chap_norm, body_norm, label_stem_f, chap_stem_f, body_stem_f, amend_norm))
                pool_row_inserts.append(("stale", idx, article_pos, num, raw_haystack, stale_norm, stale_stem))

        ins_sql = (
            "INSERT INTO {table}(row_idx, article_label, chapter, body, "
            "label_stem, chapter_stem, body_stem, amendment_history) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        )
        if op_inserts:
            self.conn.executemany(ins_sql.format(table="operative_fts"), op_inserts)
        if upcoming_inserts:
            self.conn.executemany(ins_sql.format(table="upcoming_fts"), upcoming_inserts)
        if stale_inserts:
            self.conn.executemany(ins_sql.format(table="stale_fts"), stale_inserts)
        if pool_row_inserts:
            self.conn.executemany(
                "INSERT INTO pool_rows(pool, row_idx, article_pos, article_num, haystack, norm_body, stem_body) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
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

    def query_operative(
        self,
        query: str,
        *,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
        pruned_out: Optional[list[str]] = None,
        reranker: Optional[RerankerProtocol] = None,
        rrf_k: Optional[int] = None,
        lexical_weight: Optional[float] = None,
        semantic_weight: Optional[float] = None,
    ) -> list[dict]:
        return self._query_pool(
            table_name="operative_fts",
            pool_rows=self.operative_rows,
            pool_norm_bodies=self.operative_norm_bodies,
            pool_stem_bodies=self.operative_stem_bodies,
            pool_by_number=self.operative_by_number,
            tok_cache=self._op_tok_cache,
            stem_cache=self._op_stem_cache,
            query=query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
            pruned_out=pruned_out,
            allow_rerank=True,
            reranker=reranker,
            rrf_k=rrf_k,
            lexical_weight=lexical_weight,
            semantic_weight=semantic_weight,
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
        return self._query_pool(
            table_name="upcoming_fts",
            pool_rows=self.upcoming_rows,
            pool_norm_bodies=self.upcoming_norm_bodies,
            pool_stem_bodies=self.upcoming_stem_bodies,
            pool_by_number=self.upcoming_by_number,
            tok_cache=self._up_tok_cache,
            stem_cache=self._up_stem_cache,
            query=query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
            allow_rerank=False,
        )

    def query_stale(
        self,
        query: str,
        *,
        limit: int = 2,
        definition_intent: bool = False,
    ) -> list[dict]:
        """Fast FTS5 candidate selection for Phase A stale-wins detection."""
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
        match_expr = build_dual_fts_match_query(terms)
        bm25_by_idx: dict[int, float] = {}
        if match_expr:
            try:
                rows = self.conn.execute(
                    f"SELECT row_idx, bm25(stale_fts, {_BM25_WEIGHTS_SQL}) AS rank "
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
        """Unified-corpus IDF tie-breaker when stale_best == operative_best."""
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
            term_idfs.append(_smooth_idf(df, total_docs))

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


class GlobalFTSIndex(_BaseFTSIndex):
    """Unified cross-law dual-channel FTS5 index across deduplicated operative stems."""

    def __init__(
        self,
        entries: list[tuple[str, dict]],
        *,
        cache_key: Optional[str] = None,
        cache_dir: Optional[Path] = None,
    ) -> None:
        """`entries` is a deterministic list of `(canonical_source_id, operative_article)`."""
        super().__init__()
        self.rows: list[dict] = []
        self.source_ids: list[str] = []
        self.law_ids: list[str] = []
        self.norm_bodies: list[str] = []
        self.stem_bodies: list[str] = []
        self._idx_by_source: dict[str, list[int]] = {}
        self._idx_by_law: dict[str, list[int]] = {}
        self._tok_cache: dict[int, _DocTokenIndex] = {}
        self._stem_cache: dict[int, frozenset[str]] = {}

        db_path: Optional[Path] = None
        if cache_key and cache_dir is not None:
            db_path = _cache_file_for_key(cache_dir, cache_key)
            if self._try_load_from_disk(db_path, cache_key, entries):
                self.cache_hit = True
                self.cache_path = db_path
                return

        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._build_in_memory(entries, cache_key=cache_key)
        if db_path is not None and cache_key and cache_dir is not None:
            if self._try_save_to_disk(cache_dir, db_path):
                self.cache_path = db_path

    def _index_row_meta(self, idx: int, sid: str, law_id: str) -> None:
        self.source_ids.append(sid)
        self.law_ids.append(law_id)
        if sid:
            self._idx_by_source.setdefault(sid, []).append(idx)
        if law_id:
            self._idx_by_law.setdefault(law_id, []).append(idx)

    def _try_load_from_disk(
        self,
        db_path: Path,
        cache_key: str,
        entries: list[tuple[str, dict]],
    ) -> bool:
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
                or meta.get("total_articles") != str(len(entries))
            ):
                return False
            mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
            src_conn.backup(mem_conn)
            rows = mem_conn.execute(
                "SELECT row_idx, article_pos, norm_body, stem_body "
                "FROM pool_rows WHERE pool='global_operative' ORDER BY row_idx"
            ).fetchall()

            n_entries = len(entries)
            g_rows: list[dict] = []
            g_norm: list[str] = []
            g_stem: list[str] = []
            self.source_ids = []
            self.law_ids = []
            self._idx_by_source = {}
            self._idx_by_law = {}
            for _row_idx, article_pos, norm_body, stem_body in rows:
                pos = int(article_pos)
                if pos < 0 or pos >= n_entries:
                    mem_conn.close()
                    return False
                sid, article = entries[pos]
                idx = len(g_rows)
                g_rows.append(article)
                g_norm.append(norm_body)
                g_stem.append(stem_body)
                law_id = str((article.get("_corpus") or {}).get("law") or "")
                self._index_row_meta(idx, sid, law_id)

            self.conn = mem_conn
            self.rows = g_rows
            self.norm_bodies = g_norm
            self.stem_bodies = g_stem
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

    def _build_in_memory(
        self,
        entries: list[tuple[str, dict]],
        *,
        cache_key: Optional[str] = None,
    ) -> None:
        self._create_meta_and_pool_tables()
        self._create_fts_table("global_operative_fts")

        fts_inserts: list[tuple[int, str, str, str, str, str, str, str]] = []
        pool_inserts: list[tuple[str, int, int, str, str, str, str]] = []
        for pos, (sid, article) in enumerate(entries):
            if article.get("status") == "canceled":
                continue
            text = article.get("text") or ""
            if not text.strip():
                continue
            raw_label = str(article.get("article_label") or "")
            raw_chap = str(article.get("chapter") or "")
            raw_amend = str(article.get("amendment_history") or "")
            label_norm = normalize_for_fts(raw_label)
            chap_norm = normalize_for_fts(raw_chap)
            body_norm = normalize_for_fts(text)
            amend_norm = normalize_for_fts(raw_amend)
            label_stem_c, label_stem_f = _build_fts_stem_column(raw_label)
            chap_stem_c, chap_stem_f = _build_fts_stem_column(raw_chap)
            body_stem_c, body_stem_f = _build_fts_stem_column(text)

            idx = len(self.rows)
            norm_body = f"{label_norm} {chap_norm} {body_norm}"
            stem_body = f"{label_stem_c} {chap_stem_c} {body_stem_c}".strip()
            law_id = str((article.get("_corpus") or {}).get("law") or "")
            self.rows.append(article)
            self.norm_bodies.append(norm_body)
            self.stem_bodies.append(stem_body)
            self._index_row_meta(idx, sid, law_id)
            fts_inserts.append((idx, label_norm, chap_norm, body_norm, label_stem_f, chap_stem_f, body_stem_f, amend_norm))
            pool_inserts.append(("global_operative", idx, pos, str(article.get("article", "")).strip(), "", norm_body, stem_body))

        if fts_inserts:
            self.conn.executemany(
                "INSERT INTO global_operative_fts(row_idx, article_label, chapter, body, "
                "label_stem, chapter_stem, body_stem, amendment_history) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                fts_inserts,
            )
        if pool_inserts:
            self.conn.executemany(
                "INSERT INTO pool_rows(pool, row_idx, article_pos, article_num, haystack, norm_body, stem_body) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                pool_inserts,
            )
        self.conn.executemany(
            "INSERT INTO cache_meta(key, value) VALUES (?, ?)",
            [
                ("schema_version", FTS_CACHE_SCHEMA_VERSION),
                ("cache_key", cache_key or ""),
                ("total_articles", str(len(entries))),
            ],
        )
        self.conn.commit()

    def query(
        self,
        query: str,
        *,
        limit: int = 3,
        allowed_sources: Optional[frozenset[str]] = None,
        definition_intent: bool = False,
        reranker: Optional[RerankerProtocol] = None,
        rrf_k: Optional[int] = None,
        lexical_weight: Optional[float] = None,
        semantic_weight: Optional[float] = None,
    ) -> list[dict]:
        allowed_idx_set: Optional[frozenset[int]] = None
        if allowed_sources is not None:
            idxs: set[int] = set()
            for key in allowed_sources:
                idxs.update(self._idx_by_source.get(key, ()))
                idxs.update(self._idx_by_law.get(key, ()))
            if not idxs:
                return []
            allowed_idx_set = frozenset(idxs)
        return self._query_pool(
            table_name="global_operative_fts",
            pool_rows=self.rows,
            pool_norm_bodies=self.norm_bodies,
            pool_stem_bodies=self.stem_bodies,
            pool_by_number={},
            tok_cache=self._tok_cache,
            stem_cache=self._stem_cache,
            query=query,
            limit=limit,
            definition_intent=definition_intent,
            is_global=True,
            allowed_idx_set=allowed_idx_set,
            source_ids_by_idx=self.source_ids,
            allow_rerank=True,
            reranker=reranker,
            rrf_k=rrf_k,
            lexical_weight=lexical_weight,
            semantic_weight=semantic_weight,
        )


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


@lru_cache(maxsize=8)
def _cached_global_index(
    corpus_dir_str: str,
    stems: tuple[str, ...],
    content_hashes: tuple[str, ...],
    effective_states: tuple[str, ...],
    as_of_key: str,
    cache_dir_str: str,
    entries_loader: Callable[[str], list[tuple[str, dict]]],
) -> GlobalFTSIndex:
    _ = corpus_dir_str
    cache_dir = Path(cache_dir_str) if cache_dir_str else None
    cache_key = (
        compute_fts_cache_key(
            source_id="__global__",
            stems=stems,
            content_hashes=content_hashes,
            effective_states=effective_states,
            as_of_key=as_of_key,
        )
        if cache_dir is not None
        else None
    )
    return GlobalFTSIndex(
        entries_loader(as_of_key),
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


def get_global_fts_index(
    corpus_dir_str: str,
    stems: tuple[str, ...],
    content_hashes: tuple[str, ...],
    effective_states: tuple[str, ...],
    as_of_key: str,
    entries_loader: Callable[[str], list[tuple[str, dict]]],
) -> GlobalFTSIndex:
    cache_dir = resolve_fts_cache_dir()
    cache_dir_str = str(cache_dir) if cache_dir is not None else ""
    return _cached_global_index(
        corpus_dir_str,
        stems,
        content_hashes,
        effective_states,
        as_of_key,
        cache_dir_str,
        entries_loader,
    )


def clear_fts_cache() -> None:
    _cached_index.cache_clear()
    _cached_global_index.cache_clear()
