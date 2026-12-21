"""
validate_claim_examples.py — Anonymization (PII) gate for S-003 claim examples.

Scans all non-README text/Markdown/JSON files under
`saudi_legal_mcp/data/examples/statement-of-claim/` (recursively) and rejects
any potential personal or commercial identifiers:

  1. Saudi National ID / Iqama (`[12]\\d{9}`)
  2. Commercial Registration (`[1-7]\\d{9}` near a CR cue)
  3. Non-zero Saudi IBAN (`SA\\d{22}` except zeroed `SA00...00`)
  4. Saudi mobile number (`05\\d{8}` / `+9665\\d{8}` / `009665\\d{8}` except test `0500000000`)
  5. Email address outside `example.com`

Arabic-Indic (`٠-٩`) and Extended Arabic-Indic (`۰-۹`) digits are normalized
to ASCII `0-9` prior to matching so localized PII is caught too. Matched values
are masked in reports so raw identifiers are never echoed.

Usage:
  python scripts/validate_claim_examples.py
  python scripts/validate_claim_examples.py --dir path/to/examples --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXAMPLES_DIR = (
    REPO_ROOT / "saudi_legal_mcp" / "data" / "examples" / "statement-of-claim"
)
_SCAN_SUFFIXES = frozenset({".md", ".txt", ".json"})
_SKIP_NAMES = frozenset({"readme.md"})

_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ALLOWED_MOBILES = frozenset({"0500000000", "+966500000000", "00966500000000"})

_TEN_DIGIT_ID_RE = re.compile(r"(?<![0-9])[12]\d{9}(?![0-9])")
_TEN_DIGIT_CR_RE = re.compile(r"(?<![0-9])[1-7]\d{9}(?![0-9])")
_CR_CUE_RE = re.compile(
    r"(?:سجل\s*تجاري|السجل\s*التجاري|س\.?\s*ت\.?|رقم\s*السجل|"
    r"الرقم\s*الموحد|الرقم\s*الوطني\s*الموحد|\bCR\b|\bC\.R\.)",
    re.IGNORECASE,
)
_SA_IBAN_RE = re.compile(r"(?i)\bSA(?:[\s-]?\d){22}\b")
_SA_MOBILE_RE = re.compile(
    r"(?<![0-9])(?:\+966|00966|0)[\s-]?5(?:[\s-]?\d){8}(?![0-9])"
)
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")


def _mask_match(raw: str) -> str:
    compact = re.sub(r"\s+", "", raw.strip())
    if len(compact) <= 4:
        return "***"
    return f"{compact[:2]}***{compact[-2:]}"


def _has_cr_cue(line: str, start: int, end: int, *, window: int = 45) -> bool:
    left = max(0, start - window)
    right = min(len(line), end + window)
    return _CR_CUE_RE.search(line[left:right]) is not None


def _overlaps(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    s0, s1 = span
    return any(not (s1 <= a or s0 >= b) for a, b in spans)


def scan_text(text: str, *, file_label: str) -> list[dict[str, Any]]:
    """Scan text line-by-line for unredacted PII and return structured violations."""
    violations: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        norm = raw_line.translate(_DIGIT_TRANS)
        cr_spans: list[tuple[int, int]] = []

        # 1. Commercial registration (10 digits in a CR context).
        for m in _TEN_DIGIT_CR_RE.finditer(norm):
            if _has_cr_cue(norm, m.start(), m.end()):
                cr_spans.append((m.start(), m.end()))
                violations.append({
                    "file": file_label,
                    "line": line_no,
                    "rule": "commercial_registration",
                    "masked_match": _mask_match(m.group(0)),
                })

        # 2. Saudi National ID / Iqama (skip spans already flagged as CR).
        for m in _TEN_DIGIT_ID_RE.finditer(norm):
            if _overlaps((m.start(), m.end()), cr_spans):
                continue
            violations.append({
                "file": file_label,
                "line": line_no,
                "rule": "saudi_national_id_or_iqama",
                "masked_match": _mask_match(m.group(0)),
            })

        # 3. Saudi IBAN (only fully zeroed SA0000...00 is allowed).
        for m in _SA_IBAN_RE.finditer(norm):
            compact = re.sub(r"[\s-]", "", m.group(0)).upper()
            if re.fullmatch(r"SA0{22}", compact):
                continue
            violations.append({
                "file": file_label,
                "line": line_no,
                "rule": "saudi_iban",
                "masked_match": _mask_match(compact),
            })

        # 4. Saudi mobile numbers (only 0500000000 / +966500000000 allowed).
        for m in _SA_MOBILE_RE.finditer(norm):
            compact = re.sub(r"[\s-]", "", m.group(0))
            if compact in _ALLOWED_MOBILES:
                continue
            violations.append({
                "file": file_label,
                "line": line_no,
                "rule": "saudi_mobile",
                "masked_match": _mask_match(compact),
            })

        # 5. Email addresses outside @example.com.
        for m in _EMAIL_RE.finditer(norm):
            email = m.group(0).lower()
            if email.endswith("@example.com"):
                continue
            violations.append({
                "file": file_label,
                "line": line_no,
                "rule": "non_example_email",
                "masked_match": _mask_match(email),
            })

    return violations


def validate_claim_examples(
    examples_dir: Path = DEFAULT_EXAMPLES_DIR,
) -> dict[str, Any]:
    """Validate all non-README claim example files under `examples_dir`."""
    files: list[Path] = []
    if examples_dir.is_dir():
        for path in sorted(examples_dir.rglob("*")):
            if not path.is_file():
                continue
            if path.name.lower() in _SKIP_NAMES:
                continue
            if path.suffix.lower() not in _SCAN_SUFFIXES:
                continue
            files.append(path)

    violations: list[dict[str, Any]] = []
    checked_labels: list[str] = []
    for path in files:
        try:
            label = str(path.relative_to(examples_dir)).replace("\\", "/")
        except ValueError:
            label = path.name
        checked_labels.append(label)
        content = path.read_text(encoding="utf-8")
        violations.extend(scan_text(content, file_label=label))

    return {
        "ok": len(violations) == 0,
        "directory": str(examples_dir),
        "files_checked": len(files),
        "checked_files": checked_labels,
        "violations": violations,
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Reject unredacted PII inside statement-of-claim example files."
    )
    ap.add_argument("--dir", type=Path, default=DEFAULT_EXAMPLES_DIR)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    report = validate_claim_examples(args.dir)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    if report["ok"]:
        print(
            f"[claim_examples] OK: {report['files_checked']} files checked "
            "(0 PII violations)"
        )
        return 0

    print(
        f"[claim_examples] FAILED: {len(report['violations'])} PII violation(s) "
        f"across {report['files_checked']} file(s):",
        file=sys.stderr,
    )
    for v in report["violations"]:
        print(
            f"  - {v['file']}:{v['line']} [{v['rule']}] ({v['masked_match']})",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
