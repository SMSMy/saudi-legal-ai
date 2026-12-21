"""
test_v080_locks_and_scopes.py — v0.8.0 closed-list, token-folding,
retrieval-gate and scope-guard regression tests.

Locks the v0.8.0 invariants that complement the end-to-end brief eval:
  1. Exact membership of the two closed non-substantive vocabularies
     (`DISCOURSE_FILLER_TERMS` = 18, `STATUTORY_FRAME_ONLY_WORDS` = 5).
  2. Contextual `بناء علي` folding vs substantive standalone `عقد البناء`.
  3. Single-frame cross-source floor no longer rejects on `subs/base_raw`,
     while two-frame OOS padding still requires >= 75% substantive coverage.
  4. Literal short lock query «أحكام فسخ العقد» does not abstain.
  5. Article-hint gate (`hint_boost <= 1.2` only after `substantive_hits >= 1`
     and `base_score >= 2`; weak false positives never resurrected).
  6. Within-source tail pruning (`TAIL_PRUNE_RATIO == 0.40`) protecting the top
     candidate per corpus stem and bypassed by explicit article numbers.
  7. Unsupported practice-area guard applies only to automatic domain search
     (`source_id=None`), never when the caller explicitly selects a source.
"""
from __future__ import annotations

from saudi_legal_mcp.tools._brief import (
    _is_out_of_scope_practice_query,
    _passes_cross_source_floor,
)
from saudi_legal_mcp.tools.arabic import (
    DISCOURSE_FILLER_TERMS,
    NON_SUBSTANTIVE_TERMS,
    STATUTORY_FRAME_ONLY_WORDS,
)
from saudi_legal_mcp.tools.corpus import search_articles
from saudi_legal_mcp.tools.fts import (
    SECONDARY_STEM_PROTECT_RATIO,
    TAIL_PRUNE_RATIO,
    CorpusFTSIndex,
    _iter_doc_tokens,
    count_token_term_hits,
    normalize_for_fts,
)
from saudi_legal_mcp.tools.reasoning import build_legal_brief, search_legal_provision

_BROKERAGE_WORDS = [
    "البيع",
    "الشراء",
    "الإيجار",
    "الرهن",
    "الكفالة",
    "الوكالة",
    "الشراكة",
    "المقاولة",
]


def _synthetic_article(article_id: str, number: str, text: str) -> dict:
    return {
        "id": article_id,
        "article": number,
        "article_label": "",
        "chapter": "",
        "instrument": "",
        "text": text,
        "status": "operative",
        "text_status": "operative",
    }


def test_synonym_cleanup_is_directional_and_drops_broken_equivalences():
    from saudi_legal_mcp.tools.fts import expand_query_term

    # Merchant is not a synonym of claimant.
    assert "مدعي" not in expand_query_term("تاجر")
    assert "تاجر" not in expand_query_term("مدعي")

    # Week -> seven is one-way; generic "days" is not mixed into the expansion.
    assert "سبعه" in expand_query_term("اسبوع")
    assert "ايام" not in expand_query_term("اسبوع")
    assert "اسبوع" not in expand_query_term("سبعه")
    assert "ايام" not in expand_query_term("سبعه")

    # Colloquial return maps to statutory rescission one-way; statutory "فسخ"
    # must never expand backwards into colloquial return vocabulary.
    assert "فسخ" in expand_query_term("أرجعه")
    assert "ارجع" not in expand_query_term("فسخ")
    assert "ارجاع" not in expand_query_term("فسخ")

    # Threshold/amount/claim expansion is narrowed; high-frequency "قيمة"
    # never expands to "نصاب"/"مطالبة".
    assert "قيمه" in expand_query_term("نصاب")
    assert "مطالبه" in expand_query_term("نصاب")
    assert "قيمه" in expand_query_term("المطالبة")
    assert "نصاب" not in expand_query_term("قيمه")
    assert "مطالبه" not in expand_query_term("قيمه")
    assert "نصاب" not in expand_query_term("المطالبة")


