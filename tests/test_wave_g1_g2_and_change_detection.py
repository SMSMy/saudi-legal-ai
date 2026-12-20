"""
test_wave_g1_g2_and_change_detection.py — Wave G1/G2 (Enforcement Law &
Pleadings Law) and source-aware law/article change, amendment, and
cancellation detection tests.

Covers:
  1. Wave G1 (`enforcement-law`, Royal Decree M/237 1447H — supersedes M/53 1433H):
     65 operative articles, law-level metadata from BOE `.system_info`,
     superseding clause, and verbatim retrieval (Arts 3, 7, 9, 65).
  2. Wave G2 (`pleadings-law`, Royal Decree M/1 1435H):
     242 articles separated honestly into 152 in_force, 31 amended
     (`base_not_operative`), 1 added (`operative`), and 58 canceled (`101..158`,
     `canceled`, `historical_only`). Verifies zero canceled/stale leakage in
     FTS5 and explicit notice routing on direct article queries.
  3. Source-aware change, amendment, and cancellation detection
     (`change_detection.py` + `scripts/ingest_laws.py`):
     - Distinct source detection profiles (`boe_law_details` vs `uqn_gazette_html`
       vs `watch_http_metadata`)
     - Law-level status flip (`ساري` -> `ملغي`) changes `content_sha256` and
       flags `law_canceled=True`
     - Article-level cancellation via CSS class (`canceled-article` with
       `popup=None`) AND via standalone inline repeal phrase without CSS class
     - New amendment popup added to an ALREADY-amended article changes
       `content_sha256` and flags `amendment_history_changed=True` even when
       base text and status remain unchanged
     - Cosmetic diacritic/whitespace diff vs substantive text diff (D-026/D-028).
"""
from __future__ import annotations

import hashlib
import re

import pytest

from saudi_legal_mcp.tools.change_detection import (
    DETECTION_PROFILES,
    diff_corpora,
    get_detection_profile,
    normalize_law_status,
)
from saudi_legal_mcp.tools.corpus import (
    _fts_index_for,
    _is_operative,
    corpus_file_stats,
    get_article,
    load_corpus_file,
)
from saudi_legal_mcp.tools.provenance import LINK_DOCUMENT, TEXT_ORIGIN_OFFICIAL
from saudi_legal_mcp.tools.reasoning import search_legal_provision


# ── 1. Wave G1: Execution / Enforcement Law (م/237 لعام 1447هـ) ───────────────

def test_enforcement_law_g1_metadata_counts_and_superseding_clause():
    corpus = load_corpus_file("enforcement-law")
    assert corpus is not None
    assert corpus["article_count"] == 65
    assert len(corpus["articles"]) == 65
    assert corpus["change_detection_profile"] == "boe_law_details"
    assert corpus["document_url"] == (
        "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/"
        "67dd54bc-c33a-48c8-8356-b44700a9ab55/1"
    )

    meta = corpus["law_metadata"]
    assert meta["law_status"] == "in_force"
    assert meta["law_status_ar"] == "ساري"
    assert len(meta["issuance_tools"]) >= 2
    assert any("م/237" in t["label"] for t in meta["issuance_tools"])
    assert any(t.get("viewer_url") for t in meta["issuance_tools"])
    assert corpus["supersedes_law_clause"]
    assert "53" in corpus["supersedes_law_clause"]

    stats = corpus_file_stats("enforcement-law")
    assert stats["article_count"] == 65
    assert stats["in_force_count"] == 65
    assert stats["canceled_count"] == 0
    assert stats["amended_count"] == 0

    for art in corpus["articles"]:
        assert art["text"].strip()
        assert not re.search(r"<[^>]+>", art["text"])
        assert art["sha256"] == hashlib.sha256(art["text"].encode("utf-8")).hexdigest()


