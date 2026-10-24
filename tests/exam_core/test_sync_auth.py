"""Signed master -> distributor requests: written test-first."""

from datetime import UTC, datetime, timedelta

import pytest
from exam_core.keys import KeyRole, generate_key_bundle
from exam_core.sync_auth import (
    SyncAuthError,
    SyncAuthFailure,
    parse_and_verify,
    sign_request,
)

NOW = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
LAB = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2305")
OTHER = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2306")


def _verify(
    header: str, *, method="GET", path="/api/v1/sync/packages", body=b"", now=NOW, keys=None
):
    lookup = keys if keys is not None else {"lab-2305": LAB.public()}
    return parse_and_verify(
        header,
        method=method,
        path=path,
        body=body,
        now=now,
        max_skew=timedelta(minutes=5),
        lookup_key=lookup.get,
    )


def test_valid_request_identifies_the_lab() -> None:
    header = sign_request(LAB, method="GET", path="/api/v1/sync/packages", body=b"", now=NOW)
    claim = _verify(header)
    assert claim.lab_id == "lab-2305" and len(claim.nonce) == 32


def test_each_signature_uses_a_fresh_nonce() -> None:
    a = sign_request(LAB, method="GET", path="/x", body=b"", now=NOW)
    b = sign_request(LAB, method="GET", path="/x", body=b"", now=NOW)
    assert a != b


@pytest.mark.parametrize(
    "change, failure",
    [
        ({"method": "POST"}, SyncAuthFailure.BAD_SIGNATURE),
        ({"path": "/api/v1/sync/packages/other"}, SyncAuthFailure.BAD_SIGNATURE),
        ({"body": b"changed"}, SyncAuthFailure.BAD_SIGNATURE),
        ({"now": NOW + timedelta(minutes=6)}, SyncAuthFailure.STALE),
        ({"now": NOW - timedelta(minutes=6)}, SyncAuthFailure.STALE),
        ({"keys": {}}, SyncAuthFailure.UNKNOWN_LAB),
        ({"keys": {"lab-2305": OTHER.public()}}, SyncAuthFailure.BAD_SIGNATURE),
    ],
)
def test_anything_changed_or_unknown_is_refused(change, failure) -> None:
    header = sign_request(LAB, method="GET", path="/api/v1/sync/packages", body=b"", now=NOW)
    with pytest.raises(SyncAuthError) as exc:
        _verify(header, **change)
    assert exc.value.failure is failure


@pytest.mark.parametrize(
    "header", ["", "garbage", "v1 lab-2305 x y z", "v1 ../etc 1 " + "a" * 32 + " AAAA"]
)
def test_malformed_headers_are_refused(header: str) -> None:
    with pytest.raises(SyncAuthError) as exc:
        _verify(header)
    assert exc.value.failure is SyncAuthFailure.MALFORMED


def test_only_lab_master_keys_can_sign() -> None:
    distributor = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
    with pytest.raises(ValueError):
        sign_request(distributor, method="GET", path="/x", body=b"", now=NOW)


def test_peek_only_reads_the_claimed_lab() -> None:
    from exam_core.sync_auth import peek_lab_id

    header = sign_request(LAB, method="GET", path="/x", body=b"", now=NOW)
    assert peek_lab_id(header) == "lab-2305"
    assert peek_lab_id("garbage") is None