def test_contextual_expansion_is_deterministic_deduplicated_and_directional():
    from saudi_legal_mcp.tools.arabic import (
        CONTEXTUAL_QUERY_EXPANSION_RULES,
        normalize_arabic,
    )
    from saudi_legal_mcp.tools.fts import (
        _apply_contextual_query_expansions,
        _context_term_variants,
        tokenize_query,
    )

    # Ordered tuple (never frozenset) keeps expansion order hash-seed stable.
    seen_additions: set[tuple[str, ...]] = set()
    for rule in CONTEXTUAL_QUERY_EXPANSION_RULES:
        additions = rule[-1]
        assert isinstance(additions, tuple)
        seen_additions.add(additions)
    assert seen_additions == {
        ("تسمع", "دعاوى"),
        ("تقاضي", "تعويض", "اضرار"),
        ("تشعر", "جهه", "تحكم", "بيانات", "شخصيه"),
        ("منازعات", "تاجر", "عقود", "افلاس"),
        ("مضي", "سنوات", "نشوء"),
        ("اجازه",),
        ("مده", "مدتها", "مجموع", "يزيد", "تحديد"),
    }

    base_terms = ["تاجر", "دفع", "الفاتورة", "سنوات"]
    first = _apply_contextual_query_expansions(list(base_terms))
    for _ in range(5):
        assert _apply_contextual_query_expansions(list(base_terms)) == first
    assert first[: len(base_terms)] == base_terms
    assert first[len(base_terms):] == ["تسمع", "دعاوى"]

    # Second contextual rule: litigation fees/costs + judgment cue adds
    # «تقاضي» / «تعويض» in deterministic order; ordinary judgment questions
    # without a cost cue must not trigger it.
    cost_terms = ["مصاريف", "الدعوى", "أتعاب", "المحاماة", "بعد", "الحكم", "النهائي"]
    cost_first = _apply_contextual_query_expansions(list(cost_terms))
    for _ in range(5):
        assert _apply_contextual_query_expansions(list(cost_terms)) == cost_first
    assert cost_first[: len(cost_terms)] == cost_terms
    assert cost_first[len(cost_terms):] == [
        "تقاضي", "تعويض", "اضرار",
    ]
    plain_judgment = ["حكم", "تجاري", "نهائي"]
    assert (
        _apply_contextual_query_expansions(list(plain_judgment))
        == plain_judgment
    )

    # Existing «الدعاوى» normalizes to «دعاوي» so «دعاوى» must NOT be added
    # as a duplicate term (no double base_score/substantive_hits inflation).
    dup_terms = tokenize_query("الدعاوى في فاتورة بعد 5 سنوات")
    dup_expanded = _apply_contextual_query_expansions(dup_terms)
    assert len(dup_expanded) == len(set(dup_expanded))
    assert dup_expanded.count("تسمع") == 1
    assert dup_expanded.count("دعاوى") == 0
    normalized = [
        normalize_arabic(t.lower()).removeprefix("ال") for t in dup_expanded
    ]
    assert len(normalized) == len(set(normalized))

    # Proclitic-attached forms «لسنوات» / «بعقد» resolve to their cue keys.
    assert "سنوات" in _context_term_variants("لسنوات")
    assert "عقد" in _context_term_variants("بعقد")


def test_contextual_limitation_expansion_without_merchant_synonym():
    from saudi_legal_mcp.tools.fts import (
        _apply_contextual_query_expansions,
        tokenize_query,
    )

    direct = search_articles(
        "تاجر ما دفع الفاتورة من 6 سنوات", "commercial-courts", limit=3
    )
    assert any(a["id"] == "commercial-courts/art-24" for a in direct)

    # Without the elapsed-duration cue, limitation expansion must not fire.
    no_duration = search_articles(
        "تاجر دفع الفاتورة", "commercial-courts", limit=3
    )
    assert not any(a["id"] == "commercial-courts/art-24" for a in no_duration)

    # Ordinary contract-duration questions must not trigger limitation terms.
    for ordinary in (
        "فسخ عقد الإيجار بعد سنة",
        "مكافأة نهاية الخدمة لعقد مدته 5 سنوات",
    ):
        terms = tokenize_query(ordinary)
        assert _apply_contextual_query_expansions(list(terms)) == terms

    # Generalizes to unseen wording with elapsed years + monetary claim cues.
    unseen = build_legal_brief(
        scenario="مؤسسة لم تسدد مستحقات عقد مضى عليها 7 سنوات",
        domain="commercial-dispute",
    )
    assert unseen["insufficient_evidence"] is False
    assert any(
        q.get("id") == "commercial-courts/art-24" for q in unseen["quotes"]
    )


def test_brief_discovery_does_not_call_legacy_summary_hints(monkeypatch):
    from saudi_legal_mcp.tools import _summary_search

    def boom(*args, **kwargs):
        raise AssertionError(
            "brief auto-discovery must not call legacy summary hints"
        )

    monkeypatch.setattr(_summary_search, "_summary_search", boom)
    monkeypatch.setattr(_summary_search, "_extract_article_hints", boom)

    result = build_legal_brief("تأخر الراتب شهرين", "labor-law-analysis")
    assert result["insufficient_evidence"] is False
    assert any(q.get("id") == "labor-law/art-94" for q in result["quotes"])


