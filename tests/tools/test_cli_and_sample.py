import json
from pathlib import Path

import pytest
from exam_tools.cli import EXIT_USAGE_ERROR, main
from exam_tools.keygen import PUBLIC_KEYS_FILE, load_public_keys
from exam_tools.sample_bank import generate_sample_bank


def test_full_operator_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ca_dir, lab_dir, registry = tmp_path / "ca", tmp_path / "lab", tmp_path / "registry.json"

    assert main(["ca", "init", "--dir", str(ca_dir)]) == 0
    assert main(["keygen", "--role", "lab_master", "--lab-id", "lab-1", "--out", str(lab_dir)]) == 0
    assert main(["tls-request", "--name", "lab-1", "--out", str(lab_dir)]) == 0
    sign = [
        "ca",
        "sign",
        "--dir",
        str(ca_dir),
        "--csr",
        str(lab_dir / "tls.csr"),
        "--kind",
        "lab_client",
        "--subject",
        "lab-1",
        "--out",
        str(lab_dir / "tls.crt"),
    ]
    assert main(sign) == 0

    public = load_public_keys(lab_dir / PUBLIC_KEYS_FILE)
    add = [
        "enroll",
        "add",
        "--registry",
        str(registry),
        "--bundle",
        str(lab_dir / PUBLIC_KEYS_FILE),
        "--signing-fingerprint",
        public.signing_fingerprint,
        "--encryption-fingerprint",
        public.encryption_fingerprint,
    ]
    assert main(add) == 0
    assert main(["ca", "revoke", "--dir", str(ca_dir), "--lab-id", "lab-1"]) == 0
    assert main(["enroll", "revoke", "--registry", str(registry), "--lab-id", "lab-1"]) == 0
    assert main(["ca", "list", "--dir", str(ca_dir)]) == 0
    assert "revoked" in capsys.readouterr().out


def test_cli_reports_operator_errors_without_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["keygen", "--role", "lab_master", "--out", str(tmp_path)]) == EXIT_USAGE_ERROR
    assert (
        main(["keygen", "--role", "lab_master", "--lab-id", "../x", "--out", str(tmp_path / "x")])
        == EXIT_USAGE_ERROR
    )
    err = capsys.readouterr().err
    assert "error:" in err and "Traceback" not in err


def test_sample_bank_is_deterministic_and_mixed(tmp_path: Path) -> None:
    assert generate_sample_bank(seed=7) == generate_sample_bank(seed=7)
    bank = generate_sample_bank()
    questions = bank["questions"]

    assert len({q["id"] for q in questions}) == len(questions)
    assert {q["type"] for q in questions} == {"mcq", "true_false", "word_bank"}
    assert {q["dir"] for q in questions} == {"ltr", "rtl"}
    for q in questions:
        if q["type"] == "mcq":
            option_ids = {o["id"] for o in q["options"]}
            assert set(q["key"]["correct_option_ids"]) <= option_ids
        if q["type"] == "word_bank":
            word_ids = {w["id"] for w in q["bank"]}
            assert len(word_ids) > len(q["key"]["blanks"])  # extra wrong words
            assert set(q["key"]["blanks"].values()) <= word_ids

    out = tmp_path / "bank.json"
    assert main(["sample-bank", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["sample"] is True
