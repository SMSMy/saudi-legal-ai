"""
test_v091_slice2_global_arabic_xrefs.py — Slice 2 regression & invariant tests.

Covers:
  1. `xrefs.related_articles_for`: sorts candidate edges by `_RELATION_PRIORITY`
     BEFORE deduplicating by `seen_targets` so `implements_parent`/`implemented_by`
     always win over `cites_internal`/`cited_by_internal` for the same target.
  2. `_practice_token_keys` morphology fix: definite-stripped lexical words such as
     «الودية» / «ودية» / «لديه» / «الوفاء» / «الولادة» / «الوكالة» no longer erode
     into criminal «ديه», while real «الدية» / «والدية» / «بالدية» / «للدية» / «دية»
     remain blocked fail-closed.
  3. Calibrated `is_global=True` acceptance gate for long descriptive legal queries
     (`n_sub_terms >= 6`, `bigram_hits == 0`) while keeping long OOS queries at 0 quotes.
  4. A/B-verified `arabic.py` cleanup lock keeping `CONTEXTUAL_TERM_ALIASES` and real
     semantic bridges while ensuring removed inflectional entries stay absent.
"""
from __future__ import annotations

import json
from pathlib import Path

from saudi_legal_mcp.tools import arabic, xrefs
from saudi_legal_mcp.tools.reasoning import search_legal_provision


def test_xrefs_relation_priority_wins_before_target_deduplication(tmp_path: Path, monkeypatch):
    fake_xrefs = {
        "schema_version": "1.0.0",
        "articles": {
            "fake-reg/art-1": [
                {"article_id": "fake-law/art-10", "relation": "cites_internal"},
                {"article_id": "fake-law/art-10", "relation": "implements_parent"},
                {"article_id": "fake-law/art-20", "relation": "cited_by_internal"},
                {"article_id": "fake-law/art-20", "relation": "implemented_by"},
            ],
            "fake-reg/art-2": [
                {"article_id": "fake-law/art-30", "relation": "cites_internal"},
            ],
            "fake-reg/art-3": [
                {"article_id": "fake-law/art-30", "relation": "implements_parent"},
            ],
        },
    }
    xrefs_file = tmp_path / "article_xrefs.json"
    xrefs_file.write_text(json.dumps(fake_xrefs, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(xrefs, "_xrefs_path", lambda: xrefs_file)
    xrefs.clear_xrefs_cache()
    try:
        single = xrefs.related_articles_for(["fake-reg/art-1"], limit=10)
        by_id = {r["article_id"]: r["relation"] for r in single}
        assert len(single) == 2
        assert by_id == {
            "fake-law/art-10": "implements_parent",
            "fake-law/art-20": "implemented_by",
        }

        multi = xrefs.related_articles_for(["fake-reg/art-2", "fake-reg/art-3"], limit=10)
        assert len(multi) == 1
        assert multi[0]["article_id"] == "fake-law/art-30"
        assert multi[0]["relation"] == "implements_parent"
    finally:
        xrefs.clear_xrefs_cache()


def test_practice_token_keys_preserves_diya_guard_without_corrupting_roots():
    for safe_word in ("الودية", "ودية", "لديه", "الوفاء", "الولادة", "الوكالة"):
        assert arabic.find_unsupported_practice_area_terms([safe_word]) == [], safe_word

    for criminal_word in ("الدية", "والدية", "بالدية", "للدية", "دية"):
        assert arabic.find_unsupported_practice_area_terms([criminal_word]), criminal_word

    res_ladayh = search_legal_provision(
        "صاحب العمل لديه عامل استقال قبل انتهاء عقده فكم يستحق من مكافأة نهاية الخدمة؟",
        None,
    )
    assert res_ladayh["insufficient_evidence"] is False
    assert any(q["id"] == "labor-law/art-85" for q in res_ladayh["quotes"])

    res_amicable = search_legal_provision(
        "هل يغني إثبات اللجوء إلى المصالحة أو الوساطة أو التسوية الودية قبل قيد الدعوى التجارية عن الإخطار؟",
        None,
    )
    assert res_amicable["insufficient_evidence"] is False
    assert any(q["id"] == "commercial-courts-exec-reg/art-71" for q in res_amicable["quotes"])


def test_global_long_descriptive_legal_query_passes_while_long_oos_abstain():
    legal_res = search_legal_provision(
        "عندما يرفض المؤجر إجراء الصيانة الضرورية والأساسية اللازمة للانتفاع بالعين المؤجرة فماذا يحق للمستأجر فعله؟",
        None,
    )
    assert legal_res["insufficient_evidence"] is False
    assert any(q["id"] == "civil-transactions-law/art-419" for q in legal_res["quotes"])

    for oos_query in (
        "هل يسمح نظام المرور بقطع الإشارة الحمراء وتجاوز السرعة المحددة على الطريق السريع دون مخالفة؟",
        "شروط وإجراءات استخراج رخصة القيادة وتجديد استمارة السيارة والفحص الدوري للمركبة",
        "أحكام وضوابط الابتعاث الخارجي والمنح الدراسية للطلاب في الجامعات الحكومية والخاصة",
        "شروط وضوابط التسجيل في برنامج حساب المواطن واستحقاق الدعم الشهري للأسرة ذات الدخل المحدود",
        "طريقة إعداد وتحضير القهوة السعودية بالهيل والزعفران وتقديمها للضيوف في المناسبات الرسمية",
        "هل يجوز سحب رخصة الطيران التجاري عند مخالفة قواعد السلامة الجوية في المطارات الدولية؟",
        "أحكام وضوابط الحصول على الجنسية والتجنس للمقيمين الأجانب",
        "أحكام القصاص والدية في جرائم القتل العمد",
        "ما شروط الطلاق والخلع والحضانة؟",
    ):
        res = search_legal_provision(oos_query, None)
        assert res["insufficient_evidence"] is True, (oos_query, res.get("quotes"))
        assert res["quotes"] == [], (oos_query, res.get("quotes"))


def test_arabic_cleanup_removed_redundant_inflections_and_kept_bridges():
    assert "تاسيس" not in arabic.QUERY_TERM_EXPANSIONS
    assert "تسريب" not in arabic.QUERY_TERM_EXPANSIONS
    assert "نشرها" not in arabic.QUERY_TERM_EXPANSIONS["نشر"]
    assert "متاخره" not in arabic.QUERY_TERM_EXPANSIONS["تاخر"]
    assert "يعاقب" not in arabic.QUERY_TERM_EXPANSIONS["عقوبه"]
    assert "غرامه" in arabic.QUERY_TERM_EXPANSIONS["عقوبه"]
    assert "تسريب" in arabic.QUERY_TERM_EXPANSIONS["تسربت"]
    assert frozenset({"سماع", "تسمع"}) in arabic.SYNONYM_GROUPS
    assert len(arabic.SYNONYM_GROUPS) == 12
    assert arabic.CONTEXTUAL_TERM_ALIASES
