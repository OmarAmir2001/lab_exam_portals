"""Student exam passwords: generated ones (forgiving to type) and provided ones (exact)."""

import re

import pytest
from exam_core.student_auth import (
    GENERATED_ALPHABET,
    PasswordKind,
    generate_exam_password,
    hash_exam_password,
    normalize_generated,
    verify_exam_password,
)


def test_generated_passwords_are_random_readable_and_unambiguous() -> None:
    seen = {generate_exam_password() for _ in range(200)}
    assert len(seen) == 200
    for password in seen:
        assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", password)
        assert not set(password.replace("-", "")) - set(GENERATED_ALPHABET)
    assert not set("01OI") & set(GENERATED_ALPHABET)  # no look-alikes


def test_a_generated_password_is_forgiving_to_type() -> None:
    password = "ABCD-EFGH"
    stored = hash_exam_password(password, PasswordKind.GENERATED)
    for typed in ("ABCD-EFGH", "abcd-efgh", "ABCDEFGH", " abcd efgh "):
        assert verify_exam_password(stored, typed), typed
    assert not verify_exam_password(stored, "ABCD-EFGJ")
    assert normalize_generated(" ab cd-ef gh ") == "ABCDEFGH"


def test_a_provided_password_must_match_exactly() -> None:
    stored = hash_exam_password("Sun-Flower 7", PasswordKind.PROVIDED)
    assert verify_exam_password(stored, "Sun-Flower 7")
    for wrong in ("sun-flower 7", "Sun-Flower7", "Sun-Flower 7 "):
        assert not verify_exam_password(stored, wrong), wrong


def test_hashes_are_salted_and_never_contain_the_password() -> None:
    a = hash_exam_password("ABCD-EFGH", PasswordKind.GENERATED)
    b = hash_exam_password("ABCD-EFGH", PasswordKind.GENERATED)
    assert a != b and "ABCD" not in a and "EFGH" not in a
    assert a.startswith("g$$argon2id$")
    assert hash_exam_password("x" * 8, PasswordKind.PROVIDED).startswith("p$$argon2id$")


def test_bad_inputs_are_refused_not_crashed() -> None:
    stored = hash_exam_password("ABCD-EFGH", PasswordKind.GENERATED)
    assert not verify_exam_password(stored, "")
    assert not verify_exam_password(stored, "x" * 10_000)  # too long: refused before hashing
    assert not verify_exam_password("garbage", "ABCD-EFGH")
    with pytest.raises(ValueError):
        hash_exam_password("", PasswordKind.PROVIDED)
    with pytest.raises(ValueError):
        hash_exam_password("x" * 200, PasswordKind.PROVIDED)
