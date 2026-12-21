"""
catalog.py — Unified Source Catalog loader, validator, and honest coverage views.

Implements Slice 1 (M-1 / D-013..D-016 / §20.3–§20.5):
  - Single source of truth at `saudi_legal_mcp/data/catalog/catalog.json`
    with `schema_version` and independent dimensions:
      `authority_type`, `content_status`, `quote_policy`, `link_type`,
      `monitoring_strength`, `jurisdiction`, `publisher`, `skill_links`.
  - Decoupled counts: never sums Saudi laws, private rulebooks, datasets,
    and internal indices into a misleading raw `sources_count`.
  - Domain coverage views (`domain_coverage`) separating verbatim instruments,
    summary-only instruments, rulebooks, reference resources, and known gaps.
  - Programmatic `quote_policy` guard so non-verbatim entries can never be
    quoted as official statutory text.

No network I/O happens here.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.change_detection import DETECTION_PROFILES

AUTHORITY_TYPES = frozenset({
    "saudi_law",
    "implementing_regulation",
    "regulatory_instrument",
    "institutional_rules",
    "private_rulebook",
    "reference_resource",
    "internal_index",
    "dataset",
})

SAUDI_INSTRUMENT_AUTHORITIES = frozenset({
    "saudi_law",
    "implementing_regulation",
    "regulatory_instrument",
})

RULEBOOK_AUTHORITIES = frozenset({
    "private_rulebook",
    "institutional_rules",
})

NON_LAW_REFERENCE_AUTHORITIES = frozenset({
    "reference_resource",
    "internal_index",
    "dataset",
})

CONTENT_STATUSES = frozenset({
    "official_verbatim_local",
    "summary_with_document",
    "summary_portal_only",
    "metadata_only",
    "no_local_text",
})

QUOTE_POLICIES = frozenset({
    "allow_verbatim",
    "summary_only",
    "navigation_only",
    "internal_only",
})

LINK_TYPES = frozenset({
    "direct_article_url",
    "law_document_url",
    "official_document",
    "portal",
    "none",
})

MONITORING_STRENGTHS = frozenset({
    "article_content_watch",
    "document_content_watch",
    "metadata_exact",
    "portal_only",
    "unmonitored",
})

INSTRUMENT_STATUSES = frozenset({
    "in_force",
    "not_yet_effective",
    "superseded",
})

PAIRED_RELATIONS = frozenset({
    "implementing_regulation",
    "parent_statute",
    "related_statute",
    "upcoming_successor",
    "current_operative_predecessor",
})

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_valid_iso_date(value: object) -> bool:
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False

_REQUIRED_ENTRY_FIELDS = frozenset({
    "document_id",
    "title_ar",
    "publisher",
    "jurisdiction",
    "authority_type",
    "content_status",
    "quote_policy",
    "link_type",
    "monitoring_strength",
    "skill_links",
})


def catalog_path() -> Path:
    return get_repo_path() / "catalog" / "catalog.json"


@lru_cache(maxsize=4)
def _load_catalog_cached(path_str: str) -> dict:
    path = Path(path_str)
    if not path.exists():
        return {"schema_version": None, "entries": [], "skill_gaps": []}
    return json.loads(path.read_text(encoding="utf-8"))


def load_catalog() -> dict:
    """Load the unified catalog JSON from the active data directory."""
    return _load_catalog_cached(str(catalog_path()))


def clear_catalog_cache() -> None:
    _load_catalog_cached.cache_clear()
    _effective_date_index_cached.cache_clear()


@lru_cache(maxsize=8)
def _effective_date_index_cached(path_str: str) -> dict[str, str]:
    """Build a lookup map for `instrument_effective_date` once per catalog path."""
    index: dict[str, str] = {}
    for entry in _load_catalog_cached(path_str).get("entries", []):
        val = entry.get("effective_on_iso")
        if not val:
            continue
        iso = str(val)
        for key in (
            entry.get("corpus_stem"),
            entry.get("document_id"),
            entry.get("runtime_source_id"),
        ):
            if key and key not in index:
                index[str(key)] = iso
    return index


def catalog_entries() -> list[dict]:
    return list(load_catalog().get("entries", []))


def catalog_skill_gaps() -> list[dict]:
    return list(load_catalog().get("skill_gaps", []))


def get_catalog_entry(document_id: str) -> Optional[dict]:
    for entry in catalog_entries():
        if entry.get("document_id") == document_id:
            return entry
    return None


def entries_for_runtime_source(source_id: str) -> list[dict]:
    return [
        entry for entry in catalog_entries()
        if entry.get("runtime_source_id") == source_id
    ]


def instrument_effective_date(source_id_or_stem: str) -> Optional[str]:
    """Return the declared ISO effective date (YYYY-MM-DD) for a corpus stem,
    document_id, or runtime_source_id, or None when not set in the catalog."""
    if not source_id_or_stem:
        return None
    return _effective_date_index_cached(str(catalog_path())).get(str(source_id_or_stem))


def source_authority_type(source_id: str) -> Optional[str]:
    """Return the primary catalog `authority_type` for a runtime `source_id`."""
    entries = entries_for_runtime_source(source_id)
    if entries:
        return entries[0].get("authority_type")
    entry = get_catalog_entry(source_id)
    return entry.get("authority_type") if entry else None


def paired_instruments(source_id: str) -> list[dict]:
    """Return structured paired-instrument guidance (e.g., statute <-> exec reg)
    enriched with the partner's runtime_source_id, title_ar, and effective date."""
    primary = get_catalog_entry(source_id)
    source_entries = [primary] if primary else entries_for_runtime_source(source_id)
    if not source_entries:
        return []
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for entry in source_entries:
        for pair in entry.get("paired_instruments") or []:
            doc_id = str(pair.get("document_id") or "").strip()
            rel = str(pair.get("relation") or "").strip()
            if not doc_id or (doc_id, rel) in seen:
                continue
            seen.add((doc_id, rel))
            target = get_catalog_entry(doc_id) or {}
            out.append({
                "document_id": doc_id,
                "runtime_source_id": target.get("runtime_source_id") or doc_id,
                "title_ar": target.get("title_ar") or doc_id,
                "authority_type": target.get("authority_type"),
                "relation": rel,
                "effective_on_iso": target.get("effective_on_iso"),
                "instrument_status": target.get("instrument_status"),
                "note_ar": pair.get("note_ar") or "",
            })
    return out


