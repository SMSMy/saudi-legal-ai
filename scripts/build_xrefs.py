"""
build_xrefs.py — Deterministic bidirectional cross-reference builder (v0.9.0).

Scans all official verbatim JSON files under `saudi_legal_mcp/data/corpus/`
and builds `saudi_legal_mcp/data/catalog/article_xrefs.json` using regex +
`normalize_requested_article` / `parse_arabic_article_number` plus structural
compound-numbering rules (`pleadings-exec-reg` `k/N` -> `pleadings-law` `N`).

Usage:
  python scripts/build_xrefs.py
  python scripts/build_xrefs.py --check
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DATA_DIR = REPO_ROOT / "saudi_legal_mcp" / "data"
CORPUS_DIR = DATA_DIR / "corpus"
OUTPUT_PATH = DATA_DIR / "catalog" / "article_xrefs.json"

_ARABIC_INDIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_SINGLE_REF_RE = re.compile(
    r"(?:المادة|للمادة|مادة)\s*(?:رقم\s*)?"
    r"\(?\s*([^،.,؛\n:()]{1,50}?)\s*\)?"
    r"\s*(?:\)\s*)?"
    r"من\s*(هذا\s+النظام|هذه\s+اللائحة|النظام|اللائحة)"
)
_PARENT_TITLE_REF_RE = re.compile(
    r"(?:المادة|للمادة|مادة)\s*(?:رقم\s*)?"
    r"\(?\s*([^،.,؛\n:()]{1,50}?)\s*\)?"
    r"\s*(?:\)\s*)?"
    r"من\s+(نظام\s+[\u0621-\u064A]+(?:\s+[\u0621-\u064A]+){0,3})"
)
_MULTI_REF_RE = re.compile(
    r"(?:المادتان|المادتين|للمادتين|المواد)\s*(?:رقم\s*)?"
    r"\(?\s*([^؛\n:.]{1,90}?)\s*\)?"
    r"\s*من\s*(هذا\s+النظام|هذه\s+اللائحة|النظام|اللائحة)"
)
_COMPOUND_NUM_RE = re.compile(r"^(\d+)/(\d+)$")
_RANGE_RE = re.compile(r"^(\d{1,4})\s*(?:[-–—]|إلى|الى|حتى)\s*(\d{1,4})$")
_SPLIT_MULTI_RE = re.compile(r"\s*(?:[،,]|\bو(?=\s*(?:\d|الأول|الثان|الثالث|الرابع|الخامس|السادس|السابع|الثامن|التاسع|العاشر|الحاد|الثان|العشر|الثلاث|الأربع|الخمس|الست|السبع|الثمان|التسع|المائ|المئ)))\s*")
_PARENS_STRIP_RE = re.compile(r"[()\[\]«»\"'`]+")

_REVERSE_RELATION = {
    "implements_parent": "implemented_by",
    "cites_internal": "cited_by_internal",
}
_RELATION_PRIORITY = {
    "implements_parent": 0,
    "implemented_by": 1,
    "cites_internal": 2,
    "cited_by_internal": 3,
}


def _normalize_title_words(text: str) -> str:
    from saudi_legal_mcp.tools.arabic import normalize_arabic

    norm = normalize_arabic((text or "").lower())
    return re.sub(r"\s+", " ", norm).strip()


def _parse_multi_targets(chunk: str, normalize_fn) -> list[str]:
    cleaned = _PARENS_STRIP_RE.sub(" ", chunk).translate(_ARABIC_INDIC_DIGITS)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return []
    targets: list[str] = []
    pieces = _SPLIT_MULTI_RE.split(cleaned)
    for raw in pieces:
        tok = raw.strip(" و،,.-")
        if not tok:
            continue
        rm = _RANGE_RE.match(tok)
        if rm:
            start, end = int(rm.group(1)), int(rm.group(2))
            if 0 < end - start <= 10:
                targets.extend(str(n) for n in range(start, end + 1))
                continue
        norm = normalize_fn(tok)
        if norm:
            targets.append(norm)
    return targets


def _extract_article_key(raw_span: str, normalize_fn) -> Optional[str]:
    cleaned = _PARENS_STRIP_RE.sub(" ", raw_span).strip(" و،,.-:")
    if not cleaned:
        return None
    norm = normalize_fn(cleaned)
    return norm or None


def build_xrefs_payload(corpus_dir: Path = CORPUS_DIR) -> dict:
    from saudi_legal_mcp.tools.catalog import catalog_entries, paired_instruments
    from saudi_legal_mcp.tools.corpus import normalize_requested_article

    entries_by_stem: dict[str, dict] = {}
    stem_by_id: dict[str, str] = {}
    for entry in catalog_entries():
        if entry.get("content_status") != "official_verbatim_local":
            continue
        stem = str(entry.get("corpus_stem") or "").strip()
        if not stem:
            continue
        entries_by_stem[stem] = entry
        for key in (stem, entry.get("document_id"), entry.get("runtime_source_id")):
            k = str(key or "").strip()
            if k:
                stem_by_id[k] = stem

    parent_stem_by_stem: dict[str, str] = {}
    parent_title_by_stem: dict[str, str] = {}
    for stem, entry in entries_by_stem.items():
        sid = str(entry.get("runtime_source_id") or entry.get("document_id") or stem).strip()
        for pair in paired_instruments(sid):
            if pair.get("relation") != "parent_statute":
                continue
            pid = str(pair.get("runtime_source_id") or pair.get("document_id") or "").strip()
            pstem = stem_by_id.get(pid)
            if pstem and pstem != stem:
                parent_stem_by_stem[stem] = pstem
                p_entry = entries_by_stem.get(pstem) or {}
                p_title = _normalize_title_words(str(p_entry.get("title_ar") or ""))
                if p_title:
                    parent_title_by_stem[stem] = p_title
                break

    corpora: dict[str, dict] = {}
    all_valid_ids: set[str] = set()
    by_stem_and_num: dict[str, dict[str, str]] = {}
    for path in sorted(corpus_dir.glob("*.json")):
        stem = path.stem
        data = json.loads(path.read_text(encoding="utf-8"))
        corpora[stem] = data
        num_map: dict[str, str] = {}
        for art in data.get("articles") or []:
            aid = str(art.get("id") or "").strip()
            if not aid:
                continue
            all_valid_ids.add(aid)
            if art.get("status") == "canceled":
                continue
            raw_num = str(art.get("article") or "").strip()
            norm_num = normalize_requested_article(raw_num)
            if norm_num:
                # Prefer latest non-canceled record if duplicates share display number.
                num_map[norm_num] = aid
        by_stem_and_num[stem] = num_map

    forward_edges: set[tuple[str, str, str]] = set()
    for stem, data in sorted(corpora.items()):
        entry = entries_by_stem.get(stem) or {}
        auth_type = str(entry.get("authority_type") or "")
        parent_stem = parent_stem_by_stem.get(stem)
        parent_title_norm = parent_title_by_stem.get(stem, "")
        is_reg = bool(parent_stem) or auth_type == "implementing_regulation"

        for art in data.get("articles") or []:
            src_id = str(art.get("id") or "").strip()
            if not src_id or art.get("status") == "canceled":
                continue
            text = str(art.get("text") or "")

            def _add_ref(target_stem: Optional[str], norm_num: Optional[str], relation: str) -> None:
                if not target_stem or not norm_num:
                    return
                tgt_id = (by_stem_and_num.get(target_stem) or {}).get(norm_num)
                if tgt_id and tgt_id != src_id:
                    forward_edges.add((src_id, tgt_id, relation))

            if stem == "pleadings-exec-reg" and parent_stem:
                raw_num = str(art.get("article") or "").strip().translate(_ARABIC_INDIC_DIGITS)
                cm = _COMPOUND_NUM_RE.match(raw_num)
                if cm:
                    _add_ref(parent_stem, cm.group(2), "implements_parent")

            if not text:
                continue

            for m in _SINGLE_REF_RE.finditer(text):
                single_num = _extract_article_key(m.group(1), normalize_requested_article)
                scope = m.group(2)
                if "اللائحة" in scope:
                    if is_reg:
                        _add_ref(stem, single_num, "cites_internal")
                elif "هذا" in scope:
                    if not is_reg:
                        _add_ref(stem, single_num, "cites_internal")
                elif parent_stem:
                    _add_ref(parent_stem, single_num, "implements_parent")
                elif not is_reg:
                    _add_ref(stem, single_num, "cites_internal")

            if parent_stem and parent_title_norm:
                for m in _PARENT_TITLE_REF_RE.finditer(text):
                    mentioned_norm = _normalize_title_words(m.group(2))
                    if mentioned_norm and (
                        mentioned_norm.startswith(parent_title_norm)
                        or parent_title_norm.startswith(mentioned_norm)
                    ):
                        parent_num = _extract_article_key(m.group(1), normalize_requested_article)
                        _add_ref(parent_stem, parent_num, "implements_parent")

            for m in _MULTI_REF_RE.finditer(text):
                nums = _parse_multi_targets(m.group(1), normalize_requested_article)
                scope = m.group(2)
                for norm_num in nums:
                    if "اللائحة" in scope:
                        if is_reg:
                            _add_ref(stem, norm_num, "cites_internal")
                    elif "هذا" in scope:
                        if not is_reg:
                            _add_ref(stem, norm_num, "cites_internal")
                    elif parent_stem:
                        _add_ref(parent_stem, norm_num, "implements_parent")
                    elif not is_reg:
                        _add_ref(stem, norm_num, "cites_internal")

    adjacency: dict[str, set[tuple[str, str]]] = {}
    reverse_count = 0
    for src_id, tgt_id, rel in sorted(forward_edges):
        adjacency.setdefault(src_id, set()).add((tgt_id, rel))
        rev_rel = _REVERSE_RELATION[rel]
        if (tgt_id, rev_rel) not in adjacency.get(tgt_id, set()):
            adjacency.setdefault(tgt_id, set()).add((src_id, rev_rel))
            reverse_count += 1

    broken_xrefs = 0
    articles_map: dict[str, list[dict[str, str]]] = {}
    for src_id in sorted(adjacency):
        if src_id not in all_valid_ids:
            broken_xrefs += 1
        edges = sorted(
            adjacency[src_id],
            key=lambda pair: (_RELATION_PRIORITY.get(pair[1], 99), pair[0]),
        )
        rows: list[dict[str, str]] = []
        for tgt_id, rel in edges:
            if tgt_id not in all_valid_ids:
                broken_xrefs += 1
            rows.append({"article_id": tgt_id, "relation": rel})
        articles_map[src_id] = rows

    directed_edges = sum(len(rows) for rows in articles_map.values())
    return {
        "schema_version": "1.0.0",
        "generated_by": "scripts/build_xrefs.py",
        "stats": {
            "corpora_scanned": len(corpora),
            "articles_with_xrefs": len(articles_map),
            "directed_edges": directed_edges,
            "forward_edges": len(forward_edges),
            "reverse_edges": reverse_count,
            "broken_xrefs": broken_xrefs,
        },
        "articles": articles_map,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build deterministic article cross-reference index.")
    parser.add_argument("--check", action="store_true", help="Fail if article_xrefs.json is stale or broken.")
    parser.add_argument("--out", type=Path, default=OUTPUT_PATH, help="Output JSON path.")
    args = parser.parse_args(argv)

    payload = build_xrefs_payload(CORPUS_DIR)
    stats = payload["stats"]
    if stats["broken_xrefs"] != 0:
        print(f"[build_xrefs] ERROR: broken_xrefs={stats['broken_xrefs']}", file=sys.stderr)
        return 1

    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if not args.out.is_file():
            print(f"[build_xrefs] MISSING: {args.out}", file=sys.stderr)
            return 1
        existing = args.out.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"[build_xrefs] STALE: {args.out} differs from deterministic rebuild", file=sys.stderr)
            return 1
        print(
            f"[build_xrefs --check] OK: {stats['articles_with_xrefs']} articles, "
            f"{stats['directed_edges']} directed edges, broken_xrefs=0"
        )
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered, encoding="utf-8")
    print(
        f"[build_xrefs] Wrote {args.out}: corpora={stats['corpora_scanned']}, "
        f"articles={stats['articles_with_xrefs']}, directed={stats['directed_edges']} "
        f"(forward={stats['forward_edges']}, reverse={stats['reverse_edges']}), "
        f"broken_xrefs={stats['broken_xrefs']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
