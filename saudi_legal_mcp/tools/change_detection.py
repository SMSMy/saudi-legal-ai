"""
change_detection.py — Source-aware law-level and article-level change,
amendment, and cancellation detection (D-025 / D-026 / D-027 / D-028 / D-030).

Different official Saudi legal sources expose DIFFERENT signals for law and
article lifecycle transitions. This module makes those capabilities explicit
and provides a deterministic corpus snapshot diff engine:

  - `boe_law_details` (laws.boe.gov.sa):
      * Law-level: `.system_info` (`الحالة`: ساري/ملغي/غير ساري), issuance
        tools (Royal Decrees + Cabinet Resolutions + Viewer URLs), and
        superseding clauses (`يحل النظام محل...`).
      * Article-level: `.article_item` CSS classes (`changed-article`,
        `canceled-article`), `.popup-list` amendment history hash (catches new
        amendments even when base text and status stay unchanged), inline
        addition/cancellation markers, Viewer links, and normalized text diff.
  - `moj_gateway_json` (laws-gateway.moj.gov.sa / laws.moj.gov.sa):
      * Law-level: `statuteVersionId` (explicit revision token), `legalStatueName`
        (`ساري`/`ملغي`) + `legalStatus` (`Active`), `changeDecree`, and
        `statuteFlowHistoryDataList` chronological update entries.
      * Article-level: structured `legalStatusName` (`اصلية`/`معدلة`/`مضافة`/`ملغاة`),
        boolean `isCancelled`, `isChangePublished`, and per-article `decree` +
        `decreeDate`. Crucially, when MOJ sets `legalStatusName="معدلة"` with
        `isChangePublished=True`, MOJ's `text` already contains the published
        consolidated text (unlike BOE where `changed-article` holds stale base
        text), while `isCancelled=True` / `ملغاة` rows remain non-operative.
  - `uqn_gazette_html` (uqn.gov.sa):
      * Law-level: `/rssFeed/21` daily publication discovery (`highest_seen_id`
        + sequence-gap alert), publication date, effective-date & superseding
        clauses.
      * Article-level: full-text snapshot + normalized text diff. Explicitly
        declares `has_article_css_markers=False` and
        `can_detect_article_cancellation=False` (must cross-check BOE or
        subsequent UQN decrees).
  - `hrsd_pdf_regulation` (hrsd.gov.sa):
      * Law-level: official ministerial decision page link rotation
        (`/sites/default/files/YYYY-MM/...pdf`), HTTP `ETag`/`Last-Modified`/
        `Content-Length`, PDF `source_sha256`, and ministerial replacement
        decree metadata (e.g. Decision 115921 replacing Decision 70273).
      * Article-level: consolidated replacement PDF where canceled articles
        carry explicit `(ملغاة)` / `ملغاة` body text (e.g. Arts 36 & 37 in
        Labor Exec Regs 1446H), added articles use `مكرر` numbering, and
        substantive changes across editions are caught by `diff_corpora()`.
  - `watch_http_metadata` (evals/source-registry.json):
      * HTTP headers (`ETag`/`Last-Modified`/`Content-Length`/`final_url`) and
        retired-URL detection only — never proves or disproves an article edit.

Pure stdlib; zero network I/O.
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional

_DIACRITICS_AND_TATWEEL_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_WS_RE = re.compile(r"\s+")

DETECTION_PROFILES: dict[str, dict] = {
    "boe_law_details": {
        "source": "boe",
        "law_level_signals": [
            "system_info.law_status",
            "system_info.issuance_tools",
            "system_info.issued_at_and_published_at",
            "closing_superseding_clause",
        ],
        "article_level_signals": [
            "css_class:changed-article",
            "css_class:canceled-article",
            "popup_list.amendment_history_sha256",
            "popup_list.latest_full_article_repeal",
            "inline_addition_and_repeal_markers",
            "viewer_attachment_url",
            "normalized_text_diff",
        ],
        "has_law_status_header": True,
        "has_article_css_markers": True,
        "has_amendment_popups": True,
        "can_detect_article_cancellation": True,
        "can_detect_article_amendment": True,
        "can_detect_law_cancellation": True,
        "notes": (
            "BOE LawDetails exposes law-level status in .system_info and "
            "three distinct article cancellation channels: (1) canceled-article "
            "CSS class with popup=None (e.g. pleadings-law arts 101-158), "
            "(2) changed-article CSS class whose latest .popup-list op repeals/"
            "deletes the full article (e.g. pleadings-law arts 35, 212-217, "
            "221, 227-235; labor-law arts 149-150/156/195/197/203/205-208; "
            "pdpl art 32), and (3) standalone inline repeal text."
        ),
    },
    "moj_gateway_json": {
        "source": "moj",
        "law_level_signals": [
            "model.statuteVersionId",
            "model.legalStatueName_and_legalStatus",
            "model.changeDecree",
            "model.statuteFlowHistoryDataList",
            "model.issuanceDepartmentTool_and_validFromDate",
        ],
        "article_level_signals": [
            "node.isCancelled",
            "node.legalStatusName",
            "node.isChangePublished",
            "node.decree_and_decreeDate",
            "node.id_stable_key",
            "normalized_text_diff",
        ],
        "has_law_status_header": True,
        "has_article_css_markers": False,
        "has_amendment_popups": False,
        "has_structured_json_status": True,
        "amended_text_is_consolidated": True,
        "can_detect_article_cancellation": True,
        "can_detect_article_amendment": True,
        "can_detect_law_cancellation": True,
        "notes": (
            "MOJ Legislative Gateway JSON exposes statuteVersionId, changeDecree, "
            "and per-article boolean isCancelled + legalStatusName "
            "(اصلية/معدلة/مضافة/ملغاة) + isChangePublished + decree/decreeDate. "
            "Unlike BOE (where changed-article keeps stale base text), MOJ "
            "publishes consolidated operative text directly in node.text when "
            "isChangePublished=True and isCancelled=False."
        ),
    },
    "uqn_gazette_html": {
        "source": "uqn",
        "law_level_signals": [
            "uqn_rss_feed_21_discovery",
            "uqn_rss_sequence_gap_check",
            "published_at_header",
            "closing_superseding_clause",
            "closing_effective_date_clause",
        ],
        "article_level_signals": [
            "contiguous_article_numbering",
            "normalized_text_diff",
        ],
        "has_law_status_header": False,
        "has_article_css_markers": False,
        "has_amendment_popups": False,
        "can_detect_article_cancellation": False,
        "can_detect_article_amendment": False,
        "can_detect_law_cancellation": False,
        "notes": (
            "Umm Al-Qura Gazette publishes the authoritative initial text fast "
            "via RSS /rssFeed/21 before BOE indexes it, but does NOT expose "
            "BOE-style changed-article/canceled-article markers on historical "
            "pages; later amendments/cancellations require BOE cross-check or "
            "subsequent RSS decree ingestion."
        ),
    },
    "hrsd_pdf_regulation": {
        "source": "hrsd",
        "law_level_signals": [
            "hrsd_decision_page_pdf_url_rotation",
            "http_etag_last_modified_content_length",
            "pdf_source_sha256",
            "ministerial_replacement_decision",
        ],
        "article_level_signals": [
            "inline_canceled_marker",
            "mukarrar_article_numbering",
            "normalized_text_diff",
        ],
        "has_law_status_header": False,
        "has_article_css_markers": False,
        "has_amendment_popups": False,
        "has_structured_json_status": False,
        "amended_text_is_consolidated": True,
        "can_detect_article_cancellation": True,
        "can_detect_article_amendment": True,
        "can_detect_law_cancellation": False,
        "notes": (
            "HRSD publishes consolidated ministerial implementing-regulation "
            "PDFs (e.g. Decision 115921/1446H replacing 70273/1440H). Canceled "
            "articles are explicitly marked (ملغاة) inside the PDF body (Arts "
            "36-37), added articles carry مكرر numbering, and edition-to-edition "
            "edits are detected via PDF URL/ETag/source_sha256 + diff_corpora()."
        ),
    },
    "sdaia_pdf_statute": {
        "source": "sdaia",
        "law_level_signals": [
            "http_etag_last_modified_content_length",
            "pdf_source_sha256",
            "cover_decree_list",
        ],
        "article_level_signals": [
            "inline_canceled_marker",
            "contiguous_article_numbering",
            "normalized_text_diff",
        ],
        "has_law_status_header": False,
        "has_article_css_markers": False,
        "has_amendment_popups": False,
        "has_structured_json_status": False,
        "amended_text_is_consolidated": True,
        "can_detect_article_cancellation": True,
        "can_detect_article_amendment": True,
        "can_detect_law_cancellation": False,
        "notes": (
            "SDAIA publishes the official consolidated Arabic PDPL PDF "
            "(PersonalData.pdf, incorporating Royal Decree M/148 dated 1444/9/5H). "
            "Canceled articles carry explicit (مُلغاة.) body text (Art 32), and "
            "parser safety gates verify zero RTL reversal, balanced parentheses, "
            "and contiguous 1..N article numbering."
        ),
    },
    "watch_http_metadata": {
        "source": "regulation_watch",
        "law_level_signals": [
            "http_status_and_retired_redirect",
            "etag_last_modified_content_length",
        ],
        "article_level_signals": [],
        "has_law_status_header": False,
        "has_article_css_markers": False,
        "has_amendment_popups": False,
        "can_detect_article_cancellation": False,
        "can_detect_article_amendment": False,
        "can_detect_law_cancellation": False,
        "notes": (
            "Metadata-only HTTP header watch: detects candidate page changes "
            "or retired URLs, never proves or disproves an article amendment."
        ),
    },
}

_SUPERSEDING_RE = re.compile(
    r"(?:يحل\s+(?:هذا\s+)?النظام\s+محل|يُلغى\s+نظام|يلغي\s+هذا\s+النظام)[^.\n]{5,240}\.?"
)


def get_detection_profile(profile_name: str) -> dict:
    """Return a copy of the declared detection profile metadata."""
    profile = DETECTION_PROFILES.get(profile_name)
    if profile is None:
        raise ValueError(f"Unknown change_detection_profile: {profile_name!r}")
    return dict(profile)


def normalize_law_status(raw_status: Optional[str]) -> str:
    """Normalize Arabic BOE/NCAR law-level status labels into canonical codes."""
    text = _WS_RE.sub(" ", _DIACRITICS_AND_TATWEEL_RE.sub("", (raw_status or ""))).strip()
    if not text:
        return "unknown"
    if any(k in text for k in ("ملغي", "ملغى", "ملغاة", "ملغيه")):
        return "canceled"
    if any(k in text for k in ("غير ساري", "غير نافذ", "غير نافذة", "لم يدخل حيز النفاذ")):
        return "not_in_force"
    if any(k in text for k in ("ساري", "سارية", "نافذ", "نافذة")):
        return "in_force"
    return "unknown"


def extract_superseding_clause(articles: list[dict]) -> Optional[str]:
    """Extract an explicit law-level superseding/repeal clause from closing articles."""
    # Check closing articles first (typically the last 5 articles of a Saudi law).
    for art in reversed(articles[-5:]):
        text = art.get("text") or ""
        m = _SUPERSEDING_RE.search(text)
        if m:
            return _WS_RE.sub(" ", m.group(0)).strip()
    return None


def normalize_for_comparison(text: Optional[str]) -> str:
    """D-026 / D-028 comparison normalizer: strips diacritics/tatweel and
    collapses whitespace for diff comparison only (raw text is never mutated)."""
    cleaned = _DIACRITICS_AND_TATWEEL_RE.sub("", text or "")
    return _WS_RE.sub(" ", cleaned).strip()


_FULL_ARTICLE_REPEAL_MARKERS = (
    "ألغيت هذه المادة",
    "الغيت هذه المادة",
    "حذفت هذه المادة",
    "إلغاء هذه المادة",
    "الغاء هذه المادة",
)


def is_repealed_by_latest_amendment(article: dict) -> bool:
    """True when a BOE `changed-article` row was repealed/deleted in full by
    its latest amendment popup (e.g. pleadings-law arts 35, 212-217, 221,
    227-235; labor-law arts 149/150/156/195/197/203/205-208; pdpl art 32).

    Distinguishes full-article repeal from partial paragraph/phrase deletion:
    - If structured `amendments[]` ops exist, checks the latest op in
      effective order (`scope == "article"` and `op == "cancel"`).
    - Otherwise inspects the latest segment of `amendment_history` for a
      full-article repeal marker (excluding partial paragraph/phrase edits).
    """
    ops = [o for o in (article.get("amendments") or []) if o.get("op_id")]
    if ops:
        try:
            from saudi_legal_mcp.tools.amendments import sort_key as _op_sort
            latest_op = sorted(ops, key=_op_sort)[-1]
        except Exception:  # pragma: no cover - defensive fallback
            latest_op = ops[-1]
        return (
            latest_op.get("scope") == "article"
            and latest_op.get("op") == "cancel"
        )

    history = article.get("amendment_history") or ""
    if not history:
        return False
    segments = [s.strip() for s in re.split(r"(?=المادة\s+\S+\s*[:-])", history) if s.strip()]
    latest_seg = normalize_for_comparison(segments[-1] if segments else history)
    if any(partial in latest_seg for partial in ("الفقرة", "عبارة", "البند")):
        return False
    repeal_pos = max((latest_seg.rfind(marker) for marker in _FULL_ARTICLE_REPEAL_MARKERS), default=-1)
    if repeal_pos < 0:
        return False
    # If a later re-enactment or replacement clause follows the repeal inside
    # the same unsegmented history string, the article is NOT currently canceled.
    tail_after_repeal = latest_seg[repeal_pos:]
    if any(
        reenact in tail_after_repeal
        for reenact in ("لتكون بالنص", "ليكون النص", "بالنص الآتي", "بالنص الاتي", "إعادة سريان", "اعادة سريان")
    ):
        return False
    return True


def is_effectively_canceled(article: dict) -> bool:
    """True when an article is canceled via CSS/inline status OR via its
    latest full-article repeal popup."""
    return (
        article.get("status") == "canceled"
        or article.get("text_status") == "canceled"
        or is_repealed_by_latest_amendment(article)
    )


def _sha256_or_none(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _article_lookup_key(article: dict) -> str:
    """Use stable article_key when available on both snapshots, else article number."""
    return str(article.get("article_key") or article.get("id") or article.get("article") or "")


def _index_articles(corpus: dict, *, use_article_number: bool) -> dict[str, dict]:
    indexed: dict[str, dict] = {}
    for art in corpus.get("articles", []):
        key = str(art.get("article") or "") if use_article_number else _article_lookup_key(art)
        if key:
            indexed[key] = art
    return indexed


def diff_corpora(old_corpus: dict, new_corpus: dict) -> dict:
    """Compute a structured law-level and article-level diff between two snapshots.

    Detects:
      - Law-level status changes (`in_force` -> `canceled` / `not_in_force`),
        issuance tools changes, and superseding clause changes.
      - Article additions, removals, cancellations (`canceled`), reinstatements,
        amendments (status flip OR `amendment_history` hash change even when
        base `text` stayed identical), substantive text diffs (requiring human
        review per D-026/D-028), and cosmetic diacritic/whitespace-only diffs.
    """
    old_meta = old_corpus.get("law_metadata") or {}
    new_meta = new_corpus.get("law_metadata") or {}

    old_law_status = old_meta.get("law_status") or normalize_law_status(old_meta.get("law_status_ar"))
    new_law_status = new_meta.get("law_status") or normalize_law_status(new_meta.get("law_status_ar"))
    law_status_changed = old_law_status != new_law_status and not (
        old_law_status == "unknown" and new_law_status == "unknown"
    )
    law_canceled = new_law_status == "canceled" and old_law_status != "canceled"

    old_tools = old_meta.get("issuance_tools") or []
    new_tools = new_meta.get("issuance_tools") or []
    issuance_tools_changed = old_tools != new_tools

    old_ver = old_meta.get("statute_version_id")
    new_ver = new_meta.get("statute_version_id")
    statute_version_changed = bool(old_ver or new_ver) and old_ver != new_ver

    old_change_decree = old_meta.get("change_decree")
    new_change_decree = new_meta.get("change_decree")
    change_decree_changed = old_change_decree != new_change_decree

    # Align by article_key if both corpora populate it and share keys; else by article number.
    old_arts = old_corpus.get("articles", [])
    new_arts = new_corpus.get("articles", [])
    both_have_keys = (
        bool(old_arts)
        and bool(new_arts)
        and all(a.get("article_key") for a in old_arts)
        and all(a.get("article_key") for a in new_arts)
    )
    if both_have_keys:
        old_keys = {a["article_key"] for a in old_arts}
        new_keys = {a["article_key"] for a in new_arts}
        # If box-hash keys shifted because text changed on the same article number,
        # match by article number when unique to avoid false add+remove pairs.
        old_nums = [str(a.get("article") or "") for a in old_arts]
        new_nums = [str(a.get("article") or "") for a in new_arts]
        unique_nums = len(old_nums) == len(set(old_nums)) and len(new_nums) == len(set(new_nums))
        use_num = unique_nums and len(old_keys & new_keys) < min(len(old_keys), len(new_keys))
    else:
        use_num = True

    old_map = _index_articles(old_corpus, use_article_number=use_num)
    new_map = _index_articles(new_corpus, use_article_number=use_num)

    added: list[dict] = []
    removed: list[dict] = []
    canceled: list[dict] = []
    reinstated: list[dict] = []
    amended: list[dict] = []
    text_changed_substantive: list[dict] = []
    text_changed_cosmetic_only: list[dict] = []

    for key in sorted(set(new_map) - set(old_map)):
        art = new_map[key]
        added.append({
            "article": art.get("article"),
            "article_key": art.get("article_key"),
            "status": art.get("status"),
        })

    for key in sorted(set(old_map) - set(new_map)):
        art = old_map[key]
        removed.append({
            "article": art.get("article"),
            "article_key": art.get("article_key"),
            "previous_status": art.get("status"),
        })

    for key in sorted(set(old_map) & set(new_map)):
        prev = old_map[key]
        curr = new_map[key]
        prev_status = prev.get("status", "in_force")
        curr_status = curr.get("status", "in_force")
        prev_eff_canceled = is_effectively_canceled(prev)
        curr_eff_canceled = is_effectively_canceled(curr)

        if curr_eff_canceled and not prev_eff_canceled:
            canceled.append({
                "article": curr.get("article"),
                "article_key": curr.get("article_key"),
                "from_status": prev_status,
                "to_status": "canceled",
                "signal": (
                    "css_or_inline_status"
                    if curr_status == "canceled"
                    else "popup_repeal"
                ),
            })
        elif prev_eff_canceled and not curr_eff_canceled:
            reinstated.append({
                "article": curr.get("article"),
                "article_key": curr.get("article_key"),
                "from_status": "canceled",
                "to_status": curr_status,
            })

        prev_hist_sha = _sha256_or_none(prev.get("amendment_history"))
        curr_hist_sha = _sha256_or_none(curr.get("amendment_history"))
        status_became_amended = curr_status == "amended" and prev_status != "amended"
        history_changed = prev_hist_sha != curr_hist_sha
        if status_became_amended or history_changed:
            amended.append({
                "article": curr.get("article"),
                "article_key": curr.get("article_key"),
                "from_status": prev_status,
                "to_status": curr_status,
                "amendment_history_changed": history_changed,
                "repealed_by_popup": is_repealed_by_latest_amendment(curr),
            })

        prev_text = prev.get("text") or ""
        curr_text = curr.get("text") or ""
        if prev_text != curr_text:
            if normalize_for_comparison(prev_text) != normalize_for_comparison(curr_text):
                text_changed_substantive.append({
                    "article": curr.get("article"),
                    "article_key": curr.get("article_key"),
                    "review_required": True,
                })
            else:
                text_changed_cosmetic_only.append({
                    "article": curr.get("article"),
                    "article_key": curr.get("article_key"),
                    "reason": "diacritic_or_whitespace_only",
                })

    has_legislative_change = any((
        law_status_changed,
        law_canceled,
        issuance_tools_changed,
        statute_version_changed,
        change_decree_changed,
        bool(added),
        bool(removed),
        bool(canceled),
        bool(reinstated),
        bool(amended),
        bool(text_changed_substantive),
    ))
    requires_human_review = any((
        law_canceled,
        law_status_changed,
        issuance_tools_changed,
        statute_version_changed,
        change_decree_changed,
        bool(added),
        bool(removed),
        bool(canceled),
        bool(reinstated),
        bool(amended),
        bool(text_changed_substantive),
    ))

    return {
        "law": new_corpus.get("law") or old_corpus.get("law"),
        "detection_profile": new_corpus.get("change_detection_profile"),
        "law_level": {
            "previous_status": old_law_status,
            "current_status": new_law_status,
            "law_status_changed": law_status_changed,
            "law_canceled": law_canceled,
            "issuance_tools_changed": issuance_tools_changed,
            "statute_version_changed": statute_version_changed,
            "change_decree_changed": change_decree_changed,
        },
        "article_level": {
            "added": added,
            "removed": removed,
            "canceled": canceled,
            "reinstated": reinstated,
            "amended": amended,
            "text_changed_substantive": text_changed_substantive,
            "text_changed_cosmetic_only": text_changed_cosmetic_only,
        },
        "has_legislative_change": has_legislative_change,
        "requires_human_review": requires_human_review,
    }