def test_enforcement_law_g1_verbatim_retrieval():
    res_title = search_legal_provision("السند التنفيذي والتنفيذ الجبري", "enforcement-law")
    assert res_title["insufficient_evidence"] is False
    assert res_title["retrieval_scope"] == "verbatim_corpus"
    assert res_title["text_origin"] == TEXT_ORIGIN_OFFICIAL
    assert any(q.get("article") == "7" for q in res_title["quotes"])
    assert res_title["agent_retrieval_mode"]["offline_self_contained"] is True

    res_foreign = search_legal_provision("شروط تنفيذ الحكم الأجنبي والمعاملة بالمثل", "enforcement-law")
    assert res_foreign["insufficient_evidence"] is False
    assert any(q.get("article") == "9" for q in res_foreign["quotes"])

    res_art3 = search_legal_provision("المادة 3", "enforcement-law")
    assert res_art3["quotes"][0]["article"] == "3"
    assert "ثلاثة" in res_art3["quotes"][0]["text"]


# ── 2. Wave G2: Law of Civil Procedure / Pleadings Law (م/1 لعام 1435هـ) ────

def test_pleadings_law_g2_status_breakdown_and_75_canceled_isolation():
    corpus = load_corpus_file("pleadings-law")
    assert corpus is not None
    assert corpus["article_count"] == 243
    assert corpus["change_detection_profile"] == "moj_gateway_json"
    assert corpus["law_metadata"]["law_status"] == "in_force"
    supersedes = corpus.get("supersedes_law_clause") or ""
    assert "21" in supersedes or "٢١" in supersedes

    stats = corpus_file_stats("pleadings-law")
    assert stats["article_count"] == 243
    assert stats["in_force_count"] == 153
    assert stats["amended_count"] == 14
    assert stats["added_count"] == 1
    assert stats["canceled_count"] == 75
    assert stats["active_count"] == 168
    assert stats["operative_count"] == 168  # MOJ official consolidated operative text
    assert (
        stats["in_force_count"]
        + stats["amended_count"]
        + stats["added_count"]
        + stats["canceled_count"]
        == 243
    )

    # Every single one of the 75 canceled articles must fail closed everywhere.
    canceled_arts = [a for a in corpus["articles"] if a["status"] == "canceled"]
    assert len(canceled_arts) == 75
    fts_idx = _fts_index_for("pleadings-law")
    op_nums = {a["article"] for a in fts_idx.operative_rows}
    for art in canceled_arts:
        num = art["article"]
        assert art["text_status"] == "canceled"
        assert art["quote_policy"] == "historical_only"
        assert _is_operative(art) is False
        assert get_article("pleadings-law", num) is None
        assert num not in op_nums

    # Explicit direct query on canceled articles returns canceled_article_notice.
    for q, expected_num in (
        ("المادة 101", "101"),
        ("المادة الأولى بعد المائة", "101"),
        ("المادة 158", "158"),
    ):
        res = search_legal_provision(q, "pleadings-law")
        assert res["retrieval_scope"] == "canceled_article_notice", q
        assert res["insufficient_evidence"] is True
        assert res["quotes"] == []
        assert expected_num in [n["article"] for n in res.get("canceled_notices", [])]
        assert res["agent_retrieval_mode"]["offline_self_contained"] is False

    # All 14 MOJ consolidated amended articles are operative and indexed in operative_rows.
    amended_arts = [a for a in corpus["articles"] if a["status"] == "amended"]
    assert len(amended_arts) == 14
    for art in amended_arts:
        assert art["text_status"] == "operative"
        assert _is_operative(art) is True
        assert art["article"] in op_nums
        assert art["consolidation_status"] == "not_required"


