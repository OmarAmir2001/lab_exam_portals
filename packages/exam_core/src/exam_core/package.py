"""The sealed exam package: one file per lab per exam, independent of how it travels.

Layout (all JSON, binary fields base64):

    envelope = {format_version, body, signature}      signature = Ed25519(distributor, body)
    body     = PackageHeader (plaintext, signed):
        package_id, exam_id, lab_id, subject, created_at, valid_from, valid_until, kdf,
        meta_ciphertext   SealedBox(master X25519) of PackageMeta (roster, waves, recipe)
        pool_ciphertext   XChaCha20-Poly1305(pool_key, PackagePool, aad=binding)
        waves[n].wrapped_pool_key
                          SealedBox(master X25519) of
                          XChaCha20-Poly1305(Argon2id(wave code n), pool_key, aad=binding|n)

So: the master can read the roster as soon as the package arrives (check-in starts before
the wave), but the questions open only with that master's private key AND the wave's code.
A copy on another master is useless; wave codes are never in the file; answer keys never
exist in a package because the pool holds public question models only.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from nacl.exceptions import BadSignatureError, CryptoError
from nacl.public import SealedBox
from nacl.secret import Aead
from nacl.utils import random as random_bytes
from pydantic import Field, StringConstraints, ValidationError, model_validator

from exam_core.encoding import B64Bytes
from exam_core.enums import ImageMediaType
from exam_core.ids import LabId
from exam_core.keys import KeyRole, PrivateKeyBundle, PublicKeyBundle
from exam_core.questions.base import SHA256_HEX_PATTERN, Strict, SubjectCode
from exam_core.recipe import PoolEntry, Recipe
from exam_core.wavecode import (
    KDF_SALT_BYTES,
    InvalidWaveCode,
    KdfParams,
    derive_wave_key,
)

PACKAGE_FORMAT_VERSION = 2  # 2: roster entries carry the student's exam password hash
BINDING_PREFIX = "lab-exam-package/v1"
POOL_KEY_BYTES = Aead.KEY_SIZE
MIN_DURATION_SECONDS = 60
MAX_DURATION_SECONDS = 4 * 3600

ExamId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
StudentId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
Sha256Hex = Annotated[str, StringConstraints(pattern=SHA256_HEX_PATTERN)]


class PackageRejection(StrEnum):
    TOO_LARGE = "too_large"
    MALFORMED = "malformed"
    WRONG_FORMAT_VERSION = "wrong_format_version"
    BAD_SIGNATURE = "bad_signature"
    WRONG_LAB = "wrong_lab"
    EXPIRED = "expired"
    WEAK_KDF = "weak_kdf"
    BAD_HASH = "bad_hash"
    CANNOT_DECRYPT = "cannot_decrypt"
    BINDING_MISMATCH = "binding_mismatch"
    UNKNOWN_WAVE = "unknown_wave"


class PackageRejected(ValueError):
    def __init__(self, reason: PackageRejection, message: str = "") -> None:
        super().__init__(message or reason.value)
        self.reason = reason


class WrongWaveCode(ValueError):
    """The typed code does not open this wave. Safe to show the proctor; let them retry."""


# ---- payload models ----------------------------------------------------------------------


class RosterEntry(Strict):
    student_id: StudentId
    name: str = Field(min_length=1, max_length=200)
    wave: int = Field(ge=1)
    # exam_core.student_auth hash ("g$"/"p$" + Argon2id); None: sign-in only via the proctor
    password_hash: str | None = Field(
        None, max_length=300, pattern=r"^[gp]\$\$argon2id\$v=19\$[A-Za-z0-9+/=,$]{20,}$"
    )


class PackageWaveMeta(Strict):
    number: int = Field(ge=1)
    scheduled_start: datetime | None = None
    cutoff: datetime | None = None


class PackageMeta(Strict):
    exam_id: ExamId
    exam_title: str = Field(min_length=1, max_length=200)
    subject: SubjectCode
    lab_id: LabId
    duration_seconds: int = Field(ge=MIN_DURATION_SECONDS, le=MAX_DURATION_SECONDS)
    recipe: Recipe
    waves: tuple[PackageWaveMeta, ...] = Field(min_length=1)
    roster: tuple[RosterEntry, ...] = Field(default=())

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        numbers = [w.number for w in self.waves]
        if len(set(numbers)) != len(numbers):
            raise ValueError("wave numbers must be unique")
        ids = [r.student_id for r in self.roster]
        if len(set(ids)) != len(ids):
            raise ValueError("a student appears twice in the roster")
        if any(r.wave not in numbers for r in self.roster):
            raise ValueError("a roster entry refers to a wave that does not exist")
        return self


class ImageData(Strict):
    media_type: ImageMediaType
    data: B64Bytes


class PackagePool(Strict):
    entries: tuple[PoolEntry, ...] = Field(min_length=1)
    images: dict[Sha256Hex, ImageData] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [e.question.id for e in self.entries]
        if len(set(ids)) != len(ids):
            raise ValueError("a question appears twice in the pool")
        needed = {e.question.image for e in self.entries if e.question.image}
        needed |= {
            o.image for e in self.entries for o in getattr(e.question, "options", ()) if o.image
        }
        if not needed <= set(self.images):
            raise ValueError("the pool refers to images it does not carry")
        for digest, image in self.images.items():
            if hashlib.sha256(image.data).hexdigest() != digest:
                raise ValueError("an image does not match its hash")
        return self


# ---- envelope models ---------------------------------------------------------------------


class SealedWave(Strict):
    number: int = Field(ge=1)
    kdf_salt: B64Bytes
    wrapped_pool_key: B64Bytes


class PackageHeader(Strict):
    format_version: Literal[2] = PACKAGE_FORMAT_VERSION
    package_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    exam_id: ExamId
    lab_id: LabId
    subject: SubjectCode
    created_at: datetime
    valid_from: datetime
    valid_until: datetime
    kdf: KdfParams
    waves: tuple[SealedWave, ...] = Field(min_length=1)
    meta_ciphertext: B64Bytes
    pool_ciphertext: B64Bytes
    pool_sha256: Sha256Hex

    def is_open_at(self, now: datetime) -> bool:
        """Waves may be opened only inside the validity window."""
        return self.valid_from <= now <= self.valid_until

    def binding(self) -> bytes:
        return f"{BINDING_PREFIX}|{self.package_id}|{self.exam_id}|{self.lab_id}".encode()


class _Envelope(Strict):
    format_version: Literal[2]
    body: B64Bytes
    signature: B64Bytes


def _wave_aad(binding: bytes, number: int) -> bytes:
    return binding + f"|wave:{number}".encode()


# ---- sealing (distributor) ---------------------------------------------------------------


def seal_package(
    *,
    meta: PackageMeta,
    pool: PackagePool,
    lab_keys: PublicKeyBundle,
    distributor_keys: PrivateKeyBundle,
    wave_codes: Mapping[int, str],
    valid_from: datetime,
    valid_until: datetime,
    kdf: KdfParams,
    created_at: datetime | None = None,
) -> bytes:
    """Build the sealed file for one lab. CPU heavy (one Argon2id per wave): use a worker."""
    if lab_keys.role is not KeyRole.LAB_MASTER or lab_keys.owner_id != meta.lab_id:
        raise ValueError("the lab keys do not belong to the package's lab")
    if distributor_keys.role is not KeyRole.DISTRIBUTOR:
        raise ValueError("packages are signed with the distributor's keys")
    if set(wave_codes) != {w.number for w in meta.waves}:
        raise ValueError("give exactly one wave code per wave")
    if valid_until <= valid_from:
        raise ValueError("valid_until must be after valid_from")

    package_id = uuid.uuid4().hex
    binding = f"{BINDING_PREFIX}|{package_id}|{meta.exam_id}|{meta.lab_id}".encode()
    to_master = SealedBox(lab_keys.encryption_key())

    pool_key = random_bytes(POOL_KEY_BYTES)
    pool_ciphertext = bytes(Aead(pool_key).encrypt(pool.model_dump_json().encode(), aad=binding))
    waves = []
    for number in sorted(wave_codes):
        salt = random_bytes(KDF_SALT_BYTES)
        wave_key = derive_wave_key(wave_codes[number], salt, kdf)
        inner = bytes(Aead(wave_key).encrypt(pool_key, aad=_wave_aad(binding, number)))
        waves.append(
            SealedWave(number=number, kdf_salt=salt, wrapped_pool_key=to_master.encrypt(inner))
        )

    header = PackageHeader(
        package_id=package_id,
        exam_id=meta.exam_id,
        lab_id=meta.lab_id,
        subject=meta.subject,
        created_at=created_at or datetime.now(UTC),
        valid_from=valid_from,
        valid_until=valid_until,
        kdf=kdf,
        waves=tuple(waves),
        meta_ciphertext=to_master.encrypt(meta.model_dump_json().encode()),
        pool_ciphertext=pool_ciphertext,
        pool_sha256=hashlib.sha256(pool_ciphertext).hexdigest(),
    )
    body = header.model_dump_json().encode()
    signature = distributor_keys.signing_key().sign(body).signature
    envelope = _Envelope(format_version=PACKAGE_FORMAT_VERSION, body=body, signature=signature)
    return envelope.model_dump_json().encode()


def peek_header(data: bytes) -> PackageHeader:
    """Read the header of a package *we* just sealed, for bookkeeping. Verifies nothing:
    a receiver must use `verify_package`."""
    return PackageHeader.model_validate_json(_Envelope.model_validate_json(data).body)


# ---- verifying and opening (master) ------------------------------------------------------


def verify_package(
    data: bytes,
    *,
    distributor_key: PublicKeyBundle,
    lab_id: str,
    now: datetime,
    max_bytes: int,
    min_kdf: KdfParams,
) -> PackageHeader:
    """Check a received file before trusting anything in it. Raises PackageRejected.

    Replay ("already used") is the master's check: it records imported package IDs.
    """
    if len(data) > max_bytes:
        raise PackageRejected(PackageRejection.TOO_LARGE)
    try:
        raw: Any = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise PackageRejected(PackageRejection.MALFORMED, "not a package file") from exc
    if not isinstance(raw, dict) or "format_version" not in raw:
        raise PackageRejected(PackageRejection.MALFORMED, "not a package file")
    if raw["format_version"] != PACKAGE_FORMAT_VERSION:
        raise PackageRejected(PackageRejection.WRONG_FORMAT_VERSION)
    try:
        envelope = _Envelope.model_validate(raw)
    except ValidationError as exc:
        raise PackageRejected(PackageRejection.MALFORMED, "not a package file") from exc

    if distributor_key.role is not KeyRole.DISTRIBUTOR:
        raise ValueError("verify with the pinned distributor key")
    try:
        distributor_key.verify_key().verify(envelope.body, envelope.signature)
    except BadSignatureError as exc:
        raise PackageRejected(PackageRejection.BAD_SIGNATURE) from exc

    try:
        header = PackageHeader.model_validate_json(envelope.body)
    except ValidationError as exc:
        raise PackageRejected(PackageRejection.MALFORMED, "signed body is invalid") from exc
    if header.lab_id != lab_id:
        raise PackageRejected(PackageRejection.WRONG_LAB, f"package is for lab {header.lab_id}")
    if now > header.valid_until:
        raise PackageRejected(PackageRejection.EXPIRED)
    if not header.kdf.meets(min_kdf):
        raise PackageRejected(PackageRejection.WEAK_KDF)
    if hashlib.sha256(header.pool_ciphertext).hexdigest() != header.pool_sha256:
        raise PackageRejected(PackageRejection.BAD_HASH)
    return header


def open_meta(header: PackageHeader, lab_keys: PrivateKeyBundle) -> PackageMeta:
    try:
        plaintext = SealedBox(lab_keys.decryption_key()).decrypt(header.meta_ciphertext)
    except CryptoError as exc:
        raise PackageRejected(PackageRejection.CANNOT_DECRYPT) from exc
    try:
        meta = PackageMeta.model_validate_json(plaintext)
    except ValidationError as exc:
        raise PackageRejected(PackageRejection.MALFORMED, "package metadata is invalid") from exc
    if (meta.exam_id, meta.lab_id, meta.subject) != (header.exam_id, header.lab_id, header.subject):
        raise PackageRejected(PackageRejection.BINDING_MISMATCH)
    if {w.number for w in meta.waves} != {w.number for w in header.waves}:
        raise PackageRejected(PackageRejection.BINDING_MISMATCH)
    return meta


def open_pool(
    header: PackageHeader, lab_keys: PrivateKeyBundle, wave_number: int, wave_code: str
) -> PackagePool:
    """Open the question pool for one wave. CPU heavy (Argon2id): call from a worker thread."""
    wave = next((w for w in header.waves if w.number == wave_number), None)
    if wave is None:
        raise PackageRejected(PackageRejection.UNKNOWN_WAVE)
    try:
        inner = SealedBox(lab_keys.decryption_key()).decrypt(wave.wrapped_pool_key)
    except CryptoError as exc:
        raise PackageRejected(PackageRejection.CANNOT_DECRYPT) from exc
    try:
        wave_key = derive_wave_key(wave_code, wave.kdf_salt, header.kdf)
    except InvalidWaveCode as exc:
        raise WrongWaveCode(str(exc)) from exc
    binding = header.binding()
    try:
        pool_key = Aead(wave_key).decrypt(inner, aad=_wave_aad(binding, wave_number))
    except CryptoError as exc:
        raise WrongWaveCode("this code does not open this wave") from exc
    try:
        plaintext = Aead(pool_key).decrypt(header.pool_ciphertext, aad=binding)
    except CryptoError as exc:
        raise PackageRejected(PackageRejection.CANNOT_DECRYPT) from exc
    try:
        return PackagePool.model_validate_json(plaintext)
    except ValidationError as exc:
        raise PackageRejected(PackageRejection.MALFORMED, "package pool is invalid") from exc


__all__ = [
    "PACKAGE_FORMAT_VERSION",
    "ImageData",
    "PackageHeader",
    "PackageMeta",
    "PackagePool",
    "PackageRejected",
    "PackageRejection",
    "PackageWaveMeta",
    "PoolEntry",
    "RosterEntry",
    "SealedWave",
    "WrongWaveCode",
    "open_meta",
    "open_pool",
    "peek_header",
    "seal_package",
    "verify_package",
]
