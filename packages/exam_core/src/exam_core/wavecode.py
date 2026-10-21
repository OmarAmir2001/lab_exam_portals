"""Wave codes: the secret a proctor types to open one wave's questions.

A stolen package can be attacked offline, so codes are long and random (16 base32
characters = 80 bits) and stretched with Argon2id. Shown in groups of 4; typed in any case,
with or without separators.
"""

import secrets
from typing import Self

import nacl.pwhash.argon2id as argon2id
from pydantic import BaseModel, ConfigDict, Field

WAVE_CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"  # RFC 4648 base32
WAVE_CODE_LENGTH = 16
WAVE_CODE_BITS = WAVE_CODE_LENGTH * 5
WAVE_CODE_GROUP = 4
WAVE_KEY_BYTES = 32
KDF_SALT_BYTES = argon2id.SALTBYTES


class InvalidWaveCode(ValueError):
    pass


class KdfParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    opslimit: int = Field(ge=argon2id.OPSLIMIT_MIN)
    memlimit: int = Field(ge=argon2id.MEMLIMIT_MIN)

    @classmethod
    def interactive(cls) -> Self:
        return cls(opslimit=argon2id.OPSLIMIT_INTERACTIVE, memlimit=argon2id.MEMLIMIT_INTERACTIVE)

    @classmethod
    def moderate(cls) -> Self:
        return cls(opslimit=argon2id.OPSLIMIT_MODERATE, memlimit=argon2id.MEMLIMIT_MODERATE)

    def meets(self, floor: "KdfParams") -> bool:
        return self.opslimit >= floor.opslimit and self.memlimit >= floor.memlimit


def generate_wave_code() -> str:
    raw = "".join(secrets.choice(WAVE_CODE_ALPHABET) for _ in range(WAVE_CODE_LENGTH))
    return "-".join(
        raw[i : i + WAVE_CODE_GROUP] for i in range(0, WAVE_CODE_LENGTH, WAVE_CODE_GROUP)
    )


def normalize_wave_code(typed: str) -> str:
    code = "".join(ch for ch in typed.upper() if ch not in " -\t")
    if len(code) != WAVE_CODE_LENGTH or any(ch not in WAVE_CODE_ALPHABET for ch in code):
        raise InvalidWaveCode(
            f"a wave code is {WAVE_CODE_LENGTH} letters A-Z and digits 2-7, "
            "like ABCD-EFGH-JKLM-NPQR"
        )
    return code


def derive_wave_key(code: str, salt: bytes, params: KdfParams) -> bytes:
    """Argon2id(code). CPU and memory heavy on purpose: call it from a worker thread."""
    if len(salt) != KDF_SALT_BYTES:
        raise ValueError(f"salt must be {KDF_SALT_BYTES} bytes")
    return argon2id.kdf(
        WAVE_KEY_BYTES,
        normalize_wave_code(code).encode("ascii"),
        salt,
        opslimit=params.opslimit,
        memlimit=params.memlimit,
    )