def temporal_routing_rules(source_id: str) -> list[dict]:
    """Return all catalog `temporal_routing` rules applicable to `source_id`."""
    doc_ids = {source_id} | {
        str(e.get("document_id"))
        for e in entries_for_runtime_source(source_id)
        if e.get("document_id")
    }
    rules = load_catalog().get("temporal_routing") or []
    matched: list[dict] = []
    for rule in rules:
        applies_to = set(rule.get("applies_to") or [])
        if doc_ids & applies_to:
            matched.append(dict(rule))
    return matched


def coverage_gaps_for_source(source_id: str) -> list[dict]:
    """Return known catalog `skill_gaps` linked to `source_id` or its document IDs."""
    doc_ids = {source_id} | {
        str(e.get("document_id"))
        for e in entries_for_runtime_source(source_id)
        if e.get("document_id")
    }
    matched: list[dict] = []
    for gap in catalog_skill_gaps():
        gap_id = str(gap.get("gap_id") or "").strip()
        related = {str(rs) for rs in (gap.get("related_sources") or []) if rs}
        if (gap_id and gap_id in doc_ids) or (doc_ids & related):
            matched.append({
                "gap_id": gap_id,
                "title_ar": gap.get("title_ar") or gap_id,
                "status": gap.get("status"),
                "note": gap.get("note") or "",
                "skills": list(gap.get("skills") or []),
            })
    return matched


def allows_verbatim_quotes(source_id: str) -> bool:
    """Return True only if at least one catalog entry mapped to `source_id`
    explicitly has `quote_policy == "allow_verbatim"` and
    `content_status == "official_verbatim_local"`.

    If no catalog file exists at all (isolated temp repo in a unit test),
    falls back to True so corpus-only fixtures still work.
    """
    if not catalog_path().exists():
        return True
    entries = entries_for_runtime_source(source_id)
    if not entries:
        return False
    return any(
        e.get("quote_policy") == "allow_verbatim"
        and e.get("content_status") == "official_verbatim_local"
        for e in entries
    )


