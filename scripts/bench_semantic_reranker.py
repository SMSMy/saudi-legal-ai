"""
bench_semantic_reranker.py — v0.9.1 Slice 3 isolated reranker evaluation.

Measures:
  1. Lexical Recall@15 across `cases.json`, `holdout_cases.json`, and
     `holdout_v2.json` (plus explicit breakdown of the 5 v0.9.0 missed cases:
     `hold-para-011/013/014`, `hv2-cross-004/007`).
  2. Default `NoOpReranker` baseline metrics, query latency (P50/P95 ms),
     peak RSS, and determinism (`PYTHONHASHSEED=1` vs `2`).
  3. Optional live `OnnxSemanticReranker` A/B comparison ONLY when all
     `[project.optional-dependencies].semantic` packages are installed AND a
     local ONNX model directory (`--model-dir` or
     `SAUDI_LEGAL_RERANKER_MODEL_DIR`) is provided. Never downloads models.

Usage:
  python scripts/bench_semantic_reranker.py --md-out docs/v0.9.1-reranker-eval.md
  python scripts/bench_semantic_reranker.py --model-dir C:/models/bge-reranker-v2-m3-int8
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("REPO_PATH", str(REPO_ROOT / "saudi_legal_mcp" / "data"))

from evals.metrics.strict_eval_runner import run_strict_eval  # noqa: E402
from saudi_legal_mcp.tools.reasoning import search_legal_provision  # noqa: E402
from saudi_legal_mcp.tools.reranker import (  # noqa: E402
    ENV_RERANKER_MODEL_DIR,
    NoOpReranker,
    OnnxSemanticReranker,
    RERANK_TOP_K,
    RerankerProtocol,
    find_local_onnx_artifacts,
    semantic_dependencies_status,
    use_reranker,
)
from scripts.measure_retrieval_perf import GLOBAL_QUERIES, QUERIES, _p95  # noqa: E402

SUITES: list[tuple[str, Path]] = [
    ("cases.json", REPO_ROOT / "evals" / "strict" / "cases.json"),
    ("holdout_cases.json", REPO_ROOT / "evals" / "strict" / "holdout_cases.json"),
    ("holdout_v2.json", REPO_ROOT / "evals" / "strict" / "holdout_v2.json"),
]
WATCH_CASE_IDS = (
    "hold-para-011",
    "hold-para-013",
    "hold-para-014",
    "hv2-cross-004",
    "hv2-cross-007",
)


def _peak_rss_mb() -> Optional[float]:
    if sys.platform == "win32":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        handle = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return round(pmc.PeakWorkingSetSize / (1024 * 1024), 2)
        return None
    try:
        import resource  # noqa: PLC0415

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(rss / (1024 * 1024 if sys.platform == "darwin" else 1024), 2)
    except Exception:
        return None


def _package_versions() -> dict[str, Optional[str]]:
    import importlib.metadata  # noqa: PLC0415

    versions: dict[str, Optional[str]] = {}
    for pkg in ("onnxruntime", "tokenizers", "numpy", "huggingface-hub"):
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = None
    return versions


def compute_lexical_recall_at_k(k: int = RERANK_TOP_K) -> dict[str, Any]:
    suite_stats: dict[str, dict[str, Any]] = {}
    watch_cases: list[dict[str, Any]] = []

    with use_reranker(NoOpReranker()):
        for label, path in SUITES:
            data = json.loads(path.read_text(encoding="utf-8"))
            cases = data["cases"]
            total_pos = 0
            hit_top1 = 0
            hit_top3 = 0
            hit_topk = 0
            misses_outside_k: list[dict[str, Any]] = []
            for case in cases:
                expected = list(case.get("expected_article_ids") or [])
                if not expected or case.get("category") == "must_abstain":
                    continue
                if case.get("tool") == "get_legal_article":
                    continue
                total_pos += 1
                res = search_legal_provision(
                    case["query"],
                    source_id=case.get("source_id"),
                    domain=case.get("domain"),
                    max_sections=k,
                    as_of=case.get("as_of"),
                    require_in_force=bool(case.get("require_in_force", False)),
                )
                got_ids = [str(q.get("id") or "") for q in res.get("quotes") or []]
                exp_set = set(expected)
                rank: Optional[int] = next(
                    (i + 1 for i, gid in enumerate(got_ids) if gid in exp_set),
                    None,
                )
                if rank == 1:
                    hit_top1 += 1
                if rank is not None and rank <= 3:
                    hit_top3 += 1
                if rank is not None and rank <= k:
                    hit_topk += 1
                else:
                    misses_outside_k.append({
                        "suite": label,
                        "id": case["id"],
                        "expected": expected,
                        "total_cands": len(got_ids),
                        "top5": got_ids[:5],
                    })
                if case["id"] in WATCH_CASE_IDS:
                    watch_cases.append({
                        "suite": label,
                        "id": case["id"],
                        "expected": expected,
                        "source_id": case.get("source_id"),
                        "in_top_k": rank is not None,
                        "lexical_rank": rank,
                        "total_cands": len(got_ids),
                        "top5": got_ids[:5],
                        "reranker_reachable": rank is not None and rank <= k,
                    })
            suite_stats[label] = {
                "positive_cases": total_pos,
                "top1": hit_top1,
                "top3": hit_top3,
                f"top{k}": hit_topk,
                f"recall_at_{k}": round(hit_topk / total_pos, 4) if total_pos else 1.0,
                f"outside_top{k}": misses_outside_k,
            }

    order = {cid: i for i, cid in enumerate(WATCH_CASE_IDS)}
    watch_cases.sort(key=lambda item: order.get(item["id"], 99))
    return {"k": k, "suites": suite_stats, "watch_cases": watch_cases}


def _eval_suites_with_reranker(reranker: RerankerProtocol) -> dict[str, Any]:
    out: dict[str, Any] = {}
    with use_reranker(reranker):
        for label, path in SUITES:
            report = run_strict_eval(cases_path=path)
            metrics = report["metrics"]
            counts = report["counts"]
            cases_by_id = {c["id"]: c for c in report["by_case"]}
            out[label] = {
                "passed": counts["passed_cases"],
                "total": counts["total_cases"],
                "overall_strict_pass_rate": metrics["overall_strict_pass_rate"],
                "exact_article_top1": metrics["exact_article_top1"],
                "exact_article_top3": metrics["exact_article_top3"],
                "paraphrase_top1": metrics["paraphrase_top1"],
                "paraphrase_top3": metrics["paraphrase_top3"],
                "abstention_accuracy": metrics["abstention_accuracy"],
                "stale_text_leak_count": metrics["stale_text_leak_count"],
                "deferred_in_force_leak_count": metrics["deferred_in_force_leak_count"],
                "citation_honesty_rate": metrics["citation_honesty_rate"],
                "watch_results": {
                    cid: {
                        "passed": cases_by_id[cid]["passed"],
                        "top_ids": cases_by_id[cid].get("returned_article_ids", [])[:3],
                    }
                    for cid in WATCH_CASE_IDS
                    if cid in cases_by_id
                },
            }
    return out


def _measure_latency(
    reranker: RerankerProtocol,
    *,
    reps: int = 10,
    warmup: int = 2,
) -> dict[str, Any]:
    single_samples: list[float] = []
    global_samples: list[float] = []
    with use_reranker(reranker):
        for _label, source_id, query, prefer_corpus in QUERIES:
            if not prefer_corpus:
                continue
            for _ in range(warmup):
                search_legal_provision(query, source_id=source_id)
            for _ in range(reps):
                t0 = time.perf_counter()
                search_legal_provision(query, source_id=source_id)
                single_samples.append((time.perf_counter() - t0) * 1000.0)
        for _label, query, domain in GLOBAL_QUERIES:
            for _ in range(warmup):
                search_legal_provision(query, source_id=None, domain=domain)
            for _ in range(reps):
                t0 = time.perf_counter()
                search_legal_provision(query, source_id=None, domain=domain)
                global_samples.append((time.perf_counter() - t0) * 1000.0)
    return {
        "single_p50_ms": round(statistics.median(single_samples), 2) if single_samples else 0.0,
        "single_p95_ms": round(_p95(single_samples), 2) if single_samples else 0.0,
        "global_p50_ms": round(statistics.median(global_samples), 2) if global_samples else 0.0,
        "global_p95_ms": round(_p95(global_samples), 2) if global_samples else 0.0,
        "reps": reps,
        "warmup": warmup,
    }


def _collect_ranking_signature(model_dir: Optional[str]) -> list[tuple[str, list[str]]]:
    rr: RerankerProtocol = OnnxSemanticReranker(model_dir) if model_dir else NoOpReranker()
    out: list[tuple[str, list[str]]] = []
    with use_reranker(rr):
        for _label, path in SUITES:
            data = json.loads(path.read_text(encoding="utf-8"))
            for c in data["cases"]:
                if c.get("tool") == "get_legal_article":
                    continue
                res = search_legal_provision(
                    c["query"],
                    source_id=c.get("source_id"),
                    domain=c.get("domain"),
                    as_of=c.get("as_of"),
                    require_in_force=bool(c.get("require_in_force", False)),
                )
                out.append((str(c["id"]), [str(q.get("id") or "") for q in res.get("quotes") or []]))
    return out


def _ranking_signature_under_seed(seed: str, model_dir: Optional[str]) -> list[tuple[str, list[str]]]:
    cmd = [sys.executable, str(Path(__file__).resolve()), "--dump-signature"]
    if model_dir:
        cmd.extend(["--model-dir", model_dir])
    env = os.environ.copy()
    env["PYTHONHASHSEED"] = seed
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return [(item[0], list(item[1])) for item in json.loads(proc.stdout)]


def _evaluate_go_no_go(
    base_suites: dict[str, Any],
    onnx_suites: dict[str, Any],
    onnx_latency: dict[str, Any],
) -> dict[str, Any]:
    cases_delta = onnx_suites["cases.json"]["passed"] - base_suites["cases.json"]["passed"]
    hold_delta = (
        onnx_suites["holdout_cases.json"]["passed"] - base_suites["holdout_cases.json"]["passed"]
    )
    hv2_delta = onnx_suites["holdout_v2.json"]["passed"] - base_suites["holdout_v2.json"]["passed"]
    total_hold_gain = hold_delta + hv2_delta
    leaks = sum(
        onnx_suites[s]["stale_text_leak_count"] + onnx_suites[s]["deferred_in_force_leak_count"]
        for s in onnx_suites
    )
    abst_ok = all(onnx_suites[s]["abstention_accuracy"] == 1.0 for s in onnx_suites)
    honest_ok = all(onnx_suites[s]["citation_honesty_rate"] == 1.0 for s in onnx_suites)
    max_p95 = max(onnx_latency["single_p95_ms"], onnx_latency["global_p95_ms"])
    go = (
        total_hold_gain >= 2
        and cases_delta >= 0
        and leaks == 0
        and abst_ok
        and honest_ok
        and max_p95 < 120.0
    )
    return {
        "verdict": "GO (experimental opt-in only; NoOp remains default)" if go else "NO-GO (keep NoOp default)",
        "cases_delta": cases_delta,
        "holdout_delta": hold_delta,
        "holdout_v2_delta": hv2_delta,
        "combined_holdout_gain": total_hold_gain,
        "leaks": leaks,
        "abstention_100pct": abst_ok,
        "citation_honesty_100pct": honest_ok,
        "max_p95_ms": max_p95,
    }


def render_markdown(report: dict[str, Any]) -> str:
    deps = report["environment"]["semantic_packages"]
    vers = report["environment"]["versions"]
    recall = report["lexical_recall_at_15"]
    base = report["noop_baseline"]
    lines: list[str] = [
        "# تقييم الـReranker الدلالي المعزول (`RerankerProtocol`) — v0.9.1 Slice 3 (الجزء ب)",
        "",
        f"- **تاريخ القياس:** `{report['generated_at']}`",
        f"- **البيئة:** Python `{report['environment']['python']}` · `{report['environment']['platform']}`",
        "- **القرار الافتراضي:** يبقى `NoOpReranker` هو **الافتراضي** في `v0.9.1` (صفر تبعيات إلزامية، صفر تحميل من الإنترنت، أداء `< 15ms`).",
        f"- **حالة تجربة ONNX الحية:** `{'مُنفَّذة' if report['onnx_ab_executed'] else 'غير متاحة محليًا (لا يوجد نموذج ONNX عربي/متعدد اللغات محلي و/أو tokenizers غير مثبّتة)'}`",
        "",
        "---",
        "",
        "## 1. تغطية Top-15 المعجمية (Lexical Recall@15) قبل إعادة الترتيب",
        "",
        "| المجموعة | الحالات الإيجابية | Top-1 | Top-3 | Top-15 | Recall@15 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for sname in ("cases.json", "holdout_cases.json", "holdout_v2.json"):
        st = recall["suites"][sname]
        lines.append(
            f"| `{sname}` | {st['positive_cases']} | {st['top1']} | {st['top3']} | "
            f"{st['top15']} | {st['recall_at_15'] * 100:.2f}% |"
        )

    lines.extend([
        "",
        "### مصير الحالات الخمس المرصودة من `v0.9.0` ضمن Top-15 المعجمية",
        "",
        "| الحالة | المجموعة | المادة المستهدفة | ضمن Top-15؟ | الترتيب المعجمي الحالي | قابلة للإنقاذ بالـReranker؟ | أفضل المرشحين المعجميين |",
        "| --- | --- | --- | :---: | ---: | :---: | --- |",
    ])
    for wc in recall["watch_cases"]:
        top_short = ", ".join(wc["top5"][:3]) if wc["top5"] else "—"
        lines.append(
            f"| `{wc['id']}` | `{wc['suite']}` | `{', '.join(wc['expected'])}` | "
            f"{'نعم' if wc['in_top_k'] else 'لا'} | "
            f"{wc['lexical_rank'] if wc['lexical_rank'] is not None else 'خارج القائمة'} | "
            f"{'نعم' if wc['reranker_reachable'] else 'لا (فجوة استرجاع معجمي)'} | `{top_short}` |"
        )

    reachable = sum(1 for wc in recall["watch_cases"] if wc["id"] != "hv2-cross-004" and wc["reranker_reachable"])
    missed_now = sum(1 for wc in recall["watch_cases"] if wc["id"] != "hv2-cross-004")
    lines.extend([
        "",
        f"> **خلاصة السقف النظري:** بعد فتح `hv2-cross-004` تلقائيًا في Slice 2 (بدون Reranker)، "
        f"أصبحت تغطية Top-15 على الحالات الأربع الفائتة المتبقية **`{reachable}/{missed_now}`** "
        f"(`hold-para-013` و`hold-para-014` فقط). أي أن السقف النظري لأي Reranker يعمل على Top-15 هو **`+{reachable}` حالة كحد أقصى**، "
        "بينما `hold-para-011` و`hv2-cross-007` خارج Top-15 أصلًا وتحتاجان تحسين استدعاء/استرجاع معجمي لا إعادة ترتيب.",
        "",
        "---",
        "",
        "## 2. خط الأساس الافتراضي (`NoOpReranker`)",
        "",
        "| المجموعة | الاجتياز | Exact Top-1 / Top-3 | Paraphrase Top-1 / Top-3 | الامتناع | تسرب قديم/مؤجّل | أمانة الاستشهاد |",
        "| --- | ---: | :---: | :---: | ---: | ---: | ---: |",
    ])
    for sname in ("cases.json", "holdout_cases.json", "holdout_v2.json"):
        s = base["suites"][sname]
        leaks = s["stale_text_leak_count"] + s["deferred_in_force_leak_count"]
        lines.append(
            f"| `{sname}` | `{s['passed']}/{s['total']}` ({s['overall_strict_pass_rate'] * 100:.2f}%) | "
            f"{s['exact_article_top1']:.4f} / {s['exact_article_top3']:.4f} | "
            f"{s['paraphrase_top1']:.4f} / {s['paraphrase_top3']:.4f} | "
            f"{s['abstention_accuracy'] * 100:.0f}% | {leaks} | {s['citation_honesty_rate'] * 100:.0f}% |"
        )

    lat = base["latency"]
    lines.extend([
        "",
        f"- **زمن الاستعلام (`NoOpReranker`):** أحادي `P50 = {lat['single_p50_ms']}ms` / `P95 = {lat['single_p95_ms']}ms` · عابر `P50 = {lat['global_p50_ms']}ms` / `P95 = {lat['global_p95_ms']}ms`",
        f"- **ذروة الذاكرة (RSS):** `{base['peak_rss_mb']} MB`",
        f"- **التطابق الحتمي (`PYTHONHASHSEED=1` مقابل `2`):** `{'متطابق 100%' if base['deterministic'] else 'مختلف!'}`",
        "",
        "---",
        "",
        "## 3. توفر بيئة `[semantic]` وتجربة `OnnxSemanticReranker`",
        "",
        "| المكوّن | الحالة المحلية | الإصدار / المسار |",
        "| --- | :---: | --- |",
        f"| `onnxruntime` | {'متوفر' if deps['onnxruntime'] else 'مفقود'} | `{vers['onnxruntime'] or '—'}` |",
        f"| `tokenizers` | {'متوفر' if deps['tokenizers'] else 'مفقود'} | `{vers['tokenizers'] or '—'}` |",
        f"| `numpy` | {'متوفر' if deps['numpy'] else 'مفقود'} | `{vers['numpy'] or '—'}` |",
        f"| نموذج ONNX محلي | {'متوفر' if report['environment']['model_ready'] else 'مفقود'} | `{report['environment']['model_dir'] or 'غير محدّد'}` |",
        "",
    ])

    if report["onnx_ab_executed"]:
        onnx = report["onnx_results"]
        gng = report["go_no_go"]
        lines.extend([
            "### نتائج مقارنة A/B الحية (`OnnxSemanticReranker`)",
            "",
            f"- **زمن التحميل البارد:** `{onnx['cold_load_ms']} ms`",
            f"- **زمن الاستعلام:** أحادي `P50 = {onnx['latency']['single_p50_ms']}ms` / `P95 = {onnx['latency']['single_p95_ms']}ms` · عابر `P50 = {onnx['latency']['global_p50_ms']}ms` / `P95 = {onnx['latency']['global_p95_ms']}ms`",
            f"- **ذروة الذاكرة (RSS):** `{onnx['peak_rss_mb']} MB`",
            f"- **التطابق الحتمي (`PYTHONHASHSEED=1` مقابل `2`):** `{'متطابق 100%' if onnx['deterministic'] else 'مختلف!'}`",
            "",
            "| المجموعة | `NoOp` | `ONNX` | الفرق |",
            "| --- | ---: | ---: | ---: |",
        ])
        for sname in ("cases.json", "holdout_cases.json", "holdout_v2.json"):
            bp = base["suites"][sname]["passed"]
            bt = base["suites"][sname]["total"]
            op = onnx["suites"][sname]["passed"]
            lines.append(f"| `{sname}` | `{bp}/{bt}` | `{op}/{bt}` | `{op - bp:+d}` |")
        lines.extend([
            "",
            f"### حكم Go / No-Go: **{gng['verdict']}**",
            "",
            f"- فرق `cases.json`: `{gng['cases_delta']:+d}` · فرق `holdout_cases.json`: `{gng['holdout_delta']:+d}` · فرق `holdout_v2.json`: `{gng['holdout_v2_delta']:+d}` (مجموع مكسب Holdout: `{gng['combined_holdout_gain']:+d}`)",
            f"- التسربات: `{gng['leaks']}` · الامتناع 100%: `{gng['abstention_100pct']}` · أمانة الاستشهاد 100%: `{gng['citation_honesty_100pct']}` · أعلى P95: `{gng['max_p95_ms']} ms`",
            "",
        ])
    else:
        lines.extend([
            "### حكم Go / No-Go الحالي: **NO-GO / مؤجّل لحين توفير النموذج المحلي (يبقى `NoOpReranker` افتراضيًا)**",
            "",
            "لم تُنفَّذ مقارنة ONNX الحية لأن البيئة المحلية لا تحتوي حاليًا حزمة `tokenizers` ولا نموذج ONNX عربيًا/متعدد اللغات محليًا (والكود يمنع أي تنزيل من الإنترنت وقت التشغيل أو الاختبارات).",
            "",
            "### أوامر التثبيت والتنزيل اليدوي لتشغيل المقارنة الحية لاحقًا",
            "",
            "```powershell",
            "# 1) تثبيت التبعيات الاختيارية معزولةً خارج dependencies الأساسية",
            'C:\\Python314\\python.exe -m pip install -e ".[semantic]"',
            "",
            "# 2) تنزيل نموذج ONNX عربي/متعدد اللغات كمّي يدويًا إلى مجلد محلي (مثال: bge-reranker-v2-m3 أو multilingual-e5-small)",
            "hf download intfloat/multilingual-e5-small --local-dir C:\\models\\multilingual-e5-small --include \"onnx/*\" \"tokenizer.json\"",
            "",
            "# 3) تشغيل مقارنة A/B الكاملة وتحديث هذا التقرير",
            "C:\\Python314\\python.exe scripts\\bench_semantic_reranker.py --model-dir C:\\models\\multilingual-e5-small --md-out docs\\v0.9.1-reranker-eval.md",
            "```",
            "",
        ])

    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", default=os.environ.get(ENV_RERANKER_MODEL_DIR, "").strip() or None)
    ap.add_argument("--reps", type=int, default=10)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--md-out", type=Path, default=None)
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--dump-signature", action="store_true")
    args = ap.parse_args(argv)

    if args.dump_signature:
        sig = _collect_ranking_signature(args.model_dir)
        print(json.dumps(sig, ensure_ascii=False))
        return 0

    deps = semantic_dependencies_status()
    model_dir_path = Path(args.model_dir) if args.model_dir else None
    onnx_path, tok_path = (
        find_local_onnx_artifacts(model_dir_path)
        if model_dir_path is not None
        else (None, None)
    )
    model_ready = bool(onnx_path is not None and tok_path is not None)
    can_run_onnx = all(deps.values()) and model_ready

    recall = compute_lexical_recall_at_k(RERANK_TOP_K)
    base_suites = _eval_suites_with_reranker(NoOpReranker())
    base_latency = _measure_latency(NoOpReranker(), reps=args.reps, warmup=args.warmup)
    base_det = _ranking_signature_under_seed("1", None) == _ranking_signature_under_seed("2", None)
    base_rss = _peak_rss_mb()

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "semantic_packages": deps,
            "versions": _package_versions(),
            "model_dir": str(model_dir_path) if model_dir_path else None,
            "model_ready": model_ready,
            "onnx_path": str(onnx_path) if onnx_path else None,
            "tokenizer_path": str(tok_path) if tok_path else None,
        },
        "lexical_recall_at_15": recall,
        "noop_baseline": {
            "suites": base_suites,
            "latency": base_latency,
            "peak_rss_mb": base_rss,
            "deterministic": base_det,
        },
        "onnx_ab_executed": False,
        "onnx_results": None,
        "go_no_go": None,
    }

    if can_run_onnx and model_dir_path is not None:
        rr = OnnxSemanticReranker(model_dir_path)
        t0 = time.perf_counter()
        rr.rerank("فحص التحميل البارد", [{"id": "probe", "text": "اختبار"}], top_k=1)
        cold_load_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if rr.load_error is None:
            onnx_suites = _eval_suites_with_reranker(rr)
            onnx_latency = _measure_latency(rr, reps=args.reps, warmup=args.warmup)
            onnx_det = _ranking_signature_under_seed("1", str(model_dir_path)) == _ranking_signature_under_seed(
                "2", str(model_dir_path)
            )
            report["onnx_ab_executed"] = True
            report["onnx_results"] = {
                "cold_load_ms": cold_load_ms,
                "mode": rr.mode,
                "suites": onnx_suites,
                "latency": onnx_latency,
                "peak_rss_mb": _peak_rss_mb(),
                "deterministic": onnx_det,
            }
            report["go_no_go"] = _evaluate_go_no_go(base_suites, onnx_suites, onnx_latency)

    md = render_markdown(report)
    if args.md_out is not None:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md, encoding="utf-8")
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "onnx_ab_executed": report["onnx_ab_executed"],
        "semantic_packages": deps,
        "model_ready": model_ready,
        "lexical_recall_at_15": {
            k: {
                "positive_cases": v["positive_cases"],
                "top15": v["top15"],
                "recall_at_15": v["recall_at_15"],
            }
            for k, v in recall["suites"].items()
        },
        "watch_cases": [
            {
                "id": wc["id"],
                "in_top_k": wc["in_top_k"],
                "lexical_rank": wc["lexical_rank"],
            }
            for wc in recall["watch_cases"]
        ],
        "noop_latency": base_latency,
        "noop_deterministic": base_det,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
