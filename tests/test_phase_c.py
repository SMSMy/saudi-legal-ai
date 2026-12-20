"""Phase C: relevance gate (C1), decisive-summary merge (C2a), did-you-mean (C2b).

C1: a verbatim quote survives only when the summary top-1 section (human-written
topical prose, majority term agreement >= 0.5) names its article number.
Otherwise the pool falls back to the summary path: no unrelated official quotes.
C2a: a confident decisive summary section rides along AFTER the quotes.
C2b: unknown source_id suggests the closest registered source.
"""
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.sources import read_source

HIJACK_ARTICLES = {"85", "11", "13", "14", "21", "50"}

VAGUE_QUERIES = [
    "ما مدة عدم سماع الدعوى التجارية العامة",
    "المدة العامة لعدم سماع الدعوى التجارية",
    "مدة عدم سماع الدعوى التجارية",
]


def test_vague_limitation_queries_yield_no_unrelated_quotes():
    """Reported Q6-set2 failure: vague queries quoted arts 85/11/13 as official.
    After C1, no unrelated verbatim quote may appear."""
    for query in VAGUE_QUERIES:
        result = search_legal_provision(query, "commercial-courts")
        quoted = [q.get("article") for q in result.get("quotes", [])]
        assert not (set(quoted) & HIJACK_ARTICLES), (
            f"{query!r}: hijacked quotes {quoted}"
        )
        assert result.get("retrieval_scope") != "verbatim_corpus" or "24" in quoted, (
            f"{query!r}: verbatim scope without the anchored article"
        )


def test_hint_anchored_quote_survives_alone():
    """'المادة 24 خمس سنوات' keeps ONLY the requested explicit quote via
    corpus-first isolation; no summary_supplement is appended on verbatim_corpus."""
    result = search_legal_provision("المادة 24 خمس سنوات", "commercial-courts")
    quoted = [q.get("article") for q in result.get("quotes", [])]
    assert quoted == ["24"], f"expected ['24'], got {quoted}"
    dropped = result.get("dropped_unanchored_quotes") or []
    assert "24" not in dropped
    assert not ({"50", "54"} & set(dropped))
    assert result.get("summary_supplement") is False


def test_civil_golden_query_untouched_by_gate():
    """Gate-inactivity pin: the civil golden query keeps Art 295 in top-3
    without summary_supplement."""
    result = search_legal_provision(
        "متى لا تسمع الدعوى على المنكر في الحقوق بعد عشر سنوات ومتى ينقضي الحق بالتقادم المدني",
        "civil-transactions-law",
    )
    top = [s.get("article") for s in result.get("matched_sections", [])][:3]
    assert "295" in top
    assert not ({"31", "120", "144"} & set(top))
    assert result.get("dropped_unanchored_quotes", []) == []
    assert result.get("summary_supplement", False) is False


def test_verbatim_corpus_does_not_attach_summary_supplement():
    """Slice 1 decoupling: verbatim_corpus returns official verbatim quotes
    only — never appends hand-written summary sections."""
    result = search_legal_provision(
        "هل يوجد حد أدنى لرأس مال الشركة ذات المسؤولية المحدودة",
        "companies-law",
    )
    quoted = [q.get("article") for q in result.get("quotes", [])]
    assert "156" in quoted
    assert result.get("summary_supplement") is False
    origins = [s.get("text_origin") for s in result.get("matched_sections", [])]
    assert "hand_written_summary" not in origins
    assert "official_verbatim" in origins


def test_unknown_source_id_suggests_correction():
    """Q4-UX + Slice 1: `pdpl-exec-regulations` is now a valid source_id;
    close typos like `pdpl-exec-reg` suggest correction instead of dead-ending."""
    valid_res = search_legal_provision("تسرب", "pdpl-exec-regulations")
    assert "error" not in valid_res
    for call in (
        lambda: search_legal_provision("تسرب", "pdpl-exec-reg"),
        lambda: read_source("pdpl-exec-reg"),
    ):
        result = call()
        assert "error" in result
        assert "pdpl-exec-regulations" in (result.get("did_you_mean") or []), result
        assert "pdpl-exec-regulations" in result.get("valid_options", [])
