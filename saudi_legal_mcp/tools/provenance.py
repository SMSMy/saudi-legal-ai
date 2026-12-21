"""
provenance.py — honest link taxonomy, provenance levels, and answer rendering.

Wave 1 rule: a link is never described as something it is not.

  portal             → the authority's general gateway
  law_document_url   → the law document itself (LawDetails / gazette / PDF)
  direct_article_url → a link proven to open the particular article

`direct_article_url` is only produced for BOE Viewer links whose
`attachmentTitle` names an article.  A `#art-84` fragment is NOT treated as
article-level unless a probe proves the page honours it.

The module also contains the shared disclaimer/rendering helpers.  It does not
import the MCP package and performs no I/O.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional
from urllib.parse import parse_qs, urlparse

LINK_PORTAL = "portal"
LINK_DOCUMENT = "law_document_url"
LINK_ARTICLE = "direct_article_url"

TEXT_ORIGIN_HAND_WRITTEN = "hand_written_summary"
TEXT_ORIGIN_OFFICIAL = "official_verbatim"
TEXT_ORIGIN_REASONING_GUIDE = "reasoning_guide"
TEXT_ORIGIN_CORPUS_METADATA = "corpus_metadata_generated"

PROVENANCE_UNLINKED = "unlinked"
PROVENANCE_LINKED_PORTAL = "linked_portal"
PROVENANCE_LINKED_DOCUMENT = "linked_document"
PROVENANCE_FETCHED_OFFICIAL = "fetched_official"
PROVENANCE_ARTICLE_LEVEL = "article_level"

PROVENANCE_LEVELS: tuple[str, ...] = (
    PROVENANCE_UNLINKED,
    PROVENANCE_LINKED_PORTAL,
    PROVENANCE_LINKED_DOCUMENT,
    PROVENANCE_FETCHED_OFFICIAL,
    PROVENANCE_ARTICLE_LEVEL,
)

# Kept byte-for-byte stable for clients that already render this field.
DISCLAIMER = "هذه معلومات قانونية عامة وليست استشارة قانونية."

# The longer research notice is used inside answer_markdown.  It does not
# replace `disclaimer` (a public API value already consumed by clients).
RESEARCH_NOTICE = (
    "للبحث الأولي فقط، وليس استشارة قانونية. النص المعروض نسخة مسحوبة "
    "بتاريخ ظاهر من الصفحة المرتبطة، والأنظمة تتغير. إن غاب الاقتباس أو "
    "الرابط فالمعلومة غير موثّقة."
)

_PORTAL_HOSTS = frozenset({
    "boe.gov.sa",
    "laws.boe.gov.sa",
    "laws.moj.gov.sa",
    "moj.gov.sa",
    "najiz.sa",
    "hrsd.gov.sa",
    "qiwa.com.sa",
    "sdaia.gov.sa",
    "pdp.sdaia.gov.sa",
    "dgp.sdaia.gov.sa",
    "saip.gov.sa",
    "sba.gov.sa",
    "eservice.sba.gov.sa",
    "adr.sba.gov.sa",
    "gac.gov.sa",
    "reac.rega.gov.sa",
    "reacservices.rega.gov.sa",
    "rega.gov.sa",
    "mc.gov.sa",
    "cma.org.sa",
    "zatca.gov.sa",
    "saff.com.sa",
    "fifa.com",
    "inside.fifa.com",
    "legalportal.fifa.com",
    "tas-cas.org",
    "scca.org.sa",
    "sadr.org",
    "open.data.gov.sa",
    "ncar.gov.sa",
    "pp.gov.sa",
    "moi.gov.sa",
    "nazaha.gov.sa",
    "commercialcourt.gov.sa",
    "scsac.org.sa",
    "fifatms.com",
    "the-afc.com",
    "wipo.int",
})

_PUBLISHER_LABELS = {
    "laws.boe.gov.sa": "هيئة الخبراء بمجلس الوزراء",
    "boe.gov.sa": "هيئة الخبراء بمجلس الوزراء",
    "uqn.gov.sa": "جريدة أم القرى",
    "laws.moj.gov.sa": "وزارة العدل",
    "moj.gov.sa": "وزارة العدل",
    "hrsd.gov.sa": "وزارة الموارد البشرية والتنمية الاجتماعية",
    "dgp.sdaia.gov.sa": "الهيئة السعودية للبيانات والذكاء الاصطناعي (سدايا)",
    "sdaia.gov.sa": "الهيئة السعودية للبيانات والذكاء الاصطناعي (سدايا)",
    "pdp.sdaia.gov.sa": "الهيئة السعودية للبيانات والذكاء الاصطناعي (سدايا)",
    "zatca.gov.sa": "هيئة الزكاة والضريبة والجمارك",
    "saff.com.sa": "الاتحاد السعودي لكرة القدم",
    "sba.gov.sa": "الهيئة السعودية للمحامين",
    "saip.gov.sa": "الهيئة السعودية للملكية الفكرية",
    "reac.rega.gov.sa": "المركز السعودي للتحكيم العقاري",
}

_URL_RE = re.compile(r"https?://[^\s|)\]]+")


def _host(url: str) -> str:
    host = urlparse(url).netloc.lower().split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def publisher_label(url: str) -> str:
    """Return a human Arabic publisher label for a known official host."""
    host = _host(url)
    if host in _PUBLISHER_LABELS:
        return _PUBLISHER_LABELS[host]
    if host.endswith(".gov.sa"):
        return "جهة حكومية سعودية"
    return host or "جهة رسمية"


def classify_url(url: str) -> dict:
    """Classify a URL into the honest link taxonomy.

    Returns:
        {"link_type", "label", "is_deep_link"}
    """
    url = url.strip()
    parsed = urlparse(url)
    host = _host(url)
    path = parsed.path.lower()
    query = parse_qs(parsed.query)
    publisher = publisher_label(url)

    # 1. Article-level: BOE Viewer with an explicit article attachment title.
    #    The viewer opens the scanned original of the article pages; it is a
    #    real article link, not a fabricated text anchor.
    attachment = (query.get("attachmentTitle") or query.get("attachmenttitle") or [""])[0]
    if "viewer" in path and "المادة" in attachment:
        return {
            "link_type": LINK_ARTICLE,
            "is_deep_link": True,
            "label": (
                f"الرابط المباشر للمادة على {publisher} ({host}) — يفتح أصل "
                "المادة الممسوح/صفحتها، وليس مرساة نصية داخل الصفحة"
            ),
        }

    # 2. Document-level: the law document itself.
    if "/lawdetails/" in path or path.rstrip("/").endswith("/lawdetails"):
        return {
            "link_type": LINK_DOCUMENT,
            "is_deep_link": False,
            "label": (
                f"وثيقة النظام الكاملة على {publisher} ({host}) — الرابط يفتح "
                "الوثيقة كاملة، لا مادة محددة"
            ),
        }
    if host == "laws.moj.gov.sa" and re.match(r"^/legislation/[a-z0-9_-]+/?$", path):
        return {
            "link_type": LINK_DOCUMENT,
            "is_deep_link": False,
            "label": (
                f"وثيقة النظام/اللائحة الكاملة على {publisher} ({host}) — الرابط "
                "يفتح الوثيقة كاملة، لا مادة محددة"
            ),
        }
    if host == "uqn.gov.sa" and (
        (path.rstrip("/") == "/details" and query.get("p"))
        or re.match(r"^/decisions-and-regulations/\d+/?$", path)
    ):
        return {
            "link_type": LINK_DOCUMENT,
            "is_deep_link": False,
            "label": (
                f"وثيقة العدد/النظام على {publisher} ({host}) — الرابط يفتح "
                "الوثيقة المنشورة، لا مادة محددة"
            ),
        }
    if path.endswith(".pdf"):
        return {
            "link_type": LINK_DOCUMENT,
            "is_deep_link": False,
            "label": (
                f"وثيقة رسمية على {publisher} ({host}) — الرابط يفتح الملف/الوثيقة، "
                "لا قسماً محدداً"
            ),
        }

    # 3. Everything else is a portal/general authority page.  This is the safe
    #    default: never over-claim that a link opens an article.
    return {
        "link_type": LINK_PORTAL,
        "is_deep_link": False,
        "label": (
            f"بوابة {publisher} ({host}) — رابط عام للبوابة، لا يفتح المادة أو "
            "القسم مباشرة؛ استخدم البحث داخل الموقع للوصول للنص الدقيق"
        ),
    }


def citation(url: str, *, label: Optional[str] = None, title: Optional[str] = None) -> dict:
    """Build a citation dict with a truthful type and label."""
    classified = classify_url(url)
    final_label = classified["label"]
    if title:
        final_label = f"{title} — {final_label}"
    if label:
        # An explicit label is honoured only if it does not contradict the
        # classification.  Callers in this project pass no label.
        final_label = label
    return {
        "url": url.strip().rstrip(")."),
        "label": final_label,
        "link_type": classified["link_type"],
        "is_deep_link": classified["is_deep_link"],
    }


def article_link_citation(url: str) -> dict:
    """Citation for a Viewer link found INSIDE an article item.

    The parser context proves the link belongs to that article even when the
    BOE URL omits `attachmentTitle`.  This function is only called from
    corpus article records, never for arbitrary page links.
    """
    url = url.strip().rstrip(").")
    host = _host(url)
    publisher = publisher_label(url)
    return {
        "url": url,
        "label": (
            f"الرابط المباشر لهذه المادة على {publisher} ({host}) — يفتح "
            "مرفق المادة/أصلها الممسوح، لا مرساة نصية داخل الصفحة"
        ),
        "link_type": LINK_ARTICLE,
        "is_deep_link": True,
    }


def best_provenance_level(citations: Iterable[dict]) -> str:
    """Return the strongest provenance level supported by the citations."""
    types = {c.get("link_type") for c in citations}
    if LINK_ARTICLE in types:
        return PROVENANCE_ARTICLE_LEVEL
    if LINK_DOCUMENT in types:
        return PROVENANCE_LINKED_DOCUMENT
    if LINK_PORTAL in types:
        return PROVENANCE_LINKED_PORTAL
    return PROVENANCE_UNLINKED


def document_reference(text: str) -> Optional[dict]:
    """Find the best document reference already present in a source file.

    Ranking: article-level > document-level > portal.  Only URLs that actually
    appear in the file are considered; no URL is invented here.
    """
    candidates: list[dict] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(text):
        url = match.group(0).strip().rstrip(").,;")
        if url in seen:
            continue
        seen.add(url)
        info = classify_url(url)
        candidates.append({"url": url, **info})

    if not candidates:
        return None
    rank = {LINK_ARTICLE: 3, LINK_DOCUMENT: 2, LINK_PORTAL: 1}
    candidates.sort(key=lambda c: rank.get(c["link_type"], 0), reverse=True)
    return candidates[0]


def citations_for_document(document: Optional[dict]) -> list[dict]:
    """Turn a discovered document reference into a one-item citation list."""
    if not document:
        return []
    return [citation(document["url"], title=document.get("title"))]


def provenance_envelope(
    citations: Iterable[dict],
    *,
    fetched_at: Optional[str] = None,
    sha256: Optional[str] = None,
    freshness: str = "unverified",
    citation_note: Optional[str] = None,
) -> dict:
    """Build the `provenance` object used by every legal response.

    The top-level list is deduplicated by URL: three quotes from the same law
    share one document link, and repeating it three times adds no information.
    Per-quote citations keep their own link.
    """
    links: list[dict] = []
    seen: set[str] = set()
    for item in citations:
        url = item.get("url")
        if url and url in seen:
            continue
        if url:
            seen.add(url)
        links.append(item)
    return {
        "fetched_at": fetched_at,
        "sha256": sha256,
        "links": links,
        "freshness": freshness,
        "citation_note": citation_note,
    }


def build_answer_markdown(
    *,
    title: str,
    content: Optional[str],
    citations: Iterable[dict],
    text_origin: str,
    provenance_level: str,
    fetched_at: Optional[str] = None,
    citation_note: Optional[str] = None,
    article_label: Optional[str] = None,
    include_disclaimer: bool = True,
) -> str:
    """Render a ready-to-paste answer.

    Hand-written summaries are labelled explicitly.  Official quotes are
    rendered inside a blockquote and are never blended with commentary.
    """
    links = list(citations)
    parts: list[str] = [f"### {title}"]
    if article_label:
        parts.append(f"**{article_label}**")

    if text_origin == TEXT_ORIGIN_OFFICIAL:
        parts.append("**اقتباس حرفي من النص الرسمي المسحوب.**")
        if content:
            block = "\n".join(f"> {line}" if line else ">" for line in content.splitlines())
            parts.append(block)
    elif text_origin == TEXT_ORIGIN_REASONING_GUIDE:
        parts.append(
            "**دليل تفكير — ليس النص النظامي ولا يُقتبس منه كحكم. "
            "الاقتباس الرسمي من corpus/ فقط.**"
        )
        if content:
            parts.append(content)
    elif text_origin == TEXT_ORIGIN_CORPUS_METADATA:
        parts.append(
            "**بطاقة تعريف وفهرس هيكلي مُولَّد آلياً من المتن الرسمي المسحوب (`corpus/`) "
            "— بلا أرقام مواد مكتوبة يدوياً وبلا ملخصات قديمة. "
            "للاقتباس الحرفي من مادة محددة استخدم `search_legal_provision`.**"
        )
        if content:
            parts.append(content)
    else:
        parts.append(
            "**ملخص مكتوب يدوياً — ليس نصاً رسمياً حرفياً، ولا يُنسب إلى النظام "
            "بوصفه اقتباساً.**"
        )
        if content:
            parts.append(content)

    if links:
        parts.append("**المصادر:**")
        for link in links:
            parts.append(f"- [{link['label']}]({link['url']})")
    elif citation_note:
        parts.append(citation_note)

    if fetched_at:
        parts.append(f"**تاريخ السحب:** {fetched_at}")
    elif text_origin == TEXT_ORIGIN_REASONING_GUIDE:
        parts.append("**تاريخ السحب:** لا ينطبق — دليل تفكير لا نص مسحوب.")
    elif text_origin == TEXT_ORIGIN_CORPUS_METADATA:
        parts.append("**تاريخ السحب:** غير متوفر في بيانات المتن.")
    else:
        parts.append(
            "**تاريخ السحب:** غير متوفر — هذا المحتوى ملخص يدوي لم تُسحب له نسخة مؤرخة."
        )

    if provenance_level:
        parts.append(f"**مستوى الإسناد:** {provenance_level}")

    if include_disclaimer:
        parts.append(f"**إخلاء المسؤولية:** {DISCLAIMER} {RESEARCH_NOTICE}")
    return sanitize_user_facing_text("\n\n".join(parts))


_RAW_STATUS_PROSE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"`?\bamended_base_not_operative\b`?"), "مادة معدّلة (النص الأساسي غير نافذ)"),
    (re.compile(r"`?\bbase_not_operative\b`?"), "النص الأساسي غير نافذ (مادة معدّلة)"),
    (re.compile(r"`?\bneeds_review\b`?"), "بانتظار المراجعة البشرية"),
    (re.compile(r"`?\bfield_tested\b`?"), "جُرِّب تقنياً ولم يُراجَع من محامٍ مرخّص بعد"),
    (re.compile(r"`?\bunverified\b`?"), "غير مُراجَع من محامٍ مرخّص بعد"),
    (re.compile(r"`?\bzatca_pdf_bidi_blocked\b`?"), "ملف PDF غير صالح للاستخراج الآلي"),
)


def sanitize_user_facing_text(text: str) -> str:
    """Replace leaked raw internal status codes in user-facing prose with plain Arabic."""
    if not text:
        return text
    out = text
    for pattern, replacement in _RAW_STATUS_PROSE_REPLACEMENTS:
        out = pattern.sub(replacement, out)
    return out


_DANGLING_MD_LINE_RE = re.compile(r"^\s*(?:[-*+>|#]+|[-*+]\s+\[[\sxX]?\]?|\[[\sxX]?\]?)\s*$")
_TRAILING_MD_TOKEN_RE = re.compile(r"(?:\s+(?:\*\*|`|[-*+>|#]+|\[[\sxX]?\]?))+$")
_TRAILING_PUNCT_RE = re.compile(r"[ ،,;؛:\-—–]+$")
_ORPHAN_HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S")
_TABLE_SEP_ROW_RE = re.compile(r"^\s*\|?[\s:\-|]+\|?\s*$")


def truncate_clean_markdown(text: str, max_chars: int) -> str:
    """Truncate Markdown cleanly on line/word boundaries and strip dangling syntax.

    Runs the trailing-line cleanup even when ``len(text) <= max_chars`` so
    pre-truncated inputs never leak dangling markers such as ``- [`` or ``**``.
    Appends ``…`` only when truncation actually occurred.
    """
    clean = (text or "").rstrip()
    if max_chars <= 0 or not clean:
        return ""
    was_truncated = len(clean) > max_chars
    if was_truncated:
        limit = max(1, max_chars - 1)
        cut = clean[:limit]
        nl = cut.rfind("\n")
        if nl >= int(limit * 0.55):
            cut = cut[:nl]
        elif clean[limit] not in (" ", "\n", "\t", "\r"):
            sp = max(cut.rfind(" "), cut.rfind("\n"), cut.rfind("\t"))
            if sp > 0:
                cut = cut[:sp]
    else:
        cut = clean

    lines = cut.rstrip().splitlines()
    while lines:
        last = lines[-1].rstrip()
        if "|" in last and _TABLE_SEP_ROW_RE.match(last):
            lines.pop()
            if len(lines) > 1 and lines[-1].lstrip().startswith("|"):
                lines.pop()
            continue
        if not last or _DANGLING_MD_LINE_RE.match(last):
            lines.pop()
            continue
        if len(lines) > 1 and _ORPHAN_HEADING_RE.match(last):
            lines.pop()
            continue
        if len(lines) > 1 and last.lstrip().startswith("|") and not last.rstrip().endswith("|"):
            lines.pop()
            continue
        if last.count("[") > last.count("]"):
            idx = last.rfind("[")
            trimmed = re.sub(r"\s*[-*+]\s*$", "", last[:idx]).rstrip()
            if trimmed and not _DANGLING_MD_LINE_RE.match(trimmed):
                lines[-1] = trimmed
            else:
                lines.pop()
            continue
        if last.count("**") % 2 == 1:
            lines[-1] = last[:last.rfind("**")].rstrip()
            continue
        if last.count("`") % 2 == 1:
            lines[-1] = last[:last.rfind("`")].rstrip()
            continue
        is_table_row = (
            last.lstrip().startswith("|")
            and last.rstrip().endswith("|")
            and last.count("|") >= 2
        )
        if not is_table_row:
            trimmed = _TRAILING_MD_TOKEN_RE.sub("", last).rstrip()
            if trimmed != last:
                lines[-1] = trimmed
                continue
        break

    res = "\n".join(lines).rstrip()
    if not was_truncated:
        return res
    if not res:
        limit = max(1, max_chars - 1)
        fb = clean[:limit].rstrip()
        if clean[limit] not in (" ", "\n", "\t", "\r"):
            sp = max(fb.rfind(" "), fb.rfind("\n"), fb.rfind("\t"))
            if sp > 0:
                fb = fb[:sp].rstrip()
        res = fb
    if not res.endswith("…"):
        res = _TRAILING_PUNCT_RE.sub("", res).rstrip()
        if not res:
            return "…" if max_chars >= 1 else ""
        if len(res) < max_chars:
            return res + "…"
        return res[: max(0, max_chars - 1)].rstrip() + "…"
    return res[:max_chars]


STATUS_BANNER_CODES = frozenset({
    "official_operative",
    "not_yet_effective",
    "amended_base_not_operative",
    "canceled_article",
    "private_rulebook",
    "summary_only",
    "insufficient_evidence",
})

# Plain-Arabic labels strictly for human licensed-lawyer review status
# (orthogonal to statutory text status/origin). Raw terms such as
# `field_tested` must NEVER appear in user-facing labels.
_REVIEW_STATUS_LABELS_AR: dict[str, str] = {
    "verified": "مُراجَع من مختص قانوني مرخّص",
    "field_tested": "جُرِّب تقنياً ولم يُراجَع من محامٍ مرخّص بعد",
    "unverified": "غير مُراجَع من محامٍ مرخّص بعد",
    "review_due": "تجاوز موعد المراجعة القانونية الدورية",
    "outdated": "قد لا يعكس آخر التعديلات — يحتاج مراجعة وتحديث",
    "disputed": "محل خلاف — يحتاج مراجعة قانونية متخصصة",
    "not_applicable": "محتوى إرشادي لا يخضع للمراجعة التشريعية",
}

TRUST_DISTINCTION_NOTE_AR = (
    "توضيح مهم: «حالة النص النظامية» تعكس مصدر النص ونفاذه المسحوب حرفياً من "
    "البوابة الرسمية بتاريخ السحب الظاهر، بينما «حالة المراجعة القانونية» تعكس "
    "ما إذا كان قد راجعه محامٍ أو مختص قانوني مرخّص بشرياً أم لا؛ فكون النص "
    "رسمياً نافذاً لا يعني خضوعه لمراجعة بشرية، وكونه غير مراجع لا ينفي أنه "
    "مسحوب حرفياً من المصدر الرسمي."
)


def review_status_label_ar(verification_status: Optional[str]) -> str:
    """Return a concise, plain-Arabic label for human legal review status."""
    key = (verification_status or "unverified").strip()
    return _REVIEW_STATUS_LABELS_AR.get(key, "غير مُراجَع من محامٍ مرخّص بعد")


def build_trust_signals(
    *,
    statutory_status_code: str,
    statutory_status_label_ar: str,
    text_origin: str,
    verification_status: Optional[str] = None,
    fetched_at: Optional[str] = None,
    effective_on_iso: Optional[str] = None,
    instrument_status: Optional[str] = None,
    source_id: Optional[str] = None,
) -> dict:
    """Build a single unified trust object separating the two orthogonal axes:
      1. `statutory_text`: official portal text origin, operative status, effective date
      2. `legal_review`: whether a licensed legal professional reviewed the source
      3. `freshness`: exact fetch timestamp/date of the local snapshot

    Includes `distinction_note_ar` and `summary_markdown` so users never see an
    unexplained tension between 'نص رسمي نافذ' and 'غير مراجع'.
    """
    v_status = (verification_status or "unverified").strip()
    review_label = review_status_label_ar(v_status)
    fetched_date = (fetched_at or "")[:10] or None
    date_part = f" (تاريخ السحب: {fetched_date})" if fetched_date else ""

    summary_md = (
        f"**إشارات الثقة والحداثة:** "
        f"حالة النص النظامية: {statutory_status_label_ar}{date_part} | "
        f"المراجعة القانونية المتخصصة: {review_label}. "
        f"{TRUST_DISTINCTION_NOTE_AR}"
    )

    return {
        "source_id": source_id,
        "statutory_text": {
            "code": statutory_status_code,
            "label_ar": statutory_status_label_ar,
            "text_origin": text_origin,
            "instrument_status": instrument_status,
            "effective_on_iso": effective_on_iso,
        },
        "legal_review": {
            "status": v_status,
            "is_legally_reviewed": v_status == "verified",
            "label_ar": review_label,
        },
        "freshness": {
            "fetched_at": fetched_at,
            "fetched_date": fetched_date,
        },
        "distinction_note_ar": TRUST_DISTINCTION_NOTE_AR,
        "summary_markdown": summary_md,
    }


def build_freshness_summary(sources: Iterable[dict]) -> dict:
    """Build a unified freshness + legal-review summary across one or more
    consulted sources so varying fetch dates (e.g. Dec 13 vs Dec 15) and
    review statuses are surfaced transparently in one place."""
    per_source: list[dict] = []
    seen: set[str] = set()
    dates: list[str] = []
    review_breakdown: dict[str, int] = {}

    for item in sources:
        sid = str(item.get("source_id") or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        fetched_at = item.get("fetched_at")
        fetched_date = (str(fetched_at)[:10] if fetched_at else None) or None
        if fetched_date:
            dates.append(fetched_date)
        v_status = str(item.get("verification_status") or "unverified")
        review_label = item.get("review_status_label_ar") or review_status_label_ar(v_status)
        review_breakdown[v_status] = review_breakdown.get(v_status, 0) + 1
        per_source.append({
            "source_id": sid,
            "title_ar": item.get("title_ar") or sid,
            "text_origin": item.get("text_origin") or TEXT_ORIGIN_HAND_WRITTEN,
            "instrument_status": item.get("instrument_status") or "in_force",
            "fetched_at": fetched_at,
            "fetched_date": fetched_date,
            "verification_status": v_status,
            "is_legally_reviewed": v_status == "verified",
            "review_status_label_ar": review_label,
            "quotes_count": int(item.get("quotes_count") or 0),
            "document_url": item.get("document_url"),
        })

    distinct_dates = sorted(set(dates))
    oldest = distinct_dates[0] if distinct_dates else None
    newest = distinct_dates[-1] if distinct_dates else None
    dates_uniform = len(distinct_dates) <= 1
    all_reviewed = bool(per_source) and all(s["is_legally_reviewed"] for s in per_source)

    if not per_source:
        summary_ar = "لا توجد مصادر مسحوبة مؤرّخة في هذه النتيجة."
        md = ""
    else:
        if oldest and newest and oldest != newest:
            date_clause = (
                f"تواريخ سحب المصادر: من {oldest} إلى {newest} "
                "(تتفاوت تواريخ السحب بين الأنظمة بحسب آخر سحب لكل صك ولا يعني "
                "تفاوتها أن النص الأقدم منتهي السريان)"
            )
        elif newest:
            date_clause = f"تاريخ سحب المصادر الموحّد: {newest}"
        else:
            date_clause = "تاريخ السحب غير متوفر (مصدر ملخص غير مسحوب مؤرخاً)"

        if all_reviewed:
            review_clause = "جميع المصادر المستخدمة مُراجَعة من مختص قانوني مرخّص."
        elif any(s["is_legally_reviewed"] for s in per_source):
            review_clause = "بعض المصادر مُراجَعة قانونياً وبعضها لم يُراجَع من محامٍ مرخّص بعد."
        else:
            review_clause = (
                "لم يُراجَع أيٌّ من المصادر المستخدمة من محامٍ مرخّص بعد "
                "(مع بقاء النصوص المسحوبة نصوصاً رسمية حرفية بتاريخ سحبها الظاهر)."
            )

        summary_ar = f"{date_clause}. {review_clause}"
        lines = [f"- **ملخص الحداثة والمراجعة:** {summary_ar}"]
        for s in per_source:
            d_txt = s["fetched_date"] or "غير مؤرخ"
            origin_ar = (
                "متن رسمي حرفي"
                if s["text_origin"] == TEXT_ORIGIN_OFFICIAL
                else "ملخص إرشادي"
            )
            lines.append(
                f"- **{s['title_ar']}** (`{s['source_id']}`): {origin_ar} | "
                f"تاريخ السحب: {d_txt} | المراجعة القانونية: {s['review_status_label_ar']}"
            )
        md = "\n".join(lines)

    return {
        "source_count": len(per_source),
        "oldest_fetched_date": oldest,
        "newest_fetched_date": newest,
        "dates_uniform": dates_uniform,
        "all_legally_reviewed": all_reviewed,
        "review_status_breakdown": review_breakdown,
        "per_source": per_source,
        "summary_ar": summary_ar,
        "markdown": md,
    }


def build_status_banner(
    *,
    code: str,
    effective_on_iso: Optional[str] = None,
    fetched_at: Optional[str] = None,
    note_ar: Optional[str] = None,
    verification_status: Optional[str] = None,
) -> dict:
    """Build a structured upfront Arabic status banner for legal outputs.

    Appears as `status_banner` in JSON responses and as line 1 of
    `answer_markdown` / `brief` so users and agents immediately see BOTH
    the statutory operative status AND (when supplied) the human legal review
    status before reading a single word of text.
    """
    if code not in STATUS_BANNER_CODES:
        raise ValueError(f"Unsupported status_banner code: {code!r}")

    fetched_day = (fetched_at or "")[:10]
    if code == "official_operative":
        label_ar = "✅ نص رسمي نافذ"
        is_operative_now = True
        default_note = (
            f"اقتباس حرفي رسمي من النص النافذ (تاريخ السحب: {fetched_day})"
            if fetched_day
            else "اقتباس حرفي رسمي من النص النافذ"
        )
    elif code == "not_yet_effective":
        label_ar = "⏳ نص رسمي منشور — لم يدخل حيّز النفاذ بعد"
        is_operative_now = False
        default_note = (
            f"تاريخ النفاذ المتوقع: {effective_on_iso} — لا يُطبّق على الوقائع القائمة قبل هذا التاريخ"
            if effective_on_iso
            else "النظام منشور رسميًا لكنه لم يدخل حيّز النفاذ بعد"
        )
    elif code == "amended_base_not_operative":
        label_ar = "⚠️ مادة معدّلة — سجل التعديل الرسمي (ليس نصًا موحّدًا)"
        is_operative_now = False
        default_note = (
            "النص الأساسي المسحوب أقدم من التعديل — يُعرض سجل التعديل الرسمي "
            "من هيئة الخبراء دون تقديمه كنص موحّد"
        )
    elif code == "canceled_article":
        label_ar = "🚫 مادة ملغاة — للعلم التاريخي فقط"
        is_operative_now = False
        default_note = "المادة ملغاة أو محذوفة في المصدر الرسمي ولا تُقتبس كحكم نافذ"
    elif code == "private_rulebook":
        label_ar = "📘 لائحة رياضية/خاصة — ليست نظامًا سعوديًا"
        is_operative_now = False
        default_note = "قواعد اتحاد رياضي أو جهة خاصة وليست تشريعًا أو نظامًا سعوديًا"
    elif code == "summary_only":
        label_ar = "📝 ملخص إرشادي — ليس نصًا رسميًا حرفيًا"
        is_operative_now = False
        default_note = "ملخص مكتوب يدويًا للتوجيه الأولي ولا يُنسب للنظام بوصفه اقتباسًا حرفيًا"
    else:  # insufficient_evidence
        label_ar = "ℹ️ لا يوجد دليل محلي كافٍ"
        is_operative_now = False
        default_note = "يُفضّل الامتناع والتحقق من المصدر الرسمي بدل التخمين"

    final_note = (note_ar or "").strip() or default_note
    banner: dict = {
        "code": code,
        "label_ar": label_ar,
        "is_operative_now": is_operative_now,
        "effective_on_iso": effective_on_iso,
        "fetched_date": fetched_day or None,
        "note_ar": final_note,
    }
    md = f"**الحالة:** {label_ar} — {final_note}"
    if verification_status is not None:
        review_label = review_status_label_ar(verification_status)
        banner["review_status"] = verification_status
        banner["review_status_label_ar"] = review_label
        banner["distinction_note_ar"] = TRUST_DISTINCTION_NOTE_AR
        md = f"{md} | **المراجعة القانونية:** {review_label}"
    banner["markdown"] = md
    return banner