def test_closed_non_substantive_vocabularies_are_exact():
    assert DISCOURSE_FILLER_TERMS == frozenset({
        "افضل",
        "اسوا",
        "اسرع",
        "اهم",
        "احسن",
        "طريقه",
        "طرق",
        "كيفيه",
        "سؤال",
        "اجابه",
        "استفسار",
        "مشكله",
        "نصيحه",
        "نصائح",
        "شرح",
        "ملخص",
        "توضيح",
        "مساعده",
    })
    assert len(DISCOURSE_FILLER_TERMS) == 18

    assert STATUTORY_FRAME_ONLY_WORDS == frozenset({
        "شروط",
        "شرط",
        "احكام",
        "حاله",
        "حالات",
    })
    assert len(STATUTORY_FRAME_ONLY_WORDS) == 5

    assert NON_SUBSTANTIVE_TERMS == (
        DISCOURSE_FILLER_TERMS | STATUTORY_FRAME_ONLY_WORDS
    )

    # Legitimate legal anchors and polysemous words must never enter either list.
    for word in ("بناء", "وقت", "عمليه", "عامه", "خاصه", "عقد", "فسخ", "فصل", "اجر"):
        assert word not in NON_SUBSTANTIVE_TERMS


def test_binaa_ala_folded_contextually_while_construction_stays_substantive():
    assert _iter_doc_tokens("بناء علي نص") == [
        ("بناء_علي", True),
        ("نص", False),
    ]
    assert _iter_doc_tokens("وبناء علي ما سبق") == [
        ("بناء_علي", True),
        ("ما", False),
        ("سبق", False),
    ]
    assert count_token_term_hits(normalize_for_fts("بناءً على النص"), ["بناء"]) == 0
    assert count_token_term_hits(normalize_for_fts("وبناءً على ما سبق"), ["بناء"]) == 0
    assert count_token_term_hits(normalize_for_fts("عقد البناء وأعمال البناء"), ["بناء"]) == 1
    assert count_token_term_hits(normalize_for_fts("فسخ عقد البناء"), ["بناء", "فسخ"]) == 2


def test_cross_source_floor_does_not_penalize_single_frame_base_score():
    article = {
        "_substantive_hits": 2,
        "_bm25_score": 4.5,
        "_term_coverage": 0.5,
        "_base_score": 3,
    }
    # One statutory frame word (e.g. شروط) + 2 substantive hits: the removed
    # `subs / base_raw >= 0.75` ratio would have dropped 2/3 = 0.667.
    assert _passes_cross_source_floor(
        article,
        min_substantive=2,
        n_substantive_query=3,
        n_frame_query=1,
    ) is True
    # Two frame words padding an OOS query still require >= 75% substantive coverage.
    assert _passes_cross_source_floor(
        article,
        min_substantive=2,
        n_substantive_query=3,
        n_frame_query=2,
    ) is False
    # Zero genuine substantive hits always fail, regardless of BM25 magnitude.
    assert _passes_cross_source_floor(
        {
            "_substantive_hits": 0,
            "_bm25_score": 9.0,
            "_term_coverage": 0.9,
            "_base_score": 2,
        },
        min_substantive=2,
        n_substantive_query=2,
        n_frame_query=1,
    ) is False


def test_short_lock_query_ahkam_faskh_al_aqd_does_not_abstain():
    provision = search_legal_provision("أحكام فسخ العقد", "civil-transactions-law")
    assert provision["insufficient_evidence"] is False
    assert provision["quotes"]
    assert all(
        q.get("text_origin") == "official_verbatim" for q in provision["quotes"]
    )

    brief = build_legal_brief("أحكام فسخ العقد", "commercial-dispute")
    assert brief["insufficient_evidence"] is False
    assert brief["quotes"]
    assert brief["brief"] is not None
    assert brief["abstention_reason"] is None


def test_fts_article_hints_are_bounded_tie_breakers_not_weak_matches():
    tie_articles = [
        _synthetic_article("alpha/art-1", "1", "البيع الشراء"),
        _synthetic_article("alpha/art-2", "2", "البيع الشراء"),
    ]
    tie_idx = CorpusFTSIndex(tie_articles, is_operative_fn=lambda a: True)
    plain = tie_idx.query_operative("البيع الشراء", limit=2)
    assert {r["id"]: r["relevance_score"] for r in plain} == {
        "alpha/art-1": 1.0,
        "alpha/art-2": 1.0,
    }

    hinted = tie_idx.query_operative(
        "البيع الشراء", limit=2, hint_numbers={"2"}
    )
    hinted_scores = {r["id"]: r["relevance_score"] for r in hinted}
    assert hinted[0]["id"] == "alpha/art-2"
    assert hinted_scores["alpha/art-2"] == 1.0
    assert 0.50 <= hinted_scores["alpha/art-1"] < 1.0

    # A hinted article with base_score=1 (substantive_hits=1) must stay rejected:
    # hint boost only applies when substantive_hits >= 1 AND base_score >= 2.
    weak_articles = [
        _synthetic_article("alpha/art-1", "1", "البيع"),
        _synthetic_article("alpha/art-2", "2", "البيع الشراء"),
        _synthetic_article("alpha/art-3", "3", " ".join(_BROKERAGE_WORDS)),
    ]
    weak_idx = CorpusFTSIndex(weak_articles, is_operative_fn=lambda a: True)
    weak = weak_idx.query_operative(
        " ".join(_BROKERAGE_WORDS), limit=3, hint_numbers={"1", "2"}
    )
    assert [r["id"] for r in weak] == ["alpha/art-3"]