def official_verification_urls(source_id: str) -> list[dict]:
    """Return verified official document/gazette URLs from catalog layers for
    a runtime source_id (never fabricated). Used for optional browser checks
    when an agent has browser capability; ignored cleanly when offline."""
    urls: list[dict] = []
    seen: set[str] = set()
    for entry in entries_for_runtime_source(source_id):
        layers = entry.get("layers") or {}
        for role, layer_key in (("canonical_text", "canonical_text"), ("gazette", "gazette")):
            layer = layers.get(layer_key) or {}
            url = layer.get("url")
            if url and url not in seen:
                seen.add(url)
                urls.append({
                    "role": role,
                    "source": layer.get("source"),
                    "document_id": entry.get("document_id"),
                    "url": url,
                })
        for link in layers.get("cross_links") or []:
            url = (link or {}).get("url")
            if url and url not in seen:
                seen.add(url)
                urls.append({
                    "role": "cross_link",
                    "source": link.get("source"),
                    "document_id": entry.get("document_id"),
                    "url": url,
                })
    return urls


def browser_optional_guidance(
    source_id: str,
    *,
    has_verbatim_quotes: bool,
    insufficient_evidence: bool,
    stale_fallback: bool = False,
    not_yet_effective: bool = False,
    effective_on_iso: Optional[str] = None,
) -> dict:
    """Browser-optional contract for both offline agents and browser-capable agents.

    The MCP server NEVER performs network/browser calls itself. Instead, every
    response tells the caller truthfully:
      - whether the local answer is self-contained offline (`offline_self_contained`)
      - what an agent WITHOUT a browser must do (`if_no_browser`)
      - which exact verified official URLs a browser-capable agent may open if
        it chooses to verify live (`if_browser_available.verify_official_urls`).
    """
    self_contained = bool(
        has_verbatim_quotes
        and not insufficient_evidence
        and not stale_fallback
        and not not_yet_effective
    )
    if not_yet_effective:
        eff_clause = f" (تاريخ النفاذ المتوقع: {effective_on_iso})" if effective_on_iso else ""
        no_browser_msg = (
            f"هذا النظام منشور رسميًا لكنه لم يدخل حيّز النفاذ بعد{eff_clause} — "
            "لا تقدّم نصوصه بوصفها نظامًا نافذًا اليوم، واستخدم النظام الساري "
            "حاليًا للنزاعات القائمة."
        )
    elif self_contained:
        no_browser_msg = (
            "الاقتباس الحرفي الرسمي متوفر محليًا بالكامل — لا حاجة للمتصفح؛ "
            "انقل النص والرابط وتاريخ السحب كما وردت."
        )
    elif stale_fallback:
        no_browser_msg = (
            "المادة المطابقة معدّلة وسجل تعديلها أحدث من النص المسحوب — التزم "
            "بالملخص وسجل التعديل الرسمي (غير الموحّد) ولا تقتبس النص القديم كنافذ ولا تخترع نصًا من الذاكرة."
        )
    elif insufficient_evidence:
        no_browser_msg = (
            "لا يتوفر دليل محلي كافٍ — امتنع عن الجزم ولا تخترع أرقام مواد أو "
            "أحكامًا من الذاكرة."
        )
    else:
        no_browser_msg = (
            "المتوفر محليًا ملخص يدوي فقط وليس نصًا حرفيًا — قدّمه بوصفه ملخصًا "
            "إرشاديًا ولا تنسبه كاقتباس رسمي."
        )

    return {
        "offline_self_contained": self_contained,
        "requires_browser": False,
        "not_yet_effective": bool(not_yet_effective),
        "if_no_browser": no_browser_msg,
        "if_browser_available": {
            "verify_official_urls": official_verification_urls(source_id),
            "note": (
                "إن توفّر للوكيل متصفح يمكنه فتح الروابط الرسمية المسجّلة أعلاه فقط "
                "للتحقق من آخر التعديلات أو سد الفجوة؛ لا يُستبدل المصدر الرسمي ببحث ويب عشوائي."
            ),
        },
    }


