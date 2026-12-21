"""
server.py — Saudi Legal AI MCP Server (v0.9.3 / 7-tool surface).
Pure local retrieval for any MCP client. No external API calls, no LLM keys.

Default MCP surface (7 focused tools; 8 when ENABLE_LOCAL_REPORTS=true):
  1. search_legal_provision — single-law or cross-law operative verbatim search
  2. get_legal_article      — deterministic O(1) full-text lookup (<= 10 articles)
  3. get_legal_brief        — structured legal brief (skill + quotes + risks)
  4. get_legal_skill        — domain reasoning guide (`reasoning_guide`)
  5. get_regulation_source  — metadata + overview + merged source status/warnings
  6. list_legal_domains     — compact (default) or full catalog & provenance index
  7. search_contract_risks  — bilingual contract risk search with policy check
  [8. report_source_issue   — registered ONLY when ENABLE_LOCAL_REPORTS=true]
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from mcp.server.fastmcp import FastMCP

from saudi_legal_mcp import __version__
from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.catalog import (
    all_domains_coverage,
    catalog_entries,
    catalog_summary_counts,
    domain_coverage,
    load_catalog,
)
from saudi_legal_mcp.tools.corpus import (
    CORPUS_FILES,
    available_corpus_sources,
    corpus_file_stats,
    corpus_stats,
    source_effective_status,
)
from saudi_legal_mcp.tools.policy import enforce_evidence
from saudi_legal_mcp.tools.provenance import (
    LINK_ARTICLE,
    LINK_DOCUMENT,
    LINK_PORTAL,
    PROVENANCE_ARTICLE_LEVEL,
    PROVENANCE_FETCHED_OFFICIAL,
    PROVENANCE_LINKED_DOCUMENT,
    PROVENANCE_LINKED_PORTAL,
    PROVENANCE_UNLINKED,
    document_reference,
)
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    get_legal_article as fetch_legal_article,
    search_legal_provision as search_provisions,
)
from saudi_legal_mcp.tools.schemas import ReportIssueResponse, SourceStatusResponse
from saudi_legal_mcp.tools.search import find_risks
from saudi_legal_mcp.tools.skills import VALID_DOMAINS, read_skill
from saudi_legal_mcp.tools.sources import (
    VALID_REGULATIONS,
    build_source_status_fields,
    read_source,
)

# ── Configuration ─────────────────────────────────────────────────────────────
REPO_PATH = get_repo_path()
ISSUE_REPORTS_DIR = Path(os.environ.get("ISSUE_REPORTS_DIR", str(REPO_PATH / "issues")))
ENABLE_LOCAL_REPORTS = os.environ.get("ENABLE_LOCAL_REPORTS", "false").lower() == "true"
_VALID_ISSUE_TYPES = frozenset({
    "outdated", "missing_article", "incorrect_citation", "broken_url",
})
_VALID_DETAIL_MODES = frozenset({"compact", "full"})
_DISCLAIMER = "هذه معلومات قانونية عامة وليست استشارة قانونية."


def _attach_server_version(result: dict) -> dict:
    """Attach the running package version so clients can verify the loaded build."""
    if isinstance(result, dict):
        result.setdefault("server_version", __version__)
    return result


# ── MCP server ────────────────────────────────────────────────────────────────
mcp = FastMCP(
    "Saudi Legal AI Framework",
    instructions=(
        f"Saudi Legal AI MCP Server v{__version__}. "
        "Offline Saudi legal knowledge retrieval server for any MCP client or agent — "
        "no external LLM calls, no network access, no API keys. "
        "DEFAULT WORKFLOW: start with `search_legal_provision` (pass `source_id` or omit it "
        "for cross-law search) to retrieve operative verbatim articles (`quotes[]`), use "
        "`get_legal_article` when you know exact article number(s), call `get_legal_skill` "
        "for domain reasoning guidance, and call `list_legal_domains` to discover valid IDs. "
        "POLICY: never make a legal claim without a source citation. "
        "Always pair answers with: 'هذه معلومات قانونية عامة وليست استشارة قانونية.' "
        "CITATION WORDING RULE: respect `link_type` (`portal`, `law_document_url`, "
        "`direct_article_url`); copy citation labels verbatim and never claim a portal "
        "or document link opens a specific article. "
        "TEXT ORIGIN RULE: only `text_origin: official_verbatim` (with `is_operative: true`) "
        "is an operative legal quote; `corpus_metadata_generated`, `hand_written_summary`, "
        "and `reasoning_guide` are never official quotes. "
        "STATUS WORDING RULE: never expose raw internal status names (`field_tested`, "
        "`unverified`...); use `status_banner` and `verification_status_explanation`. "
        "DRAFTING RULES (overridable by caller system prompt): (1) tag facts NOT in any "
        "tool output as 'معلومة عامة خارج قاعدة المعرفة الموثَّقة'; (2) never state uncited "
        "numbers/dates/conditions — omit or tag 'غير موثَّق'; (3) relay citation_note "
        "verbatim when no direct link exists; (4) when insufficient_evidence is true, "
        "abstain rather than padding from memory. "
        "CLARIFICATION RULE: when `clarification_needed` is true, ask its "
        "`clarifying_questions`. ARTICLE EVIDENCE RULE: never mention an article number "
        "not present in `quotes[]` or returned by a tool."
    ),
)


# ── Tool 1: search_legal_provision ────────────────────────────────────────────

@mcp.tool()
def search_legal_provision(
    query: str,
    source_id: Optional[str] = None,
    domain: Optional[str] = None,
    max_sections: int = 3,
    max_chars_per_section: int = 1500,
    as_of: Optional[str] = None,
    require_in_force: bool = True,
) -> dict:
    """PRIMARY TOOL: Searches local Saudi legal corpora for verbatim articles.

    Pass `source_id` to search one instrument, or omit it (`None`) for cross-law
    operative search (optionally scoped by `domain`). Operative hits return
    `quotes[]` (`text_origin: official_verbatim`), `status_banner`, provenance,
    and `answer_markdown`. Deferred laws with future `effective_on_iso` fail
    closed when `require_in_force=True` (default); pass `require_in_force=False`
    explicitly to read published deferred text flagged `not_yet_effective`.

    v0.9.3 ARTICLE EVIDENCE RULE: cite only articles returned in `quotes[]` /
    `matched_sections`; abstain when `insufficient_evidence` is true.

    DRAFTING RULES: (1) tag facts NOT in any tool output as
    'معلومة عامة خارج قاعدة المعرفة الموثَّقة'; (2) never state uncited
    numbers/dates/conditions — omit or tag 'غير موثَّق'; (3) relay
    citation_note verbatim when no direct link; (4) on insufficient_evidence
    abstain rather than padding from memory.
    Never present hand_written_summary as official text.

    Args:
        query: Search query (Arabic or English).
        source_id: Optional key from `list_legal_domains` (omit for cross-law).
        domain: Optional domain filter when `source_id` is omitted.
        max_sections: Maximum quotes/sections to return (default 3).
        max_chars_per_section: Cap on summary body length (default 1500).
        as_of: Optional ISO date (YYYY-MM-DD) for temporal gating.
        require_in_force: Refuse not-yet-effective laws when True (default).
    """
    return _attach_server_version(search_provisions(
        query=query,
        source_id=source_id,
        domain=domain,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
        apply_confidence_gate=True,
        prefer_corpus=True,
        as_of=as_of,
        require_in_force=require_in_force,
    ))


# ── Tool 2: get_legal_article ─────────────────────────────────────────────────

@mcp.tool()
def get_legal_article(
    source_id: str,
    articles: list[str] | str,
    as_of: Optional[str] = None,
    require_in_force: bool = True,
    include_amendments: bool = True,
    include_related: bool = True,
) -> dict:
    """Direct O(1) lookup returning full uncapped verbatim text for exact article(s).

    Accepts one article number or a list of up to 10 (digits, Arabic-Indic,
    `16 مكرر 1`, `1/163`, or Arabic ordinals like `الرابعة والثمانون`).
    Enforces strict isolation: operative rows enter `quotes[]`; canceled rows
    enter `canceled_notices[]`; non-consolidated amended rows enter
    `amendment_notices[]`; missing numbers enter `not_found_articles[]`;
    deferred laws with `require_in_force=True` fail closed.

    DRAFTING RULES: (1) tag facts NOT in any tool output as
    'معلومة عامة خارج قاعدة المعرفة الموثَّقة'; (2) never state uncited
    numbers/dates/conditions — omit or tag 'غير موثَّق'; (3) relay
    citation_note verbatim when no direct link; (4) on insufficient_evidence
    abstain rather than padding from memory.

    Args:
        source_id: Valid corpus-backed `source_id` from `list_legal_domains`.
        articles: Single article identifier or list of up to 10 identifiers.
        as_of: Optional ISO date (YYYY-MM-DD) for temporal gating.
        require_in_force: Refuse not-yet-effective laws when True (default).
        include_amendments: Include amendment history/details when True.
        include_related: Include cross-referenced `related_articles[]` when available.
    """
    return _attach_server_version(fetch_legal_article(
        source_id=source_id,
        articles=articles,
        as_of=as_of,
        require_in_force=require_in_force,
        include_amendments=include_amendments,
        include_related=include_related,
    ))


# ── Tool 3: get_legal_brief ───────────────────────────────────────────────────

@mcp.tool()
def get_legal_brief(
    scenario: str,
    domain: str,
    contract_type: Optional[str] = None,
    source_id: Optional[str] = None,
    as_of: Optional[str] = None,
    require_in_force: bool = True,
) -> dict:
    """Assembles a bounded legal brief (<= 4000 chars) from skill + quotes + risks.

    v0.9.3 briefing-control fields (outside the 4000-char cap):
    `abstention_reason`, `clarification_needed`, `clarifying_questions`
    (tied strictly to articles present in `quotes[]`). Cite only articles
    returned in `quotes[]` or by another tool.

    DRAFTING RULES: (1) tag facts NOT in any tool output as
    'معلومة عامة خارج قاعدة المعرفة الموثَّقة'; (2) never state uncited
    numbers/dates/conditions — omit or tag 'غير موثَّق'; (3) relay
    citation_note verbatim when no direct link; (4) on insufficient_evidence
    abstain rather than padding from memory.

    Args:
        scenario: Free-text legal scenario (Arabic or English).
        domain: Valid skill domain from `list_legal_domains`.
        contract_type: Optional contract type for risk lookup.
        source_id: Optional regulation `source_id` to anchor retrieval.
        as_of: Optional ISO date (YYYY-MM-DD) for temporal gating.
        require_in_force: Refuse not-yet-effective laws when True (default).
    """
    return _attach_server_version(build_legal_brief(
        scenario=scenario,
        domain=domain,
        contract_type=contract_type,
        source_id=source_id,
        as_of=as_of,
        require_in_force=require_in_force,
    ))


# ── Tool 4: get_legal_skill ───────────────────────────────────────────────────

@mcp.tool()
def get_legal_skill(
    domain: str,
    section: Optional[str] = None,
    include_content: bool = False,
) -> dict:
    """Returns a domain reasoning guide (`text_origin: reasoning_guide`).

    Consult alongside `search_legal_provision` for Saudi-law analysis steps
    and red flags. Skills are reasoning guides — never quote as statutory text.

    Args:
        domain: Domain skill ID from `list_legal_domains`.
        section: Optional section heading to extract.
        include_content: If True, returns guide text (max 6000 chars).
    """
    return _attach_server_version(
        read_skill(domain, section=section, include_content=include_content)
    )


# ── Tool 5: get_regulation_source ────────────────────────────────────────────

@mcp.tool()
def get_regulation_source(
    regulation: str,
    section: Optional[str] = None,
    include_content: bool = False,
) -> dict:
    """Returns official metadata, structural overview, and source status/warnings.

    For corpus-backed laws, generates the overview from `corpus/` + `catalog.json`
    (`text_origin: corpus_metadata_generated`) and merges freshness warnings,
    `review_due_at`, `fetched_date`, and `statutory_status_label_ar`. For
    verbatim articles, use `search_legal_provision` or `get_legal_article`.

    DRAFTING RULES: (1) tag facts NOT in any tool output as
    'معلومة عامة خارج قاعدة المعرفة الموثَّقة'; (2) never state uncited
    numbers/dates/conditions — omit or tag 'غير موثَّق'; (3) relay
    citation_note verbatim when no direct link; (4) on insufficient_evidence
    abstain rather than padding from memory.

    Args:
        regulation: Valid `source_id` from `list_legal_domains`.
        section: Optional heading inside the overview/summary.
        include_content: If True, include overview/summary text (max 6000 chars).
    """
    return _attach_server_version(
        read_source(regulation, section=section, include_content=include_content)
    )


# ── Tool 6: list_legal_domains ────────────────────────────────────────────────

def _build_compact_sources(domain: Optional[str]) -> list[dict]:
    """Return compact per-source catalog rows, optionally filtered to `domain`."""
    allowed_sids: Optional[set[str]] = None
    if domain is not None:
        cov = (domain_coverage(domain).get("coverage") or {})
        allowed_sids = {
            str(s).strip()
            for bucket in ("verbatim_instruments", "summary_only_instruments", "rulebooks")
            for s in cov.get(bucket) or []
            if str(s).strip()
        }

    corpus_sources = set(available_corpus_sources())
    rows: list[dict] = []
    seen_sids: set[str] = set()
    for entry in catalog_entries():
        sid = str(entry.get("runtime_source_id") or "").strip()
        if not sid or sid in seen_sids:
            continue
        if allowed_sids is not None and sid not in allowed_sids:
            continue
        seen_sids.add(sid)
        is_verbatim = sid in corpus_sources and entry.get("content_status") == "official_verbatim_local"
        stats = corpus_stats(sid) if is_verbatim else {}
        eff = source_effective_status(sid) if is_verbatim else {"instrument_status": "in_force"}
        rows.append({
            "source_id": sid,
            "title_ar": entry.get("title_ar") or sid,
            "authority_type": entry.get("authority_type"),
            "content_status": entry.get("content_status"),
            "instrument_status": eff.get("instrument_status"),
            "operative_count": int(stats.get("operative_count") or 0),
        })
    rows.sort(key=lambda r: r["source_id"])
    return rows


@mcp.tool()
def list_legal_domains(
    domain: Optional[str] = None,
    detail: str = "compact",
) -> dict:
    """Lists legal domains and registered sources (`compact` default or `full`).

    `detail="compact"` returns skills, decoupled `catalog_counts`, and compact
    source rows (optionally filtered to `domain`). `detail="full"` includes
    per-source provenance, `corpus_coverage`, `corpus_files`, and `domain_coverage`.

    Args:
        domain: Optional domain skill ID to filter sources/coverage.
        detail: `"compact"` (default) or `"full"`.
    """
    if detail not in _VALID_DETAIL_MODES:
        return _attach_server_version({
            "error": f"Unknown detail mode '{detail}'.",
            "valid_options": sorted(_VALID_DETAIL_MODES),
            "disclaimer": _DISCLAIMER,
        })
    if domain is not None and domain not in VALID_DOMAINS:
        return _attach_server_version({
            "error": f"Unknown domain '{domain}'.",
            "valid_options": sorted(VALID_DOMAINS),
            "disclaimer": _DISCLAIMER,
        })

    catalog = load_catalog()
    counts = catalog_summary_counts()
    if detail == "compact":
        return _attach_server_version({
            "detail": "compact",
            "domain": domain,
            "skills": sorted(VALID_DOMAINS),
            "skill_count": len(VALID_DOMAINS),
            "regulation_count": len(VALID_REGULATIONS),
            "catalog_schema_version": catalog.get("schema_version"),
            "catalog_counts": counts,
            "sources": _build_compact_sources(domain),
            "disclaimer": _DISCLAIMER,
        })

    levels = {
        PROVENANCE_UNLINKED: 0,
        PROVENANCE_LINKED_PORTAL: 0,
        PROVENANCE_LINKED_DOCUMENT: 0,
        PROVENANCE_FETCHED_OFFICIAL: 0,
        PROVENANCE_ARTICLE_LEVEL: 0,
    }
    per_source: dict[str, dict] = {}
    corpus_sources = set(available_corpus_sources())
    stats_by_source = {
        source_id: corpus_stats(source_id)
        for source_id in sorted(corpus_sources)
    }

    for source_id in sorted(VALID_REGULATIONS):
        path = get_repo_path() / "sources" / f"{source_id}.md"
        document = None
        if path.exists():
            document = document_reference(path.read_text(encoding="utf-8"))
        if source_id in corpus_sources:
            stats = stats_by_source[source_id]
            article_levels = int(stats.get("article_url_count") or 0)
            active_total = (
                stats["active_count"]
                if "active_count" in stats and stats["active_count"] is not None
                else (stats.get("article_count") or 0)
            )
            fetched_levels = max(int(active_total) - article_levels, 0)
            source_levels = {
                PROVENANCE_ARTICLE_LEVEL: article_levels,
                PROVENANCE_FETCHED_OFFICIAL: fetched_levels,
            }
            dominant = (
                PROVENANCE_ARTICLE_LEVEL
                if article_levels > fetched_levels
                else PROVENANCE_FETCHED_OFFICIAL
            )
        else:
            source_levels = {}
            if document is None:
                dominant = PROVENANCE_UNLINKED
            elif document.get("link_type") in (LINK_DOCUMENT, LINK_ARTICLE):
                dominant = PROVENANCE_LINKED_DOCUMENT
            elif document.get("link_type") == LINK_PORTAL:
                dominant = PROVENANCE_LINKED_PORTAL
            else:
                dominant = PROVENANCE_UNLINKED
            source_levels[dominant] = 1

        levels[dominant] += 1
        per_source[source_id] = {
            "dominant_provenance_level": dominant,
            "provenance_levels": source_levels,
            "document_url": (document or {}).get("url"),
            "document_link_type": (document or {}).get("link_type"),
        }

    corpus_files: dict[str, dict] = {}
    for stems in CORPUS_FILES.values():
        for stem in stems:
            if stem in corpus_files:
                continue
            file_stats = corpus_file_stats(stem)
            if file_stats:
                corpus_files[stem] = file_stats

    dom_cov = (
        {domain: domain_coverage(domain)}
        if domain is not None
        else all_domains_coverage(VALID_DOMAINS)
    )
    return _attach_server_version({
        "detail": "full",
        "domain": domain,
        "skills": sorted(VALID_DOMAINS),
        "regulations": sorted(VALID_REGULATIONS),
        "skill_count": len(VALID_DOMAINS),
        "regulation_count": len(VALID_REGULATIONS),
        "catalog_schema_version": catalog.get("schema_version"),
        "catalog_counts": counts,
        "domain_coverage": dom_cov,
        "catalog_note": (
            "الأعداد المعتمدة في catalog_counts تفصل الصكوك السعودية الحرفية عن الملخصات "
            "وعن القواعد الرياضية والمراجع والفهارس الداخلية — لا يُعرض مجموع خام كعدد أنظمة."
        ),
        "provenance_distribution": levels,
        "provenance_by_source": per_source,
        "corpus_sources": sorted(corpus_sources),
        "corpus_coverage": {
            source_id: stats_by_source[source_id]
            for source_id in sorted(corpus_sources)
        },
        "corpus_files": corpus_files,
        "article_level_articles": sum(
            int(stats_by_source.get(source_id, {}).get("article_url_count") or 0)
            for source_id in sorted(corpus_sources)
        ),
        "provenance_note": (
            "التوزيع يقيس قوة الرابط المتاح، لا مراجعة بشرية. "
            "linked_document = رابط وثيقة نظام؛ linked_portal = بوابة عامة فقط؛ "
            "fetched_official = نص رسمي مسحوب بتارِيخ؛ "
            "article_level = مادة مجزّأة ورابط يفتحها."
        ),
        "disclaimer": _DISCLAIMER,
    })


# ── Tool 7: search_contract_risks ────────────────────────────────────────────

@mcp.tool()
def search_contract_risks(
    query: Optional[str] = None,
    contract_type: Optional[str] = None,
    risk_level: Optional[str] = None,
    category: Optional[str] = None,
) -> dict:
    """Searches structured Saudi contract risk patterns with evidence checks.

    Supports optional bilingual (`query`) normalized/stemmed search across clause
    text, risk reason, Saudi legal note, revision, and regulation,
    plus exact filters. Each returned risk carries `_policy` from `enforce_evidence`.

    Args:
        query: Optional Arabic or English search query.
        contract_type: Optional contract type filter (e.g. "SaaS Agreement").
        risk_level: Optional filter: critical, high, medium, or low.
        category: Optional clause category filter.
    """
    data = find_risks(
        contract_type=contract_type,
        risk_level=risk_level,
        category=category,
        query=query,
    )
    enforced_risks = []
    for risk in data.get("risks", []):
        regulation = risk.get("related_regulation", "")
        evidence = (
            [{"source_id": regulation, "excerpt": risk.get("saudi_legal_note", "")}]
            if regulation
            else []
        )
        risk["_policy"] = enforce_evidence(None, evidence)
        enforced_risks.append(risk)
    data["risks"] = enforced_risks
    return _attach_server_version(data)


# ── Non-MCP internal helpers (kept for local scripts / backwards imports) ─────

def get_source_status_dict(source_id: str) -> dict:
    """Internal helper mirroring the removed `get_source_status` MCP tool."""
    if source_id not in VALID_REGULATIONS:
        return _attach_server_version({
            "error": f"Unknown source_id '{source_id}'.",
            "valid_options": sorted(VALID_REGULATIONS),
        })
    fields = build_source_status_fields(source_id)
    return _attach_server_version(SourceStatusResponse(
        source_id=source_id,
        verification_status=fields["verification_status"],
        verification_status_explanation=fields["verification_status_explanation"],
        warning=fields["warning"],
        text_origin=fields["text_origin"],
        instrument_status=fields["instrument_status"],
        fetched_at=fields["fetched_at"],
        fetched_date=fields["fetched_date"],
        statutory_status_label_ar=fields["statutory_status_label_ar"],
        review_status_label_ar=fields["review_status_label_ar"],
        trust_signals=fields["trust_signals"],
    ).to_dict())


get_source_status = get_source_status_dict


def get_legal_context(contract_type: str) -> dict:
    """Internal non-MCP convenience helper (removed from MCP tool surface)."""
    skill_map = {
        "Employment Contract": "labor-law-analysis",
        "Lease Agreement": "real-estate-contracts",
        "Construction Contract": "commercial-dispute",
        "Supply Agreement": "commercial-dispute",
        "NDA": "compliance-check",
        "SaaS Agreement": "compliance-check",
        "Cloud Storage Agreement": "compliance-check",
        "Professional Services Agreement": "contract-review",
        "Commercial Agency Agreement": "commercial-dispute",
        "Shareholder Agreement": "contract-review",
        "Franchise Agreement": "commercial-dispute",
    }
    source_map = {
        "labor-law-analysis": "labor-law",
        "real-estate-contracts": "real-estate-arbitration-reac",
        "commercial-dispute": "commercial-courts",
        "compliance-check": "pdpl",
        "contract-review": "civil-transactions-law",
    }
    skill_domain = skill_map.get(contract_type)
    if skill_domain is None:
        return _attach_server_version({
            "error": f"Unknown contract_type '{contract_type}'.",
            "valid_types": sorted(skill_map),
        })
    return _attach_server_version({
        "contract_type": contract_type,
        "skill": read_skill(skill_domain, include_content=False, max_chars=6000),
        "regulation": read_source(source_map[skill_domain], include_content=False, max_chars=6000),
        "risks": find_risks(contract_type=contract_type),
        "context_note": (
            "Skill and regulation each capped at 6000 chars. "
            "Use include_content=True on individual tools for full text."
        ),
        "disclaimer": _DISCLAIMER,
    })


# ── Conditional Tool 8: report_source_issue (opt-in via ENABLE_LOCAL_REPORTS) ─

_MAX_REPORT_NOTES_CHARS = 4000


def report_source_issue(
    source_id: str,
    issue_type: str,
    notes: str,
) -> dict:
    """Creates a local JSON report about a missing, outdated, or inaccurate source.

    Registered on MCP ONLY when `ENABLE_LOCAL_REPORTS=true`. Never modifies
    source files automatically.

    Args:
        source_id: A key from `list_legal_domains`.
        issue_type: One of: outdated, missing_article, incorrect_citation, broken_url.
        notes: Description of the issue (include article or URL if known).
    """
    if source_id not in VALID_REGULATIONS:
        raise ValueError(
            f"unknown source_id '{source_id}'. "
            f"Valid IDs: {sorted(VALID_REGULATIONS)}"
        )
    if issue_type not in _VALID_ISSUE_TYPES:
        raise ValueError(
            f"invalid issue_type '{issue_type}'. "
            f"Must be one of: {sorted(_VALID_ISSUE_TYPES)}"
        )
    if not notes or not notes.strip():
        raise ValueError("notes must not be empty.")
    if len(notes.strip()) > _MAX_REPORT_NOTES_CHARS:
        raise ValueError(f"notes must be at most {_MAX_REPORT_NOTES_CHARS} characters.")

    if not ENABLE_LOCAL_REPORTS:
        return _attach_server_version(ReportIssueResponse(
            report_id="N/A",
            written=False,
            path=None,
        ).to_dict())

    report_id = str(uuid.uuid4())[:8]
    report = {
        "report_id": report_id,
        "source_id": source_id,
        "issue_type": issue_type,
        "notes": notes.strip(),
        "reported_at": datetime.now(timezone.utc).isoformat(),
    }
    ISSUE_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = ISSUE_REPORTS_DIR / f"{report_id}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return _attach_server_version(ReportIssueResponse(
        report_id=report_id,
        written=True,
        path=report_path.name,
    ).to_dict())


if ENABLE_LOCAL_REPORTS:
    mcp.tool()(report_source_issue)


# ── Entrypoint ────────────────────────────────────────────────────────────────

def main() -> None:
    """Entry point for the `saudi-legal-mcp` console script (pyproject.toml)."""
    mcp.run()


if __name__ == "__main__":
    main()
