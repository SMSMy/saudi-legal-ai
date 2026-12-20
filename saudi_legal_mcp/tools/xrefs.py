"""
xrefs.py — Runtime loader & validator for bidirectional `article_xrefs.json` (v0.9.0).

Pure offline stdlib lookup returning compact `{article_id, title_ar, relation}`
entries without bloating quote text or Markdown output.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.catalog import catalog_entries, get_catalog_entry

_FALLBACK_XREFS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "catalog" / "article_xrefs.json"
)
_RELATION_PRIORITY = {
    "implements_parent": 0,
    "implemented_by": 1,
    "cites_internal": 2,
    "cited_by_internal": 3,
}
_REVERSE_RELATION = {
    "implements_parent": "implemented_by",
    "implemented_by": "implements_parent",
    "cites_internal": "cited_by_internal",
    "cited_by_internal": "cites_internal",
}


def _xrefs_path() -> Path:
    repo_candidate = get_repo_path() / "catalog" / "article_xrefs.json"
    return repo_candidate if repo_candidate.is_file() else _FALLBACK_XREFS_PATH


@lru_cache(maxsize=4)
def _load_xrefs_cached(path_str: str) -> dict:
    path = Path(path_str)
    if not path.is_file():
        return {"articles": {}, "stats": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"articles": {}, "stats": {}}
    return data if isinstance(data, dict) else {"articles": {}, "stats": {}}


def clear_xrefs_cache() -> None:
    _load_xrefs_cached.cache_clear()
    _title_by_source_id.cache_clear()


@lru_cache(maxsize=4)
def _title_by_source_id() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in catalog_entries():
        title = str(entry.get("title_ar") or "").strip()
        if not title:
            continue
        for key in (entry.get("corpus_stem"), entry.get("runtime_source_id"), entry.get("document_id")):
            k = str(key or "").strip()
            if k and k not in mapping:
                mapping[k] = title
    return mapping


def _article_title_ar(article_id: str) -> str:
    stem = article_id.split("/art-", 1)[0] if "/art-" in article_id else article_id.split("/", 1)[0]
    titles = _title_by_source_id()
    if stem in titles:
        return titles[stem]
    entry = get_catalog_entry(stem) or {}
    return str(entry.get("title_ar") or stem)


def related_articles_for(
    article_ids: Iterable[str],
    *,
    limit: int = 10,
    exclude_ids: Optional[set[str]] = None,
) -> list[dict[str, str]]:
    """Return compact deduplicated `{article_id, title_ar, relation}` links."""
    if limit <= 0:
        return []
    payload = _load_xrefs_cached(str(_xrefs_path()))
    articles_map = payload.get("articles") or {}
    excluded = set(exclude_ids or ())
    candidates: list[tuple[int, str, str]] = []
    for src_id in article_ids:
        key = str(src_id or "").strip()
        if not key:
            continue
        for edge in articles_map.get(key) or ():
            tgt = str(edge.get("article_id") or "").strip()
            rel = str(edge.get("relation") or "").strip()
            if not tgt or not rel or tgt in excluded:
                continue
            candidates.append((_RELATION_PRIORITY.get(rel, 99), tgt, rel))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    results: list[dict[str, str]] = []
    seen_targets: set[str] = set()
    for _prio, tgt, rel in candidates:
        if tgt in seen_targets:
            continue
        seen_targets.add(tgt)
        results.append(
            {"article_id": tgt, "title_ar": _article_title_ar(tgt), "relation": rel}
        )
        if len(results) >= limit:
            break
    return results


def validate_article_xrefs(xrefs_path: Optional[Path] = None) -> dict:
    """Validate schema, corpus target existence, self-loops, and symmetry."""
    path = xrefs_path or _xrefs_path()
    if not path.is_file():
        return {"ok": False, "error": f"Missing {path}", "broken_xrefs": -1, "directed_edges": 0}
    data = json.loads(path.read_text(encoding="utf-8"))
    articles_map = data.get("articles")
    if not isinstance(articles_map, dict):
        return {"ok": False, "error": "Invalid 'articles' mapping", "broken_xrefs": -1, "directed_edges": 0}

    corpus_dir = get_repo_path() / "corpus"
    valid_ids: set[str] = set()
    for cpath in sorted(corpus_dir.glob("*.json")):
        cdata = json.loads(cpath.read_text(encoding="utf-8"))
        for art in cdata.get("articles") or []:
            aid = str(art.get("id") or "").strip()
            if aid:
                valid_ids.add(aid)

    broken = 0
    self_loops = 0
    asymmetric = 0
    directed_edges = 0
    edge_set: set[tuple[str, str, str]] = set()
    for src_id, edges in articles_map.items():
        if src_id not in valid_ids:
            broken += 1
        if not isinstance(edges, list):
            broken += 1
            continue
        for edge in edges:
            tgt_id = str(edge.get("article_id") or "").strip()
            rel = str(edge.get("relation") or "").strip()
            directed_edges += 1
            if not tgt_id or tgt_id not in valid_ids or rel not in _REVERSE_RELATION:
                broken += 1
                continue
            if tgt_id == src_id:
                self_loops += 1
            edge_set.add((src_id, tgt_id, rel))

    for src_id, tgt_id, rel in edge_set:
        rev_rel = _REVERSE_RELATION[rel]
        if (tgt_id, src_id, rev_rel) not in edge_set:
            asymmetric += 1

    ok = broken == 0 and self_loops == 0 and asymmetric == 0
    return {
        "ok": ok,
        "schema_version": data.get("schema_version"),
        "articles_with_xrefs": len(articles_map),
        "directed_edges": directed_edges,
        "broken_xrefs": broken,
        "self_loops": self_loops,
        "asymmetric_edges": asymmetric,
    }
