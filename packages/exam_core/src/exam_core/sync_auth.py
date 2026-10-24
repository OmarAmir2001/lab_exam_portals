"""Signed requests from a lab master to the distributor.

Mutual TLS proves the caller holds *a* valid, unrevoked lab certificate. This header
proves *which* lab it is, with the lab's enrolled Ed25519 key, and binds the signature to
the method, path, body, a timestamp and a single-use nonce (the distributor stores nonces,
so a captured request cannot be replayed).

    X-Lab-Signature: v1 <lab_id> <unix_seconds> <nonce_hex32> <signature_base64>
"""

import base64
import binascii
import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from nacl.exceptions import BadSignatureError

from exam_core.ids import LAB_ID_PATTERN
from exam_core.keys import KeyRole, PrivateKeyBundle, PublicKeyBundle

HEADER_NAME = "X-Lab-Signature"
SCHEME = "v1"
NONCE_HEX_LENGTH = 32
_HEADER_RE = re.compile(
    rf"^{SCHEME} (?P<lab>{LAB_ID_PATTERN[1:-1]}) (?P<ts>\d{{1,12}}) "
    rf"(?P<nonce>[0-9a-f]{{{NONCE_HEX_LENGTH}}}) (?P<sig>[A-Za-z0-9+/=]{{1,200}})$"
)


class SyncAuthFailure(StrEnum):
    MALFORMED = "malformed"
    UNKNOWN_LAB = "unknown_lab"
    STALE = "stale"
    BAD_SIGNATURE = "bad_signature"
    REPLAYED = "replayed"  # raised by the distributor's nonce store


class SyncAuthError(ValueError):
    def __init__(self, failure: SyncAuthFailure) -> None:
        super().__init__(failure.value)
        self.failure = failure


@dataclass(frozen=True)
class SyncClaim:
    lab_id: str
    timestamp: datetime
    nonce: str


def _message(method: str, path: str, lab_id: str, ts: int, nonce: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    return f"{SCHEME}\n{method.upper()}\n{path}\n{lab_id}\n{ts}\n{nonce}\n{digest}".encode()


def sign_request(
    keys: PrivateKeyBundle, *, method: str, path: str, body: bytes, now: datetime
) -> str:
    if keys.role is not KeyRole.LAB_MASTER:
        raise ValueError("only lab masters sign sync requests")
    ts = int(now.timestamp())
    nonce = secrets.token_hex(NONCE_HEX_LENGTH // 2)
    signature = keys.signing_key().sign(_message(method, path, keys.owner_id, ts, nonce, body))
    sig_b64 = base64.b64encode(signature.signature).decode("ascii")
    return f"{SCHEME} {keys.owner_id} {ts} {nonce} {sig_b64}"


def peek_lab_id(header: str) -> str | None:
    """The lab ID a header *claims*, to look up its key. Proves nothing until verified."""
    match = _HEADER_RE.fullmatch(header or "")
    return match["lab"] if match else None


def parse_and_verify(
    header: str,
    *,
    method: str,
    path: str,
    body: bytes,
    now: datetime,
    max_skew: timedelta,
    lookup_key: Callable[[str], PublicKeyBundle | None],
) -> SyncClaim:
    """Verify the header. The caller must then record the nonce (and refuse a repeat)."""
    match = _HEADER_RE.fullmatch(header or "")
    if match is None:
        raise SyncAuthError(SyncAuthFailure.MALFORMED)
    lab_id, ts, nonce = match["lab"], int(match["ts"]), match["nonce"]
    try:
        signature = base64.b64decode(match["sig"], validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SyncAuthError(SyncAuthFailure.MALFORMED) from exc

    timestamp = datetime.fromtimestamp(ts, UTC)
    if abs(now - timestamp) > max_skew:
        raise SyncAuthError(SyncAuthFailure.STALE)
    key = lookup_key(lab_id)
    if key is None:
        raise SyncAuthError(SyncAuthFailure.UNKNOWN_LAB)
    try:
        key.verify_key().verify(_message(method, path, lab_id, ts, nonce, body), signature)
    except (BadSignatureError, ValueError) as exc:
        raise SyncAuthError(SyncAuthFailure.BAD_SIGNATURE) from exc
    return SyncClaim(lab_id=lab_id, timestamp=timestamp, nonce=nonce)
