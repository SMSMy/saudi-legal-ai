"""
server.py — Saudi Legal AI MCP Server (v0.8.6)
Pure local retrieval for any MCP client. No external API calls, no LLM keys.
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

from saudi_legal_mcp.tools.skills import read_skill, VALID_DOMAINS
from saudi_legal_mcp.tools.sources import read_source, VALID_REGULATIONS
from saudi_legal_mcp.tools.search import find_risks
from saudi_legal_mcp.tools.reasoning import search_legal_provision as search_provisions, build_legal_brief
from saudi_legal_mcp.tools.manifests import read_manifest
from saudi_legal_mcp.tools.policy import enforce_evidence
from saudi_legal_mcp.tools.schemas import SourceStatusResponse, ReportIssueResponse, human_status
from saudi_legal_mcp.tools.provenance import (
    LINK_ARTICLE,
    LINK_DOCUMENT,
    LINK_PORTAL,
    PROVENANCE_FETCHED_OFFICIAL,
    PROVENANCE_ARTICLE_LEVEL,
    PROVENANCE_LINKED_DOCUMENT,
    PROVENANCE_LINKED_PORTAL,
    PROVENANCE_UNLINKED,
    document_reference,
)
from saudi_legal_mcp.tools.catalog import (
    all_domains_coverage,
    catalog_summary_counts,
    load_catalog,
)
from saudi_legal_mcp.tools.corpus import (
    CORPUS_FILES,
    available_corpus_sources,
    corpus_file_stats,
    corpus_stats,
)
from saudi_legal_mcp.tools import get_repo_path

# ── Configuration ────────────────────────────────────────────────────────────────────────────────
# Uses get_repo_path() from tools/__init__.py:
# Priority 1: REPO_PATH env var (local dev / custom data override)
# Priority 2: importlib.resources — works after pip install (no env var needed)
REPO_PATH = get_repo_path()

# Docker/env-var support for report_source_issue (v0.4 will add volumes)
ISSUE_REPORTS_DIR = Path(os.environ.get("ISSUE_REPORTS_DIR", str(REPO_PATH / "issues")))
ENABLE_LOCAL_REPORTS = os.environ.get("ENABLE_LOCAL_REPORTS", "false").lower() == "true"

# Freshness warning threshold (days before review_due_at triggers a warning)
REVIEW_DUE_WARNING_DAYS = 30


def _attach_server_version(result: dict) -> dict:
    """Attach the running package version so clients can verify the loaded build."""
    if isinstance(result, dict):
        result.setdefault("server_version", __version__)
    return result

# Valid issue types for report_source_issue
_VALID_ISSUE_TYPES = frozenset({
    "outdated", "missing_article", "incorrect_citation", "broken_url",
})

# ── MCP server ────────────────────────────────────────────────────────────────
mcp = FastMCP(
    "Saudi Legal AI Framework",
    instructions=(
        f"Saudi Legal AI MCP Server v{__version__}. "
        "Offline Saudi legal knowledge retrieval server for any MCP client or agent. "
        "All tools return structured JSON from local Saudi statutory corpora and guides — "
        "no external LLM calls, no network access, no API keys. "
        "DEFAULT WORKFLOW: start with `search_legal_provision` to retrieve verbatim "
        "operative articles (`quotes[]`), call `get_legal_skill` when domain reasoning "
        "guidance is needed, and call `list_legal_domains` to discover valid `source_id`s. "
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
        "`clarifying_questions`; on `abstention_reason` "
        "`out_of_scope_no_legal_relevance`, abstain and ask for clarification. "
        "ARTICLE EVIDENCE RULE: never mention an article number not present "
        "in `quotes[]` (or returned by a tool). "
        "Ref: prompts/answer-drafting-discipline.md."
    ),
)


# ── Tool 1: get_legal_skill ───────────────────────────────────────────────────

@mcp.tool()
def get_legal_skill(
    domain: str,
    section: Optional[str] = None,
    include_content: bool = False,
) -> dict:
    """Returns a domain reasoning guide (`text_origin: reasoning_guide`).

    Consult alongside `search_legal_provision` when you need Saudi-law analysis
    steps, red flags, or structuring guidance. Skills are reasoning guides —
    never quote them as statutory text.

    Args:
        domain:          Domain skill ID (e.g. "labor-law-analysis",
                         "commercial-dispute", "contract-review"). Call
                         `list_legal_domains` for the full list.
        section:         Optional section heading to extract (e.g. "المخاطر الشائعة").
        include_content: If True, returns guide text (capped at 6000 chars).
                         Default False returns metadata only.
    """
    return _attach_server_version(
        read_skill(domain, section=section, include_content=include_content)
    )


# ── Tool 2: get_regulation_source ────────────────────────────────────────────

@mcp.tool()
def get_regulation_source(
    regulation: str,
    section: Optional[str] = None,
    include_content: bool = False,
) -> dict:
    """Returns official metadata and structural overview for a regulation.

    Single-source-of-truth: for corpus-backed Saudi laws, returns official
    metadata, document URL(s), corpus stats, paired instruments, temporal
    routing rules, and (with `include_content=True`) a corpus-generated
    overview (`text_origin: corpus_metadata_generated`) rather than stale
    summaries. For verbatim article quotes, ALWAYS use `search_legal_provision`.
    Non-corpus sources return `text_origin: hand_written_summary`.

    DRAFTING RULES (verified delivery channel): (1) tag facts NOT present
    in any tool output as 'معلومة عامة خارج قاعدة المعرفة الموثَّقة';
    (2) never state uncited numbers/dates/legal conditions — omit or tag
    'غير موثَّق'; (3) relay citation_note verbatim when no direct link;
    (4) on insufficient_evidence prefer abstention, never pad with your
    own knowledge.

    Args:
        regulation:      Valid `source_id` (e.g. "labor-law", "pdpl"). Call
                         `list_legal_domains` for all valid IDs.
        section:         Optional heading inside the overview/summary.
        include_content: If True, include overview/summary text (max 6000 chars);
                         default False returns metadata only.
    """
    return _attach_server_version(
        read_source(regulation, section=section, include_content=include_content)
    )


# ── Tool 3: get_legal_context ─────────────────────────────────────────────────

@mcp.tool()
def get_legal_context(contract_type: str) -> dict:
    """Convenience bundle for contract review: skill metadata + regulation
    metadata + known Saudi contract risk patterns.

    For verbatim statutory articles supporting a risk flag, follow up with
    `search_legal_provision`.

    Args:
        contract_type: One of: Employment Contract, Lease Agreement,
                       Construction Contract, Supply Agreement, NDA,
                       SaaS Agreement, Cloud Storage Agreement,
                       Professional Services Agreement,
                       Commercial Agency Agreement, Shareholder Agreement,
                       Franchise Agreement
    """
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

    skill = read_skill(skill_domain, include_content=False, max_chars=6000)
    source = read_source(source_map[skill_domain], include_content=False, max_chars=6000)
    risks = find_risks(contract_type=contract_type)  # returns dict directly (v0.3)

    return _attach_server_version({
        "contract_type": contract_type,
        "skill": skill,
        "regulation": source,
        "risks": risks,
        "context_note": (
            "Skill and regulation each capped at 6000 chars. "
            "Use include_content=True on individual tools for full text."
        ),
        "disclaimer": "هذه معلومات قانونية عامة وليست استشارة قانونية.",
    })


# ── Tool 4: search_contract_risks ────────────────────────────────────────────

@mcp.tool()
def search_contract_risks(
    contract_type: Optional[str] = None,
    risk_level: Optional[str] = None,
    category: Optional[str] = None,
) -> dict:
    """Returns structured risk data from the Saudi contract risk dataset.

    Read-only tabular data describing known legal risk patterns in Saudi
    contracts. Each record contains: risk_level, category, clause_text,
    risk_reason, saudi_legal_note, recommended_revision, related_regulation,
    requires_escalation. Evidence is required for each flag (policy enforced).

    Args:
        contract_type: Optional filter. One of: Employment Contract, Lease Agreement,
                       NDA, SaaS Agreement, Construction Contract, Supply Agreement,
                       Professional Services Agreement, Commercial Agency Agreement,
                       Shareholder Agreement, Franchise Agreement, Cloud Storage Agreement
        risk_level:    Optional filter. One of: critical, high, medium, low
        category:      Optional filter. One of: Employment & Labor, Saudization,
                       Termination, Liability, Data Protection & Privacy,
                       Jurisdiction & Dispute Resolution, Governing Law,
                       Payment Terms, Confidentiality, Intellectual Property,
                       Force Majeure, Warranties, Indemnification, Corporate Governance
    """
    data = find_risks(contract_type, risk_level, category)  # returns dict directly (v0.3)

    # Policy enforcement: each risk must have related_regulation as evidence
    enforced_risks = []
    for risk in data.get("risks", []):
        regulation = risk.get("related_regulation", "")
        evidence = [{"source_id": regulation, "excerpt": risk.get("saudi_legal_note", "")}] if regulation else []
        policy_result = enforce_evidence(None, evidence)
        risk["_policy"] = policy_result
        enforced_risks.append(risk)

    data["risks"] = enforced_risks
    return _attach_server_version(data)


# ── Tool 5: list_legal_domains ────────────────────────────────────────────────

@mcp.tool()
def list_legal_domains() -> dict:
    """Lists legal domains and regulation sources with their provenance mix.

    `verified_count` is intentionally gone.  It measured a human-review gate
    that is not a release condition.  The distribution below reports what each
    source actually has: a document link, a portal link only, or no link.
    """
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
            # A source is classified by its dominant evidence, not by its
            # best three articles.  Labor is fetched_official, not article_level.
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

    catalog = load_catalog()
    corpus_files: dict[str, dict] = {}
    for stems in CORPUS_FILES.values():
        for stem in stems:
            if stem in corpus_files:
                continue
            file_stats = corpus_file_stats(stem)
            if file_stats:
                corpus_files[stem] = file_stats
    return _attach_server_version({
        "skills": sorted(VALID_DOMAINS),
        "regulations": sorted(VALID_REGULATIONS),
        "skill_count": len(VALID_DOMAINS),
        "regulation_count": len(VALID_REGULATIONS),
        "catalog_schema_version": catalog.get("schema_version"),
        "catalog_counts": catalog_summary_counts(),
        "domain_coverage": all_domains_coverage(VALID_DOMAINS),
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
        # Per-file breakdown to avoid the ambiguous pdpl=81 single number:
        # pdpl is 43, pdpl-exec-regulations is 38.  Retrieval still merges
        # both files under source_id=pdpl (see CORPUS_FILES); only the stats
        # are split here for honest display.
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
        "disclaimer": "هذه معلومات قانونية عامة وليست استشارة قانونية.",
    })


# ── Tool 6: get_source_status ─────────────────────────────────────────────────

@mcp.tool()
def get_source_status(source_id: str) -> dict:
    """Returns unified source status separating statutory text status (verbatim
    official corpus + fetch date + operative status) from human legal-review
    status (`verification_status`), plus any freshness warnings.

    Args:
        source_id: A key from VALID_REGULATIONS (e.g. "labor-law", "pdpl").
    """
    if source_id not in VALID_REGULATIONS:
        return _attach_server_version({
            "error": f"Unknown source_id '{source_id}'.",
            "valid_options": sorted(VALID_REGULATIONS),
        })

    from saudi_legal_mcp.tools.catalog import allows_verbatim_quotes, source_authority_type
    from saudi_legal_mcp.tools.corpus import corpus_stats, has_corpus, source_effective_status
    from saudi_legal_mcp.tools.provenance import (
        TEXT_ORIGIN_HAND_WRITTEN,
        TEXT_ORIGIN_OFFICIAL,
        build_trust_signals,
        review_status_label_ar,
    )

    manifest = read_manifest(source_id)
    verification_status = (
        manifest.get("verification_status", "unverified") if manifest else "unverified"
    )
    review_due_at_str = manifest.get("review_due_at") if manifest else None

    corpus_backed = has_corpus(source_id) and allows_verbatim_quotes(source_id)
    auth_type = source_authority_type(source_id)
    stats = corpus_stats(source_id) if corpus_backed else {}
    inst_info = source_effective_status(source_id) if corpus_backed else {
        "instrument_status": "in_force",
        "not_yet_effective": False,
        "effective_on_iso": None,
    }
    _eff_iso_raw = inst_info.get("effective_on_iso")
    effective_on_iso_val: Optional[str] = (
        str(_eff_iso_raw) if _eff_iso_raw is not None else None
    )
    _inst_status_raw = inst_info.get("instrument_status")
    instrument_status_val: Optional[str] = (
        str(_inst_status_raw) if _inst_status_raw is not None else None
    )
    fetched_at = stats.get("fetched_at") if corpus_backed else None
    fetched_date = (str(fetched_at)[:10] if fetched_at else None) or None
    text_origin = TEXT_ORIGIN_OFFICIAL if corpus_backed else TEXT_ORIGIN_HAND_WRITTEN

    if corpus_backed and inst_info.get("not_yet_effective"):
        statutory_code = "not_yet_effective"
        eff_iso = inst_info.get("effective_on_iso") or "تاريخ لاحق"
        statutory_label = f"⏳ نص رسمي منشور — لم يدخل حيّز النفاذ بعد (النفاذ: {eff_iso})"
    elif corpus_backed:
        statutory_code = "official_operative"
        op_cnt = stats.get("operative_count", 0)
        tot_cnt = stats.get("article_count", 0)
        statutory_label = f"✅ نص رسمي نافذ — مسحوب حرفياً ({op_cnt}/{tot_cnt} مادة نافذة)"
    elif auth_type in ("private_rulebook", "institutional_rules"):
        statutory_code = "private_rulebook"
        statutory_label = "📘 لائحة رياضية/خاصة — ملخص إرشادي وليس نظاماً سعودياً"
    else:
        statutory_code = "summary_only"
        statutory_label = "📝 ملخص إرشادي مكتوب يدوياً — ليس نصاً رسمياً حرفياً"

    review_label = review_status_label_ar(verification_status)
    trust = build_trust_signals(
        statutory_status_code=statutory_code,
        statutory_status_label_ar=statutory_label,
        text_origin=text_origin,
        verification_status=verification_status,
        fetched_at=fetched_at,
        effective_on_iso=effective_on_iso_val,
        instrument_status=instrument_status_val,
        source_id=source_id,
    )

    if manifest is None:
        return _attach_server_version(SourceStatusResponse(
            source_id=source_id,
            verification_status="unverified",
            verification_status_explanation=human_status("unverified"),
            warning="Manifest not yet generated. Run scripts/generate_manifests.py.",
            text_origin=text_origin,
            instrument_status=instrument_status_val,
            fetched_at=fetched_at,
            fetched_date=fetched_date,
            statutory_status_label_ar=statutory_label,
            review_status_label_ar=review_label,
            trust_signals=trust,
        ).to_dict())

    # Build warning — plain Arabic only, never raw internal terms
    # (v0.4.9: 'field_tested' must not appear in user-facing text)
    warning_parts = []
    date_note = f" (تاريخ السحب: {fetched_date})" if fetched_date else ""

    if corpus_backed:
        if verification_status == "field_tested":
            warning_parts.append(
                f"المصدر '{source_id}' نصه مسحوب حرفياً من المصدر الرسمي{date_note} "
                "وجُرِّب تقنياً، لكنه لم يُراجع من محامٍ مرخّص بعد — حالة النص "
                "النظامية مستقلة عن المراجعة القانونية البشرية."
            )
        elif verification_status != "verified":
            warning_parts.append(
                f"المصدر '{source_id}' نصه مسحوب حرفياً من المصدر الرسمي{date_note}، "
                "لكنه لم يُراجع من محامٍ مرخّص بعد — حالة النص النظامية مستقلة "
                "عن المراجعة القانونية البشرية، ويُوصى بالتحقق من عدم صدور تعديلات لاحقة."
            )
    else:
        if verification_status == "field_tested":
            warning_parts.append(
                f"المصدر '{source_id}' جُرِّب تقنياً ونجح في الاختبارات الآلية، "
                "لكنه لم يُراجع من محامٍ مرخّص بعد — استخدمه للتوجيه العام فقط."
            )
        elif verification_status != "verified":
            warning_parts.append(
                f"المصدر '{source_id}' لم يُراجع بعد — لا تستخدمه في إجابة جازمة."
            )

    # Only check freshness if review_due_at is explicitly set (not None)
    # Never raise exception on None — all current sources have review_due_at=null
    if review_due_at_str is not None:
        try:
            review_due = datetime.fromisoformat(review_due_at_str.replace("Z", "+00:00"))
            days_until_due = (review_due - datetime.now(timezone.utc)).days
            if days_until_due <= REVIEW_DUE_WARNING_DAYS:
                warning_parts.append(
                    f"موعد المراجعة ({review_due_at_str}) "
                    f"يقترب خلال {max(days_until_due, 0)} يوماً."
                )
        except (ValueError, TypeError):
            warning_parts.append(f"قيمة review_due_at غير صالحة: {review_due_at_str!r}")

    return _attach_server_version(SourceStatusResponse(
        source_id=source_id,
        verification_status=verification_status,
        verification_status_explanation=human_status(verification_status),
        warning=" | ".join(warning_parts) if warning_parts else None,
        text_origin=text_origin,
        instrument_status=instrument_status_val,
        fetched_at=fetched_at,
        fetched_date=fetched_date,
        statutory_status_label_ar=statutory_label,
        review_status_label_ar=review_label,
        trust_signals=trust,
    ).to_dict())


# ── Tool 7: report_source_issue ───────────────────────────────────────────────

@mcp.tool()
def report_source_issue(
    source_id: str,
    issue_type: str,
    notes: str,
) -> dict:
    """Creates a local JSON report about a missing, outdated, or inaccurate source.

    Does NOT modify any source file automatically. Requires ENABLE_LOCAL_REPORTS=true
    environment variable to write anything — disabled by default.

    Args:
        source_id:  A key from VALID_REGULATIONS.
        issue_type: One of: outdated, missing_article, incorrect_citation, broken_url
        notes:      Description of the issue. Include the specific article or URL if known.
    """
    # ── Validation always runs first, regardless of ENABLE_LOCAL_REPORTS ─────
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

    # ── Only after validation: check if writing is enabled ───────────────────
    if not ENABLE_LOCAL_REPORTS:
        return _attach_server_version(ReportIssueResponse(
            report_id="N/A",
            written=False,
            path=None,
        ).to_dict())

    # Write the report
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
        path=str(report_path),
    ).to_dict())


# ── Tool 8: find_legal_provision (v0.4.6 — was dead code, now registered) ─────

@mcp.tool()
def search_legal_provision(
    query: str,
    source_id: str,
    max_sections: int = 3,
    max_chars_per_section: int = 1500,
    require_in_force: bool = True,
) -> dict:
    """PRIMARY TOOL: Searches the Saudi legal corpus for verbatim provisions.

    Corpus-first: for corpus-backed sources the verbatim operative articles
    are searched first. A hit returns `quotes[]` with
    `text_origin: official_verbatim`, the article number, the document
    (and article link where BOE exposes one), `fetched_at`, `status_banner`,
    and `answer_markdown`. When an instrument has a future `effective_on_iso`
    (not yet in force), `require_in_force=True` (the default) fails closed
    with `insufficient_evidence: true` and `quotes: []` so deferred 2027 laws
    are never returned as current law unless the caller explicitly passes
    `require_in_force=False` (which returns published text explicitly flagged
    `not_yet_effective: true` and `is_operative: false`). When no local corpus
    exists, the hand-written summary is searched and explicitly marked
    `hand_written_summary`.

    The legacy confidence gate (0.7) still applies to SUMMARY sections only —
    it is a relative keyword score, not a probability.  Verbatim articles are
    never discarded for scoring below 0.7.

    The response includes:
      - status_banner: upfront Arabic status header (operative / not yet effective / amended / canceled / summary / rulebook)
      - quotes: official verbatim articles (the only place for legal quotes)
      - matched_sections: the same quotes (or summary sections) with citations
      - related_instruments / temporal_routing: paired statute/exec-reg links and dual-regime cutoffs
      - provenance / provenance_level / fetched_at / as_of
      - answer_markdown: ready-to-paste status banner + quote + link + date + disclaimer
      - excluded_low_confidence_count: summary sections dropped by the gate
      - insufficient_evidence: true when nothing usable was found
      - placeholder_warning: set when summary sections contain [يحتاج تحقق]

    v0.8.6 ARTICLE NUMBER EVIDENCE RULE: cite only articles actually returned
    in `quotes[]` / `matched_sections`; never mention an article number that
    was not returned by a tool. When `insufficient_evidence` is true, abstain
    and relay the status banner instead of answering from memory.

    DRAFTING RULES (verified delivery channel): (1) tag facts NOT present
    in any tool output as 'معلومة عامة خارج قاعدة المعرفة الموثَّقة';
    (2) never state uncited numbers/dates/legal conditions — omit or tag
    'غير موثَّق'; (3) relay citation_note verbatim when no direct link;
    (4) on insufficient_evidence prefer abstention, never pad with your
    own knowledge. Never present hand_written_summary as the official text.

    Args:
        query:      Search query (Arabic or English).
        source_id:  A key from VALID_REGULATIONS (e.g. "labor-law", "pdpl").
        max_sections: Maximum sections to return (default 3).
        max_chars_per_section: Cap on returned summary body length (default 1500).
        require_in_force: If True (default), refuse instruments whose effective_on_iso is in the future; set False explicitly to retrieve published deferred texts flagged not_yet_effective.
    """
    return _attach_server_version(search_provisions(
        query=query,
        source_id=source_id,
        max_sections=max_sections,
        max_chars_per_section=max_chars_per_section,
        apply_confidence_gate=True,
        prefer_corpus=True,
        require_in_force=require_in_force,
    ))


# ── Tool 9: build_legal_brief (v0.4.6 — was dead code, now registered) ────────

@mcp.tool()
def get_legal_brief(
    scenario: str,
    domain: str,
    contract_type: Optional[str] = None,
    source_id: Optional[str] = None,
) -> dict:
    """Assembles a structured legal brief from skill + provisions + risks.

    Orchestrator tool: retrieves the domain skill, searches the regulation
    source for matching provisions, and pulls known contract risks — then
    assembles them into a single capped brief (max 4000 chars).

    When the verbatim corpus answers, the brief carries the official quote
    (`text_origin: official_verbatim`) and its document link, not a summary row.

    Evidence policy:
      - insufficient_evidence: true when no usable evidence is found
      - placeholder_dominated: when ALL retrieved sections are placeholder
        text, the brief is withheld (insufficient_evidence: true)
      - placeholder_warning: attached when partial placeholder text exists

    v0.8.6 briefing-control fields (independent JSON fields — never consume
    the 4000-char brief cap and never drop any quote):
      - abstention_reason: e.g. "out_of_scope_no_legal_relevance" — abstain
        and ask for clarification instead of answering from memory.
      - clarification_needed / clarifying_questions: procedural questions
        tied ONLY to articles present in `quotes[]`. Ask them before final
        advice. ARTICLE NUMBER EVIDENCE RULE: never mention any article
        number that is not present in `quotes[]` or not returned by a tool.

    DRAFTING RULES (verified delivery channel): (1) tag facts NOT present
    in any tool output as 'معلومة عامة خارج قاعدة المعرفة الموثَّقة';
    (2) never state uncited numbers/dates/legal conditions — omit or tag
    'غير موثَّق'; (3) relay citation_note verbatim when no direct link;
    (4) on insufficient_evidence prefer abstention, never pad with your
    own knowledge.

    Args:
        scenario:      Free-text legal scenario (Arabic or English).
        domain:        A key from VALID_DOMAINS (e.g. "labor-law-analysis").
        contract_type: Optional contract type for risk lookup (e.g. "SaaS Agreement").
        source_id:     Optional regulation key from VALID_REGULATIONS.
    """
    return _attach_server_version(build_legal_brief(
        scenario=scenario,
        domain=domain,
        contract_type=contract_type,
        source_id=source_id,
    ))


# ── Entrypoint ────────────────────────────────────────────────────────────────────────────────

def main() -> None:
    """Entry point for the `saudi-legal-mcp` console script (pyproject.toml)."""
    mcp.run()


if __name__ == "__main__":
    main()