def catalog_summary_counts() -> dict:
    """Decoupled counts derived strictly from the unified catalog (D-016 / §20.5).

    Intentionally omits any combined raw `sources_count` across incompatible
    authority types.
    """
    entries = catalog_entries()
    saudi_instruments = [
        e for e in entries if e.get("authority_type") in SAUDI_INSTRUMENT_AUTHORITIES
    ]
    rulebooks = [
        e for e in entries if e.get("authority_type") in RULEBOOK_AUTHORITIES
    ]
    references = [
        e for e in entries if e.get("authority_type") in NON_LAW_REFERENCE_AUTHORITIES
    ]

    verbatim_saudi = [
        e for e in saudi_instruments
        if e.get("content_status") == "official_verbatim_local"
        and e.get("quote_policy") == "allow_verbatim"
    ]
    summary_only_saudi = [
        e for e in saudi_instruments
        if e.get("quote_policy") == "summary_only"
    ]
    documented_gap_saudi = [
        e for e in saudi_instruments
        if e.get("known_gap") is True
    ]
    verbatim_rulebooks = [
        e for e in rulebooks
        if e.get("content_status") == "official_verbatim_local"
        and e.get("quote_policy") == "allow_verbatim"
    ]

    declared_gap_ids = {g.get("gap_id") for g in catalog_skill_gaps() if g.get("gap_id")}
    entry_gap_ids = {e.get("document_id") for e in documented_gap_saudi if e.get("document_id")}

    return {
        "verbatim_saudi_instruments_count": len(verbatim_saudi),
        "summary_only_saudi_instruments_count": len(summary_only_saudi),
        "documented_gap_saudi_instruments_count": len(documented_gap_saudi),
        "rulebooks_count": len(rulebooks),
        "verbatim_rulebooks_count": len(verbatim_rulebooks),
        "reference_resources_count": len(references),
        "known_skill_gaps_count": len(declared_gap_ids | entry_gap_ids),
    }


def domain_coverage(domain: str) -> dict:
    """Return the §20.5 coverage breakdown for a single skill domain."""
    verbatim: list[str] = []
    summary_only: list[str] = []
    rulebooks: list[str] = []
    reference_resources: list[str] = []
    known_gaps: list[str] = []
    scope_limitations: list[str] = []

    for entry in catalog_entries():
        if domain not in (entry.get("skill_links") or []):
            continue
        doc_id = entry["document_id"]
        auth = entry.get("authority_type")
        policy = entry.get("quote_policy")
        if entry.get("known_gap"):
            known_gaps.append(doc_id)
            if entry.get("gap_note"):
                scope_limitations.append(entry["gap_note"])
        elif auth in RULEBOOK_AUTHORITIES:
            rulebooks.append(doc_id)
        elif auth in NON_LAW_REFERENCE_AUTHORITIES:
            reference_resources.append(doc_id)
        elif policy == "allow_verbatim":
            verbatim.append(doc_id)
        else:
            summary_only.append(doc_id)

    for gap in catalog_skill_gaps():
        if domain not in (gap.get("skills") or []):
            continue
        gid = gap["gap_id"]
        if gid not in known_gaps:
            known_gaps.append(gid)
        if gap.get("note"):
            scope_limitations.append(f"{gap.get('title_ar', gid)}: {gap['note']}")

    return {
        "domain": domain,
        "coverage": {
            "verbatim_instruments": sorted(verbatim),
            "summary_only_instruments": sorted(summary_only),
            "rulebooks": sorted(rulebooks),
            "reference_resources": sorted(reference_resources),
            "known_gaps": sorted(known_gaps),
        },
        "scope_limitations": scope_limitations,
    }


def all_domains_coverage(domains: list[str] | set[str]) -> dict[str, dict]:
    return {domain: domain_coverage(domain) for domain in sorted(domains)}


