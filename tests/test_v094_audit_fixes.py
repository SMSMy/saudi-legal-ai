"""
test_v094_audit_fixes.py — regression locks for v0.9.4 Slice 1 audit fixes.

Covers:
  1. arbitration-law/art-31 label correction (and Art 21 isolation).
  2. Long OOS leaks (medical/hospital/birth, municipal/sanitation, hotel/flight)
     plus exact bigram requirement in `long_phrase_strong`, while keeping
     T4-a, T4-b, hv2-cross-004, and mixed occupational-injury queries intact.
  3. Explicit `source_id` validation in `get_legal_brief`.
  4. `_possessive_ya_base` `-تي` feminine nouns, definite prefixes after `و`/`ف`,
     nisba adjectives, dual-oblique guards, and proclitic-initial roots.
  5. `search.py` empty-compiled/underscore/prefix/error-path fixes,
     `report_source_issue` relative path & notes cap, path-traversal guards in
     `manifests.py`/`corpus.py`, `get_legal_article` None/bool guards,
     `max_sections`/`max_chars_per_section` bounds, and `placeholder_warning`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from saudi_legal_mcp import server
from saudi_legal_mcp.tools import _summary_search, corpus, fts, manifests, search
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    get_legal_article,
    search_legal_provision,
)
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_arbitration_law_art_31_corrected_and_art_21_clean():
    art31 = get_legal_article("arbitration-law", "31")
    assert art31["insufficient_evidence"] is False
    assert [q["id"] for q in art31["quotes"]] == ["arbitration-law/art-31"]
    assert art31["quotes"][0]["article_label"] == "المادة الحادية والثلاثون"
    assert "ترسل صورة مما يقدمه أحد الطرفين" in art31["quotes"][0]["text"]

    raw_arb = json.loads(
        (REPO_ROOT / "saudi_legal_mcp" / "data" / "corpus" / "arbitration-law.json").read_text(
            encoding="utf-8"
        )
    )
    rec31 = next(a for a in raw_arb["articles"] if a["id"] == "arbitration-law/art-31")
    assert rec31["source_label_correction"].startswith("MOJ gateway mislabeled Art 31")
    assert not any(a["id"] == "arbitration-law/art-21-v2" for a in raw_arb["articles"])

    art21 = get_legal_article("arbitration-law", "21")
    assert [q["id"] for q in art21["quotes"]] == ["arbitration-law/art-21"]
    assert "شرط التحكيم" in art21["quotes"][0]["text"]


def test_long_oos_queries_blocked_while_t4_and_mixed_anchor_stay_open():
    for oos_query in (
        "ما هي إجراءات تقديم شكوى خطأ طبي ضد مستشفى خاص بعد مضاعفات عملية الولادة والمطالبة بالتعويض أمام الهيئة الصحية؟",
        "ما هي غرامة المخالفات البلدية والصحية لإغلاق مطعم من قبل البلدية بسبب مخالفة اشتراطات النظافة والتراخيص؟",
        "ما هي أحكام إلغاء حجز فندق وتذاكر الطيران السياحي واسترداد المبلغ المدفوع عند تأخر الرحلة الدولية؟",
    ):
        res = search_legal_provision(oos_query, None)
        assert res["insufficient_evidence"] is True, (oos_query, res.get("quotes"))
        assert res["quotes"] == [], (oos_query, res.get("quotes"))

    t4a = search_legal_provision(
        "شركة لديها نزاع مع مقاول بخصوص تسوية ودية قبل إقامة الدعوى التجارية، هل تغني عن الإخطار؟",
        None,
    )
    assert t4a["insufficient_evidence"] is False
    assert t4a["quotes"][0]["id"] == "commercial-courts-exec-reg/art-71"

    t4b = search_legal_provision(
        "صاحب المحل طردني من شغلي فجأة بدون سبب وباقي في عقدي المحدد خمس شهور، كم تعويضي؟",
        None,
    )
    assert t4b["insufficient_evidence"] is False
    assert t4b["quotes"][0]["id"] == "labor-law/art-77"

    hv2 = json.loads(
        (REPO_ROOT / "evals" / "strict" / "holdout_v2.json").read_text(encoding="utf-8")
    )
    hv2_q = next(c["query"] for c in hv2["cases"] if c["id"] == "hv2-cross-004")
    hv2_res = search_legal_provision(hv2_q, None)
    assert "commercial-courts-exec-reg/art-71" in [q["id"] for q in hv2_res["quotes"]]

    # Mixed supported occupational-injury query stays searchable via anchor phrase.
    mixed = search_legal_provision(
        "ما حقوق العامل عند إصابة عمل وعلاجه في مستشفى بسبب العمل؟",
        "labor-law",
    )
    assert mixed["insufficient_evidence"] is False
    assert mixed["quotes"]


def test_get_legal_brief_rejects_unknown_source_id():
    res = build_legal_brief(
        "فصل العامل تعسفيًا",
        domain="labor-law-analysis",
        source_id="bogus-source-id",
    )
    assert "error" in res
    assert "did_you_mean" in res
    assert res["valid_options"] == sorted(VALID_REGULATIONS)
    assert res["insufficient_evidence"] is True
    assert res["brief"] is None
    assert res["quotes"] == []
    assert res["disclaimer"]


def test_possessive_ya_base_feminine_ti_and_guards():
    expected_map = {
        "إجازتي": "اجازه",
        "شركتي": "شركه",
        "قضيتي": "قضيه",
        "هويتي": "هويه",
        "مكافأتي": "مكافاه",
        "مدتي": "مده",
        "فريقي": "فريق",
        "بلادي": "بلاد",
        "عقدي": "عقد",
        "تعويضي": "تعويض",
    }
    for word, expected in expected_map.items():
        assert fts._possessive_ya_base(word) == expected, (word, fts._possessive_ya_base(word))

    for skipped in (
        "مائتي", "مئتي", "ومائتي",
        "وبالمكاني", "والدولي", "فالدولي",
        "دولي", "مالي", "مكاني", "يومي", "شهري", "عملي", "مهني", "مدني", "وظيفي",
        "ودولي", "بمالي", "فمكاني",
        "انهى", "مضى", "دعوى",
    ):
        assert fts._possessive_ya_base(skipped) is None, (skipped, fts._possessive_ya_base(skipped))


def test_search_security_bounds_and_path_traversal_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Risk search empty compiled tokens, underscore preservation, frame prefix, error masking.
    for q in ("???", "_", "a__b", "___foo"):
        res = search.find_risks(query=q)
        assert res["total_found"] == 0, (q, res["total_found"])
        assert res["risks"] == [], q

    assert search._strip_frame_prefix("وبالشروط") == "شروط"
    assert search._strip_frame_prefix("وفالشروط") == "شروط"

    monkeypatch.setattr(search, "get_repo_path", lambda: tmp_path)
    missing = search.find_risks(query="شرط")
    assert missing["error"] == "Dataset not found: saudi-contract-risk-dataset.csv"
    assert str(tmp_path) not in missing["error"]
    monkeypatch.undo()

    # report_source_issue relative path & notes cap.
    monkeypatch.setattr(server, "ENABLE_LOCAL_REPORTS", True)
    monkeypatch.setattr(server, "ISSUE_REPORTS_DIR", tmp_path / "reports")
    rep = server.report_source_issue("labor-law", "outdated", "valid note")
    assert rep["written"] is True
    assert "/" not in rep["path"] and "\\" not in rep["path"]
    assert rep["path"].endswith(".json")
    with pytest.raises(ValueError, match="4000"):
        server.report_source_issue("labor-law", "outdated", "س" * 4001)
    monkeypatch.undo()

    # Path traversal guards.
    for bad in ("../labor-law", "..\\labor-law", "a/b", "a\\b", "", "   "):
        assert manifests.read_manifest(bad) is None, bad
        assert corpus.load_corpus_file(bad) is None, bad

    # get_legal_article null / bool guards.
    for bad_articles in (None, True, False, [True], [None]):
        err = get_legal_article("labor-law", bad_articles)  # type: ignore[arg-type]
        assert err["retrieval_scope"] == "invalid_request", (bad_articles, err)
        assert err["insufficient_evidence"] is True
        assert err["quotes"] == []

    # search_legal_provision max_sections / max_chars_per_section bounds.
    for kwargs in (
        {"max_sections": 0},
        {"max_sections": -1},
        {"max_sections": True},
        {"max_chars_per_section": 0},
        {"max_chars_per_section": -5},
        {"max_chars_per_section": False},
    ):
        err = search_legal_provision("الأجر", "labor-law", **kwargs)
        assert err["retrieval_scope"] == "invalid_request", (kwargs, err)
        assert err["insufficient_evidence"] is True
        assert err["quotes"] == []

    # _finish_summary_result sets placeholder_warning only when dropped > 0.
    empty_res = _summary_search._finish_summary_result(
        {"source_id": "labor-law", "matched_sections": [], "insufficient_evidence": False},
        apply_confidence_gate=True,
    )
    assert empty_res["excluded_low_confidence_count"] == 0
    assert empty_res.get("placeholder_warning") is None
