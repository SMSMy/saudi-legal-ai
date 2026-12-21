"""
reranker.py — Pure-stdlib RerankerProtocol + safe local-only ONNX hook.

Architectural invariants:
  - Pure stdlib at import time: NEVER imports `onnxruntime`, `tokenizers`,
    `numpy`, or any HTTP/network library at module load.
  - Default runtime reranker is `NoOpReranker` (zero overhead, zero optional
    dependencies, bit-for-bit identical lexical ordering).
  - `OnnxSemanticReranker` loads lazily ONLY when `SAUDI_LEGAL_RERANKER=onnx`,
    all optional `[project.optional-dependencies].semantic` packages are
    installed, and local ONNX + `tokenizer.json` files exist under
    `SAUDI_LEGAL_RERANKER_MODEL_DIR`. NEVER downloads models from the internet.
    Missing dependencies/files or runtime errors fall back safely to
    `NoOpReranker` with a `RuntimeWarning`.
  - `fts.py` invokes reranking exclusively AFTER FTS5 + `practice_area_guard`
    + `acceptance_gate` + pruning, on at most `RERANK_TOP_K = 15` accepted
    operative candidates, fused via hardened Reciprocal Rank Fusion (RRF).
"""
from __future__ import annotations

import importlib.util
import math
import os
import warnings
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

RERANK_TOP_K = 15
RRF_K = 60

ENV_RERANKER = "SAUDI_LEGAL_RERANKER"
ENV_RERANKER_MODEL_DIR = "SAUDI_LEGAL_RERANKER_MODEL_DIR"
ENV_RERANKER_RRF_K = "SAUDI_LEGAL_RERANKER_RRF_K"
ENV_RERANKER_LEXICAL_WEIGHT = "SAUDI_LEGAL_RERANKER_LEXICAL_WEIGHT"
ENV_RERANKER_SEMANTIC_WEIGHT = "SAUDI_LEGAL_RERANKER_SEMANTIC_WEIGHT"

_NOOP_MODES = frozenset({"", "noop", "none", "off", "0", "false"})
_REQUIRED_SEMANTIC_PACKAGES = ("onnxruntime", "tokenizers", "numpy")
_PREFERRED_ONNX_FILENAMES = (
    "model_quantized.onnx",
    "model_int8.onnx",
    "model_qint8_avx512.onnx",
    "model_qint8_avx2.onnx",
    "model.onnx",
)


@runtime_checkable
class RerankerProtocol(Protocol):
    """Contract for optional post-gate candidate rerankers."""

    name: str

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int,
    ) -> list[tuple[int, float]]:
        """Return `(candidate_index, score)` pairs for indices within `0..top_k-1`."""
        ...


class NoOpReranker:
    """Default zero-overhead reranker preserving exact lexical ordering."""

    name: str = "noop"

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int,
    ) -> list[tuple[int, float]]:
        _ = query
        limit = min(len(candidates), max(0, top_k))
        return [(i, float(limit - i)) for i in range(limit)]


_NOOP_RERANKER = NoOpReranker()


def semantic_dependencies_status() -> dict[str, bool]:
    """Check whether optional `[semantic]` packages are importable via `find_spec`."""
    return {
        pkg: importlib.util.find_spec(pkg) is not None
        for pkg in _REQUIRED_SEMANTIC_PACKAGES
    }


def find_local_onnx_artifacts(model_dir: Path) -> tuple[Optional[Path], Optional[Path]]:
    """Locate a local `.onnx` model file and `tokenizer.json` without network I/O."""
    if not model_dir.is_dir():
        return None, None

    tokenizer_path: Optional[Path] = None
    for cand_tok in (model_dir / "tokenizer.json", model_dir / "onnx" / "tokenizer.json"):
        if cand_tok.is_file():
            tokenizer_path = cand_tok
            break

    onnx_path: Optional[Path] = None
    search_dirs = (model_dir, model_dir / "onnx")
    for sdir in search_dirs:
        if not sdir.is_dir():
            continue
        for fname in _PREFERRED_ONNX_FILENAMES:
            cand = sdir / fname
            if cand.is_file():
                onnx_path = cand
                break
        if onnx_path is not None:
            break
    if onnx_path is None:
        for sdir in search_dirs:
            if not sdir.is_dir():
                continue
            found = sorted(p for p in sdir.glob("*.onnx") if p.is_file())
            if found:
                onnx_path = found[0]
                break

    return onnx_path, tokenizer_path


