"""Sealed results (master -> distributor) and signed receipts (distributor -> master).

    envelope = {format_version, body, signature}     signature = Ed25519(master, body)
    body     = ResultsHeader (plaintext, signed): results_id, lab, exam, package, wave, created_at,
               ciphertext = SealedBox(distributor X25519) of ResultsPayload

Only the distributor can read the answers; only the enrolled master could have produced them.
The payload carries counts (roster, checked in, submitted, locked) that must match the student
records, so a missing or truncated result is noticed at once. The format is independent of
transport: the same file can travel over the network or on a drive.
"""

import hashlib
import json
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Self

from nacl.exceptions import BadSignatureError, CryptoError
from nacl.public import SealedBox
from pydantic import Field, ValidationError, model_validator

from exam_core.draw import SeenQuestion
from exam_core.encoding import B64Bytes
from exam_core.ids import LabId
from exam_core.keys import KeyRole, PrivateKeyBundle, PublicKeyBundle
from exam_core.package import ExamId, StudentId
from exam_core.questions.base import QuestionId, Strict
from exam_core.questions.registry import StudentAnswer

RESULTS_FORMAT_VERSION = 1
RECEIPT_FORMAT_VERSION = 1


class SessionStatus(StrEnum):
    ABSENT = "absent"  # on the roster, never checked in
    CHECKED_IN = "checked_in"  # checked in, never pressed Start
    SUBMITTED = "submitted"
    LOCKED_BY_TIMEOUT = "locked_by_timeout"


class ResultsRejection(StrEnum):
    TOO_LARGE = "too_large"
    MALFORMED = "malformed"
    WRONG_FORMAT_VERSION = "wrong_format_version"
    BAD_SIGNATURE = "bad_signature"
    CANNOT_DECRYPT = "cannot_decrypt"
    BINDING_MISMATCH = "binding_mismatch"


class ResultsRejected(ValueError):
    def __init__(self, reason: ResultsRejection) -> None:
        super().__init__(reason.value)
        self.reason = reason


class ReceiptRejected(ValueError):
    pass


class StudentResult(Strict):
    student_id: StudentId
    wave: int = Field(ge=1)
    status: SessionStatus
    seat: int | None = Field(None, ge=1)
    seed: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    seen: tuple[SeenQuestion, ...] = ()
    answers: dict[QuestionId, StudentAnswer] = Field(default_factory=dict)
    added_at_desk: bool = False
    seat_moves: tuple[int, ...] = ()  # earlier seats, if the student was moved (proctor action)


class ResultsCounts(Strict):
    roster: int = Field(ge=0)
    checked_in: int = Field(ge=0)
    submitted: int = Field(ge=0)
    locked_by_timeout: int = Field(ge=0)


class ResultsPayload(Strict):
    format_version: Literal[1] = RESULTS_FORMAT_VERSION
    lab_id: LabId
    exam_id: ExamId
    package_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    wave: int = Field(ge=1)
    created_at: datetime
    students: tuple[StudentResult, ...]
    counts: ResultsCounts
    events: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _counts_match(self) -> Self:
        statuses = [s.status for s in self.students]
        actual = ResultsCounts(
            roster=len(statuses),
            checked_in=sum(s is not SessionStatus.ABSENT for s in statuses),
            submitted=statuses.count(SessionStatus.SUBMITTED),
            locked_by_timeout=statuses.count(SessionStatus.LOCKED_BY_TIMEOUT),
        )
        if actual != self.counts:
            raise ValueError(f"counts {self.counts} do not match the student records {actual}")
        if any(s.wave != self.wave for s in self.students):
            raise ValueError("every student record must belong to this wave")
        if len({s.student_id for s in self.students}) != len(self.students):
            raise ValueError("a student appears twice")
        return self


class ResultsHeader(Strict):
    format_version: Literal[1] = RESULTS_FORMAT_VERSION
    results_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    lab_id: LabId
    exam_id: ExamId
    package_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    wave: int = Field(ge=1)
    created_at: datetime
    ciphertext: B64Bytes


class _Envelope(Strict):
    format_version: Literal[1]
    body: B64Bytes
    signature: B64Bytes


class Receipt(Strict):
    format_version: Literal[1] = RECEIPT_FORMAT_VERSION
    results_id: str
    results_sha256: str
    lab_id: LabId
    exam_id: ExamId
    wave: int
    received_at: datetime


