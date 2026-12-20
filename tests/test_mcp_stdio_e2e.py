"""
test_mcp_stdio_e2e.py — Layer 4 real-stdio end-to-end verification (v0.8.5).

Spawns the real MCP server subprocess (`python -m saudi_legal_mcp.server`) over
newline-delimited JSON-RPC stdin/stdout to lock behavior that in-process unit
tests cannot catch:

  1. Arabic round-trip over Windows stdio: raw UTF-8 Arabic bytes sent on stdin
     return intact in `quotes[]` / `answer_markdown` with no replacement chars
     or encoding failures (the test uses binary pipes with strict UTF-8 decoding,
     and strips PYTHONIOENCODING/PYTHONUTF8 so the MCP SDK transport itself is
     exercised).
  2. Clean stdout protocol: every stdout line parses as JSON-RPC 2.0 with the
     matching request id and no stray log/print pollution; nothing remains on
     stdout after clean shutdown.
  3. Real-process `instructions` and `server_version`: initialize instructions
     advertise `v{__version__}` and all four v0.8.4-wrapped tools plus
     `search_legal_provision` return `server_version` matching the package.
  4. Cold vs warm persistent FTS cache across processes: process 1 builds the
     on-disk cache file; a second already-initialized process reuses that exact
     file without rewriting it (same size/mtime), returning the right article.
  5. Field-test core tool coverage (v0.8.5): `get_legal_brief` is called over
     real stdio on a compressed multi-question prompt (Art 16 + Art 164), and
     user-facing `brief` / `answer_markdown` / `warning` texts across tools are
     checked to be free of raw `field_tested` / `unverified` identifiers.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from saudi_legal_mcp import __version__
from saudi_legal_mcp.tools.sources import VALID_REGULATIONS

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "saudi_legal_mcp" / "data"

EXPECTED_TOOL_NAMES = {
    "search_legal_provision",
    "get_legal_article",
    "get_legal_brief",
    "get_legal_skill",
    "get_regulation_source",
    "list_legal_domains",
    "search_contract_risks",
}
EXPECTED_OPT_IN_TOOL_NAMES = EXPECTED_TOOL_NAMES | {"report_source_issue"}


class _StdioServer:
    """Minimal binary JSON-RPC client around a real server subprocess."""

    def __init__(self, env: dict[str, str]) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "saudi_legal_mcp.server"],
            cwd=str(REPO_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.sent_lines: list[bytes] = []
        self.raw_stdout_lines: list[bytes] = []

    def send_json(self, obj: dict[str, Any]) -> bytes:
        raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw)
        self.proc.stdin.flush()
        self.sent_lines.append(raw)
        return raw

    def read_message(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        raw = self.proc.stdout.readline()
        if not raw:
            stderr = b""
            if self.proc.stderr is not None:
                try:
                    stderr = self.proc.stderr.read()
                except OSError:
                    pass
            raise AssertionError(
                "MCP server stdout closed unexpectedly; "
                f"stderr={stderr.decode('utf-8', 'replace')[-1500:]}"
            )
        self.raw_stdout_lines.append(raw)
        # Strict UTF-8 decode: fails on Windows cp1256/cp1252 or broken bytes.
        text = raw.decode("utf-8", errors="strict")
        try:
            msg = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"Non-JSON stdout pollution from MCP server: {raw!r}"
            ) from exc
        assert isinstance(msg, dict) and msg.get("jsonrpc") == "2.0", (
            f"Unexpected stdout message (not JSON-RPC 2.0): {msg!r}"
        )
        return msg

    def request(
        self,
        req_id: int,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], float]:
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        start = time.perf_counter()
        self.send_json(payload)
        msg = self.read_message()
        elapsed = time.perf_counter() - start
        assert msg.get("id") == req_id, (
            f"Expected response id={req_id}, got: {msg!r}"
        )
        assert "error" not in msg, f"JSON-RPC error for {method}: {msg['error']!r}"
        return msg, elapsed

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self.send_json(payload)

    def call_tool(
        self,
        req_id: int,
        name: str,
        arguments: dict[str, Any],
    ) -> tuple[dict[str, Any], float]:
        msg, elapsed = self.request(
            req_id,
            "tools/call",
            {"name": name, "arguments": arguments},
        )
        result = msg.get("result") or {}
        assert result.get("isError") is not True, (
            f"Tool {name} failed over stdio: {result!r}"
        )
        content = result.get("content") or []
        assert content and content[0].get("type") == "text", result
        return json.loads(content[0]["text"]), elapsed

    def close(self) -> tuple[int, bytes, str]:
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        assert self.proc.stderr is not None
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            returncode = self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
            raise AssertionError("MCP server did not exit after stdin EOF")
        leftover = self.proc.stdout.read()
        stderr_text = self.proc.stderr.read().decode("utf-8", "replace")
        self.proc.stdout.close()
        self.proc.stderr.close()
        return returncode, leftover, stderr_text


_INTERNAL_JARGON = ("field_tested", "unverified")


def _assert_no_internal_jargon(text: str, context: str) -> None:
    for term in _INTERNAL_JARGON:
        assert term not in text, (
            f"Raw internal status {term!r} leaked into {context}: {text[:240]!r}"
        )


def _assert_user_facing_text_clean(payload: dict[str, Any], label: str) -> None:
    for field in ("answer_markdown", "warning", "placeholder_warning", "brief"):
        value = payload.get(field)
        if isinstance(value, str) and value:
            _assert_no_internal_jargon(value, f"{label}.{field}")
    banner = payload.get("status_banner")
    if isinstance(banner, dict):
        _assert_no_internal_jargon(
            str(banner.get("markdown") or ""), f"{label}.status_banner"
        )
    for field in (
        "review_status_label_ar",
        "verification_status_explanation",
        "statutory_status_label_ar",
    ):
        value = payload.get(field)
        if isinstance(value, str) and value:
            _assert_no_internal_jargon(value, f"{label}.{field}")
    trust = payload.get("trust_signals")
    if isinstance(trust, dict):
        _assert_no_internal_jargon(
            str(trust.get("summary_markdown") or ""), f"{label}.trust_signals"
        )
    questions = payload.get("clarifying_questions")
    if isinstance(questions, list):
        for idx, question in enumerate(questions):
            _assert_no_internal_jargon(
                str(question), f"{label}.clarifying_questions[{idx}]"
            )


def _spawn_env(cache_dir: Path, issues_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["REPO_PATH"] = str(DATA_DIR)
    env["SAUDI_LEGAL_FTS_CACHE_DIR"] = str(cache_dir)
    env["ISSUE_REPORTS_DIR"] = str(issues_dir)
    env["ENABLE_LOCAL_REPORTS"] = "false"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    )
    # Exercise the MCP SDK's own UTF-8 stdio transport on Windows rather than
    # relying on interpreter-level encoding overrides.
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    return env


def test_real_stdio_arabic_clean_jsonrpc_version_and_cold_warm_cache(tmp_path):
    cache_dir = tmp_path / "fts-cache"
    issues_dir = tmp_path / "issues"
    env = _spawn_env(cache_dir, issues_dir)

    cold = _StdioServer(env)
    warm = _StdioServer(env)
    try:
        init_params = {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest-stdio-e2e", "version": __version__},
        }
        init_cold, _ = cold.request(1, "initialize", init_params)
        init_warm, _ = warm.request(1, "initialize", init_params)
        for label, init_msg in (("cold", init_cold), ("warm", init_warm)):
            result = init_msg["result"]
            instructions = result.get("instructions") or ""
            assert "Saudi Legal AI MCP Server" in instructions, label
            assert f"v{__version__}" in instructions, label
            assert "هذه معلومات قانونية عامة وليست استشارة قانونية." in instructions, (
                label
            )

        cold.notify("notifications/initialized")
        warm.notify("notifications/initialized")

        tools_msg, _ = cold.request(2, "tools/list", {})
        tool_names = {t["name"] for t in tools_msg["result"]["tools"]}
        assert tool_names == EXPECTED_TOOL_NAMES, (
            tool_names ^ EXPECTED_TOOL_NAMES
        )

        # Cold phase: first search builds and persists the FTS disk cache.
        assert not list(cache_dir.glob("fts-*.sqlite3"))
        cold_payload, cold_elapsed = cold.call_tool(
            3,
            "search_legal_provision",
            {
                "query": "اختصاص المحكمة التجارية",
                "source_id": "commercial-courts",
            },
        )
        # Raw (non-escaped) Arabic UTF-8 bytes actually crossed stdin on Windows.
        assert "اختصاص المحكمة التجارية".encode("utf-8") in cold.sent_lines[-1]
        assert cold_payload["server_version"] == __version__
        assert cold_payload["quotes"], cold_payload
        top_cold = cold_payload["quotes"][0]
        assert top_cold["id"] == "commercial-courts/art-16", top_cold
        assert top_cold["text_origin"] == "official_verbatim", top_cold
        cold_text = top_cold["text"]
        assert "\ufffd" not in cold_text
        assert "تختص المحكمة" in cold_text and "التجار" in cold_text, cold_text[:200]
        cold_md = cold_payload.get("answer_markdown") or ""
        assert "المحكمة" in cold_md
        assert "المادة 31" not in cold_md and "500,000" not in cold_md, cold_md
        _assert_user_facing_text_clean(cold_payload, "cold search")

        cache_files = sorted(cache_dir.glob("fts-*.sqlite3"))
        assert len(cache_files) == 1, cache_files
        cold_stat = cache_files[0].stat()

        # Warm phase: a second fresh process reuses the persisted cache file
        # without rebuilding or rewriting it.
        warm_payload, warm_elapsed = warm.call_tool(
            2,
            "search_legal_provision",
            {
                "query": "الاختصاص المكاني للمحكمة التجارية",
                "source_id": "commercial-courts",
            },
        )
        assert warm_payload["server_version"] == __version__
        assert warm_payload["quotes"], warm_payload
        top_warm = warm_payload["quotes"][0]
        assert top_warm["id"] == "commercial-courts/art-17", top_warm
        warm_text = top_warm["text"]
        assert "\ufffd" not in warm_text
        assert "الاختصاص المكاني للمحكمة" in warm_text, warm_text[:200]
        _assert_user_facing_text_clean(warm_payload, "warm search")

        cache_files_after = sorted(cache_dir.glob("fts-*.sqlite3"))
        assert cache_files_after == cache_files, cache_files_after
        warm_stat = cache_files_after[0].stat()
        assert warm_stat.st_size == cold_stat.st_size
        assert warm_stat.st_mtime_ns == cold_stat.st_mtime_ns
        assert cold_elapsed < 5.0 and warm_elapsed < 2.0, (
            cold_elapsed,
            warm_elapsed,
        )

        # Pipeline list_legal_domains on the warm process while the cold
        # process runs the remaining tool checks.
        domains_req_id = 3
        warm.send_json({
            "jsonrpc": "2.0",
            "id": domains_req_id,
            "method": "tools/call",
            "params": {"name": "list_legal_domains", "arguments": {}},
        })

        # Cross-law search_legal_provision(source_id=None) + bilingual risks search.
        cross_payload, _ = cold.call_tool(
            4,
            "search_legal_provision",
            {"query": "مكافأة نهاية الخدمة عند انتهاء علاقة العمل"},
        )
        assert cross_payload.get("server_version") == __version__
        assert cross_payload.get("retrieval_scope") == "global_verbatim_corpus"
        assert any(q.get("id") == "labor-law/art-84" for q in cross_payload.get("quotes") or [])
        _assert_user_facing_text_clean(cross_payload, "cross_law search")

        risks_en, _ = cold.call_tool(
            5, "search_contract_risks", {"query": "arbitration"}
        )
        risks_ar, _ = cold.call_tool(
            6, "search_contract_risks", {"query": "تحكيم"}
        )
        assert risks_en.get("total_found", 0) > 0
        assert risks_ar.get("total_found", 0) > 0
        for name, payload in (
            ("search_contract_risks_en", risks_en),
            ("search_contract_risks_ar", risks_ar),
        ):
            assert payload.get("server_version") == __version__, name
            assert all("_policy" in r for r in payload.get("risks") or [])

        # Direct O(1) get_legal_article coverage over real stdio.
        art_cases = [
            (7, {"source_id": "labor-law", "articles": "84"}, "labor-law/art-84", False),
            (8, {"source_id": "companies-law", "articles": ["4", "156"]}, "companies-law/art-156", False),
            (9, {"source_id": "labor-exec-reg", "articles": "16 مكرر 1"}, "labor-exec-reg/art-16-مكرر-1", False),
            (10, {"source_id": "pleadings-exec-reg", "articles": "1/163"}, "pleadings-exec-reg/art-1/163", False),
        ]
        for req_id, args, expect_id, expect_insuff in art_cases:
            art_payload, _ = cold.call_tool(req_id, "get_legal_article", args)
            assert art_payload.get("server_version") == __version__, args
            assert art_payload.get("insufficient_evidence") is expect_insuff, args
            assert any(q.get("id") == expect_id for q in art_payload.get("quotes") or []), (args, art_payload)
            _assert_user_facing_text_clean(art_payload, f"get_legal_article({args['source_id']})")

        canc_payload, _ = cold.call_tool(
            11, "get_legal_article", {"source_id": "commercial-courts", "articles": "38"}
        )
        assert canc_payload.get("insufficient_evidence") is True
        assert canc_payload.get("quotes") == []
        assert [n.get("article_id") for n in canc_payload.get("canceled_notices") or []] == ["commercial-courts/art-38"]

        l53_payload, _ = cold.call_tool(
            12, "get_legal_article", {"source_id": "labor-law", "articles": "53"}
        )
        assert l53_payload.get("insufficient_evidence") is False
        assert [q.get("id") for q in l53_payload.get("quotes") or []] == ["labor-law/art-53"]
        assert "مائة وثمانين" in (l53_payload["quotes"][0].get("text") or "")

        stale_payload, _ = cold.call_tool(
            16, "get_legal_article", {"source_id": "vat-law", "articles": "2"}
        )
        assert stale_payload.get("insufficient_evidence") is True
        assert stale_payload.get("quotes") == []
        assert any(n.get("article_id") == "vat-law/art-2" for n in stale_payload.get("amendment_notices") or [])

        def_payload, _ = cold.call_tool(
            13,
            "get_legal_article",
            {"source_id": "designs-law", "articles": "20", "as_of": "2026-12-15", "require_in_force": True},
        )
        assert def_payload.get("insufficient_evidence") is True
        assert def_payload.get("not_yet_effective") is True
        assert def_payload.get("quotes") == []

        miss_payload, _ = cold.call_tool(
            14, "get_legal_article", {"source_id": "companies-law", "articles": "999"}
        )
        assert miss_payload.get("insufficient_evidence") is True
        assert miss_payload.get("not_found_articles") == ["999"]

        # Field-test core tool: get_legal_brief over real stdio on a compressed
        # multi-question shipment prompt must preserve both governing articles
        # and keep user-facing text free of raw internal status identifiers.
        brief_payload, _ = cold.call_tool(
            15,
            "get_legal_brief",
            {
                "scenario": (
                    "وش الشروط اللي تخلي القضايا تجارية بدلا من شخصية او عامه "
                    "القضية بين مؤسسة وشركة على شحنة أغراض كهربائية منزلية "
                    "وفازت المؤسسة على الشركة والمبلغ 5600 ريال وهل يحق "
                    "المطالبة بالتعويض أو أتعاب المحاماة؟"
                ),
                "domain": "commercial-dispute",
                "source_id": "commercial-courts",
            },
        )
        assert brief_payload.get("server_version") == __version__
        brief_ids = [q.get("id") for q in brief_payload.get("quotes") or []]
        assert set(brief_ids) == {
            "commercial-courts/art-16",
            "commercial-courts-exec-reg/art-164",
        }, brief_ids
        assert brief_payload.get("insufficient_evidence") is False
        assert brief_payload.get("clarification_needed") is True
        assert len(brief_payload.get("clarifying_questions") or []) == 2
        brief_text = brief_payload.get("brief") or ""
        assert brief_text and "\ufffd" not in brief_text
        assert "المحكمة" in brief_text or "التعويض" in brief_text
        _assert_user_facing_text_clean(brief_payload, "get_legal_brief")

        # get_regulation_source now merges status/warnings for both field_tested
        # and unverified sources without leaking raw internal status identifiers.
        for req_id, sid in (
            (16, "commercial-courts"),
            (17, "commercial-courts-exec-reg"),
        ):
            reg_payload, _ = cold.call_tool(
                req_id, "get_regulation_source", {"regulation": sid}
            )
            assert reg_payload.get("server_version") == __version__, sid
            assert reg_payload.get("warning"), sid
            assert reg_payload.get("fetched_date"), sid
            assert "review_due_at" in reg_payload, sid
            _assert_user_facing_text_clean(reg_payload, f"get_regulation_source({sid})")

        # Read pipelined compact list_legal_domains + verify full detail mode.
        domains_msg = warm.read_message()
        assert domains_msg.get("id") == domains_req_id, domains_msg
        assert "error" not in domains_msg, domains_msg
        domains_result = domains_msg.get("result") or {}
        assert domains_result.get("isError") is not True, domains_result
        domains_content = domains_result.get("content") or []
        assert domains_content and domains_content[0].get("type") == "text"
        domains = json.loads(domains_content[0]["text"])
        assert domains.get("server_version") == __version__
        assert domains.get("detail") == "compact"
        assert domains.get("regulation_count") == len(VALID_REGULATIONS)
        assert "sources" in domains and "provenance_by_source" not in domains

        domains_full, _ = warm.call_tool(
            4, "list_legal_domains", {"detail": "full"}
        )
        assert domains_full.get("detail") == "full"
        assert "provenance_by_source" in domains_full
        _assert_no_internal_jargon(
            str(domains_full.get("provenance_note") or ""),
            "list_legal_domains.provenance_note",
        )
        _assert_no_internal_jargon(
            str(domains_full.get("disclaimer") or ""), "list_legal_domains.disclaimer"
        )

        # Clean shutdown: no leftover or non-JSON stdout bytes.
        for label, server in (("cold", cold), ("warm", warm)):
            returncode, leftover, stderr_text = server.close()
            assert leftover == b"", (
                f"Stray stdout after shutdown ({label}): {leftover!r}"
            )
            assert returncode == 0, (
                f"Server {label} exit code {returncode}; "
                f"stderr={stderr_text[-1000:]}"
            )
            assert "Traceback" not in stderr_text, (
                f"Server {label} crashed: {stderr_text[-1000:]}"
            )
    finally:
        for server in (cold, warm):
            proc = server.proc
            if proc.poll() is None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass


def test_real_stdio_opt_in_local_reports_registers_eight_tools(tmp_path):
    cache_dir = tmp_path / "fts-cache-optin"
    issues_dir = tmp_path / "issues-optin"
    env = _spawn_env(cache_dir, issues_dir)
    env["ENABLE_LOCAL_REPORTS"] = "true"

    srv = _StdioServer(env)
    try:
        srv.request(
            1,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest-stdio-optin", "version": __version__},
            },
        )
        srv.notify("notifications/initialized")
        tools_msg, _ = srv.request(2, "tools/list", {})
        tool_names = {t["name"] for t in tools_msg["result"]["tools"]}
        assert tool_names == EXPECTED_OPT_IN_TOOL_NAMES, (
            tool_names ^ EXPECTED_OPT_IN_TOOL_NAMES
        )
        returncode, leftover, stderr_text = srv.close()
        assert leftover == b""
        assert returncode == 0, stderr_text[-1000:]
    finally:
        proc = srv.proc
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
