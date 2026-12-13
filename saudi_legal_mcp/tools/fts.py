"""
fts.py — Zero-dependency local SQLite FTS5 / BM25 search engine for Saudi legal corpora.

Uses Python's built-in `sqlite3` with FTS5 (`:memory:` per corpus directory +
source_id) — zero external dependencies, 100% offline, works identically for
agents with or without browser access.

Design invariants:
  - Operative index (`operative_fts`) holds ONLY non-canceled, operative rows
    (checked via `_is_operative`). Canceled and stale amended texts NEVER enter
    the operative index.
  - Stale index (`stale_fts`) holds ONLY non-canceled `base_not_operative` rows
    so Phase A stale-wins detection stays fast and exact.
  - Arabic normalization mirrors `arabic.py` (`normalize_arabic` + safe
    definite-article prefix stripping `لل/وال/بال/كال/فال/ال` + documented
    `SYNONYM_GROUPS` + conservative attached-pronoun fallback strictly against
    `SYNONYM_GROUPS` so colloquial forms like "أفصله" map to {"افصل","فصل","انهاء"}).
  - Every FTS5 query token is safely quoted so arbitrary Arabic/English user
    punctuation can never raise an `OperationalError`.
"""
from __future__ import annotations

import re
import sqlite3
from functools import lru_cache
from typing import Callable, Iterable, Optional

from saudi_legal_mcp.tools.arabic import (
    SYNONYM_GROUPS,
    normalize_arabic,
    synonym_variants,
    tokenize_query,
)

_SAFE_PREFIXES = ("لل", "وال", "بال", "كال", "فال", "ال")
_WORD_RE = re.compile(r"[\u0621-\u064A]{2,}|[a-zA-Z0-9]{2,}")
_SYNONYM_KEYS: frozenset[str] = frozenset(w for g in SYNONYM_GROUPS for w in g)
_PRONOUN_SUFFIXES = ("ها", "هم", "هن", "كم", "نا", "ه", "ك")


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


def expand_query_term(term: str) -> list[str]:
    """Expand one query term into normalized FTS5 lookup variants.

    Includes:
      - normalized form + safe prefix-stripped form
      - documented `SYNONYM_GROUPS` variants
      - conservative attached-pronoun strip ONLY when the stem matches an
        explicit `SYNONYM_GROUPS` member (e.g. "أفصله" -> "افصل" -> "انهاء")
    """
    norm = normalize_arabic((term or "").lower())
    if not norm:
        return []
    bases = {norm, _strip_safe_prefix(norm)}

    # Conservative suffix check strictly against documented synonym keys.
    for base in list(bases):
        for suf in _PRONOUN_SUFFIXES:
            if base.endswith(suf) and len(base) - len(suf) >= 3:
                stem = base[: -len(suf)]
                if stem in _SYNONYM_KEYS:
                    bases.add(stem)

    variants: set[str] = set()
    for base in bases:
        variants.add(base)
        for syn in synonym_variants(base):
            variants.add(syn)
            stripped = _strip_safe_prefix(syn)
            if stripped:
                variants.add(stripped)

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


def build_fts_match_query(terms: Iterable[str]) -> str:
    """Build a safe FTS5 MATCH expression (OR across expanded term variants)."""
    clauses: list[str] = []
    seen: set[str] = set()
    for term in terms:
        for variant in expand_query_term(term):
            q = _fts_quote(variant)
            if q and q not in seen:
                seen.add(q)
                clauses.append(q)
    return " OR ".join(clauses)