def seal_results(
    payload: ResultsPayload, *, lab_keys: PrivateKeyBundle, distributor_keys: PublicKeyBundle
) -> bytes:
    if lab_keys.role is not KeyRole.LAB_MASTER or lab_keys.owner_id != payload.lab_id:
        raise ValueError("results are signed by the lab's own master keys")
    if distributor_keys.role is not KeyRole.DISTRIBUTOR:
        raise ValueError("results are encrypted to the distributor")
    header = ResultsHeader(
        results_id=uuid.uuid4().hex,
        lab_id=payload.lab_id,
        exam_id=payload.exam_id,
        package_id=payload.package_id,
        wave=payload.wave,
        created_at=payload.created_at,
        ciphertext=SealedBox(distributor_keys.encryption_key()).encrypt(
            payload.model_dump_json().encode()
        ),
    )
    body = header.model_dump_json().encode()
    signature = lab_keys.signing_key().sign(body).signature
    return (
        _Envelope(format_version=RESULTS_FORMAT_VERSION, body=body, signature=signature)
        .model_dump_json()
        .encode()
    )


def _envelope(data: bytes, max_bytes: int) -> _Envelope:
    if len(data) > max_bytes:
        raise ResultsRejected(ResultsRejection.TOO_LARGE)
    try:
        raw: Any = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ResultsRejected(ResultsRejection.MALFORMED) from exc
    if not isinstance(raw, dict) or "format_version" not in raw:
        raise ResultsRejected(ResultsRejection.MALFORMED)
    if raw["format_version"] != RESULTS_FORMAT_VERSION:
        raise ResultsRejected(ResultsRejection.WRONG_FORMAT_VERSION)
    try:
        return _Envelope.model_validate(raw)
    except ValidationError as exc:
        raise ResultsRejected(ResultsRejection.MALFORMED) from exc


def read_results_header(data: bytes, max_bytes: int) -> ResultsHeader:
    """Who claims to have sent this (to look up their key). Verifies nothing."""
    try:
        return ResultsHeader.model_validate_json(_envelope(data, max_bytes).body)
    except ValidationError as exc:
        raise ResultsRejected(ResultsRejection.MALFORMED) from exc


def open_results(
    data: bytes,
    *,
    lab_key: PublicKeyBundle,
    distributor_keys: PrivateKeyBundle,
    max_bytes: int,
) -> tuple[ResultsHeader, ResultsPayload]:
    envelope = _envelope(data, max_bytes)
    try:
        lab_key.verify_key().verify(envelope.body, envelope.signature)
    except BadSignatureError as exc:
        raise ResultsRejected(ResultsRejection.BAD_SIGNATURE) from exc
    try:
        header = ResultsHeader.model_validate_json(envelope.body)
    except ValidationError as exc:
        raise ResultsRejected(ResultsRejection.MALFORMED) from exc
    if header.lab_id != lab_key.owner_id:
        raise ResultsRejected(ResultsRejection.BINDING_MISMATCH)
    try:
        plaintext = SealedBox(distributor_keys.decryption_key()).decrypt(header.ciphertext)
    except CryptoError as exc:
        raise ResultsRejected(ResultsRejection.CANNOT_DECRYPT) from exc
    try:
        payload = ResultsPayload.model_validate_json(plaintext)
    except ValidationError as exc:
        raise ResultsRejected(ResultsRejection.MALFORMED) from exc
    if (payload.lab_id, payload.exam_id, payload.package_id, payload.wave) != (
        header.lab_id,
        header.exam_id,
        header.package_id,
        header.wave,
    ):
        raise ResultsRejected(ResultsRejection.BINDING_MISMATCH)
    return header, payload


def sign_receipt(
    data: bytes, header: ResultsHeader, *, distributor_keys: PrivateKeyBundle, received_at: datetime
) -> bytes:
    receipt = Receipt(
        results_id=header.results_id,
        results_sha256=hashlib.sha256(data).hexdigest(),
        lab_id=header.lab_id,
        exam_id=header.exam_id,
        wave=header.wave,
        received_at=received_at,
    )
    body = receipt.model_dump_json().encode()
    signature = distributor_keys.signing_key().sign(body).signature
    return (
        _Envelope(format_version=RECEIPT_FORMAT_VERSION, body=body, signature=signature)
        .model_dump_json()
        .encode()
    )


def verify_receipt(receipt: bytes, data: bytes, *, distributor_key: PublicKeyBundle) -> Receipt:
    """The master keeps its copy until a receipt for exactly these bytes verifies."""
    try:
        envelope = _Envelope.model_validate_json(receipt)
        distributor_key.verify_key().verify(envelope.body, envelope.signature)
        parsed = Receipt.model_validate_json(envelope.body)
    except (ValidationError, BadSignatureError, ValueError) as exc:
        raise ReceiptRejected("the receipt is not validly signed by the distributor") from exc
    if parsed.results_sha256 != hashlib.sha256(data).hexdigest():
        raise ReceiptRejected("the receipt is for a different results file")
    return parsed
