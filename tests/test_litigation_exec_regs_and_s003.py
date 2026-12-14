"""
test_litigation_exec_regs_and_s003.py — Tests for the Litigation Wave
(MOJ Implementing Regulations + BOE Judicial Costs Law & Exec Reg) and
Skill S-003 (Statement of Claim — `statement-of-claim`).

Covers:
  1. MOJ `moj_gateway_json` ingestion & integrity for:
     - `commercial-courts-exec-reg` (281 operative articles)
     - `pleadings-exec-reg` (639 articles: 538 original, 17 amended operative,
       21 added operative, 63 canceled isolated)
     - `enforcement-exec-reg` (54 operative articles, 1448H Decision 617)
  2. BOE Judicial Costs instruments (`judicial-costs-law` 23 arts +
     `judicial-costs-exec-reg` 17 arts).
  3. MOJ URL provenance (`laws.moj.gov.sa/legislation/<serial>` -> `law_document_url`),
     compound regulation numbering (`1/163`, `5/17`, `5/3`, Arabic-Indic `٥/١٧`),
     and paragraph non-confusion (`فقرة 2 من المادة 31` -> ONLY `31`).
  4. MOJ change detection (`moj_gateway_json` profile vs `boe_law_details` vs
     `uqn_gazette_html`, `statuteVersionId`, `changeDecree`, `isCancelled`,
     and `isChangePublished=False` fail-closed guard).
  5. Skill S-003 (`statement-of-claim`): all 5 owner-approved components,
     mandatory draft banner, machine-readable `skill_links`, verified article
     citations against local `corpus/`, and honest `known_gaps` separation.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from saudi_legal_mcp.tools.catalog import domain_coverage, get_catalog_entry
from saudi_legal_mcp.tools.change_detection import (
    DETECTION_PROFILES,
    diff_corpora,
    get_detection_profile,
)
from saudi_legal_mcp.tools.corpus import (
    _explicit_article_numbers,
    _fts_index_for,
    _is_operative,
    corpus_file_stats,
    get_article,
    has_corpus,
    load_corpus_file,
)
from saudi_legal_mcp.tools.provenance import (
    LINK_DOCUMENT,
    TEXT_ORIGIN_OFFICIAL,
    TEXT_ORIGIN_REASONING_GUIDE,
    classify_url,
)
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.skills import VALID_DOMAINS, read_skill

REPO_ROOT = Path(__file__).parent.parent


# ── 1. MOJ & BOE Litigation Wave Corpus Integrity ────────────────────────────

@pytest.mark.parametrize(
    ("stem", "expected_count", "expected_profile", "expected_url_substr"),
    [
        ("commercial-courts-exec-reg", 281, "moj_gateway_json", "laws.moj.gov.sa/legislation/AOQoW16lDlm3PYZCshWpNw"),
        ("pleadings-exec-reg", 639, "moj_gateway_json", "laws.moj.gov.sa/legislation/3PpcH7Pox63dH0Jw82s-UA"),
        ("enforcement-exec-reg", 54, "moj_gateway_json", "laws.moj.gov.sa/legislation/x_FJkA-Ltfan7NZMbMf60Q"),
        ("judicial-costs-law", 23, "boe_law_details", "laws.boe.gov.sa/BoeLaws/Laws/LawDetails/3e368087-7b31-46e7-8005-ada100b8f703/1"),
        ("judicial-costs-exec-reg", 17, "boe_law_details", "laws.boe.gov.sa/BoeLaws/Laws/LawDetails/d7e8efd3-4021-4413-8255-ae7c00f190de/1"),
    ],
)
def test_litigation_wave_corpora_integrity_hashes_and_document_links(
    stem: str,
    expected_count: int,
    expected_profile: str,
    expected_url_substr: str,
):
    from scripts.ingest_laws import corpus_content_sha256

    corpus = load_corpus_file(stem)
    assert corpus is not None
    assert corpus["article_count"] == expected_count
    assert len(corpus["articles"]) == expected_count
    assert corpus["change_detection_profile"] == expected_profile
    assert expected_url_substr in corpus["document_url"]
    assert classify_url(corpus["document_url"])["link_type"] == LINK_DOCUMENT

    meta = corpus["law_metadata"]
    assert meta["law_status"] == "in_force"

    # Recompute content_sha256 and confirm exact match.
    expected_sha = corpus_content_sha256(
        corpus["articles"],
        law_status=meta.get("law_status"),
        issuance_tools=meta.get("issuance_tools"),
        statute_version_id=meta.get("statute_version_id"),
        change_decree=meta.get("change_decree"),
    )
    assert corpus["content_sha256"] == expected_sha

    for art in corpus["articles"]:
        assert art["text"].strip() or art["status"] == "canceled"
        assert not re.search(r"<[^>]+>", art["text"])
        assert "&nbsp;" not in art["text"]
        assert art["sha256"] == hashlib.sha256(art["text"].encode("utf-8")).hexdigest()


def test_pleadings_exec_reg_status_split_and_63_canceled_isolation():
    corpus = load_corpus_file("pleadings-exec-reg")
    assert corpus is not None
    stats = corpus_file_stats("pleadings-exec-reg")
    assert stats["article_count"] == 639
    assert stats["in_force_count"] == 538
    assert stats["amended_count"] == 17
    assert stats["added_count"] == 21
    assert stats["canceled_count"] == 63
    assert stats["active_count"] == 576
    # MOJ publishes consolidated operative text for its 17 isChangePublished=True rows
    assert stats["operative_count"] == 576

    fts_idx = _fts_index_for("pleadings-exec-reg")
    op_keys = {a["article_key"] for a in fts_idx.operative_rows}
    canceled_arts = [a for a in corpus["articles"] if a["status"] == "canceled"]
    assert len(canceled_arts) == 63
    # D-027: MOJ reuses display numbers (3/65, 3/104, 3/166) with a NEW distinct
    # moj-<id> article_key for the operative replacement while retaining the old
    # canceled node. Verify ZERO canceled article_keys ever enter FTS5 or
    # get_article(), and purely canceled numbers return None.
    replaced_display_nums = {"3/65", "3/104", "3/166"}
    for art in canceled_arts:
        assert art["text_status"] == "canceled"
        assert art["quote_policy"] == "historical_only"
        assert _is_operative(art) is False
        assert art["article_key"] not in op_keys
        fetched = get_article("pleadings-exec-reg", art["article"])
        if art["article"] in replaced_display_nums:
            assert fetched is not None
            assert fetched["article_key"] != art["article_key"]
            assert _is_operative(fetched) is True
        else:
            assert fetched is None, art["article"]

    # MOJ consolidated amended row (5/3) is operative and quotable verbatim
    art_5_3 = get_article("pleadings-exec-reg", "5/3")
    assert art_5_3 is not None
    assert art_5_3["status"] == "amended"
    assert art_5_3["is_change_published"] is True
    assert _is_operative(art_5_3) is True
    assert get_article("pleadings-exec-reg", "٥/٣")["article"] == "5/3"


# ── 2. Compound Regulation Numbering & Verbatim Retrieval ────────────────────

def test_compound_regulation_numbers_and_paragraph_non_confusion():
    assert _explicit_article_numbers("المادة 1/163 من اللوائح التنفيذية") == {"1/163"}
    assert _explicit_article_numbers("الفقرة ٥/١٧ من لائحة المرافعات") == {"5/17"}
    assert _explicit_article_numbers("اللائحة 1/66") == {"1/66"}
    # Plain paragraph reference must NEVER be mistaken for an article number.
    assert _explicit_article_numbers("فقرة 2 من المادة 31") == {"31"}
    assert _explicit_article_numbers("اللائحة التنفيذية ١٤٤٨هـ") == set()

    # Canceled compound article (5/17 & 1/187) must trigger canceled_article_notice.
    for q, exp in (("المادة 5/17", "5/17"), ("الفقرة ٥/١٧", "5/17"), ("المادة 1/187", "1/187")):
        res = search_legal_provision(q, "pleadings-exec-reg")
        assert res["retrieval_scope"] == "canceled_article_notice", q
        assert res["insufficient_evidence"] is True
        assert res["quotes"] == []
        assert any(n["article"] == exp for n in res.get("canceled_notices", []))

    # Operative compound articles retrieve verbatim with MOJ law_document_url.
    res_163 = search_legal_provision("المادة 1/163", "pleadings-exec-reg")
    assert res_163["retrieval_scope"] == "verbatim_corpus"
    assert res_163["quotes"][0]["article"] == "1/163"
    assert res_163["quotes"][0]["citations"][0]["link_type"] == LINK_DOCUMENT

    res_5_3 = search_legal_provision("المادة 5/3", "pleadings-exec-reg")
    assert res_5_3["retrieval_scope"] == "verbatim_corpus"
    assert res_5_3["quotes"][0]["article"] == "5/3"

    # Topical queries (no explicit article number) on compound-numbered
    # pleadings-exec-reg must NOT be dropped by Phase C summary anchoring.
    for topical_q, expected_art in (
        ("الحكم بصرف النظر عن الدعوى لعدم تحريرها وطرق الاعتراض", "1/66"),
        ("تدوين الحكم في الضبط بانتهاء المداولة ولو نطق به", "1/163"),
        ("التعويض عما لحق المتضرر من ضرر الدعوى", "5/3"),
        ("ترفع صحيفة الدعوى بعد توقيعها إلى المحكمة المختصة", "1/41"),
    ):
        res_top = search_legal_provision(topical_q, "pleadings-exec-reg")
        assert res_top["retrieval_scope"] == "verbatim_corpus", topical_q
        assert res_top["text_origin"] == TEXT_ORIGIN_OFFICIAL, topical_q
        assert any(q["article"] == expected_art for q in res_top["quotes"]), (
            topical_q, [q["article"] for q in res_top["quotes"]]
        )

    # Duplicate display numbers in pleadings-exec-reg:
    # - 3/65 has operative replacement + old canceled node -> quotes operative
    #   and clarifies the duplicate-number canceled banner in answer_markdown.
    res_3_65 = search_legal_provision("المادة 3/65", "pleadings-exec-reg")
    assert res_3_65["retrieval_scope"] == "verbatim_corpus"
    assert [q["id"] for q in res_3_65["quotes"]] == ["pleadings-exec-reg/art-3/65"]
    assert any(n["article_id"] == "pleadings-exec-reg/art-3/65-v2" for n in res_3_65.get("canceled_notices", []))
    assert "النسخة النافذة البديلة" in (res_3_65.get("answer_markdown") or "")

    # - 3/179 has BOTH nodes canceled -> canceled_article_notice with quotes=[].
    res_3_179 = search_legal_provision("المادة 3/179", "pleadings-exec-reg")
    assert res_3_179["retrieval_scope"] == "canceled_article_notice"
    assert res_3_179["quotes"] == []
    assert len(res_3_179.get("canceled_notices") or []) == 2


def test_litigation_wave_verbatim_retrieval_across_new_instruments():
    # Commercial Courts Exec Reg: pre-litigation notice & unlinked claims
    res_notice = search_legal_provision("بيانات الإخطار الأطراف وموضوع النزاع", "commercial-courts-exec-reg")
    assert res_notice["retrieval_scope"] == "verbatim_corpus"
    assert res_notice["text_origin"] == TEXT_ORIGIN_OFFICIAL
    assert any(q["article"] == "70" for q in res_notice["quotes"])

    res_link = search_legal_provision("ارتباط بين الطلبات حال تعددها عدم قبول الدعوى", "commercial-courts-exec-reg")
    assert any(q["article"] == "77" for q in res_link["quotes"])

    # Enforcement Exec Reg 1448H: reciprocity burden of proof
    res_enf = search_legal_provision("عبء إثبات تحقق المعاملة بالمثل طالب التنفيذ", "enforcement-exec-reg")
    assert res_enf["retrieval_scope"] == "verbatim_corpus"
    assert any(q["article"] == "9" for q in res_enf["quotes"])

    # Judicial Costs Law: 25% non-framing penalty & worker exemption
    res_pen = search_legal_provision("عدم قبولها لعدم تحريرها تكاليف قضائية إضافية", "judicial-costs-law")
    assert any(q["article"] == "4" for q in res_pen["quotes"])

    res_exempt = search_legal_provision("العمال المشمولون بنظام العمل لا تفرض التكاليف القضائية", "judicial-costs-law")
    assert any(q["article"] == "17" for q in res_exempt["quotes"])

    # Judicial Costs Exec Reg: 5%/4%/3%/2% tiers and enforcement 2%
    res_tiers = search_legal_provision("نسبة خمسة بالمائة أقل من مائة ألف ريال الدعوى المحددة القيمة", "judicial-costs-exec-reg")
    assert any(q["article"] == "2" for q in res_tiers["quotes"])


# ── 3. MOJ Gateway JSON Change Detection Profile & Diff Engine ───────────────

def test_moj_gateway_json_detection_profile_and_diff_transitions():
    pytest.importorskip("bs4")
    from scripts.ingest_laws import parse_moj

    moj_profile = get_detection_profile("moj_gateway_json")
    boe_profile = get_detection_profile("boe_law_details")
    assert set(DETECTION_PROFILES) >= {
        "boe_law_details",
        "moj_gateway_json",
        "uqn_gazette_html",
        "watch_http_metadata",
    }
    assert moj_profile["has_structured_json_status"] is True
    assert moj_profile["amended_text_is_consolidated"] is True
    assert moj_profile["can_detect_article_cancellation"] is True
    assert boe_profile["has_article_css_markers"] is True

    source = {
        "url": "https://laws-gateway.moj.gov.sa/apis/legislations/v1/statute/get-Statute-gateway-Detail?Serial=DEMO",
        "document_url": "https://laws.moj.gov.sa/legislation/DEMO",
        "kind": "moj",
        "title_ar": "لائحة تجريبية",
        "instrument": "قرار وزير العدل التجريبي",
        "publisher": "وزارة العدل",
        "min_articles": 1,
        "max_articles": 10,
    }

    payload_v1 = {
        "model": {
            "name": "لائحة تجريبية",
            "serial": "DEMO",
            "statuteId": "STAT-1",
            "statuteVersionId": "VER-1",
            "legalStatueName": "ساري",
            "legalStatus": "Active",
            "issuanceDepartmentTool": "قرار رقم 1",
            "changeDecree": None,
            "statuteFlowHistoryDataList": [],
            "statuteStructure": [
                {
                    "type": 3,
                    "name": "الباب الأول",
                    "items": [
                        {
                            "type": 1,
                            "id": "N1",
                            "sequence": "١/١",
                            "name": "",
                            "text": "<p>نص &nbsp; المادة الأولى الأصلي.</p>",
                            "legalStatusName": "اصلية",
                            "isCancelled": False,
                            "isChangePublished": False,
                            "decree": None,
                            "decreeDate": None,
                        },
                        {
                            "type": 1,
                            "id": "N2",
                            "sequence": "٢/١",
                            "name": "",
                            "text": "<p>نص المادة الثانية القائم.</p>",
                            "legalStatusName": "اصلية",
                            "isCancelled": False,
                            "isChangePublished": False,
                            "decree": None,
                            "decreeDate": None,
                        },
                    ],
                }
            ],
        }
    }

    # v2 simulates:
    # (1) statuteVersionId bumped VER-1 -> VER-2 + changeDecree set + law canceled
    # (2) N1 marked amended with isChangePublished=False -> MUST fail closed (base_not_operative)
    # (3) N2 marked isCancelled=True + legalStatusName="ملغاة" -> canceled/historical_only
    payload_v2 = {
        "model": {
            "name": "لائحة تجريبية",
            "serial": "DEMO",
            "statuteId": "STAT-1",
            "statuteVersionId": "VER-2",
            "legalStatueName": "ملغي",
            "legalStatus": "Cancelled",
            "issuanceDepartmentTool": "قرار رقم 1",
            "changeDecree": {"decree": "قرار رقم 99", "decreeDate": "1448-06-01T00:00:00"},
            "statuteFlowHistoryDataList": [{"statusName": "تحديث تشريع"}],
            "statuteStructure": [
                {
                    "type": 3,
                    "name": "الباب الأول",
                    "items": [
                        {
                            "type": 1,
                            "id": "N1",
                            "sequence": "١/١",
                            "name": "",
                            "text": "<p>نص المادة الأولى غير المنشور تعديله.</p>",
                            "legalStatusName": "معدلة",
                            "isCancelled": False,
                            "isChangePublished": False,
                            "decree": "قرار رقم 99",
                            "decreeDate": "1448-06-01T00:00:00",
                        },
                        {
                            "type": 1,
                            "id": "N2",
                            "sequence": "٢/١",
                            "name": "",
                            "text": "<p>نص المادة الثانية الملغاة.</p>",
                            "legalStatusName": "ملغاة",
                            "isCancelled": True,
                            "isChangePublished": True,
                            "decree": "قرار رقم 99",
                            "decreeDate": "1448-06-01T00:00:00",
                        },
                    ],
                }
            ],
        }
    }

    c1 = parse_moj(json.dumps(payload_v1, ensure_ascii=False).encode("utf-8"), source, "demo-moj")
    c2 = parse_moj(json.dumps(payload_v2, ensure_ascii=False).encode("utf-8"), source, "demo-moj")

    assert "&nbsp;" not in c1["articles"][0]["text"]
    assert c1["content_sha256"] != c2["content_sha256"]

    # Unpublished MOJ amendment MUST fail closed!
    n1_v2 = next(a for a in c2["articles"] if a["article"] == "1/1")
    assert n1_v2["status"] == "amended"
    assert n1_v2["text_status"] == "base_not_operative"
    assert _is_operative(n1_v2) is False

    # Cancelled MOJ article MUST fail closed!
    n2_v2 = next(a for a in c2["articles"] if a["article"] == "2/1")
    assert n2_v2["status"] == "canceled"
    assert n2_v2["text_status"] == "canceled"
    assert _is_operative(n2_v2) is False

    diff = diff_corpora(c1, c2)
    assert diff["has_legislative_change"] is True
    assert diff["requires_human_review"] is True
    assert diff["law_level"]["law_canceled"] is True
    assert diff["law_level"]["statute_version_changed"] is True
    assert diff["law_level"]["change_decree_changed"] is True
    assert [x["article"] for x in diff["article_level"]["canceled"]] == ["2/1"]
    assert any(x["article"] == "1/1" for x in diff["article_level"]["amended"])


# ── 4. Skill S-003 (Statement of Claim) Contract & Citation Verification ─────

def test_s003_statement_of_claim_skill_contract_and_verified_citations():
    assert "statement-of-claim" in VALID_DOMAINS
    res = read_skill("statement-of-claim", include_content=True, max_chars=25000)
    assert res["text_origin"] == TEXT_ORIGIN_REASONING_GUIDE
    assert res["verification_status"] == "not_applicable"
    content = res["content"] or ""

    # Mandatory draft banner & all 5 approved components (docs/skills-plan.md §7)
    assert "مسودة للمراجعة المهنية — ليست لوثيقة تُرفع" in content
    for required_marker in (
        "المكون 1",
        "المكون 2",
        "المكون 3",
        "المكون 4",
        "المكون 5",
        "نموذج حقول ناجز",
        "المذكرة الشارحة المرفقة",
        "IRAC",
        "Anti-Slop",
        "Progressive Disclosure",
        "examples/statement-of-claim/",
    ):
        assert required_marker in content, f"Missing S-003 element: {required_marker}"

    # Few-shot README slot exists and honestly notes awaiting anonymized exemplars
    readme = REPO_ROOT / "saudi_legal_mcp" / "data" / "examples" / "statement-of-claim" / "README.md"
    assert readme.exists()
    assert "Progressive Disclosure" in readme.read_text(encoding="utf-8")

    # Every explicit `source/art-N` citation inside statement-of-claim.md MUST
    # actually exist in the local verbatim corpus (skills-plan §6 gate #2).
    refs = re.findall(r"`([a-z0-9-]+)/art-([0-9]+(?:/[0-9]+)?(?:-مكرر(?:-[0-9]+)?)?)`", content)
    assert len(refs) >= 18
    for source_id, raw_art in refs:
        assert has_corpus(source_id), f"Cited source {source_id} has no local corpus"
        corpus = load_corpus_file(source_id)
        assert corpus is not None
        art_num = raw_art.replace("-", " ") if "مكرر" in raw_art else raw_art
        assert any(
            str(a.get("article")) == art_num for a in corpus["articles"]
        ), f"Cited article {source_id}/art-{raw_art} does not exist in corpus!"

    # Catalog domain_coverage separates verbatim instruments from honest known_gaps.
    cov = domain_coverage("statement-of-claim")
    verbatim = set(cov["coverage"]["verbatim_instruments"])
    gaps = set(cov["coverage"]["known_gaps"])
    for req_src in (
        "commercial-courts",
        "commercial-courts-exec-reg",
        "pleadings-law",
        "pleadings-exec-reg",
        "enforcement-law",
        "enforcement-exec-reg",
        "judicial-costs-law",
        "judicial-costs-exec-reg",
        "evidence-law",
        "labor-law",
        "labor-exec-reg",
        "gosi-law",
        "gosi-exec-reg",
        "gosi-law-1421",
        "saned-law",
    ):
        assert req_src in verbatim, req_src
    # Wave G3/G4 closed labor-exec-regulations and gosi-law gaps.
    assert not ({"labor-exec-regulations", "gosi-law"} & gaps)
    assert not (verbatim & gaps)

    # Final Gaps Wave closed commercial-agency-law into official_verbatim_local.
    agency = get_catalog_entry("commercial-agency-law")
    assert agency is not None and agency["known_gap"] is False
    assert agency["content_status"] == "official_verbatim_local"