def _format_candidate_text(cand: dict[str, Any]) -> str:
    label = str(cand.get("article_label") or "").strip()
    chapter = str(cand.get("chapter") or "").strip()
    body = str(cand.get("text") or "").strip()
    parts = [p for p in (label, chapter, body) if p]
    return "\n".join(parts)


class OnnxSemanticReranker:
    """Lazy, strictly offline ONNX CPU reranker (cross-encoder or bi-encoder).

    Loads ONLY from local `model_dir`. Never accesses the network. Falls back
    safely to `NoOpReranker` order with a `RuntimeWarning` if optional packages
    or model files are missing or if session load/inference fails.
    """

    name: str = "onnx"

    def __init__(
        self,
        model_dir: str | Path,
        *,
        max_length: int = 512,
        num_threads: int = 2,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.max_length = max(32, int(max_length))
        self.num_threads = max(1, int(num_threads))
        self._session: Any = None
        self._tokenizer: Any = None
        self._np: Any = None
        self._mode: Optional[str] = None
        self._input_names: tuple[str, ...] = ()
        self._use_e5_prefix: bool = "e5" in self.model_dir.name.lower()
        self._load_attempted: bool = False
        self._load_error: Optional[str] = None

    @property
    def load_error(self) -> Optional[str]:
        return self._load_error

    @property
    def mode(self) -> Optional[str]:
        return self._mode

    def _ensure_loaded(self) -> bool:
        if self._session is not None and self._tokenizer is not None and self._np is not None:
            return True
        if self._load_attempted and self._load_error is not None:
            return False
        self._load_attempted = True

        onnx_path, tok_path = find_local_onnx_artifacts(self.model_dir)
        if onnx_path is None or tok_path is None:
            self._load_error = (
                f"Local ONNX artifacts missing in '{self.model_dir}' "
                "(expected *.onnx and tokenizer.json); falling back to NoOpReranker."
            )
            warnings.warn(self._load_error, RuntimeWarning, stacklevel=2)
            return False

        try:
            import numpy as np  # noqa: PLC0415
            import onnxruntime as ort  # noqa: PLC0415
            import tokenizers as _tok_mod  # noqa: PLC0415
        except ImportError as exc:
            self._load_error = (
                f"Optional semantic dependencies missing ({exc}); install with "
                '`pip install -e ".[semantic]"`. Falling back to NoOpReranker.'
            )
            warnings.warn(self._load_error, RuntimeWarning, stacklevel=2)
            return False

        try:
            tok_mod: Any = _tok_mod
            raw_tok: Any = tok_mod.Tokenizer.from_file(str(tok_path))
            existing_pad: Any = getattr(raw_tok, "padding", None)
            pad_kwargs: dict[str, Any] = {"length": None}
            if hasattr(raw_tok, "enable_padding"):
                # Legacy tokenizers < 1.0 API.
                raw_tok.enable_truncation(max_length=self.max_length)
                if existing_pad is not None:
                    for key in ("direction", "pad_id", "pad_type_id", "pad_token"):
                        val = (
                            existing_pad.get(key)
                            if isinstance(existing_pad, dict)
                            else getattr(existing_pad, key, None)
                        )
                        if val is not None:
                            pad_kwargs[key] = val
                else:
                    for cand_tok in ("<pad>", "[PAD]"):
                        tid = raw_tok.token_to_id(cand_tok)
                        if tid is not None:
                            pad_kwargs["pad_id"] = int(tid)
                            pad_kwargs["pad_token"] = cand_tok
                            break
                raw_tok.enable_padding(**pad_kwargs)
                tokenizer: Any = raw_tok
            elif hasattr(raw_tok, "compile"):
                # Modern tokenizers >= 1.0 editable/compiled API.
                raw_tok.truncation = tok_mod.Truncation(max_length=self.max_length)
                if existing_pad is not None:
                    for key in ("direction", "pad_id", "pad_type_id", "pad_token"):
                        val = (
                            existing_pad.get(key)
                            if isinstance(existing_pad, dict)
                            else getattr(existing_pad, key, None)
                        )
                        if val is not None:
                            pad_kwargs[key] = val
                else:
                    probe: Any = raw_tok.compile()
                    for cand_tok in ("<pad>", "[PAD]"):
                        tid = probe.token_to_id(cand_tok)
                        if tid is not None:
                            pad_kwargs["pad_id"] = int(tid)
                            pad_kwargs["pad_token"] = cand_tok
                            break
                raw_tok.padding = tok_mod.Padding(**pad_kwargs)
                tokenizer = raw_tok.compile()
            else:
                raise RuntimeError("Unsupported tokenizers.Tokenizer API.")

            sess_opts = ort.SessionOptions()
            sess_opts.intra_op_num_threads = self.num_threads
            sess_opts.inter_op_num_threads = 1
            session = ort.InferenceSession(
                str(onnx_path),
                sess_options=sess_opts,
                providers=["CPUExecutionProvider"],
            )
            input_names = tuple(inp.name for inp in session.get_inputs())
            outputs = session.get_outputs()
            out_shape = tuple(outputs[0].shape) if outputs else ()
            last_dim = out_shape[-1] if out_shape else None
            if len(out_shape) == 1 or last_dim in (1, 2):
                mode = "cross_encoder"
            else:
                mode = "bi_encoder"

            self._np = np
            self._tokenizer = tokenizer
            self._session = session
            self._input_names = input_names
            self._mode = mode
            self._load_error = None
            return True
        except Exception as exc:  # pragma: no cover - requires broken local model
            self._load_error = (
                f"Failed to load local ONNX reranker from '{self.model_dir}' ({exc}); "
                "falling back to NoOpReranker."
            )
            warnings.warn(self._load_error, RuntimeWarning, stacklevel=2)
            return False

    def _run_batch(self, encodings: list[Any]) -> Any:
        np = self._np
        input_ids = np.asarray([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.asarray([e.attention_mask for e in encodings], dtype=np.int64)
        feeds: dict[str, Any] = {}
        if "input_ids" in self._input_names:
            feeds["input_ids"] = input_ids
        if "attention_mask" in self._input_names:
            feeds["attention_mask"] = attention_mask
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.asarray(
                [e.type_ids for e in encodings], dtype=np.int64
            )
        return self._session.run(None, feeds)[0], attention_mask

    def _score_cross_encoder(self, query: str, docs: list[str]) -> list[float]:
        np = self._np
        encodings = self._tokenizer.encode_batch([(query, d) for d in docs])
        logits, _ = self._run_batch(encodings)
        arr = np.asarray(logits, dtype=np.float64)
        if arr.ndim == 2 and arr.shape[1] == 2:
            raw = arr[:, 1] - arr[:, 0]
        else:
            raw = arr.reshape(len(docs), -1)[:, 0]
        return [float(x) for x in raw]

    def _score_bi_encoder(self, query: str, docs: list[str]) -> list[float]:
        np = self._np
        q_text = f"query: {query}" if self._use_e5_prefix else query
        d_texts = [f"passage: {d}" if self._use_e5_prefix else d for d in docs]
        encodings = self._tokenizer.encode_batch([q_text, *d_texts])
        out, mask = self._run_batch(encodings)
        arr = np.asarray(out, dtype=np.float64)
        if arr.ndim == 3:
            weights = np.asarray(mask, dtype=np.float64)[:, :, None]
            denom = np.clip(weights.sum(axis=1), 1e-9, None)
            pooled = (arr * weights).sum(axis=1) / denom
        else:
            pooled = arr
        norms = np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        unit = pooled / norms
        q_vec = unit[0]
        doc_vecs = unit[1:]
        sims = doc_vecs @ q_vec
        return [float(x) for x in sims]

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        top_k: int,
    ) -> list[tuple[int, float]]:
        if not candidates or top_k <= 0:
            return []
        pool = candidates[:top_k]
        if not self._ensure_loaded():
            return _NOOP_RERANKER.rerank(query, pool, top_k=len(pool))
        try:
            docs = [_format_candidate_text(c) for c in pool]
            if self._mode == "bi_encoder":
                scores = self._score_bi_encoder(query, docs)
            else:
                scores = self._score_cross_encoder(query, docs)
            ranked = sorted(enumerate(scores), key=lambda item: (-item[1], item[0]))
            return ranked
        except Exception as exc:  # pragma: no cover - defensive inference fallback
            warnings.warn(
                f"ONNX reranker inference failed ({exc}); falling back to NoOpReranker.",
                RuntimeWarning,
                stacklevel=2,
            )
            return _NOOP_RERANKER.rerank(query, pool, top_k=len(pool))


def rrf_fuse_ranks(
    candidate_count: int,
    rerank_results: Sequence[tuple[int, float]],
    *,
    k: int = RRF_K,
    lexical_weight: float = 1.0,
    semantic_weight: float = 1.0,
) -> list[tuple[int, float]]:
    """Hardened Reciprocal Rank Fusion over `0..candidate_count - 1`.

    Rejects out-of-range indices, `bool` values, duplicates, and non-finite
    scores so no adversarial reranker can inject, drop, or corrupt candidates.
    Always returns a deterministic permutation of `0..candidate_count - 1`
    with lexical-rank tie breaking.
    """
    if candidate_count <= 0:
        return []
    eff_k = max(1, int(k))

    valid: list[tuple[int, float, int]] = []
    for pos, entry in enumerate(rerank_results):
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            continue
        idx_raw, score_raw = entry
        if type(idx_raw) is not int:
            continue
        if idx_raw < 0 or idx_raw >= candidate_count:
            continue
        if isinstance(score_raw, bool) or not isinstance(score_raw, (int, float)):
            continue
        score_f = float(score_raw)
        if not math.isfinite(score_f):
            continue
        valid.append((idx_raw, score_f, pos))

    valid.sort(key=lambda item: (-item[1], item[2]))
    sem_rank_by_idx: dict[int, int] = {}
    rank = 1
    for idx_val, _score_val, _pos in valid:
        if idx_val not in sem_rank_by_idx:
            sem_rank_by_idx[idx_val] = rank
            rank += 1

    fused: list[tuple[int, float]] = []
    for lex_idx in range(candidate_count):
        score = float(lexical_weight) / (eff_k + lex_idx + 1)
        sem_rank = sem_rank_by_idx.get(lex_idx)
        if sem_rank is not None:
            score += float(semantic_weight) / (eff_k + sem_rank)
        fused.append((lex_idx, score))

    fused.sort(key=lambda item: (-item[1], item[0]))
    return fused


def get_rrf_config() -> tuple[int, float, float]:
    """Read `(rrf_k, lexical_weight, semantic_weight)` from env with safe defaults."""
    raw_k = os.environ.get(ENV_RERANKER_RRF_K, "").strip()
    raw_lw = os.environ.get(ENV_RERANKER_LEXICAL_WEIGHT, "").strip()
    raw_sw = os.environ.get(ENV_RERANKER_SEMANTIC_WEIGHT, "").strip()

    try:
        rrf_k = max(1, int(raw_k)) if raw_k else RRF_K
    except ValueError:
        rrf_k = RRF_K

    try:
        lw = float(raw_lw) if raw_lw else 1.0
        if not math.isfinite(lw) or lw < 0.0:
            lw = 1.0
    except ValueError:
        lw = 1.0

    try:
        sw = float(raw_sw) if raw_sw else 1.0
        if not math.isfinite(sw) or sw < 0.0:
            sw = 1.0
    except ValueError:
        sw = 1.0

    return rrf_k, lw, sw


_ACTIVE_OVERRIDE: Optional[RerankerProtocol] = None
_CACHED_ENV_KEY: Optional[tuple[str, str]] = None
_CACHED_ENV_RERANKER: RerankerProtocol = _NOOP_RERANKER


def resolve_reranker_from_env() -> RerankerProtocol:
    """Resolve the active reranker from environment variables (safe fallback)."""
    mode = os.environ.get(ENV_RERANKER, "").strip().lower()
    if mode in _NOOP_MODES:
        return _NOOP_RERANKER

    if mode == "onnx":
        model_dir_str = os.environ.get(ENV_RERANKER_MODEL_DIR, "").strip()
        if not model_dir_str:
            warnings.warn(
                f"{ENV_RERANKER}=onnx set without {ENV_RERANKER_MODEL_DIR}; "
                "falling back to NoOpReranker.",
                RuntimeWarning,
                stacklevel=2,
            )
            return _NOOP_RERANKER

        deps = semantic_dependencies_status()
        missing = [pkg for pkg, ok in deps.items() if not ok]
        if missing:
            warnings.warn(
                f"{ENV_RERANKER}=onnx requires optional packages {missing}; "
                'install with `pip install -e ".[semantic]"`. '
                "Falling back to NoOpReranker.",
                RuntimeWarning,
                stacklevel=2,
            )
            return _NOOP_RERANKER

        model_dir = Path(model_dir_str)
        onnx_path, tok_path = find_local_onnx_artifacts(model_dir)
        if onnx_path is None or tok_path is None:
            warnings.warn(
                f"{ENV_RERANKER}=onnx could not find local *.onnx and tokenizer.json "
                f"in '{model_dir}'; falling back to NoOpReranker.",
                RuntimeWarning,
                stacklevel=2,
            )
            return _NOOP_RERANKER

        return OnnxSemanticReranker(model_dir)

    warnings.warn(
        f"Unknown {ENV_RERANKER}={mode!r}; falling back to NoOpReranker.",
        RuntimeWarning,
        stacklevel=2,
    )
    return _NOOP_RERANKER


def get_active_reranker() -> RerankerProtocol:
    """Return the active reranker (override if set, else env-cached instance)."""
    global _CACHED_ENV_KEY, _CACHED_ENV_RERANKER
    if _ACTIVE_OVERRIDE is not None:
        return _ACTIVE_OVERRIDE
    key = (
        os.environ.get(ENV_RERANKER, "").strip().lower(),
        os.environ.get(ENV_RERANKER_MODEL_DIR, "").strip(),
    )
    if key != _CACHED_ENV_KEY:
        _CACHED_ENV_KEY = key
        _CACHED_ENV_RERANKER = resolve_reranker_from_env()
    return _CACHED_ENV_RERANKER


def set_active_reranker(reranker: Optional[RerankerProtocol]) -> None:
    """Install an explicit reranker override (pass `None` to clear)."""
    global _ACTIVE_OVERRIDE
    _ACTIVE_OVERRIDE = reranker


def reset_active_reranker() -> None:
    """Clear any active override and invalidate the env-resolved cache."""
    global _ACTIVE_OVERRIDE, _CACHED_ENV_KEY, _CACHED_ENV_RERANKER
    _ACTIVE_OVERRIDE = None
    _CACHED_ENV_KEY = None
    _CACHED_ENV_RERANKER = _NOOP_RERANKER


@contextmanager
def use_reranker(reranker: Optional[RerankerProtocol]) -> Iterator[None]:
    """Temporarily activate a reranker inside a `with` block."""
    prev = _ACTIVE_OVERRIDE
    set_active_reranker(reranker)
    try:
        yield
    finally:
        set_active_reranker(prev)