def validate_catalog(
    *,
    valid_regulations: Optional[set[str]] = None,
    valid_domains: Optional[set[str]] = None,
    watch_registry_path: Optional[Path] = None,
) -> list[str]:
    """Validate structural invariants and §20.12 anti-mixing rules.

    Returns a list of error strings (empty = valid).
    """
    errors: list[str] = []
    data = load_catalog()

    if not data.get("schema_version"):
        errors.append("catalog missing schema_version")

    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog has no entries"]

    seen_ids: set[str] = set()
    runtime_mapped: set[str] = set()
    watch_mapped: set[str] = set()
    data_root = get_repo_path()

    for idx, entry in enumerate(entries):
        doc_id = entry.get("document_id", f"entry#{idx}")
        missing = _REQUIRED_ENTRY_FIELDS - set(entry.keys())
        if missing:
            errors.append(f"{doc_id}: missing required fields {sorted(missing)}")
            continue

        if doc_id in seen_ids:
            errors.append(f"{doc_id}: duplicate document_id")
        seen_ids.add(doc_id)

        auth = entry["authority_type"]
        content_status = entry["content_status"]
        quote_policy = entry["quote_policy"]
        link_type = entry["link_type"]
        monitoring = entry["monitoring_strength"]

        if auth not in AUTHORITY_TYPES:
            errors.append(f"{doc_id}: invalid authority_type {auth!r}")
        if content_status not in CONTENT_STATUSES:
            errors.append(f"{doc_id}: invalid content_status {content_status!r}")
        if quote_policy not in QUOTE_POLICIES:
            errors.append(f"{doc_id}: invalid quote_policy {quote_policy!r}")
        if link_type not in LINK_TYPES:
            errors.append(f"{doc_id}: invalid link_type {link_type!r}")
        if monitoring not in MONITORING_STRENGTHS:
            errors.append(f"{doc_id}: invalid monitoring_strength {monitoring!r}")
        profile = entry.get("change_detection_profile")
        if profile is not None and profile not in DETECTION_PROFILES:
            errors.append(f"{doc_id}: invalid change_detection_profile {profile!r}")
        eff_iso = entry.get("effective_on_iso")
        if eff_iso is not None and not _is_valid_iso_date(eff_iso):
            errors.append(f"{doc_id}: invalid effective_on_iso {eff_iso!r} (expected YYYY-MM-DD)")
        inst_status = entry.get("instrument_status")
        if inst_status is not None and inst_status not in INSTRUMENT_STATUSES:
            errors.append(f"{doc_id}: invalid instrument_status {inst_status!r}")

        # Anti-mixing guard 1: no summary_file / source_file under skills/
        for path_field in ("summary_file", "source_file"):
            val = entry.get(path_field)
            if val and ("skills/" in str(val).replace("\\", "/")):
                errors.append(f"{doc_id}: {path_field} must never point to skills/ ({val})")

        # Anti-mixing guard 2: allow_verbatim requires official_verbatim_local + corpus file
        if quote_policy == "allow_verbatim":
            if content_status != "official_verbatim_local":
                errors.append(
                    f"{doc_id}: allow_verbatim requires content_status=official_verbatim_local"
                )
            if auth in NON_LAW_REFERENCE_AUTHORITIES:
                errors.append(
                    f"{doc_id}: non-law reference/index/dataset cannot have allow_verbatim"
                )
            stem = entry.get("corpus_stem")
            if not stem or not (data_root / "corpus" / f"{stem}.json").exists():
                errors.append(f"{doc_id}: allow_verbatim missing corpus file for stem {stem!r}")

        # Anti-mixing guard 3: FIFA and SAFF are NEVER saudi_law
        if doc_id in ("fifa-rstp", "sports-law-saff") and auth in SAUDI_INSTRUMENT_AUTHORITIES:
            errors.append(f"{doc_id}: FIFA/SAFF must never be classified as {auth}")

        # Anti-mixing guard 4: internal/reference/dataset entries (and D-019 IP hub) are never saudi_law
        if doc_id in (
            "regulation-index",
            "saudi-laws",
            "open-data-judicial-sources",
            "intellectual-property-law",
        ):
            if auth in SAUDI_INSTRUMENT_AUTHORITIES:
                errors.append(f"{doc_id}: reference/index/dataset must not be {auth}")

        # Summary file existence check
        summary_file = entry.get("summary_file")
        if summary_file and not (data_root / summary_file).exists():
            errors.append(f"{doc_id}: summary_file does not exist: {summary_file}")

        if entry.get("runtime_source_id"):
            runtime_mapped.add(entry["runtime_source_id"])
        if entry.get("watch_registry_id"):
            watch_mapped.add(entry["watch_registry_id"])

        if valid_domains is not None:
            unknown_skills = set(entry.get("skill_links") or []) - valid_domains
            if unknown_skills:
                errors.append(f"{doc_id}: unknown skill_links {sorted(unknown_skills)}")

    # Cross-entry checks (require full `seen_ids`): paired_instruments + temporal_routing
    for entry in entries:
        doc_id = entry.get("document_id", "")
        pairs = entry.get("paired_instruments")
        if pairs is not None:
            if not isinstance(pairs, list):
                errors.append(f"{doc_id}: paired_instruments must be a list")
            else:
                for p in pairs:
                    if not isinstance(p, dict):
                        errors.append(f"{doc_id}: paired_instruments item must be an object")
                        continue
                    target_id = p.get("document_id")
                    rel = p.get("relation")
                    if not target_id or target_id not in seen_ids:
                        errors.append(f"{doc_id}: paired_instruments references unknown document_id {target_id!r}")
                    elif target_id == doc_id:
                        errors.append(f"{doc_id}: paired_instruments must not reference itself")
                    if rel not in PAIRED_RELATIONS:
                        errors.append(f"{doc_id}: invalid paired_instruments relation {rel!r}")
                    if not str(p.get("note_ar") or "").strip():
                        errors.append(f"{doc_id}: paired_instruments[{target_id}] missing note_ar")

    temporal_rules = data.get("temporal_routing")
    if temporal_rules is not None:
        if not isinstance(temporal_rules, list):
            errors.append("catalog temporal_routing must be a list")
        else:
            seen_rules: set[str] = set()
            for r in temporal_rules:
                if not isinstance(r, dict):
                    errors.append("temporal_routing entry must be an object")
                    continue
                rid = str(r.get("rule_id") or "").strip()
                if not rid:
                    errors.append("temporal_routing entry missing rule_id")
                elif rid in seen_rules:
                    errors.append(f"temporal_routing duplicate rule_id {rid!r}")
                else:
                    seen_rules.add(rid)
                cutoff = r.get("cutoff_iso")
                if not _is_valid_iso_date(cutoff):
                    errors.append(f"temporal_routing[{rid}]: invalid cutoff_iso {cutoff!r}")
                if not str(r.get("rule_ar") or "").strip():
                    errors.append(f"temporal_routing[{rid}]: missing rule_ar")
                for field in ("applies_to", "pre_cutoff_documents", "post_cutoff_documents"):
                    refs = r.get(field)
                    if not isinstance(refs, list) or not refs:
                        errors.append(f"temporal_routing[{rid}]: {field} must be a non-empty list")
                        continue
                    for ref in refs:
                        if ref not in seen_ids:
                            errors.append(
                                f"temporal_routing[{rid}]: {field} references unknown document_id {ref!r}"
                            )

    skill_gaps = data.get("skill_gaps")
    if skill_gaps is not None:
        if not isinstance(skill_gaps, list):
            errors.append("catalog skill_gaps must be a list")
        else:
            for idx, gap in enumerate(skill_gaps):
                if not isinstance(gap, dict):
                    errors.append(f"skill_gaps[{idx}] must be an object")
                    continue
                gid = str(gap.get("gap_id") or f"skill_gaps[{idx}]")
                related_sources = gap.get("related_sources")
                if related_sources is not None:
                    if not isinstance(related_sources, list):
                        errors.append(f"skill_gaps[{gid}]: related_sources must be a list")
                    else:
                        for ref in related_sources:
                            if not isinstance(ref, str) or ref not in seen_ids:
                                errors.append(
                                    f"skill_gaps[{gid}]: related_sources references unknown document_id {ref!r}"
                                )

    if valid_regulations is not None:
        missing_runtime = valid_regulations - runtime_mapped
        extra_runtime = runtime_mapped - valid_regulations
        if missing_runtime:
            errors.append(f"VALID_REGULATIONS missing from catalog: {sorted(missing_runtime)}")
        if extra_runtime:
            errors.append(f"catalog runtime_source_id not in VALID_REGULATIONS: {sorted(extra_runtime)}")

    if watch_registry_path is not None and watch_registry_path.exists():
        reg = json.loads(watch_registry_path.read_text(encoding="utf-8"))
        watch_keys = {k for k in reg if not k.startswith("_")}
        missing_watch = watch_keys - watch_mapped
        extra_watch = watch_mapped - watch_keys
        if missing_watch:
            errors.append(f"source-registry.json keys missing from catalog: {sorted(missing_watch)}")
        if extra_watch:
            errors.append(f"catalog watch_registry_id not in source-registry.json: {sorted(extra_watch)}")
        for k in sorted(watch_keys):
            sf = str(reg[k].get("source_file") or "").replace("\\", "/")
            if "skills/" in sf:
                errors.append(f"source-registry.json[{k}].source_file points into skills/: {sf}")

    return errors
