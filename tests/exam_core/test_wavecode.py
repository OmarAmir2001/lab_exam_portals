import re

import pytest
from exam_core.wavecode import (
    WAVE_CODE_BITS,
    InvalidWaveCode,
    KdfParams,
    derive_wave_key,
    generate_wave_code,
    normalize_wave_code,
)

FAST_KDF = KdfParams.interactive()


def test_generated_codes_are_long_random_and_grouped() -> None:
    code = generate_wave_code()
    assert re.fullmatch(r"[A-Z2-7]{4}(-[A-Z2-7]{4}){3}", code)
    assert WAVE_CODE_BITS >= 80
    assert len({generate_wave_code() for _ in range(200)}) == 200


@pytest.mark.parametrize(
    "typed",
    ["abcd-efgh-ijkl-mnop", "ABCD EFGH IJKL MNOP", " abcdefghijklmnop ", "ABCD-EFGH IJKL-mnop"],
)
def test_normalize_accepts_how_proctors_type(typed: str) -> None:
    assert normalize_wave_code(typed) == "ABCDEFGHIJKLMNOP"


@pytest.mark.parametrize(
    "bad", ["", "ABCD-EFGH-IJKL", "ABCD-EFGH-IJKL-MNOP-QRST", "ABCD-EFGH-IJKL-MN01"]
)
def test_normalize_rejects_wrong_length_or_alphabet(bad: str) -> None:
    with pytest.raises(InvalidWaveCode):
        normalize_wave_code(bad)


def test_key_derivation_is_deterministic_per_code_and_salt() -> None:
    salt = bytes(16)
    code = generate_wave_code()
    key = derive_wave_key(code, salt, FAST_KDF)
    assert len(key) == 32
    assert derive_wave_key(code.lower().replace("-", " "), salt, FAST_KDF) == key
    assert derive_wave_key(generate_wave_code(), salt, FAST_KDF) != key
    assert derive_wave_key(code, b"\x01" * 16, FAST_KDF) != key


def test_kdf_params_have_a_floor() -> None:
    assert KdfParams.interactive().meets(KdfParams.interactive())
    weak = KdfParams(opslimit=1, memlimit=8192)
    assert not weak.meets(KdfParams.interactive())