def test_pleadings_law_g2_operative_and_explicit_stale_routing():
    # Operative articles retrieve verbatim with official MOJ Legislative Gateway document link.
    res_frame = search_legal_provision("تحرير الدعوى وصرف النظر", "pleadings-law")
    assert res_frame["insufficient_evidence"] is False
    assert res_frame["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "66" for q in res_frame["quotes"])
    assert any(
        c["link_type"] == LINK_DOCUMENT and "sSe-gyvwrajdndY5P08WZg" in c["url"]
        for q in res_frame["quotes"]
        for c in q["citations"]
    )

    res_appeal = search_legal_provision("مدة الاعتراض بطلب الاستئناف ثلاثون يومًا", "pleadings-law")
    assert any(q.get("article") == "187" for q in res_appeal["quotes"])

    # Phase 1 upgrade: MOJ consolidated amended articles (11, 31, 41) are now
    # directly quotable verbatim_corpus operative provisions.
    for q, expected_num in (
        ("المادة 11", "11"),
        ("المادة الحادية عشرة", "11"),
        ("المادة 31", "31"),
        ("المادة 41", "41"),
    ):
        res = search_legal_provision(q, "pleadings-law")
        assert res["retrieval_scope"] == "verbatim_corpus", q
        assert any(qt.get("article") == expected_num for qt in res["quotes"]), (q, res["quotes"])
        assert res["agent_retrieval_mode"]["offline_self_contained"] is True

    # Native MOJ canceled articles (pleadings-law 35, 212, 227) AND HRSD
    # consolidated canceled article (labor-law 150) must ALL surface as
    # canceled_article_notice — never quoted as operative.
    for source_id, q, expected_num, expected_signal, expected_decree in (
        ("pleadings-law", "المادة 35", "35", "css_or_inline_status", None),
        ("pleadings-law", "المادة 212", "212", "css_or_inline_status", None),
        ("pleadings-law", "المادة 227", "227", "css_or_inline_status", None),
        ("labor-law", "المادة 150", "150", "css_or_inline_status", None),
    ):
        res = search_legal_provision(q, source_id)
        assert res["retrieval_scope"] == "canceled_article_notice", (source_id, q)
        assert res["insufficient_evidence"] is True
        assert res["quotes"] == []
        notices = res.get("canceled_notices") or []
        assert any(
            n.get("article") == expected_num
            and n.get("cancellation_signal") == expected_signal
            and (expected_decree is None or expected_decree in (n.get("instrument") or ""))
            for n in notices
        ), (source_id, q, notices)

    # Multi-file source disambiguation (`pdpl` has BOTH statute `pdpl` where
    # Art 32 is canceled in SDAIA consolidated PDF AND `pdpl-exec-regulations`
    # where Art 32 is operative): returns the operative exec-reg quote AND
    # explicitly attaches `canceled_notices` for `pdpl/art-32` so the repealed
    # statute article is NEVER hidden.
    res_pdpl32 = search_legal_provision("المادة 32", "pdpl")
    assert res_pdpl32["retrieval_scope"] == "verbatim_corpus"
    assert [q["id"] for q in res_pdpl32["quotes"]] == ["pdpl-exec-regulations/art-32"]
    assert any(
        n.get("article_id") == "pdpl/art-32"
        and n.get("cancellation_signal") == "css_or_inline_status"
        for n in (res_pdpl32.get("canceled_notices") or [])
    )
    assert "pdpl/art-32" in (res_pdpl32.get("answer_markdown") or "")

    # Mixed query in a single law (canceled Art 35 + operative Art 36):
    # quotes ONLY operative Art 36 while surfacing canceled_notices for Art 35.
    res_mixed = search_legal_provision("المادة 35 والمادة 36", "pleadings-law")
    assert res_mixed["retrieval_scope"] == "verbatim_corpus"
    assert all(q["article"] != "35" for q in res_mixed["quotes"])
    assert any(q["article"] == "36" for q in res_mixed["quotes"])
    assert any(n.get("article") == "35" for n in (res_mixed.get("canceled_notices") or []))

    # Mixed canceled + operative query in consolidated labor-law ("المادة 150 والمادة 53"):
    # Art 53 is quoted operative while canceled Art 150 attaches canceled_notices.
    res_canceled_op = search_legal_provision("المادة 150 والمادة 53", "labor-law")
    assert res_canceled_op["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "53" for q in res_canceled_op["quotes"])
    assert any(n.get("article") == "150" for n in (res_canceled_op.get("canceled_notices") or []))
    assert "labor-law/art-150" in (res_canceled_op.get("answer_markdown") or "")


def test_arabic_ordinals_200_plus_and_labor_ymd_repeal_dates():
    """Regression guard for >=200 Arabic ordinals and Y/M/D repeal dates:
    - Ordinals >=200 (201, 211, 212, 227, 235, 301, 720) must NOT truncate
      'بعد المائتين/الثلاثمائة' into 1/11/12/27/35.
    - Multi-op repealed articles (labor-law 197, 203) must preserve the true
      Y/M/D repeal date (1446/2/8) of م/44 rather than copying م/46's 1436/6/5.
    """
    from saudi_legal_mcp.tools.change_detection import is_repealed_by_latest_amendment
    from saudi_legal_mcp.tools.corpus import _explicit_article_numbers

    ordinal_cases = [
        ("المادة الأولى بعد المائتين", {"201"}),
        ("المادة الحادية عشرة بعد المائتين", {"211"}),
        ("المادة الثانية عشرة بعد المائتين", {"212"}),
        ("المادة السابعة والعشرون بعد المائتين", {"227"}),
        ("المادة الخامسة والثلاثون بعد المائتين", {"235"}),
        ("المادة الأولى بعد الثلاثمائة", {"301"}),
        ("المادة العشرون بعد السبعمائة", {"720"}),
        ("المادة الخامسة والثلاثون والمادة السادسة والثلاثون", {"35", "36"}),
        # Trailing conjunctions in natural Arabic must NOT swallow the ordinal.
        ("المادة الخامسة والثلاثون وتعديلاتها في نظام المرافعات", {"35"}),
        ("المادة الأولى بعد المائة وتعديلاتها", {"101"}),
        ("المادة الحادية عشرة والفقرة (ب)", {"11"}),
        ("المادة السابعة والعشرون بعد المائتين والنظام التجاري", {"227"}),
        ("بالمادة الثانية عشرة بعد المائتين واللائحة التنفيذية", {"212"}),
        ("للمادة الخامسة والثلاثون وتعديلاتها", {"35"}),
        # False-positive guards: word ending in 'مادة' and Royal Decree 'م/53'.
        ("العمادة الأولى في الجامعة", set()),
        ("المرسوم الملكي م/53 لنظام التنفيذ", set()),
    ]
    for query, expected in ordinal_cases:
        assert _explicit_article_numbers(query) == expected, query

    # End-to-end routing for trailing-و natural Arabic queries on canceled/operative/stale arts.
    for q, exp_scope, exp_art in (
        ("المادة الخامسة والثلاثون وتعديلاتها", "canceled_article_notice", "35"),
        ("المادة الأولى بعد المائة وتعديلاتها", "canceled_article_notice", "101"),
        ("المادة السابعة والعشرون بعد المائتين وتعديلاتها", "canceled_article_notice", "227"),
    ):
        res = search_legal_provision(q, "pleadings-law")
        assert res["retrieval_scope"] == exp_scope, (q, res["retrieval_scope"])
        assert res["quotes"] == [], q
        notices = res.get("canceled_notices") or []
        assert any(n.get("article") == exp_art for n in notices), (q, notices)

    res_p11 = search_legal_provision("المادة الحادية عشرة والفقرة (ب)", "pleadings-law")
    assert res_p11["retrieval_scope"] == "verbatim_corpus"
    assert any(qt.get("article") == "11" for qt in res_p11["quotes"])

    res_l53 = search_legal_provision("المادة الثالثة والخمسون وتعديلاتها", "labor-law")
    assert res_l53["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "53" and "مائة وثمانين" in (q.get("text") or "") for q in res_l53["quotes"])

    # End-to-end routing for >=200 ordinals in pleadings-law and civil-transactions-law
    res_212 = search_legal_provision("المادة الثانية عشرة بعد المائتين", "pleadings-law")
    assert res_212["retrieval_scope"] == "canceled_article_notice"
    assert res_212["quotes"] == []
    assert any(n.get("article") == "212" for n in (res_212.get("canceled_notices") or []))

    res_235 = search_legal_provision("المادة الخامسة والثلاثون بعد المائتين", "pleadings-law")
    assert res_235["retrieval_scope"] == "canceled_article_notice"
    assert any(n.get("article") == "235" for n in (res_235.get("canceled_notices") or []))

    res_211 = search_legal_provision("المادة الحادية عشرة بعد المائتين", "pleadings-law")
    assert res_211["retrieval_scope"] == "verbatim_corpus"
    assert any(qt.get("article") == "211" for qt in res_211["quotes"])

    res_301 = search_legal_provision("المادة الأولى بعد الثلاثمائة", "civil-transactions-law")
    assert res_301["retrieval_scope"] == "verbatim_corpus"
    assert any(q.get("article") == "301" for q in res_301["quotes"])

    # Labor arts 197 & 203 are natively marked canceled in the HRSD consolidated PDF.
    for num in ("197", "203"):
        res = search_legal_provision(f"المادة {num}", "labor-law")
        assert res["retrieval_scope"] == "canceled_article_notice", num
        assert res["quotes"] == []
        notices = res.get("canceled_notices") or []
        assert any(
            n.get("article") == num
            and n.get("cancellation_signal") == "css_or_inline_status"
            for n in notices
        ), (num, notices)

    # Synthetic popup-repeal multi-op Y/M/D date regression guard stays covered.
    synthetic_repealed = {
        "article": "197",
        "status": "amended",
        "amendment_history": (
            "المادة السابعة والتسعون بعد المائة: عُدلت بالمرسوم الملكي رقم (م/46) بتاريخ 5/6/1436هـ، "
            "ثم أُلغيت هذه المادة بموجب المرسوم الملكي رقم (م/44) بتاريخ 8/2/1446هـ."
        ),
    }
    assert is_repealed_by_latest_amendment(synthetic_repealed) is not None

    # Single-segment repeal followed by re-enactment/replacement is NOT canceled.
    reenacted = {
        "article": "99",
        "status": "amended",
        "amendment_history": (
            "المادة التاسعة والتسعون: أُلغيت هذه المادة بموجب م/1، ثم أُعيدت وعدّلت لتكون بالنص الآتي: \"نص جديد\"."
        ),
    }
    assert is_repealed_by_latest_amendment(reenacted) is False


# ── 3. Source-Aware Law & Article Change/Amendment/Cancellation Detection ────

def test_detection_profiles_distinguish_boe_uqn_and_watch_capabilities():
    boe = get_detection_profile("boe_law_details")
    uqn = get_detection_profile("uqn_gazette_html")
    watch = get_detection_profile("watch_http_metadata")

    assert boe["has_law_status_header"] is True
    assert boe["has_article_css_markers"] is True
    assert boe["can_detect_article_cancellation"] is True
    assert boe["can_detect_law_cancellation"] is True

    # UQN must honestly declare that it lacks BOE's historical article markers.
    assert uqn["has_article_css_markers"] is False
    assert uqn["can_detect_article_cancellation"] is False
    assert "uqn_rss_feed_21_discovery" in uqn["law_level_signals"]

    assert watch["can_detect_article_amendment"] is False
    assert set(DETECTION_PROFILES) >= {"boe_law_details", "uqn_gazette_html", "watch_http_metadata"}

    assert normalize_law_status("ساري") == "in_force"
    assert normalize_law_status("ملغي") == "canceled"
    assert normalize_law_status("حديثة وغير نافذة") == "not_in_force"


def test_boe_change_detection_catches_law_cancel_popup_amendment_and_inline_repeal():
    pytest.importorskip("bs4")
    from scripts.ingest_laws import parse_boe

    source = {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/demo/1",
        "kind": "boe",
        "title_ar": "نظام تجريبي",
        "instrument": "مرسوم تجريبي",
        "publisher": "هيئة الخبراء",
        "min_articles": 1,
        "max_articles": 10,
    }

    html_v1 = """
    <html><body>
      <div class="col system_info">
        <div><label>الاسم</label><span>نظام تجريبي</span></div>
        <div><label>الحالة</label><span>ساري</span></div>
        <div><label>أدوات إصدار النظام</label><ul><li><a href="/BoeLaws/Laws/Viewer/1">مرسوم ملكي رقم (م/1) وتاريخ 1440/1/1هـ</a></li></ul></div>
      </div>
      <div id="divLawText">
        <div class="article_item no_alternate" data-articleid="a1">
          <h3>المادة الأولى</h3>
          <div class="HTMLContainer">تسري أحكام هذا النظام على الجميع.</div>
        </div>
        <div class="article_item no_alternate changed-article" data-articleid="a2">
          <h3>المادة الثانية</h3>
          <div class="HTMLContainer">النص الأساسي للمادة الثانية.</div>
          <div class="popup-list">المادة الثانية: - عُدلت هذه المادة بموجب المرسوم الملكي رقم (م/10) وتاريخ 1442/1/1هـ.</div>
        </div>
        <div class="article_item no_alternate" data-articleid="a3">
          <h3>المادة الثالثة</h3>
          <div class="HTMLContainer">حكم ثالث قائم حاليًا.</div>
        </div>
      </div>
    </body></html>
    """.encode("utf-8")

    # v2 simulates 4 distinct real-world legislative transitions simultaneously:
    # (1) Law-level status flips ساري -> ملغي
    # (2) Art 1 gets diacritic-only change (cosmetic, NOT substantive)
    # (3) Art 2 stays status="amended" with IDENTICAL base text, but gets a NEW
    #     second decree appended inside .popup-list!
    # (4) Art 3 gets canceled via inline repeal text (without canceled-article CSS class!)
    html_v2 = """
    <html><body>
      <div class="col system_info">
        <div><label>الاسم</label><span>نظام تجريبي</span></div>
        <div><label>الحالة</label><span>ملغي</span></div>
        <div><label>أدوات إصدار النظام</label><ul><li><a href="/BoeLaws/Laws/Viewer/1">مرسوم ملكي رقم (م/1) وتاريخ 1440/1/1هـ</a></li></ul></div>
      </div>
      <div id="divLawText">
        <div class="article_item no_alternate" data-articleid="a1">
          <h3>المادة الأولى</h3>
          <div class="HTMLContainer">تَسري أَحكامُ هذا النظامِ على الجميع.</div>
        </div>
        <div class="article_item no_alternate changed-article" data-articleid="a2">
          <h3>المادة الثانية</h3>
          <div class="HTMLContainer">النص الأساسي للمادة الثانية.</div>
          <div class="popup-list">المادة الثانية: - عُدلت هذه المادة بموجب المرسوم الملكي رقم (م/10) وتاريخ 1442/1/1هـ. - ثم عُدلت مجددًا بموجب المرسوم الملكي رقم (م/99) وتاريخ 1447/5/5هـ.</div>
        </div>
        <div class="article_item no_alternate" data-articleid="a3">
          <h3>المادة الثالثة</h3>
          <div class="HTMLContainer">أُلغيت هذه المادة بموجب المرسوم الملكي رقم (م/99).</div>
        </div>
      </div>
    </body></html>
    """.encode("utf-8")

    c1 = parse_boe(html_v1, source, "demo-law")
    c2 = parse_boe(html_v2, source, "demo-law")

    # content_sha256 MUST change!
    assert c1["content_sha256"] != c2["content_sha256"]

    # Inline repeal without CSS class is still caught as canceled + non-operative.
    art3_v2 = next(a for a in c2["articles"] if a["article"] == "3")
    assert art3_v2["status"] == "canceled"
    assert art3_v2["text_status"] == "canceled"
    assert _is_operative(art3_v2) is False

    # Structured diff catches ALL 4 transitions cleanly.
    diff = diff_corpora(c1, c2)
    assert diff["has_legislative_change"] is True
    assert diff["requires_human_review"] is True
    assert diff["law_level"]["law_status_changed"] is True
    assert diff["law_level"]["law_canceled"] is True
    assert diff["law_level"]["previous_status"] == "in_force"
    assert diff["law_level"]["current_status"] == "canceled"

    # Art 1: diacritic-only change is classified cosmetic, not substantive.
    assert [x["article"] for x in diff["article_level"]["text_changed_cosmetic_only"]] == ["1"]
    assert "1" not in [x["article"] for x in diff["article_level"]["text_changed_substantive"]]

    # Art 2: popup-only amendment addition on already-amended article is caught!
    amended_entries = diff["article_level"]["amended"]
    assert any(x["article"] == "2" and x["amendment_history_changed"] is True for x in amended_entries)

    # Art 3: cancellation caught!
    assert [x["article"] for x in diff["article_level"]["canceled"]] == ["3"]


def test_popup_only_amendment_changes_content_sha256_even_when_law_status_unchanged():
    """Isolated guard: adding a new amendment decree to .popup-list on an
    already-amended article with identical base text & law_status MUST change
    content_sha256 so write_corpus preserves the previous snapshot."""
    pytest.importorskip("bs4")
    from scripts.ingest_laws import parse_boe

    source = {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/demo/1",
        "kind": "boe",
        "title_ar": "نظام تجريبي",
        "instrument": "مرسوم تجريبي",
        "publisher": "هيئة الخبراء",
        "min_articles": 1,
        "max_articles": 5,
    }
    base = """
    <html><body>
      <div class="col system_info"><div><label>الحالة</label><span>ساري</span></div></div>
      <div class="article_item no_alternate changed-article" data-articleid="a1">
        <h3>المادة الأولى</h3>
        <div class="HTMLContainer">نص أساسي ثابت لم يتغير.</div>
        <div class="popup-list">{popup}</div>
      </div>
    </body></html>
    """
    c1 = parse_boe(base.format(popup="عُدلت بموجب م/1 بتاريخ 1440/1/1هـ").encode("utf-8"), source, "demo")
    c2 = parse_boe(base.format(popup="عُدلت بموجب م/1 ثم م/2 بتاريخ 1447/1/1هـ").encode("utf-8"), source, "demo")

    assert c1["content_sha256"] != c2["content_sha256"]
    diff = diff_corpora(c1, c2)
    assert diff["has_legislative_change"] is True
    assert diff["requires_human_review"] is True
    assert diff["article_level"]["amended"][0]["amendment_history_changed"] is True


def test_popup_repeal_and_issuance_tools_addition_caught_by_hash_and_diff():
    """Isolated guard for two subtle BOE change channels:
    (1) BOE keeps `changed-article` CSS class and appends a full-article repeal
        decree inside `.popup-list` (e.g. pleadings-law arts 35/212/227).
    (2) BOE appends a new Royal Decree to `.system_info` issuance tools."""
    pytest.importorskip("bs4")
    from scripts.ingest_laws import parse_boe

    source = {
        "url": "https://laws.boe.gov.sa/BoeLaws/Laws/LawDetails/demo/1",
        "kind": "boe",
        "title_ar": "نظام تجريبي",
        "instrument": "مرسوم تجريبي",
        "publisher": "هيئة الخبراء",
        "min_articles": 1,
        "max_articles": 5,
    }
    html_v1 = """
    <html><body>
      <div class="col system_info">
        <div><label>الحالة</label><span>ساري</span></div>
        <div><label>أدوات إصدار النظام</label><ul><li><a href="/BoeLaws/Laws/Viewer/1">مرسوم ملكي رقم (م/1)</a></li></ul></div>
      </div>
      <div class="article_item no_alternate changed-article" data-articleid="a1">
        <h3>المادة الأولى</h3>
        <div class="HTMLContainer">نص قديم للمادة الأولى.</div>
        <div class="popup-list">المادة الأولى: - عُدلت هذه المادة بموجب المرسوم الملكي رقم (م/10) وتاريخ 1442/1/1هـ.</div>
      </div>
    </body></html>
    """.encode("utf-8")
    html_v2 = """
    <html><body>
      <div class="col system_info">
        <div><label>الحالة</label><span>ساري</span></div>
        <div><label>أدوات إصدار النظام</label><ul>
          <li><a href="/BoeLaws/Laws/Viewer/1">مرسوم ملكي رقم (م/1)</a></li>
          <li><a href="/BoeLaws/Laws/Viewer/2">مرسوم ملكي رقم (م/99)</a></li>
        </ul></div>
      </div>
      <div class="article_item no_alternate changed-article" data-articleid="a1">
        <h3>المادة الأولى</h3>
        <div class="HTMLContainer">نص قديم للمادة الأولى.</div>
        <div class="popup-list">المادة الأولى: - عُدلت هذه المادة بموجب المرسوم الملكي رقم (م/10) وتاريخ 1442/1/1هـ. المادة الأولى: - أُلغيت هذه المادة وذلك بموجب المرسوم الملكي رقم (م/99) وتاريخ 1447/6/1هـ.</div>
      </div>
    </body></html>
    """.encode("utf-8")

    c1 = parse_boe(html_v1, source, "demo")
    c2 = parse_boe(html_v2, source, "demo")
    assert c1["content_sha256"] != c2["content_sha256"]

    diff = diff_corpora(c1, c2)
    assert diff["has_legislative_change"] is True
    assert diff["requires_human_review"] is True
    assert diff["law_level"]["issuance_tools_changed"] is True
    assert diff["article_level"]["canceled"] == [
        {
            "article": "1",
            "article_key": "demo:boe-a1",
            "from_status": "amended",
            "to_status": "canceled",
            "signal": "popup_repeal",
        }
    ]
    assert diff["article_level"]["amended"][0]["repealed_by_popup"] is True
