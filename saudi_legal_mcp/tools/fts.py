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
import os
import re
import sqlite3
import tempfile
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Optional

from saudi_legal_mcp.tools.arabic import (
    SYNONYM_GROUPS,
    normalize_arabic,
    synonym_variants,
    tokenize_query,
)

FTS_CACHE_SCHEMA_VERSION = "2"
_DISABLE_CACHE_VALUES = frozenset({"memory", "none", "off", "0", "false"})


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
                self.stale_rows.append(article)
                self.stale_haystacks.append(raw_haystack)
                stale_inserts.append((idx, label_norm, chap_norm, body_norm, amend_norm))
                pool_row_inserts.append(("stale", idx, article_pos, num, raw_haystack, ""))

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

    def _query_pool(
        self,
        *,
        table_name: str,
        pool_rows: list[dict],
        pool_haystacks: list[str],
        pool_norm_bodies: list[str],
        pool_by_number: dict[str, list[int]],
        query: str,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
    ) -> list[dict]:
        """Rank articles in one FTS5 pool (operative or upcoming) using BM25 +
        term hits + grounded hints."""
        if not pool_rows:
            return []
        query_terms = tokenize_query(query)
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
        # (protects rare Arabic substring compounds not split at token boundary).
        if query_terms and not candidate_indices:
            for idx, hay in enumerate(pool_haystacks):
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
            article = pool_rows[idx]
            number = str(article.get("article", "")).strip()
            hay = pool_haystacks[idx]
            norm_body = pool_norm_bodies[idx]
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

    def query_operative(
        self,
        query: str,
        *,
        limit: int = 3,
        hint_numbers: Optional[set[str]] = None,
        explicit_numbers: Optional[set[str]] = None,
        definition_intent: bool = False,
    ) -> list[dict]:
        """Rank operative (currently in-force) articles via FTS5 BM25."""
        return self._query_pool(
            table_name="operative_fts",
            pool_rows=self.operative_rows,
            pool_haystacks=self.operative_haystacks,
            pool_norm_bodies=self.operative_norm_bodies,
            pool_by_number=self.operative_by_number,
            query=query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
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
            query=query,
            limit=limit,
            hint_numbers=hint_numbers,
            explicit_numbers=explicit_numbers,
            definition_intent=definition_intent,
        )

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
    if as_of_key:
        op_fn: Callable[[dict], bool] = lambda a: is_operative_fn(a, as_of=as_of_key)
        up_fn: Optional[Callable[[dict], bool]] = (
            (lambda a: is_upcoming_fn(a, as_of=as_of_key))
            if is_upcoming_fn is not None
            else None
        )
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
