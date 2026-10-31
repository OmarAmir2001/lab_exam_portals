"""Signed session tokens (JWT) for people using Momtahan's web pages: proctors, coordinators,
doctors, and students at a lab PC.

HS256 with a per-service secret of at least 32 random bytes; the algorithm is pinned, and the
issuer, audience, expiry, issue time, subject and token ID are required on every token. A token
only says who someone is until it expires; the services also check, on every request, that the
session it names hasn't been ended (so removing someone's access works at once).
"""

import os
import secrets
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt

ALGORITHM = "HS256"
MIN_SECRET_BYTES = 32
LEEWAY = timedelta(seconds=5)  # clock differences between a service's own processes
_REQUIRED = ["exp", "iat", "iss", "aud", "sub", "jti"]


class TokenError(Exception):
    """The token is missing, malformed, forged, expired or meant for something else."""


class TokenSigner:
    def __init__(self, secret: bytes, issuer: str) -> None:
        if len(secret) < MIN_SECRET_BYTES:
            raise ValueError(f"the token secret must be at least {MIN_SECRET_BYTES} bytes")
        self._secret = secret
        self.issuer = issuer

    def issue(
        self,
        audience: str,
        subject: str,
        ttl: timedelta,
        *,
        now: datetime | None = None,
        **claims: Any,
    ) -> str:
        issued = int((now or datetime.now(UTC)).timestamp())
        payload = {
            **claims,
            "iss": self.issuer,
            "aud": audience,
            "sub": subject,
            "iat": issued,
            "exp": issued + int(ttl.total_seconds()),
            "jti": secrets.token_urlsafe(16),
        }
        return jwt.encode(payload, self._secret, algorithm=ALGORITHM)

    def verify(self, token: str, audience: str, *, now: datetime | None = None) -> dict[str, Any]:
        """The token's claims, or TokenError. `now` is for tests and the master's own clock."""
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                audience=audience,
                issuer=self.issuer,
                leeway=LEEWAY,
                options={
                    "require": _REQUIRED,
                    "enforce_minimum_key_length": True,
                    "verify_exp": now is None,
                    "verify_iat": now is None,
                },
            )
        except jwt.PyJWTError as exc:
            raise TokenError(type(exc).__name__) from exc
        if now is not None:  # the caller's clock decides (the master's monotonic-safe clock)
            moment = now.timestamp()
            if claims["exp"] + LEEWAY.total_seconds() < moment:
                raise TokenError("ExpiredSignatureError")
            if claims["iat"] - LEEWAY.total_seconds() > moment:
                raise TokenError("ImmatureSignatureError")
        return claims


def load_or_create_secret(path: Path) -> bytes:
    """A random secret kept in a private file: created on first use, the same ever after."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # another process created it first: use theirs
        else:
            with os.fdopen(fd, "wb") as out:
                out.write(secrets.token_bytes(MIN_SECRET_BYTES))
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError(f"{path} is readable by other users; run: chmod 600 {path}")
    secret = path.read_bytes()
    if len(secret) < MIN_SECRET_BYTES:
        raise ValueError(f"{path} is shorter than {MIN_SECRET_BYTES} bytes")
    return secret
