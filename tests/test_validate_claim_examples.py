"""
test_validate_claim_examples.py — v0.9.1 Slice 4 PII gate tests.

Covers:
  - Live repo `examples/statement-of-claim/` passes cleanly with 0 files checked
    (README.md excluded; zero synthetic examples created).
  - Clean anonymized claim template passes with zero violations.
  - All 5 PII rules fire on ASCII and Arabic-Indic numerals: National ID/Iqama,
    Commercial Registration in context, real Saudi IBAN, Saudi mobile, and
    non-`example.com` email.
  - Masked output never echoes full raw identifiers.
  - CLI exit codes (0 vs 1) and `verify_release.py` Gate 2.7 wiring.
"""
from __future__ import annotations

from pathlib import Path

from scripts.validate_claim_examples import main as cli_main, scan_text, validate_claim_examples

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_live_statement_of_claim_dir_is_empty_and_clean():
    report = validate_claim_examples()
    assert report["ok"] is True
    assert report["files_checked"] == 0
    assert report["violations"] == []


def test_clean_anonymized_example_passes(tmp_path: Path):
    sample = (
        "# نموذج صحيفة دعوى مجهّلة\n"
        "- المدعي: [المدعي]\n"
        "- المدعى عليها: [شركة أ] — [السجل التجاري: ___]\n"
        "- الآيبان المجهّل: SA0000000000000000000000\n"
        "- صيغة بديلة: SA00XXXXXXXXXXXXXXXXXXXX\n"
        "- جوال تجريبي: 0500000000 أو +966500000000\n"
        "- بريد تجريبي: client@example.com\n"
    )
    (tmp_path / "README.md").write_text("1023456789 lawyer@lawfirm.sa\n", encoding="utf-8")
    (tmp_path / "commercial-debt-claim.md").write_text(sample, encoding="utf-8")

    report = validate_claim_examples(tmp_path)
    assert report["ok"] is True
    assert report["files_checked"] == 1
    assert report["checked_files"] == ["commercial-debt-claim.md"]
    assert report["violations"] == []
    assert cli_main(["--dir", str(tmp_path)]) == 0


def test_rejects_all_pii_classes_and_masks_values(tmp_path: Path, capsys):
    raw_lines = [
        "رقم الهوية الوطنية: 1023456789",
        "رقم الإقامة: 2123456789",
        "هوية عربية: ١٠٢٣٤٥٦٧٨٩",
        "السجل التجاري رقم 4030123456",
        "س.ت 1010123456",
        "CR: 7001234567",
        "آيبان متصل: SA4420000001234567891234",
        "آيبان متباعد: SA44 2000 0001 2345 6789 1234",
        "آيبان غير صفري: SA0012345678901234567890",
        "جوال: 0551234567",
        "جوال دولي: +966551234567",
        "جوال دولي متباعد: +966 50 987 6543",
        "جوال عربي: ٠٥٥١٢٣٤٥٦٧",
        "بريد محامي: lawyer@lawfirm.sa",
        "بريد شخصي: user@gmail.com",
    ]
    raw_text = "\n".join(raw_lines)
    violations = scan_text(raw_text, file_label="bad.md")
    by_line = {v["line"]: v for v in violations}
    assert len(violations) == len(raw_lines)

    assert by_line[1]["rule"] == "saudi_national_id_or_iqama"
    assert by_line[2]["rule"] == "saudi_national_id_or_iqama"
    assert by_line[3]["rule"] == "saudi_national_id_or_iqama"
    assert by_line[4]["rule"] == "commercial_registration"
    assert by_line[5]["rule"] == "commercial_registration"
    assert by_line[6]["rule"] == "commercial_registration"
    assert by_line[7]["rule"] == "saudi_iban"
    assert by_line[8]["rule"] == "saudi_iban"
    assert by_line[9]["rule"] == "saudi_iban"
    assert by_line[10]["rule"] == "saudi_mobile"
    assert by_line[11]["rule"] == "saudi_mobile"
    assert by_line[12]["rule"] == "saudi_mobile"
    assert by_line[13]["rule"] == "saudi_mobile"
    assert by_line[14]["rule"] == "non_example_email"
    assert by_line[15]["rule"] == "non_example_email"

    for v in violations:
        assert "***" in v["masked_match"]
        assert "1023456789" not in v["masked_match"]
        assert "4030123456" not in v["masked_match"]
        assert "SA4420000001234567891234" not in v["masked_match"]
        assert "0551234567" not in v["masked_match"]
        assert "lawyer@lawfirm.sa" not in v["masked_match"]

    (tmp_path / "bad.md").write_text(raw_text, encoding="utf-8")
    exit_code = cli_main(["--dir", str(tmp_path)])
    assert exit_code == 1
    err = capsys.readouterr().err
    assert "FAILED" in err
    assert "1023456789" not in err
    assert "lawyer@lawfirm.sa" not in err


def test_verify_release_and_evidence_wire_claim_examples_gate():
    verify_src = (REPO_ROOT / "scripts" / "verify_release.py").read_text(encoding="utf-8")
    assert "validate_claim_examples.py" in verify_src
    evidence_src = (REPO_ROOT / "scripts" / "generate_release_evidence.py").read_text(
        encoding="utf-8"
    )
    assert "claim_examples_pii_clean" in evidence_src
    assert "_verify_claim_examples_clean" in evidence_src
