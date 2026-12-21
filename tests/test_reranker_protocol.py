"""
test_reranker_protocol.py — v0.9.1 Slice 3 Part B tests.

Covers:
  1. Default `NoOpReranker` protocol compliance & bit-for-bit parity.
  2. Hardened RRF fusion math, determinism, and adversarial input sanitization.
  3. Deterministic `FakeReranker` reordering within accepted Top-15 (single-law
     and global cross-law search), explicit-article immunity, and raising-reranker
     fallback.
  4. Adversarial `FakeReranker` impossibility of reviving OOS, practice-area,
     canceled, `base_not_operative`, or `not_yet_effective` articles.
  5. Safe offline fallback of `OnnxSemanticReranker` when optional `[semantic]`
     deps or local model files are missing, plus AST zero-network/lazy-import
     and `pyproject.toml` dependency-boundary enforcement.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import math
import tomllib
from pathlib import Path
from typing import Any

import pytest

from saudi_legal_mcp.tools.corpus import _fts_index_for, search_articles
from saudi_legal_mcp.tools.reasoning import search_legal_provision
from saudi_legal_mcp.tools.reranker import (
    ENV_RERANKER,
    ENV_RERANKER_LEXICAL_WEIGHT,
    ENV_RERANKER_MODEL_DIR,
    ENV_RERANKER_SEMANTIC_WEIGHT,
    NoOpReranker,
    OnnxSemanticReranker,
    RERANK_TOP_K,
    RerankerProtocol,
    get_active_reranker,
    reset_active_reranker,
    resolve_reranker_from_env,
    rrf_fuse_ranks,
    use_reranker,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_reranker_state(monkeypatch: pytest.MonkeyPatch):
    reset_active_reranker()
    monkeypatch.delenv(ENV_RERANKER, raising=False)
    monkeypatch.delenv(ENV_RERANKER_MODEL_DIR, raising=False)
    monkeypatch.delenv(ENV_RERANKER_LEXICAL_WEIGHT, raising=False)
    monkeypatch.delenv(ENV_RERANKER_SEMANTIC_WEIGHT, raising=False)
    yield
    reset_active_reranker()


class _FakeBoostReranker:
    name: str = "fake"

    def __init__(self, preferred_id: str) -> None:
        self.preferred_id = preferred_id
        self.calls: list[tuple[str, list[str]]] = []

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int,
    ) -> list[tuple[int, float]]:
        limit = min(len(candidates), top_k)
        self.calls.append((query, [str(c.get("id") or "") for c in candidates[:limit]]))
        out: list[tuple[int, float]] = []
        for idx in range(limit):
            cid = str(candidates[idx].get("id") or "")
            out.append((idx, 100.0 if cid == self.preferred_id else float(limit - idx) * 0.1))
        return out


class _AdversarialReranker:
    name: str = "adversarial"

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int,
    ) -> list[tuple[int, float]]:
        self.calls.append((query, [str(c.get("id") or "") for c in candidates]))
        # Attempt out-of-range injection, bool confusion, NaN/inf, and extreme reversal.
        bad: list[tuple[int, float]] = [
            (-1, 9999.0),
            (999, 9999.0),
            (True, 9999.0),  # type: ignore[list-item]
            (0, float("inf")),
            (0, float("nan")),
        ]
        for idx in range(min(len(candidates), top_k)):
            bad.append((idx, float(idx + 1)))
        return bad


class _RaisingReranker:
    name: str = "broken"

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int,
    ) -> list[tuple[int, float]]:
        _ = (query, candidates, top_k)
        raise RuntimeError("simulated reranker crash")


def test_default_reranker_is_noop_and_protocol_compliant():
    rr = get_active_reranker()
    assert isinstance(rr, NoOpReranker)
    assert isinstance(rr, RerankerProtocol)
    assert rr.name == "noop"

    cands = [{"id": f"law/art-{i}"} for i in range(20)]
    out = rr.rerank("سؤال", cands, top_k=RERANK_TOP_K)
    assert len(out) == RERANK_TOP_K
    assert [idx for idx, _ in out] == list(range(RERANK_TOP_K))
    assert rr.rerank("سؤال", [], top_k=15) == []
    assert rr.rerank("سؤال", cands, top_k=0) == []

    # Default search path emits zero reranker metadata and matches NoOp explicitly.
    baseline = search_articles("مكافأة نهاية الخدمة", "labor-law", limit=3)
    with use_reranker(NoOpReranker()):
        explicit_noop = search_articles("مكافأة نهاية الخدمة", "labor-law", limit=3)
    assert [a["id"] for a in baseline] == [a["id"] for a in explicit_noop]
    assert [a["relevance_score"] for a in baseline] == [a["relevance_score"] for a in explicit_noop]
    assert all("_reranker" not in a for a in baseline)


def test_rrf_fuse_ranks_math_determinism_and_adversarial_sanitization():
    # Exact RRF math with k=60, lexical_weight=1.0, semantic_weight=2.0.
    fused = rrf_fuse_ranks(
        3,
        [(2, 10.0), (0, 1.0), (1, 0.5)],
        k=60,
        lexical_weight=1.0,
        semantic_weight=2.0,
    )
    by_idx = dict(fused)
    assert math.isclose(by_idx[2], 1.0 / 63.0 + 2.0 / 61.0, rel_tol=1e-12)
    assert math.isclose(by_idx[0], 1.0 / 61.0 + 2.0 / 62.0, rel_tol=1e-12)
    assert math.isclose(by_idx[1], 1.0 / 62.0 + 2.0 / 63.0, rel_tol=1e-12)
    assert [i for i, _ in fused] == [2, 0, 1]

    # Tie-breaking stays strictly deterministic by lexical rank.
    tied = rrf_fuse_ranks(4, [], k=60, lexical_weight=1.0, semantic_weight=1.0)
    assert [i for i, _ in tied] == [0, 1, 2, 3]

    # Adversarial inputs: out-of-range, booleans, NaN/inf, duplicates, malformed entries.
    dirty: list[Any] = [
        (-5, 100.0),
        (10, 100.0),
        (True, 100.0),
        (False, 100.0),
        (2, float("inf")),
        (1, float("nan")),
        (2, True),
        ("2", 99.0),
        (2, 5.0),
        (2, 1.0),  # duplicate lower score ignored
    ]
    sanitized = rrf_fuse_ranks(4, dirty, k=60, lexical_weight=1.0, semantic_weight=2.0)
    assert sorted(i for i, _ in sanitized) == [0, 1, 2, 3]
    assert sanitized[0][0] == 2  # valid entry for idx=2 wins cleanly
    assert rrf_fuse_ranks(0, dirty) == []


def test_fake_reranker_promotes_accepted_candidate_via_rrf_in_single_and_global_search(
    monkeypatch: pytest.MonkeyPatch,
):
    holdout = json.loads(
        (REPO_ROOT / "evals" / "strict" / "holdout_cases.json").read_text(encoding="utf-8")
    )
    case = next(c for c in holdout["cases"] if c["id"] == "hold-para-013")
    target_id = case["expected_article_ids"][0]
    source_id = case["source_id"]
    query = case["query"]

    lex_top15 = search_articles(query, source_id, limit=RERANK_TOP_K)
    lex_ids = [a["id"] for a in lex_top15]
    assert target_id in lex_ids
    assert target_id not in lex_ids[:3]

    fake = _FakeBoostReranker(target_id)
    monkeypatch.setenv(ENV_RERANKER_LEXICAL_WEIGHT, "1.0")
    monkeypatch.setenv(ENV_RERANKER_SEMANTIC_WEIGHT, "8.0")
    with use_reranker(fake):
        reranked = search_articles(query, source_id, limit=3)

    assert len(fake.calls) == 1
    assert len(fake.calls[0][1]) <= RERANK_TOP_K
    assert reranked[0]["id"] == target_id
    assert reranked[0]["_reranker"] == "fake"
    assert "_rrf_score" in reranked[0]
    assert "_lexical_score" in reranked[0]
    scores = [r["relevance_score"] for r in reranked]
    assert all(0.0 <= s <= 1.0 for s in scores)
    assert scores == sorted(scores, reverse=True)

    # Global cross-law search reorders within accepted domain-filtered pool only.
    g_query = "مكافأة نهاية الخدمة عند انتهاء عقد العمل"
    g_lex = search_legal_provision(
        g_query, source_id=None, domain="labor-law-analysis", max_sections=3
    )
    g_lex_pool = search_legal_provision(
        g_query, source_id=None, domain="labor-law-analysis", max_sections=10
    )
    assert len(g_lex_pool["quotes"]) >= 2
    g_target = g_lex_pool["quotes"][-1]["id"]
    g_fake = _FakeBoostReranker(g_target)
    with use_reranker(g_fake):
        g_rr = search_legal_provision(
            g_query, source_id=None, domain="labor-law-analysis", max_sections=3
        )
    assert g_rr["quotes"][0]["id"] == g_target
    allowed_sids = {q["source_id"] for q in g_lex["quotes"]} | {
        q["source_id"] for q in g_lex_pool["quotes"]
    }
    assert all(q["source_id"] in allowed_sids for q in g_rr["quotes"])

    # Explicit article query never invokes reranker or loses explicit rank #0.
    explicit_fake = _FakeBoostReranker("labor-law/art-999")
    with use_reranker(explicit_fake):
        exp = search_legal_provision("المادة 53 من نظام العمل", "labor-law")
    assert explicit_fake.calls == []
    assert exp["quotes"][0]["id"] == "labor-law/art-53"

    # Raising reranker falls back cleanly with RuntimeWarning to lexical order.
    with use_reranker(_RaisingReranker()):
        with pytest.warns(RuntimeWarning, match="simulated reranker crash"):
            fallback = search_articles(query, source_id, limit=3)
    assert [a["id"] for a in fallback] == lex_ids[:3]


def test_adversarial_reranker_cannot_revive_oos_canceled_stale_or_deferred():
    adv = _AdversarialReranker()
    with use_reranker(adv):
        # 1. OOS / practice_area_guard / gibberish (single-law and global).
        for q, sid in (
            ("عقوبة القتل العمد والقصاص", "labor-law"),
            ("عقوبة القتل العمد والقصاص", None),
            ("xyzxyzqqq zzzkkk", "evidence-law"),
            ("xyzxyzqqq zzzkkk", None),
        ):
            res = search_legal_provision(q, source_id=sid)
            assert res["quotes"] == [], (q, sid, res["quotes"])
            assert res["insufficient_evidence"] is True
        assert adv.calls == []

        # 2. Canceled articles (labor-law Art 14 & 222).
        for q, num in (
            ("المادة 14 من نظام العمل", "14"),
            ("المادة 222 من نظام العمل", "222"),
        ):
            res = search_legal_provision(q, "labor-law")
            assert not any(qt["id"] == f"labor-law/art-{num}" for qt in res["quotes"])
            assert num in [n["article"] for n in res.get("canceled_notices", [])]

        # 3. Stale `base_not_operative` articles (vat-law Art 2, gosi-law-1421 Art 38).
        for sid, num in (("vat-law", "2"), ("gosi-law-1421", "38")):
            res = search_legal_provision(f"نص المادة {num}", sid)
            assert not any(qt["id"] == f"{sid}/art-{num}" for qt in res["quotes"])
            assert num in [n["article"] for n in res.get("amendment_notices", [])]

        # 4. Deferred `not_yet_effective` law (`designs-law` before 2027-05-26).
        deferred = search_legal_provision(
            "حماية التصميم الصناعي المسجل",
            "designs-law",
            as_of="2026-12-20",
            require_in_force=True,
        )
        assert deferred["quotes"] == []
        assert deferred["not_yet_effective"] is True

        # Even calling `query_upcoming` directly never invokes reranker (`allow_rerank=False`).
        idx = _fts_index_for("designs-law", as_of="2026-12-20")
        adv_up = _AdversarialReranker()
        with use_reranker(adv_up):
            up_rows = idx.query_upcoming("حماية التصميم الصناعي المسجل", limit=3)
        assert up_rows
        assert adv_up.calls == []


def test_onnx_reranker_safe_fallback_and_zero_network_imports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # 1. Missing model dir env.
    monkeypatch.setenv(ENV_RERANKER, "onnx")
    monkeypatch.delenv(ENV_RERANKER_MODEL_DIR, raising=False)
    with pytest.warns(RuntimeWarning, match=ENV_RERANKER_MODEL_DIR):
        assert isinstance(resolve_reranker_from_env(), NoOpReranker)

    # 2. Artifacts present, optional `tokenizers` missing via find_spec monkeypatch.
    model_dir = tmp_path / "fake_onnx_model"
    model_dir.mkdir()
    (model_dir / "model.onnx").write_bytes(b"placeholder")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv(ENV_RERANKER_MODEL_DIR, str(model_dir))
    real_find_spec = importlib.util.find_spec

    def _hide_tokenizers(name: str, package: str | None = None):
        if name == "tokenizers":
            return None
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", _hide_tokenizers)
    with pytest.warns(RuntimeWarning, match="tokenizers"):
        assert isinstance(resolve_reranker_from_env(), NoOpReranker)

    # 3. Nonexistent/empty model dir when optional deps report installed.
    empty_dir = tmp_path / "empty_model"
    empty_dir.mkdir()
    monkeypatch.setattr(
        "saudi_legal_mcp.tools.reranker.semantic_dependencies_status",
        lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True},
    )
    monkeypatch.setenv(ENV_RERANKER_MODEL_DIR, str(empty_dir))
    with pytest.warns(RuntimeWarning, match="local"):
        assert isinstance(resolve_reranker_from_env(), NoOpReranker)

    # 4. Unknown mode falls back safely.
    monkeypatch.setenv(ENV_RERANKER, "mystery-backend")
    with pytest.warns(RuntimeWarning, match="Unknown"):
        assert isinstance(resolve_reranker_from_env(), NoOpReranker)

    # 5. Direct OnnxSemanticReranker.rerank() on missing files returns identity NoOp order.
    direct = OnnxSemanticReranker(empty_dir)
    cands = [{"id": "a", "text": "نص أول"}, {"id": "b", "text": "نص ثاني"}]
    with pytest.warns(RuntimeWarning, match="missing"):
        res = direct.rerank("استعلام", cands, top_k=2)
    assert [i for i, _ in res] == [0, 1]
    assert direct.load_error is not None

    # 6. AST enforcement: pure stdlib at module load + zero network imports anywhere.
    src_path = REPO_ROOT / "saudi_legal_mcp" / "tools" / "reranker.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    forbidden_anywhere = {"urllib", "http", "httpx", "requests", "socket", "huggingface_hub"}
    optional_ml = {"onnxruntime", "tokenizers", "numpy"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in forbidden_anywhere, f"forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root not in forbidden_anywhere, f"forbidden import: {node.module}"

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in optional_ml
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in optional_ml

    # 7. pyproject.toml keeps core dependencies untouched and isolates semantic deps.
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["dependencies"] == ["mcp>=1.27.2,<2.0.0"]
    sem_deps = pyproject["project"]["optional-dependencies"]["semantic"]
    joined = " ".join(sem_deps)
    for pkg in ("onnxruntime", "tokenizers", "numpy"):
        assert pkg in joined


def test_onnx_reranker_preserves_pad_id_when_enabling_padding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import sys
    import types

    model_dir = tmp_path / "xlmr_mock"
    model_dir.mkdir()
    (model_dir / "model.onnx").write_bytes(b"placeholder")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

    recorded_calls: list[dict] = []

    class _FakeTokenizer:
        def __init__(self, padding, tok_map):
            self.padding = padding
            self._tok_map = tok_map

        def enable_truncation(self, max_length):
            pass

        def token_to_id(self, tok):
            return self._tok_map.get(tok)

        def enable_padding(self, **kwargs):
            recorded_calls.append(kwargs)

    class _FakeIO:
        def __init__(self, name, shape=None):
            self.name = name
            self.shape = shape or ()

    class _FakeSessionOptions:
        def __init__(self):
            self.intra_op_num_threads = 1
            self.inter_op_num_threads = 1

    class _FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        def get_inputs(self):
            return [_FakeIO("input_ids"), _FakeIO("attention_mask")]

        def get_outputs(self):
            return [_FakeIO("logits", (1, 1))]

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = _FakeSessionOptions  # type: ignore[attr-defined]
    fake_ort.InferenceSession = _FakeSession  # type: ignore[attr-defined]
    fake_np = types.ModuleType("numpy")
    fake_tok_mod = types.ModuleType("tokenizers")

    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tok_mod)

    # Case 1: tokenizer.padding already configured with XLM-R `<pad>` id=1.
    tok_with_pad = _FakeTokenizer(
        {"direction": "right", "pad_id": 1, "pad_type_id": 0, "pad_token": "<pad>"},
        {"<pad>": 1},
    )
    fake_tok_cls = types.SimpleNamespace(from_file=lambda _p: tok_with_pad)
    fake_tok_mod.Tokenizer = fake_tok_cls  # type: ignore[attr-defined]
    rr1 = OnnxSemanticReranker(model_dir)
    assert rr1._ensure_loaded() is True
    assert recorded_calls[-1]["pad_id"] == 1
    assert recorded_calls[-1]["pad_token"] == "<pad>"
    assert recorded_calls[-1]["pad_type_id"] == 0
    assert recorded_calls[-1]["direction"] == "right"
    assert recorded_calls[-1]["length"] is None

    # Case 2: tokenizer.padding is None -> detect `<pad>` id=1 via token_to_id.
    tok_no_pad = _FakeTokenizer(None, {"<pad>": 1, "[PAD]": 0})
    fake_tok_mod.Tokenizer = types.SimpleNamespace(from_file=lambda _p: tok_no_pad)  # type: ignore[attr-defined]
    rr2 = OnnxSemanticReranker(model_dir)
    assert rr2._ensure_loaded() is True
    assert recorded_calls[-1]["pad_id"] == 1
    assert recorded_calls[-1]["pad_token"] == "<pad>"
    assert recorded_calls[-1]["length"] is None

    # Case 3: Modern tokenizers >= 1.0 API (Truncation / Padding / .compile()).
    compiled_sentinel = object()

    class _FakePadding:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeTruncation:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeModernTokenizer:
        def __init__(self, padding, tok_map):
            self.padding = padding
            self.truncation = None
            self._tok_map = tok_map

        def compile(self):
            tok_map = self._tok_map
            if self.padding is None:
                return types.SimpleNamespace(token_to_id=lambda tok: tok_map.get(tok))
            return compiled_sentinel

    fake_tok_mod.Padding = _FakePadding  # type: ignore[attr-defined]
    fake_tok_mod.Truncation = _FakeTruncation  # type: ignore[attr-defined]

    modern_pre = _FakeModernTokenizer(
        types.SimpleNamespace(direction="right", pad_id=1, pad_type_id=0, pad_token="<pad>"),
        {"<pad>": 1},
    )
    fake_tok_mod.Tokenizer = types.SimpleNamespace(from_file=lambda _p: modern_pre)  # type: ignore[attr-defined]
    rr3 = OnnxSemanticReranker(model_dir)
    assert rr3._ensure_loaded() is True
    assert rr3._tokenizer is compiled_sentinel
    assert modern_pre.truncation.kwargs == {"max_length": rr3.max_length}
    assert modern_pre.padding.kwargs == {
        "length": None,
        "direction": "right",
        "pad_id": 1,
        "pad_type_id": 0,
        "pad_token": "<pad>",
    }

    modern_none = _FakeModernTokenizer(None, {"<pad>": 1, "[PAD]": 0})
    fake_tok_mod.Tokenizer = types.SimpleNamespace(from_file=lambda _p: modern_none)  # type: ignore[attr-defined]
    rr4 = OnnxSemanticReranker(model_dir)
    assert rr4._ensure_loaded() is True
    assert rr4._tokenizer is compiled_sentinel
    assert modern_none.padding.kwargs == {"length": None, "pad_id": 1, "pad_token": "<pad>"}
