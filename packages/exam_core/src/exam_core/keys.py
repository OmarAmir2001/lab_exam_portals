"""Long-term keys: generation, serialization and fingerprints.

Every party has an Ed25519 signing key and an X25519 encryption key (libsodium via PyNaCl).
The distributor signs packages and receives results encrypted to it; each lab master signs
results and receives packages sealed to it.

This module is pure: it produces and parses bytes and models. Writing files with strict
permissions is the caller's job.
"""

import base64
import hashlib
from enum import StrEnum
from typing import Annotated, Literal, Self

from nacl.public import PrivateKey, PublicKey
from nacl.signing import SigningKey, VerifyKey
from pydantic import BaseModel, BeforeValidator, ConfigDict, PlainSerializer, model_validator

from exam_core.ids import validate_lab_id

KEY_BUNDLE_FORMAT_VERSION = 1
KEY_LENGTH = 32
FINGERPRINT_GROUP = 4
DISTRIBUTOR_OWNER_ID = "distributor"


class KeyRole(StrEnum):
    DISTRIBUTOR = "distributor"
    LAB_MASTER = "lab_master"


def _decode_key(value: object) -> bytes:
    if isinstance(value, bytes):
        raw = value
    elif isinstance(value, str):
        try:
            raw = base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValueError("key is not valid base64") from exc
    else:
        raise ValueError("key must be base64 text")
    if len(raw) != KEY_LENGTH:
        raise ValueError(f"key must be {KEY_LENGTH} bytes, got {len(raw)}")
    return raw


RawKey = Annotated[
    bytes,
    BeforeValidator(_decode_key),
    PlainSerializer(lambda b: base64.b64encode(b).decode("ascii"), return_type=str),
]


def fingerprint(public_key: bytes) -> str:
    """Human-checkable fingerprint: base32 SHA-256, grouped for reading aloud."""
    digest = base64.b32encode(hashlib.sha256(public_key).digest()).decode("ascii").rstrip("=")
    groups = [digest[i : i + FINGERPRINT_GROUP] for i in range(0, len(digest), FINGERPRINT_GROUP)]
    return "-".join(groups)


class _OwnedKeyBundle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format_version: Literal[1] = KEY_BUNDLE_FORMAT_VERSION
    role: KeyRole
    owner_id: str

    @model_validator(mode="after")
    def _owner_matches_role(self) -> Self:
        if self.role is KeyRole.DISTRIBUTOR:
            if self.owner_id != DISTRIBUTOR_OWNER_ID:
                raise ValueError(f"distributor keys must have owner_id '{DISTRIBUTOR_OWNER_ID}'")
        else:
            validate_lab_id(self.owner_id)
        return self


class PublicKeyBundle(_OwnedKeyBundle):
    """What a party shares at enrollment. Safe to copy anywhere."""

    signing_public: RawKey
    encryption_public: RawKey

    @property
    def signing_fingerprint(self) -> str:
        return fingerprint(self.signing_public)

    @property
    def encryption_fingerprint(self) -> str:
        return fingerprint(self.encryption_public)

    def verify_key(self) -> VerifyKey:
        return VerifyKey(self.signing_public)

    def encryption_key(self) -> PublicKey:
        return PublicKey(self.encryption_public)


class PrivateKeyBundle(_OwnedKeyBundle):
    """Secret seeds. Never logged, never committed, stored with mode 0600."""

    signing_seed: RawKey
    encryption_secret: RawKey

    def __repr__(self) -> str:  # keep secrets out of logs and tracebacks
        return f"PrivateKeyBundle(role={self.role.value!r}, owner_id={self.owner_id!r})"

    __str__ = __repr__

    def signing_key(self) -> SigningKey:
        return SigningKey(self.signing_seed)

    def decryption_key(self) -> PrivateKey:
        return PrivateKey(self.encryption_secret)

    def public(self) -> PublicKeyBundle:
        return PublicKeyBundle(
            role=self.role,
            owner_id=self.owner_id,
            signing_public=bytes(self.signing_key().verify_key),
            encryption_public=bytes(self.decryption_key().public_key),
        )


def normalize_fingerprint(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())


def fingerprints_match(
    bundle: PublicKeyBundle, signing_fingerprint: str, encryption_fingerprint: str
) -> bool:
    """The in-person enrollment check: both fingerprints, as read off the master's screen."""
    return normalize_fingerprint(signing_fingerprint) == normalize_fingerprint(
        bundle.signing_fingerprint
    ) and normalize_fingerprint(encryption_fingerprint) == normalize_fingerprint(
        bundle.encryption_fingerprint
    )


def generate_key_bundle(role: KeyRole, owner_id: str) -> PrivateKeyBundle:
    """Fresh signing + encryption keys for one party."""
    return PrivateKeyBundle(
        role=role,
        owner_id=owner_id,
        signing_seed=bytes(SigningKey.generate()),
        encryption_secret=bytes(PrivateKey.generate()),
    )


__all__ = [
    "DISTRIBUTOR_OWNER_ID",
    "KEY_BUNDLE_FORMAT_VERSION",
    "KeyRole",
    "PrivateKeyBundle",
    "PublicKeyBundle",
    "fingerprint",
    "fingerprints_match",
    "generate_key_bundle",
    "normalize_fingerprint",
]