class CorpusFTSIndex:
    """In-memory SQLite FTS5 index for one source_id's corpus files."""

    def __init__(
        self,
        articles: list[dict],
        is_operative_fn: Callable[[dict], bool],
    ) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute(
            "CREATE VIRTUAL TABLE operative_fts USING fts5("
            "  row_idx UNINDEXED,"
            "  article_label,"
            "  chapter,"
            "  body,"
            "  amendment_history,"
            "  tokenize='unicode61'"
            ")"
        )
        self.conn.execute(
            "CREATE VIRTUAL TABLE stale_fts USING fts5("
            "  row_idx UNINDEXED,"
            "  article_label,"
            "  chapter,"
            "  body,"
            "  amendment_history,"
            "  tokenize='unicode61'"
            ")"
        )

        self.operative_rows: list[dict] = []
        self.operative_haystacks: list[str] = []
        self.operative_norm_bodies: list[str] = []
        self.operative_by_number: dict[str, list[int]] = {}
        self.stale_rows: list[dict] = []
        self.stale_haystacks: list[str] = []

        op_inserts: list[tuple[int, str, str, str, str]] = []
        stale_inserts: list[tuple[int, str, str, str, str]] = []

        for article in articles:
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

            if is_operative_fn(article):
                idx = len(self.operative_rows)
                self.operative_rows.append(article)
                self.operative_haystacks.append(raw_haystack)
                self.operative_norm_bodies.append(f"{label_norm} {chap_norm} {body_norm}")
                num = str(article.get("article", "")).strip()
                if num:
                    self.operative_by_number.setdefault(num, []).append(idx)
                op_inserts.append((idx, label_norm, chap_norm, body_norm, amend_norm))
            elif article.get("text_status") == "base_not_operative":
                idx = len(self.stale_rows)
                self.stale_rows.append(article)
                self.stale_haystacks.append(raw_haystack)
                stale_inserts.append((idx, label_norm, chap_norm, body_norm, amend_norm))

        if op_inserts:
            self.conn.executemany(
                "INSERT INTO operative_fts(row_idx, article_label, chapter, body, amendment_history) "
                "VALUES (?, ?, ?, ?, ?)",
                op_inserts,
            )
        if stale_inserts:
            self.conn.executemany(
                "INSERT INTO stale_fts(row_idx, article_label, chapter, body, amendment_history) "
                "VALUES (?, ?, ?, ?, ?)",
                stale_inserts,
            )

    def _term_hits(self, haystack: str, query_terms: list[str]) -> int:
        score = 0
        for term in query_terms:
            variants = expand_query_term(term)
            matched = False
            for variant in variants:
                if variant in haystack:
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

    def query_operative(
        self,
        query: str,
        *,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
    ) -> list[dict]:
        """Rank operative articles using FTS5 BM25 + term hits + grounded hints."""
        query_terms = tokenize_query(query)
        hints = hint_numbers or set()
        explicit = explicit_numbers or set()

        bm25_by_idx: dict[int, float] = {}
        match_expr = build_fts_match_query(query_terms) if query_terms else ""
        if match_expr:
            try:
                rows = self.conn.execute(
                    "SELECT row_idx, bm25(operative_fts, 3.0, 2.0, 1.0, 0.5) AS rank "
                    "FROM operative_fts WHERE operative_fts MATCH ? "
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
            for idx in self.operative_by_number.get(num, ()):
                candidate_indices.add(idx)

        # Fallback scan ONLY if FTS5 yielded 0 hits on a non-empty query
        # (protects rare Arabic substring compounds not split at token boundary).
        if query_terms and not candidate_indices:
            for idx, hay in enumerate(self.operative_haystacks):
                if self._term_hits(hay, query_terms) > 0:
                    candidate_indices.add(idx)

        def _article_sort_key(number_str: object) -> tuple[int, str]:
            try:
                return (int(str(number_str).strip()), "")
            except (ValueError, TypeError):
                return (10**9, str(number_str))

        # Build normalized adjacent query bigrams for phrase-proximity scoring
        # (e.g. "مدة حماية", "حماية شهادة", "عدم سماع").
        norm_terms = [_strip_safe_prefix(normalize_arabic(t.lower())) for t in query_terms]
        query_bigrams = [
            f"{norm_terms[i]} {norm_terms[i + 1]}"
            for i in range(len(norm_terms) - 1)
            if norm_terms[i] and norm_terms[i + 1]
        ]

        scored: list[tuple[float, tuple[int, str], dict]] = []
        for idx in candidate_indices:
            article = self.operative_rows[idx]
            number = str(article.get("article", "")).strip()
            hay = self.operative_haystacks[idx]
            norm_body = self.operative_norm_bodies[idx]
            base_score = self._term_hits(hay, query_terms) if query_terms else 0
            bm25_mag = bm25_by_idx.get(idx, 0.0)

            hint_boost = 0.0
            if number and number in hints:
                if base_score > 0:
                    hint_boost = 3.0
                elif number not in explicit:
                    continue

            explicit_boost = 4.0 if (number and number in explicit) else 0.0
            bigram_hits = sum(1 for bg in query_bigrams if bg in norm_body)
            phrase_bonus = min(bigram_hits * 0.35, 1.05)
            # Bounded BM25 IDF tie-breaker: favors denser, rarer legal matches
            # without overriding multi-term overlap, bigrams, or grounded hints.
            bm25_bonus = (
                min(bm25_mag * 0.08, 0.45)
                if (base_score > 0 or explicit_boost > 0)
                else 0.0
            )

            total = float(base_score) + hint_boost + explicit_boost + phrase_bonus + bm25_bonus
            if number in ("1", "2") and not definition_intent and total > 0 and number not in explicit:
                total = max(0.0, total - 2.0)
            if total > 0:
                scored.append((total, _article_sort_key(number), article))

        scored.sort(
            key=lambda item: (-item[0], item[1], str(item[2].get("id") or ""))
        )
        max_score = scored[0][0] if scored else 1.0
        results: list[dict] = []
        for total, _, article in scored[:limit]:
            enriched = dict(article)
            enriched["relevance_score"] = round(total / max_score, 2)
            results.append(enriched)
        return results

    def query_stale(self, query: str, *, limit: int = 2) -> list[dict]:
        """Fast FTS5 candidate selection for Phase A stale-wins detection.

        Returns raw integer term-hit `relevance_score` so comparisons against
        `_score_article()` remain strictly apples-to-apples.
        """
        terms = tokenize_query(query)
        if not terms or not self.stale_rows:
            return []

        match_expr = build_fts_match_query(terms)
        candidate_indices: set[int] = set()
        if match_expr:
            try:
                rows = self.conn.execute(
                    "SELECT row_idx FROM stale_fts WHERE stale_fts MATCH ? LIMIT 40",
                    (match_expr,),
                ).fetchall()
                candidate_indices = {int(r[0]) for r in rows}
            except sqlite3.OperationalError:
                candidate_indices = set()

        if not candidate_indices:
            candidate_indices = set(range(len(self.stale_rows)))

        scored: list[tuple[int, tuple[int, str], dict]] = []
        for idx in candidate_indices:
            article = self.stale_rows[idx]
            score = self._term_hits(self.stale_haystacks[idx], terms)
            if score <= 0:
                continue
            number = str(article.get("article", "")).strip()
            try:
                key = (int(number), "")
            except (ValueError, TypeError):
                key = (10**9, number)
            scored.append((score, key, article))

        scored.sort(key=lambda item: (-item[0], item[1], str(item[2].get("id") or "")))
        out: list[dict] = []
        for score, _, article in scored[:limit]:
            row = dict(article)
            row["relevance_score"] = score
            out.append(row)
        return out


@lru_cache(maxsize=32)
def _cached_index(
    corpus_dir_str: str,
    source_id: str,
    stems: tuple[str, ...],
    corpora_ids: tuple[int, ...],
    articles_loader: Callable[[str], Iterable[dict]],
    is_operative_fn: Callable[[dict], bool],
) -> CorpusFTSIndex:
    _ = (corpus_dir_str, stems, corpora_ids)
    return CorpusFTSIndex(list(articles_loader(source_id)), is_operative_fn)


def get_fts_index(
    corpus_dir_str: str,
    source_id: str,
    stems: tuple[str, ...],
    corpora_ids: tuple[int, ...],
    articles_loader: Callable[[str], Iterable[dict]],
    is_operative_fn: Callable[[dict], bool],
) -> CorpusFTSIndex:
    return _cached_index(
        corpus_dir_str, source_id, stems, corpora_ids, articles_loader, is_operative_fn
    )


def clear_fts_cache() -> None:
    _cached_index.cache_clear()
