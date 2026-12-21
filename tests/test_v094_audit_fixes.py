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
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from saudi_legal_mcp import server
from saudi_legal_mcp.tools import (
    _notices,
    _summary_search,
    corpus,
    fts,
    manifests,
    provenance,
    reranker,
    search,
)
from saudi_legal_mcp.tools.reasoning import (
    build_legal_brief,
    get_legal_article,
    search_legal_provision,
)
from saudi_legal_mcp.tools.skills import read_skill
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS, read_source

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


# ── Slice 2 regression tests ──────────────────────────────────────────────────


def _assert_clean_truncation(truncated: str, original: str, max_chars: int) -> None:
    assert len(truncated) <= max_chars
    tail = truncated.rstrip()
    assert not tail.endswith(("- [", "**", "`"))
    if tail.endswith("…"):
        inner = tail[:-1].rstrip()
        if inner and " " in inner:
            last_word = inner.splitlines()[-1].split()[-1]
            # Verify the trailing word appears as a complete token in `original`
            # (never sliced mid-word).
            assert re.search(
                rf"(?<![\w\u0600-\u06FF]){re.escape(last_word)}(?![\w\u0600-\u06FF])",
                original,
            ), f"mid-word cut detected for {last_word!r} in {tail[-60:]!r}"


@pytest.mark.parametrize(
    "query",
    [
        "هل يجوز للبلدية إغلاق المحل التجاري وتغريم المالك بسبب مخالفة الاشتراطات الصحية",
        "فسخ عقد حجز الفندق وطلب استرداد المبلغ بسبب تأخير الطيران وتغيير الموعد",
        "هل يحق للمريض مقاضاة المستشفى الخاص والحصول على تعويض عن خطأ طبي أثناء الولادة",
    ],
)
def test_swarm_literal_oos_queries_abstain_globally(query: str):
    res = search_legal_provision(query, source_id=None)
    assert res["insufficient_evidence"] is True
    assert res["quotes"] == []


def test_slice2_clean_truncation_and_arabic_brief_status(tmp_path: Path):
    # 1. _summary_search uses truncate_clean_markdown.
    src_dir = tmp_path / "sources"
    src_dir.mkdir()
    synth_body = (
        "يستحق المتضرر التعويض العادل عن الأضرار المادية المباشرة الناتجة عن "
        "الإخلال بالالتزامات التعاقدية الثابتة بموجب المستندات الرسمية المعتمدة "
        "وتُقدَّر قيمة التعويض وفق ما لحق الدائن من خسارة وما فاته من كسب متوقع.\n"
        "- [بند ناقص مفتوح"
    )
    (src_dir / "synth-law.md").write_text(
        f"# نظام تجريبي\n\n## التعويض عن الضرر\n{synth_body}\n",
        encoding="utf-8",
    )
    sum_res = _summary_search._summary_search(
        "التعويض",
        "synth-law",
        max_sections=1,
        max_chars_per_section=120,
        repo_path_fn=lambda: tmp_path,
    )
    assert sum_res["total_matched"] == 1
    _assert_clean_truncation(sum_res["matched_sections"][0]["body"], synth_body, 120)

    # 2. skills.py full content & section truncation preserve content_truncated accurately.
    skill_full = read_skill("contract-review", include_content=True, max_chars=260)
    assert skill_full["content_truncated"] is True
    raw_skill_text = (
        REPO_ROOT / "saudi_legal_mcp" / "data" / "skills" / "contract-review.md"
    ).read_text(encoding="utf-8")
    _assert_clean_truncation(skill_full["content"], raw_skill_text, 260)

    skill_sec = read_skill("contract-review", section="Red Flags", max_chars=220)
    assert skill_sec["content_truncated"] is True
    _assert_clean_truncation(skill_sec["content"], raw_skill_text, 220)

    # 3. sources.py corpus overview & legacy summary source truncation.
    src_overview = read_source("labor-law", include_content=True, max_chars=260)
    assert src_overview["content_truncated"] is True
    _assert_clean_truncation(src_overview["content"], src_overview["content"], 260)

    src_sec = read_source("labor-law", section="فهرس", max_chars=180)
    assert src_sec["content_truncated"] is True
    _assert_clean_truncation(src_sec["content"], src_sec["content"], 180)

    legacy_full = read_source("zatca-e-invoicing", include_content=True, max_chars=260)
    raw_legacy_text = (
        REPO_ROOT / "saudi_legal_mcp" / "data" / "sources" / "zatca-e-invoicing.md"
    ).read_text(encoding="utf-8")
    assert legacy_full["content_truncated"] is True
    _assert_clean_truncation(legacy_full["content"], raw_legacy_text, 260)

    # 4. _notices._amendment_notice truncates latest_history_excerpt cleanly at 600 chars.
    long_history = "المادة الخامسة: " + ("تعديل نظامي تفصيلي حول الالتزامات المالية والتنظيمية " * 18)
    notice = _notices._amendment_notice(
        {
            "id": "synth/art-5",
            "article": "5",
            "article_label": "المادة الخامسة",
            "status": "amended",
            "text_status": "base_not_operative",
            "amendment_history": long_history,
        }
    )
    _assert_clean_truncation(notice["latest_history_excerpt"], long_history, 600)

    # 5. _brief_renderer handles a 4300-char scenario cleanly & renders Arabic status.
    long_scenario = (
        "وقعت عقد عمل جديد "
        + ("وتفاصيل طويلة حول الأجر وساعات العمل والإجازة السنوية " * 85)
    )
    assert len(long_scenario) >= 4300
    brief_res = build_legal_brief(
        long_scenario,
        domain="labor-law-analysis",
        source_id="labor-law",
    )
    brief = brief_res["brief"]
    assert isinstance(brief, str)
    assert len(brief) <= 4000
    assert "الحالة: نافذ" in brief
    assert "الحالة: in_force" not in brief
    assert "*الأدلة المستخدمة:" in brief
    assert not brief.rstrip().endswith(("- [", "**", "`"))

    # 6. provenance.truncate_clean_markdown preserves valid Markdown tables.
    tbl = "مقدمة\n\n| البند | الحكم |\n|---|---|\n| أ | ب |\n| ج | د |\n\n---"
    tbl_kept = provenance.truncate_clean_markdown(tbl, 500)
    assert "| البند | الحكم |" in tbl_kept
    assert "|---|---|" in tbl_kept
    assert "| أ | ب |" in tbl_kept
    assert "| ج | د |" in tbl_kept

    tbl_mid = "مقدمة\n\n| البند | الحكم |\n|---|---|\n| أ | ب |\n| صف طويل مقطوع"
    tbl_mid_cut = provenance.truncate_clean_markdown(tbl_mid, 60)
    assert "| البند | الحكم |" in tbl_mid_cut
    assert "| أ | ب |" in tbl_mid_cut
    assert "صف طويل" not in tbl_mid_cut

    tbl_sep = "مقدمة واضحة\n\n| البند | الحكم |\n|---|---|"
    assert provenance.truncate_clean_markdown(tbl_sep, 200) == "مقدمة واضحة"

    prose_pipe = "نص عادي ينتهي بفاصل غير مكتمل |"
    assert provenance.truncate_clean_markdown(prose_pipe, 200) == "نص عادي ينتهي بفاصل غير مكتمل"


