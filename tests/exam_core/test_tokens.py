"""Signed session tokens (JWT, HS256): what is accepted and everything that is refused."""

import os
import stat
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from exam_core.tokens import TokenError, TokenSigner, load_or_create_secret

SECRET = os.urandom(32)  # made up for the test


def _signer(secret: bytes = SECRET, issuer: str = "momtahan-test") -> TokenSigner:
    return TokenSigner(secret, issuer)


def test_a_token_round_trips_with_its_claims() -> None:
    now = datetime(2026, 11, 1, 9, tzinfo=UTC)
    token = _signer().issue("proctor", "amal", timedelta(minutes=15), now=now, sid="s1", role="x")
    claims = _signer().verify(token, "proctor", now=now + timedelta(minutes=14))
    assert (claims["sub"], claims["sid"], claims["role"], claims["aud"]) == (
        "amal",
        "s1",
        "x",
        "proctor",
    )
    assert claims["exp"] - claims["iat"] == 15 * 60 and len(claims["jti"]) >= 16


@pytest.mark.parametrize(
    "case",
    [
        "expired",
        "other_audience",
        "other_issuer",
        "other_secret",
        "tampered",
        "alg_none",
        "garbage",
    ],
)
def test_bad_tokens_are_refused(case: str) -> None:
    now = datetime(2026, 11, 1, 9, tzinfo=UTC)
    good = _signer().issue("proctor", "amal", timedelta(minutes=15), now=now)
    token, audience, when, signer = good, "proctor", now, _signer()
    if case == "expired":
        when = now + timedelta(minutes=16)
    elif case == "other_audience":
        audience = "student"
    elif case == "other_issuer":
        signer = _signer(issuer="someone-else")
    elif case == "other_secret":
        signer = _signer(secret=os.urandom(32))
    elif case == "tampered":
        head, body, sig = good.split(".")
        token = f"{head}.{body[:-2]}AA.{sig}"
    elif case == "alg_none":
        token = jwt.encode(
            {
                "sub": "amal",
                "aud": "proctor",
                "iss": "momtahan-test",
                "exp": 4102444800,
                "iat": 0,
                "jti": "x" * 22,
            },
            key="",
            algorithm="none",
        )
    elif case == "garbage":
        token = "not.a.token"
    with pytest.raises(TokenError):
        signer.verify(token, audience, now=when)


def test_short_secrets_are_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        TokenSigner(b"short", "momtahan-test")


def test_the_secret_file_is_created_once_and_kept_private(tmp_path) -> None:
    path = tmp_path / "jwt.key"
    first = load_or_create_secret(path)
    assert len(first) == 32 and load_or_create_secret(path) == first  # safe to call again
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.chmod(0o644)
    with pytest.raises(PermissionError, match="readable by other users"):
        load_or_create_secret(path)
