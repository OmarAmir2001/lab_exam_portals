"""Sealed results and signed receipts: written test-first."""

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from exam_core.draw import SeenQuestion
from exam_core.keys import KeyRole, generate_key_bundle
from exam_core.questions import TrueFalseAnswer
from exam_core.results import (
    ReceiptRejected,
    ResultsCounts,
    ResultsPayload,
    ResultsRejected,
    ResultsRejection,
    SessionStatus,
    StudentResult,
    open_results,
    seal_results,
    sign_receipt,
    verify_receipt,
)

NOW = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
DIST = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
OTHER_DIST = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
LAB = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2305")
OTHER_LAB = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2306")


def _payload() -> ResultsPayload:
    student = StudentResult(
        student_id="2026001",
        wave=1,
        seat=7,
        seed="ab" * 16,
        status=SessionStatus.SUBMITTED,
        started_at=NOW - timedelta(minutes=14),
        ended_at=NOW,
        seen=(SeenQuestion(question_id="q1", version=2, item_order=()),),
        answers={"q1": TrueFalseAnswer(value=True)},
    )
    absent = StudentResult(student_id="2026002", wave=1, status=SessionStatus.ABSENT)
    return ResultsPayload(
        lab_id="lab-2305",
        exam_id="cs101-mid",
        package_id="0" * 32,
        wave=1,
        created_at=NOW,
        students=(student, absent),
        counts=ResultsCounts(roster=2, checked_in=1, submitted=1, locked_by_timeout=0),
        events=("wave 1 opened", "clock jump of 0 s"),
    )


def test_round_trip_and_routing_header() -> None:
    data = seal_results(_payload(), lab_keys=LAB, distributor_keys=DIST.public())
    header, payload = open_results(
        data, lab_key=LAB.public(), distributor_keys=DIST, max_bytes=10**7
    )
    assert (header.lab_id, header.exam_id, header.wave) == ("lab-2305", "cs101-mid", 1)
    assert payload == _payload()
    assert b"2026001" not in data  # student data is encrypted, not just signed


def test_rejections() -> None:
    data = seal_results(_payload(), lab_keys=LAB, distributor_keys=DIST.public())
    with pytest.raises(ResultsRejected) as exc:
        open_results(data, lab_key=OTHER_LAB.public(), distributor_keys=DIST, max_bytes=10**7)
    assert exc.value.reason is ResultsRejection.BAD_SIGNATURE
    with pytest.raises(ResultsRejected) as exc:
        open_results(data, lab_key=LAB.public(), distributor_keys=OTHER_DIST, max_bytes=10**7)
    assert exc.value.reason is ResultsRejection.CANNOT_DECRYPT
    envelope = json.loads(data)
    body = bytearray(base64.b64decode(envelope["body"]))
    body[-5] ^= 1
    envelope["body"] = base64.b64encode(bytes(body)).decode()
    with pytest.raises(ResultsRejected) as exc:
        open_results(
            json.dumps(envelope).encode(),
            lab_key=LAB.public(),
            distributor_keys=DIST,
            max_bytes=10**7,
        )
    assert exc.value.reason is ResultsRejection.BAD_SIGNATURE
    with pytest.raises(ResultsRejected) as exc:
        open_results(data, lab_key=LAB.public(), distributor_keys=DIST, max_bytes=10)
    assert exc.value.reason is ResultsRejection.TOO_LARGE


def test_counts_must_match_students() -> None:
    payload = _payload()
    with pytest.raises(ValueError, match="counts"):
        ResultsPayload.model_validate(
            {**payload.model_dump(), "counts": {**payload.counts.model_dump(), "submitted": 2}}
        )


def test_receipts() -> None:
    data = seal_results(_payload(), lab_keys=LAB, distributor_keys=DIST.public())
    header, _ = open_results(data, lab_key=LAB.public(), distributor_keys=DIST, max_bytes=10**7)
    receipt = sign_receipt(data, header, distributor_keys=DIST, received_at=NOW)
    verify_receipt(receipt, data, distributor_key=DIST.public())
    with pytest.raises(ReceiptRejected):
        verify_receipt(receipt, data, distributor_key=OTHER_DIST.public())
    other = seal_results(_payload(), lab_keys=LAB, distributor_keys=DIST.public())
    with pytest.raises(ReceiptRejected):
        verify_receipt(receipt, other, distributor_key=DIST.public())  # receipt for another file