def test_global_search_as_of_and_reranker_load_error_no_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    res_hit = search_legal_provision("الأجر الإضافي للعامل", source_id=None, as_of="2026-12-20")
    assert res_hit["as_of"] == "2026-12-20"
    assert res_hit["quotes"]

    res_miss = search_legal_provision(
        "غرامة قطع الإشارة الحمراء في نظام المرور",
        source_id=None,
        as_of="2026-12-20",
    )
    assert res_miss["insufficient_evidence"] is True
    assert res_miss["as_of"] == "2026-12-20"

    # When OnnxSemanticReranker fails to load, FTS must NOT stamp `_reranker`.
    rr = reranker.OnnxSemanticReranker(model_dir=tmp_path / "missing_model")
    idx = corpus._fts_index_for("labor-law")
    with pytest.warns(RuntimeWarning):
        rows = idx.query_operative("مكافأة نهاية الخدمة", limit=3, reranker=rr)
    assert rows
    assert rr.load_error
    assert all("_reranker" not in r for r in rows)

    # Legacy tokenizers < 1.0 API: padding object accessed via getattr.
    model_dir = tmp_path / "fake_legacy_tok"
    model_dir.mkdir()
    (model_dir / "model.onnx").write_bytes(b"fake")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    captured_pad: dict = {}

    class _LegacyTokenizer:
        padding = SimpleNamespace(
            direction="right",
            pad_id=1,
            pad_type_id=0,
            pad_token="<pad>",
        )

        @classmethod
        def from_file(cls, _path: str) -> "_LegacyTokenizer":
            return cls()

        def enable_truncation(self, *, max_length: int) -> None:
            self.max_length = max_length

        def enable_padding(self, **kwargs: object) -> None:
            captured_pad.update(kwargs)

        def token_to_id(self, _tok: str) -> int | None:
            return None

    class _FakeSessionOptions:
        intra_op_num_threads = 0
        inter_op_num_threads = 0

    class _FakeInferenceSession:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def get_inputs(self) -> list[object]:
            return [SimpleNamespace(name="input_ids")]

        def get_outputs(self) -> list[object]:
            return [SimpleNamespace(shape=[1, 1])]

    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace())
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            SessionOptions=_FakeSessionOptions,
            InferenceSession=_FakeInferenceSession,
        ),
    )
    monkeypatch.setitem(sys.modules, "tokenizers", SimpleNamespace(Tokenizer=_LegacyTokenizer))

    legacy_rr = reranker.OnnxSemanticReranker(model_dir=model_dir)
    assert legacy_rr._ensure_loaded() is True
    assert captured_pad["pad_id"] == 1
    assert captured_pad["pad_token"] == "<pad>"
    assert captured_pad["direction"] == "right"
    assert captured_pad["pad_type_id"] == 0


def test_skills_hygiene_and_catalog_sync_v094():
    skills_dir = REPO_ROOT / "saudi_legal_mcp" / "data" / "skills"
    skill_files = sorted(skills_dir.glob("*.md"))
    assert len(skill_files) >= 10
    for sf in skill_files:
        text = sf.read_text(encoding="utf-8")
        assert "[يحتاج تحقق" not in text, sf.name
        for lineno, line in enumerate(text.splitlines(), 1):
            assert not ("م/191" in line and "1443هـ" in line), f"{sf.name}:{lineno}: {line}"

    soc_text = (skills_dir / "statement-of-claim.md").read_text(encoding="utf-8")
    fm_match = re.match(r"^---\n(.*?)\n---", soc_text, flags=re.DOTALL)
    assert fm_match is not None
    fm = fm_match.group(1)
    assert "legal-profession-law" in fm
    assert "legal-profession-exec-reg" in fm
    assert "known_gaps: []" in fm
    for line in soc_text.splitlines():
        if "summary_after_stale_fallback" in line:
            assert "المادة 16" not in line
            assert "80/53/75" not in line

    re_text = (skills_dir / "real-estate-contracts.md").read_text(encoding="utf-8")
    assert "النص الأساسي غير نافذ" not in re_text
