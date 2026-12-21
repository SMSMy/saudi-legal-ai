"""
sources.py — Saudi Legal AI MCP Server
Trusted source registry with validation before registration.

Wave 1 changes (2026-11-23):
  - citations are classified honestly: portal / law_document_url /
    direct_article_url.  A LawDetails page is a DOCUMENT, never a portal.
  - a section whose own body has no link falls back to the source document
    reference (when one is already present in the source file).  It never
    fabricates a link and never silently falls back to a whole-file portal
    list without saying so.
  - every response carries `text_origin`, `provenance_level`, `fetched_at`
    (None when unknown), `answer_markdown`, and `disclaimer`.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from saudi_legal_mcp.tools import get_repo_path
from saudi_legal_mcp.tools.provenance import (
    DISCLAIMER,
    PROVENANCE_FETCHED_OFFICIAL,
    PROVENANCE_UNLINKED,
    TEXT_ORIGIN_CORPUS_METADATA,
    TEXT_ORIGIN_HAND_WRITTEN,
    TEXT_ORIGIN_OFFICIAL,
    best_provenance_level,
    build_answer_markdown,
    build_freshness_summary,
    build_status_banner,
    build_trust_signals,
    citation,
    citations_for_document,
    document_reference,
    provenance_envelope,
    review_status_label_ar,
    sanitize_user_facing_text,
    truncate_clean_markdown,
)
from saudi_legal_mcp.tools.schemas import human_status

# ---------------------------------------------------------------------------
# Validation guard — runs before any file is accepted into VALID_REGULATIONS
# ---------------------------------------------------------------------------

def validate_before_register(filepath: Path) -> tuple[bool, str]:
    """Verify a source file is safe to register.

    Checks:
    1. File is non-empty.
    2. Content is valid UTF-8.
    3. Contains at least one Markdown H1 heading (# …).

    Returns:
        (True, "") on success.
        (False, reason) on failure — caller must NOT register the file.
    """
    try:
        text = filepath.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return False, f"encoding error: {exc}"
    except OSError as exc:
        return False, f"cannot read file: {exc}"

    if not text.strip():
        return False, "file is empty"

    has_h1 = any(
        line.startswith("# ") or line == "#"
        for line in text.splitlines()
    )
    if not has_h1:
        return False, "no Markdown H1 heading found"

    return True, ""


# ---------------------------------------------------------------------------
# VALID_REGULATIONS — derived dynamically from `catalog.json` (single source
# of truth); every entry corresponds to a validated `runtime_source_id`.
# ---------------------------------------------------------------------------

def _build_valid_regulations() -> set[str]:
    from saudi_legal_mcp.tools.catalog import catalog_entries

    return {
        str(entry["runtime_source_id"]).strip()
        for entry in catalog_entries()
        if str(entry.get("runtime_source_id") or "").strip()
    }


VALID_REGULATIONS: set[str] = _build_valid_regulations()

# Legal fields that must NEVER be auto-populated — require human verification
_LEGAL_FIELDS = frozenset({
    "official_url", "publisher", "royal_decree",
    "effective_date", "status",
})


# ---------------------------------------------------------------------------
# Core read function (graduated interface — step 4 of implementation plan)
# ---------------------------------------------------------------------------

# Freshness warning threshold (days before review_due_at triggers a warning)
REVIEW_DUE_WARNING_DAYS = 30


def build_source_status_fields(source_id: str) -> dict:
    """Compute unified source status fields separating statutory text status
    from human legal-review status, plus plain-Arabic freshness warnings.

    Shared by `read_source()` (exposed via `get_regulation_source`) and the
    internal non-MCP `get_source_status()` helper.
    """
    from saudi_legal_mcp.tools.catalog import allows_verbatim_quotes, source_authority_type
    from saudi_legal_mcp.tools.corpus import corpus_stats, has_corpus, source_effective_status
    from saudi_legal_mcp.tools.manifests import read_manifest

    manifest = read_manifest(source_id)
    verification_status = (
        manifest.get("verification_status", "unverified") if manifest else "unverified"
    )
    review_due_at_str = manifest.get("review_due_at") if manifest else None

    corpus_backed = has_corpus(source_id) and allows_verbatim_quotes(source_id)
    auth_type = source_authority_type(source_id)
    stats = corpus_stats(source_id) if corpus_backed else {}
    inst_info = (
        source_effective_status(source_id)
        if corpus_backed
        else {
            "instrument_status": "in_force",
            "not_yet_effective": False,
            "effective_on_iso": None,
        }
    )
    eff_iso_raw = inst_info.get("effective_on_iso")
    effective_on_iso_val: Optional[str] = (
        str(eff_iso_raw) if eff_iso_raw is not None else None
    )
    inst_status_raw = inst_info.get("instrument_status")
    instrument_status_val: Optional[str] = (
        str(inst_status_raw) if inst_status_raw is not None else None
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
        return {
            "source_id": source_id,
            "verification_status": "unverified",
            "verification_status_explanation": human_status("unverified"),
            "review_due_at": None,
            "warning": "Manifest not yet generated. Run scripts/generate_manifests.py.",
            "text_origin": text_origin,
            "instrument_status": instrument_status_val,
            "fetched_at": fetched_at,
            "fetched_date": fetched_date,
            "statutory_status_label_ar": statutory_label,
            "review_status_label_ar": review_label,
            "trust_signals": trust,
        }

    # Build warning — plain Arabic only, never raw internal terms
    # ('field_tested' / 'unverified' must not appear in user-facing text).
    warning_parts: list[str] = []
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

    if review_due_at_str is not None:
        try:
            review_due = datetime.fromisoformat(str(review_due_at_str).replace("Z", "+00:00"))
            days_until_due = (review_due - datetime.now(timezone.utc)).days
            if days_until_due <= REVIEW_DUE_WARNING_DAYS:
                warning_parts.append(
                    f"موعد المراجعة ({review_due_at_str}) "
                    f"يقترب خلال {max(days_until_due, 0)} يوماً."
                )
        except (ValueError, TypeError):
            warning_parts.append(f"قيمة review_due_at غير صالحة: {review_due_at_str!r}")

    return {
        "source_id": source_id,
        "verification_status": verification_status,
        "verification_status_explanation": human_status(verification_status),
        "review_due_at": review_due_at_str,
        "warning": " | ".join(warning_parts) if warning_parts else None,
        "text_origin": text_origin,
        "instrument_status": instrument_status_val,
        "fetched_at": fetched_at,
        "fetched_date": fetched_date,
        "statutory_status_label_ar": statutory_label,
        "review_status_label_ar": review_label,
        "trust_signals": trust,
    }


def _corpus_doc_citations(corpora: list[dict]) -> list[dict]:
    """Build deduplicated official document citations from corpus metadata."""
    out: list[dict] = []
    seen: set[str] = set()
    for corpus in corpora:
        url = (corpus.get("document_url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(citation(url, title=corpus.get("title_ar")))
    return out


def _build_corpus_overview_markdown(
    regulation: str,
    corpora: list[dict],
    stats: dict,
    inst_status: dict,
    related: list[dict],
    temporal: list[dict],
    coverage_gaps: Optional[list[dict]] = None,
) -> str:
    """Generate a clean, single-source-of-truth structural overview strictly
    from the official fetched corpus JSON and unified catalog — never from
    stale hand-written Markdown summaries (zero hand-typed article numbers,
    zero `[يحتاج تحقق]` placeholders)."""
    primary = corpora[0] if corpora else {}
    title_ar = primary.get("title_ar") or regulation
    lines: list[str] = [f"# {title_ar} (`{regulation}`)", ""]

    lines.append("## البيانات الرسمية (مُولَّدة من المتن المسحوب)")
    for idx, corpus in enumerate(corpora):
        if len(corpora) > 1:
            lines.append(f"### الوثيقة {idx + 1}: {corpus.get('title_ar') or corpus.get('law')}")
        if corpus.get("instrument"):
            lines.append(f"- **أداة الإصدار:** {corpus['instrument']}")
        if corpus.get("publisher"):
            lines.append(f"- **الجهة الناشرة:** {corpus['publisher']}")
        if corpus.get("document_url"):
            lines.append(f"- **الرابط الرسمي للوثيقة:** {corpus['document_url']}")
        if corpus.get("fetched_at"):
            lines.append(f"- **تاريخ سحب المتن:** {str(corpus['fetched_at'])[:10]}")
        if corpus.get("published_at"):
            lines.append(f"- **تاريخ النشر:** {corpus['published_at']}")
        eff = corpus.get("effective_on_iso") or (
            inst_status.get("effective_on_iso") if idx == 0 else None
        )
        if eff:
            lines.append(f"- **تاريخ النفاذ:** {eff}")
        if corpus.get("effective_note"):
            lines.append(f"- **ملاحظة النفاذ:** {corpus['effective_note']}")

    status_code = inst_status.get("instrument_status", "in_force")
    if status_code == "not_yet_effective":
        eff_iso = inst_status.get("effective_on_iso") or "غير محدد"
        status_label = f"منشور رسمياً ولم يدخل حيّز النفاذ بعد (النفاذ المتوقع: {eff_iso})"
    elif status_code == "superseded":
        status_label = "ملغى أو مستبدل — للعلم التاريخي فقط"
    else:
        status_label = "نافذ حاليًا"
    lines.append(f"- **حالة النفاذ على مستوى النظام:** {status_label}")
    lines.append("")

    lines.append("## إحصاءات المتن الرسمي المسحوب")
    lines.append(f"- **إجمالي المواد المسحوبة:** {stats.get('article_count', 0)}")
    lines.append(f"- **المواد النافذة القابلة للاقتباس الحرفي الآن:** {stats.get('operative_count', 0)}")
    if stats.get("upcoming_count", 0) > 0:
        lines.append(f"- **مواد منشورة بانتظار دخول النفاذ:** {stats['upcoming_count']}")
    non_op_amended = max(
        0,
        stats.get("active_count", 0)
        - stats.get("operative_count", 0)
        - stats.get("upcoming_count", 0),
    )
    if non_op_amended > 0:
        lines.append(
            f"- **مواد معدّلة بنص أساسي غير موحّد (تُعرض بسجل التعديل الرسمي فقط):** {non_op_amended}"
        )
    if stats.get("canceled_count", 0) > 0:
        lines.append(f"- **مواد ملغاة معزولة عن الاسترجاع النافذ:** {stats['canceled_count']}")
    lines.append(
        f"- **طريقة الاقتباس الموثّق:** استخدم الأداة "
        f"`search_legal_provision(query=..., source_id='{regulation}')` "
        "للوصول إلى النص الحرفي الرسمي لأي مادة."
    )
    lines.append("")

    chapters: list[str] = []
    seen_ch: set[str] = set()
    for corpus in corpora:
        for art in corpus.get("articles", []):
            ch = (art.get("chapter") or "").strip()
            if ch and ch not in seen_ch:
                seen_ch.add(ch)
                chapters.append(ch)
    if chapters:
        lines.append("## الفهرس الهيكلي للأبواب والفصول")
        for ch in chapters:
            lines.append(f"- {ch}")
        lines.append("")

    if related:
        lines.append("## الأنظمة واللوائح المرتبطة")
        for item in related:
            sid = item.get("runtime_source_id") or item.get("document_id")
            rel_title = item.get("title_ar") or sid
            note = item.get("note_ar") or ""
            suffix = f" — {note}" if note else ""
            lines.append(f"- **{rel_title}** (`{sid}`){suffix}")
        lines.append("")

    if temporal:
        lines.append("## قواعد التوجيه الزمني")
        for rule in temporal:
            title = (rule.get("title_ar") or rule.get("rule_id") or "").strip()
            cutoff = (rule.get("cutoff_iso") or "").strip()
            guide = (rule.get("rule_ar") or rule.get("guidance_ar") or "").strip()
            if title and cutoff:
                prefix = f"**{title}** (تاريخ الفصل `{cutoff}`): "
            elif title:
                prefix = f"**{title}**: "
            elif cutoff:
                prefix = f"تاريخ الفصل `{cutoff}`: "
            else:
                prefix = ""
            lines.append(f"- {prefix}{guide}")
        lines.append("")

    if coverage_gaps:
        lines.append("## فجوات التغطية المعروفة (نصوص مرتبطة غير مسحوبة محليًا)")
        for gap in coverage_gaps:
            gid = gap.get("gap_id") or ""
            g_title = gap.get("title_ar") or gid
            g_note = (gap.get("note") or "").strip()
            lines.append(
                f"- **{g_title}** (`{gid}`): {g_note}" if g_note else f"- **{g_title}** (`{gid}`)"
            )
        lines.append("")

    return "\n".join(lines).strip()


def _read_corpus_source_overview(
    regulation: str,
    *,
    verification_status: str,
    section: Optional[str],
    include_content: bool,
    max_chars: int,
) -> dict:
    """Single-source-of-truth view for corpus-backed instruments.

    Never serves stale hand-written Markdown summaries (`sources/<id>.md`)
    when an official verbatim corpus exists.  Returns official metadata,
    official document URL(s), corpus statistics, paired instruments, temporal
    routing rules, and — when `include_content=True` — an auto-generated
    structural overview built exclusively from `corpus/` + `catalog.json`.
    """
    from saudi_legal_mcp.tools.catalog import (
        coverage_gaps_for_source,
        paired_instruments,
        temporal_routing_rules,
    )
    from saudi_legal_mcp.tools.corpus import (
        corpus_stats,
        load_source_corpora,
        source_effective_status,
    )

    from saudi_legal_mcp.tools._notices import (
        _enrich_related_instruments,
        _insert_before_disclaimer,
        _render_context_guidance_markdown,
    )

    corpora = load_source_corpora(regulation)
    stats = corpus_stats(regulation)
    inst_status = source_effective_status(regulation)
    related = _enrich_related_instruments(paired_instruments(regulation))
    temporal = temporal_routing_rules(regulation)
    coverage_gaps = coverage_gaps_for_source(regulation)
    doc_citations = _corpus_doc_citations(corpora)

    primary_doc: Optional[dict] = None
    if doc_citations:
        first = doc_citations[0]
        primary_doc = {
            "url": first["url"],
            "link_type": first["link_type"],
            "is_deep_link": first["is_deep_link"],
            "label": first["label"],
            "title": corpora[0].get("title_ar") if corpora else None,
        }

    full_overview = _build_corpus_overview_markdown(
        regulation, corpora, stats, inst_status, related, temporal, coverage_gaps=coverage_gaps
    )

    content: Optional[str] = None
    content_truncated = False
    sections_index: Optional[list[str]] = None
    legacy_summary_suppressed = False

    if section:
        raw_section = _extract_section(full_overview, section, None)
        if raw_section is not None:
            content_truncated = len(raw_section) > max_chars
            content = (
                truncate_clean_markdown(raw_section, max_chars)
                if content_truncated
                else raw_section
            )
            if content_truncated:
                sections_index = _extract_headings(full_overview)
        else:
            content = None
            legacy_summary_suppressed = True
        citations = doc_citations
    elif include_content:
        if len(full_overview) > max_chars:
            content = truncate_clean_markdown(full_overview, max_chars)
            content_truncated = True
            sections_index = _extract_headings(full_overview)
        else:
            content = full_overview
        citations = doc_citations
    else:
        citations = []

    fetched_at = stats.get("fetched_at")
    provenance_level = PROVENANCE_FETCHED_OFFICIAL if citations else PROVENANCE_UNLINKED

    if inst_status["not_yet_effective"]:
        banner = build_status_banner(
            code="not_yet_effective",
            effective_on_iso=inst_status["effective_on_iso"],
            fetched_at=fetched_at,
            verification_status=verification_status,
        )
    else:
        banner = build_status_banner(
            code="official_operative",
            fetched_at=fetched_at,
            note_ar=(
                "بطاقة تعريف وفهرس هيكلي مُولَّد من المتن الرسمي المسحوب — "
                "للاقتباس الحرفي من مادة محددة استخدم search_legal_provision"
            ),
            verification_status=verification_status,
        )

    trust = build_trust_signals(
        statutory_status_code=banner["code"],
        statutory_status_label_ar=banner["label_ar"],
        text_origin=TEXT_ORIGIN_OFFICIAL,
        verification_status=verification_status,
        fetched_at=fetched_at,
        effective_on_iso=inst_status["effective_on_iso"],
        instrument_status=inst_status["instrument_status"],
        source_id=regulation,
    )
    freshness = build_freshness_summary([
        {
            "source_id": regulation,
            "title_ar": corpora[0].get("title_ar") if corpora else regulation,
            "text_origin": TEXT_ORIGIN_OFFICIAL,
            "instrument_status": inst_status["instrument_status"],
            "fetched_at": fetched_at,
            "verification_status": verification_status,
            "quotes_count": 0,
            "document_url": primary_doc["url"] if primary_doc else None,
        }
    ])

    if legacy_summary_suppressed:
        retrieval_hint = (
            f"تم إيقاف عرض الملخص اليدوي القديم لهذا النظام حفاظاً على مصدر حقيقة واحد. "
            f"للبحث عن «{section}» واقتباس النص الرسمي الحرفي، استخدم "
            f"search_legal_provision(query='{section}', source_id='{regulation}')."
        )
        answer_body = retrieval_hint
    elif not include_content and not section:
        retrieval_hint = (
            f"للاقتباس الحرفي الموثّق استخدم search_legal_provision(query=..., source_id='{regulation}'). "
            "ولعرض البطاقة التعريفية والفهرس الهيكلي المُولَّد من المتن الرسمي مرّر include_content=True."
        )
        answer_body = None
    else:
        retrieval_hint = (
            f"للاقتباس الحرفي الموثّق من مادة محددة استخدم "
            f"search_legal_provision(query=..., source_id='{regulation}')."
        )
        answer_body = content

    answer_core = build_answer_markdown(
        title=f"{regulation}" + (f" — {section}" if section else ""),
        content=answer_body,
        citations=citations,
        text_origin=TEXT_ORIGIN_CORPUS_METADATA,
        provenance_level=provenance_level,
        fetched_at=fetched_at,
        citation_note=None,
    )
    if coverage_gaps and not (answer_body and "فجوات التغطية المعروفة" in answer_body):
        gap_md = _render_context_guidance_markdown([], [], coverage_gaps)
        answer_core = _insert_before_disclaimer(answer_core, gap_md)
    answer_core = _insert_before_disclaimer(answer_core, trust["summary_markdown"])
    answer = sanitize_user_facing_text(f"{banner['markdown']}\n\n{answer_core}")

    status_fields = build_source_status_fields(regulation)
    primary_sha = corpora[0].get("content_sha256") if corpora else None
    return {
        "source_id": regulation,
        "verification_status": verification_status,
        "verification_status_explanation": human_status(verification_status),
        "review_status_label_ar": review_status_label_ar(verification_status),
        "review_due_at": status_fields["review_due_at"],
        "warning": status_fields["warning"],
        "fetched_date": status_fields["fetched_date"],
        "statutory_status_label_ar": status_fields["statutory_status_label_ar"],
        "trust_signals": trust,
        "freshness_summary": freshness,
        "single_source_of_truth": "verbatim_corpus",
        "preferred_tool": "search_legal_provision",
        "legacy_summary_suppressed": legacy_summary_suppressed,
        "content": content,
        "content_available": True,
        "content_truncated": content_truncated,
        "sections_index": sections_index,
        "retrieval_hint": retrieval_hint,
        "citations": citations,
        "citation_note": None,
        "text_origin": TEXT_ORIGIN_CORPUS_METADATA,
        "provenance_level": provenance_level,
        "fetched_at": fetched_at,
        "corpus_stats": stats,
        "instrument_status": inst_status["instrument_status"],
        "not_yet_effective": inst_status["not_yet_effective"],
        "effective_on_iso": inst_status["effective_on_iso"],
        "related_instruments": related,
        "temporal_routing": temporal,
        "coverage_gaps": coverage_gaps,
        "status_banner": banner,
        "provenance": provenance_envelope(
            citations,
            fetched_at=fetched_at,
            sha256=primary_sha,
            freshness="fetched_official",
            citation_note=None,
        ),
        "source_document": primary_doc,
        "answer_markdown": answer,
        "quotes": [],
        "commentary": [],
        "disclaimer": DISCLAIMER,
    }


def read_source(
    regulation: str,
    section: Optional[str] = None,
    include_content: bool = False,
    max_chars: int = 6000,
    *,
    allow_legacy_summary: bool = False,
) -> dict:
    """Return structured information about an official Saudi regulation.

    Single-source-of-truth contract (v0.7 Phase 2):
      - When an official verbatim corpus exists for `regulation` (and
        `allow_legacy_summary` is False), returns official metadata, official
        document URL(s), corpus statistics, paired instruments, temporal
        routing, and (when `include_content=True`) a clean structural overview
        generated directly from `corpus/` + `catalog.json` — NEVER the stale
        hand-written Markdown summary file.
      - When no verbatim corpus exists (summary-only sources, private
        rulebooks, or reference indices), returns the labelled hand-written
        summary (`text_origin: "hand_written_summary"`).

    Article-level verbatim quotes live in `corpus/` and are served by
    `search_legal_provision`.

    Args:
        regulation:           A key from VALID_REGULATIONS.
        section:              Optional section hint. For corpus-backed laws,
                              searches the generated structural overview and
                              directs article/topic queries to
                              `search_legal_provision`.
        include_content:      When True, includes overview/summary content
                              (capped at max_chars). Default False.
        max_chars:            Maximum characters of content to return
                              (default 6000).
        allow_legacy_summary: Internal opt-in for backwards-compatible tests
                              explicitly inspecting legacy summary files.
                              Not exposed on the MCP tool surface.

    Returns:
        dict matching SourceResponse schema (see schemas.py).
    """
    if regulation not in VALID_REGULATIONS:
        return {
            "error": f"Unknown regulation '{regulation}'.",
            "did_you_mean": suggest_regulation(regulation or ""),
            "valid_options": sorted(VALID_REGULATIONS),
            "disclaimer": DISCLAIMER,
        }

    from saudi_legal_mcp.tools.catalog import (
        allows_verbatim_quotes,
        paired_instruments,
        source_authority_type,
        temporal_routing_rules,
    )
    from saudi_legal_mcp.tools.corpus import has_corpus

    # Load manifest if available (populated in step 3)
    manifest = _load_manifest(regulation)
    verification_status = manifest.get("verification_status", "unverified") if manifest else "unverified"

    corpus_backed = has_corpus(regulation) and allows_verbatim_quotes(regulation)
    if corpus_backed and not allow_legacy_summary:
        return _read_corpus_source_overview(
            regulation,
            verification_status=verification_status,
            section=section,
            include_content=include_content,
            max_chars=max_chars,
        )

    source_path: Path = get_repo_path() / "sources" / f"{regulation}.md"
    if not source_path.exists():
        return {
            "error": f"Source file not found: {source_path.name}",
            "source_id": regulation,
            "disclaimer": DISCLAIMER,
        }

    full_text = source_path.read_text(encoding="utf-8")
    document = document_reference(full_text)

    content: Optional[str] = None
    content_truncated = False

    if section:
        raw_section = _extract_section(full_text, section, None)
        if raw_section is not None:
            content_truncated = len(raw_section) > max_chars
            content = (
                truncate_clean_markdown(raw_section, max_chars)
                if content_truncated
                else raw_section
            )
    elif include_content:
        if len(full_text) > max_chars:
            content = truncate_clean_markdown(full_text, max_chars)
            content_truncated = True
        else:
            content = full_text

    sections_index: Optional[list[str]] = None
    if content_truncated:
        sections_index = _extract_headings(full_text)

    # Citations are scope-bound to the retrieved content.  If the section has
    # no link of its own, the source's document reference is attached with an
    # honest "opens the document, not this section" label.
    citations: list[dict] = _extract_links(content, document=document) if content else []

    citation_note: Optional[str] = None
    if content and not citations:
        citation_note = (
            "لا رابط مباشر متاح لهذا القسم تحديداً، ولا توجد وثيقة نظام معرّفة "
            "لهذا المصدر — تحقق من النص الرسمي عبر بوابة هيئة الخبراء "
            "(boe.gov.sa) بنفسك."
        )
    elif content and not any(
        c.get("link_type") in ("law_document_url", "direct_article_url")
        for c in citations
    ):
        citation_note = (
            "الرابط المتاح لهذا القسم بوابة عامة فقط، ولا يفتح المادة أو القسم "
            "مباشرة. ابحث داخل البوابة للوصول للنص الدقيق."
        )

    from saudi_legal_mcp.tools._notices import (
        _enrich_related_instruments,
        _insert_before_disclaimer,
        _render_context_guidance_markdown,
    )
    from saudi_legal_mcp.tools.catalog import coverage_gaps_for_source

    auth_type = source_authority_type(regulation)
    banner_code = (
        "private_rulebook"
        if auth_type in ("private_rulebook", "institutional_rules")
        else "summary_only"
    )
    banner = build_status_banner(
        code=banner_code,
        verification_status=verification_status,
    )
    trust = build_trust_signals(
        statutory_status_code=banner["code"],
        statutory_status_label_ar=banner["label_ar"],
        text_origin=TEXT_ORIGIN_HAND_WRITTEN,
        verification_status=verification_status,
        fetched_at=None,
        effective_on_iso=None,
        instrument_status=None,
        source_id=regulation,
    )
    freshness = build_freshness_summary([
        {
            "source_id": regulation,
            "title_ar": regulation,
            "text_origin": TEXT_ORIGIN_HAND_WRITTEN,
            "instrument_status": "in_force",
            "fetched_at": None,
            "verification_status": verification_status,
            "quotes_count": 0,
            "document_url": document.get("url") if document else None,
        }
    ])

    provenance_level = best_provenance_level(citations)
    answer_core = build_answer_markdown(
        title=f"{regulation}" + (f" — {section}" if section else ""),
        content=content,
        citations=citations,
        text_origin=TEXT_ORIGIN_HAND_WRITTEN,
        provenance_level=provenance_level,
        fetched_at=None,
        citation_note=citation_note,
    )
    coverage_gaps = coverage_gaps_for_source(regulation)
    if coverage_gaps:
        gap_md = _render_context_guidance_markdown([], [], coverage_gaps)
        answer_core = _insert_before_disclaimer(answer_core, gap_md)
    answer_core = _insert_before_disclaimer(answer_core, trust["summary_markdown"])
    answer = sanitize_user_facing_text(f"{banner['markdown']}\n\n{answer_core}")

    status_fields = build_source_status_fields(regulation)
    return {
        "source_id": regulation,
        "verification_status": verification_status,
        "verification_status_explanation": human_status(verification_status),
        "review_status_label_ar": review_status_label_ar(verification_status),
        "review_due_at": status_fields["review_due_at"],
        "warning": status_fields["warning"],
        "fetched_date": status_fields["fetched_date"],
        "statutory_status_label_ar": status_fields["statutory_status_label_ar"],
        "trust_signals": trust,
        "freshness_summary": freshness,
        "single_source_of_truth": (
            "legacy_summary_override" if corpus_backed else "hand_written_summary"
        ),
        "preferred_tool": (
            "search_legal_provision" if corpus_backed else "get_regulation_source"
        ),
        "legacy_summary_suppressed": False,
        "content": content,
        "content_available": True,
        "content_truncated": content_truncated,
        "sections_index": sections_index,
        "retrieval_hint": (
            "استخدم section أو include_content=True عند الحاجة للنص الكامل."
            if not include_content and not section else None
        ),
        "citations": citations,
        "citation_note": citation_note,
        "text_origin": TEXT_ORIGIN_HAND_WRITTEN,
        "provenance_level": provenance_level,
        "fetched_at": None,
        "related_instruments": _enrich_related_instruments(paired_instruments(regulation)),
        "temporal_routing": temporal_routing_rules(regulation),
        "coverage_gaps": coverage_gaps,
        "status_banner": banner,
        "provenance": provenance_envelope(
            citations,
            fetched_at=None,
            # The manifest sha256 hashes this summary file, not the official
            # page.  Do not present it as a source-page fingerprint.
            sha256=None,
            freshness="unverified",
            citation_note=citation_note,
        ),
        "source_document": document,
        "answer_markdown": answer,
        "quotes": [],
        "commentary": [],
        "disclaimer": DISCLAIMER,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def suggest_regulation(value: str, *, limit: int = 3) -> list[str]:
    """Closest known source_ids for a typo, alias, or corpus-file stem.

    Covers mapping gaps such as the ``pdpl-exec-regulations`` FILE stem,
    which is not itself a registered source_id (retrieval merges that file
    under ``pdpl``).  A caller that passes the stem gets ``['pdpl']``
    instead of a dead-end error.  Pure stdlib difflib + prefix rule; no I/O.
    """
    import difflib

    candidates = sorted(VALID_REGULATIONS)
    suggestions = list(difflib.get_close_matches(value or "", candidates, n=limit, cutoff=0.6))
    lowered = (value or "").strip().lower()
    for candidate in candidates:
        if candidate in suggestions:
            continue
        if lowered.startswith(candidate.lower() + "-") or lowered.startswith(candidate.lower() + "_"):
            suggestions.append(candidate)
        if len(suggestions) >= limit:
            break
    return suggestions[:limit]


def _load_manifest(regulation: str) -> Optional[dict]:
    """Load the JSON manifest for a regulation if it exists."""
    manifest_path = (
        get_repo_path() / "sources" / "manifests" / f"{regulation}.json"
    )
    if not manifest_path.exists():
        return None
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _extract_links(text: str, document: Optional[dict] = None) -> list[dict]:
    """Extract official links from retrieved content (section-scoped).

    v0.4.8 — links come ONLY from the text passed in (the retrieved
    section or content), never from the whole file.

    Wave 1 (2026-11-23) — if the section body has no link, `document`
    (a document reference already present in the source file) is attached
    as a fallback.  The fallback label states explicitly that it opens the
    document, not the section.  If a portal link is present but no document
    link, the document is attached too.

    link_type values:
      - portal             → the authority's general gateway
      - law_document_url   → the law document itself
      - direct_article_url → a link proven to open the article
    """
    import re

    citations: list[dict] = []
    seen_urls: set[str] = set()

    def add(url: str, label: Optional[str] = None) -> None:
        url = url.strip().rstrip(").,;")
        if not url.startswith(("http://", "https://")):
            return
        if url in seen_urls:
            return
        seen_urls.add(url)
        citations.append(citation(url, label=label))

    for line in text.splitlines():
        # 1. table row: | **الرابط الرسمي** | URL |
        m = re.search(r"\|\s*\*\*الرابط الرسمي\*\*\s*\|\s*(https?://[^\s|]+)", line)
        if m:
            add(m.group(1))
            continue
        # 2. markdown link: [label](URL)  (may appear multiple per line)
        for m in re.finditer(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", line):
            add(m.group(2))
        # 3. bare URL in this line if not already handled by 1/2
        for m in re.finditer(r"https?://[^\s|)\]]+", line):
            add(m.group(0))

    # Attach the source's document reference when the section itself carries
    # no document/article link.  This is explicit, labelled, and deduplicated.
    if document:
        has_document = any(
            c.get("link_type") in ("law_document_url", "direct_article_url")
            for c in citations
        )
        if not has_document:
            for doc_citation in citations_for_document(document):
                if doc_citation["url"] not in seen_urls:
                    seen_urls.add(doc_citation["url"])
                    citations.append(doc_citation)

    return citations


def _extract_headings(text: str) -> list[str]:
    """Return all Markdown headings from text as a flat list.

    Used to populate sections_index when content is truncated,
    so the agent knows what sections exist and can request them
    explicitly via the section parameter.
    """
    headings: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            headings.append(stripped)
    return headings


def _extract_section(text: str, section: str, max_chars: Optional[int]) -> Optional[str]:
    """Return lines around a heading that matches section hint.

    v0.4.3+: prefers HEADING lines (Markdown #) so a body-line match can
    never swallow the rest of the file. Arabic definite-article (ال)
    aliasing matches 'المكافأة' ↔ 'مكافأة' (consistent with reasoning.py).
    Falls back to a body-line match bounded by the next heading (any level).
    """
    lines = text.splitlines()
    section_lower = section.strip().lower()

    # Build aliasing variants: original, stripped-ال, prepended-ال
    variants = {section_lower}
    if section_lower.startswith("ال") and len(section_lower) > 2:
        variants.add(section_lower[2:])
    else:
        variants.add("ال" + section_lower)

    def matches(line: str) -> bool:
        low = line.lower()
        return any(v in low for v in variants)

    # Pass 1: prefer a heading line (e.g. '### مكافأة نهاية الخدمة')
    start_idx: Optional[int] = None
    heading_level = 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#") and matches(line):
            start_idx = i
            heading_level = len(line) - len(line.lstrip("#"))
            break

    # Pass 2: fall back to a body line, bounded by the NEXT heading
    if start_idx is None:
        for i, line in enumerate(lines):
            if matches(line):
                start_idx = i
                heading_level = 0  # stop at the very next heading
                break

    if start_idx is None:
        return None

    # Collect until next heading of same-or-higher level (or the first
    # heading at all when the match started in body text).
    collected = [lines[start_idx]]
    for line in lines[start_idx + 1:]:
        if line.lstrip().startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            if heading_level == 0 or level <= heading_level:
                break
        collected.append(line)

    result = "\n".join(collected)
    if max_chars is not None and len(result) > max_chars:
        return truncate_clean_markdown(result, max_chars)
    return result