def test_article_hints_do_not_resurrect_weak_non_governing_match():
    results = search_articles(
        "كم نصاب الدعوى التجارية",
        "commercial-courts",
        limit=3,
        article_hints=["24"],
    )
    ids = [a.get("id") for a in results]
    assert "commercial-courts/art-24" not in ids
    assert ids[0] == "commercial-courts/art-16"


def test_fts_tail_prune_ratio_and_stem_protection_and_explicit_bypass():
    assert TAIL_PRUNE_RATIO == 0.40
    assert SECONDARY_STEM_PROTECT_RATIO == 0.65

    articles = [
        _synthetic_article("pdpl/art-1", "1", " ".join(_BROKERAGE_WORDS)),
        _synthetic_article("pdpl/art-2", "2", "البيع المقاولة"),
        # v0.9.1: weak secondary-stem leader (3/8 terms incl. common filler,
        # rel=0.27 < SECONDARY_STEM_PROTECT_RATIO=0.65) is no longer forced in.
        _synthetic_article("pdpl-exec-regulations/art-1", "1", " ".join(_BROKERAGE_WORDS[:3])),
    ]
    for i in range(3, 10):
        articles.append(_synthetic_article(f"pdpl/art-{i}", str(i), "البيع الشراء"))

    idx = CorpusFTSIndex(articles, is_operative_fn=lambda a: True)
    results = idx.query_operative(" ".join(_BROKERAGE_WORDS), limit=5)
    ids = [r["id"] for r in results]
    assert ids[0] == "pdpl/art-1"
    # Tail row (ratio 2/8 = 0.25 < 0.40) and weak secondary stem (< 0.65) are pruned.
    assert "pdpl/art-2" not in ids
    assert "pdpl-exec-regulations/art-1" not in ids

    # Strong secondary-stem leader (6/8 rare terms, rel >= 0.65) remains protected.
    strong_articles = [
        a for a in articles if a["id"] != "pdpl-exec-regulations/art-1"
    ] + [
        _synthetic_article("pdpl-exec-regulations/art-9", "9", " ".join(_BROKERAGE_WORDS[2:])),
    ]
    strong_idx = CorpusFTSIndex(strong_articles, is_operative_fn=lambda a: True)
    strong_ids = [r["id"] for r in strong_idx.query_operative(" ".join(_BROKERAGE_WORDS), limit=5)]
    assert strong_ids[0] == "pdpl/art-1"
    assert "pdpl-exec-regulations/art-9" in strong_ids
    assert "pdpl/art-2" not in strong_ids

    explicit = idx.query_operative(
        "المادة 2 " + " ".join(_BROKERAGE_WORDS),
        limit=5,
        explicit_numbers={"2"},
    )
    assert "pdpl/art-2" in [r["id"] for r in explicit]


def test_practice_area_guard_only_blocks_automatic_unsupported_domain_search():
    assert _is_out_of_scope_practice_query("الطلاق والحضانة") is True
    assert _is_out_of_scope_practice_query("القتل العمد والقصاص") is True
    assert _is_out_of_scope_practice_query("فصلني من العمل دون إنذار") is False

    blocked = build_legal_brief("الطلاق والحضانة", "commercial-dispute")
    assert blocked["insufficient_evidence"] is True
    assert blocked["quotes"] == []
    assert blocked["abstention_reason"] == "out_of_scope_no_legal_relevance"

    explicit = build_legal_brief(
        "الطلاق والحضانة",
        "commercial-dispute",
        source_id="pleadings-law",
    )
    assert explicit["insufficient_evidence"] is False
    assert explicit["abstention_reason"] is None
    assert explicit["quotes"]
    explicit_ids = [str(q.get("id") or "") for q in explicit["quotes"]]
    assert any(aid.startswith("pleadings-law/") for aid in explicit_ids)
    # Paired-exec-reg enrichment stays within the pleadings_* instruments.
    assert all(aid.startswith("pleadings-") for aid in explicit_ids)
