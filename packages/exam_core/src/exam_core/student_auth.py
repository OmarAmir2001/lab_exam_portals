"""Student exam passwords: students sign in at any lab PC with their ID and this password.

Two kinds:
- **generated** by Momtahan per exam: 8 characters from an alphabet without look-alikes,
  shown as ABCD-EFGH (about 40 bits). Typing is forgiving: case, spaces and the dash don't count.
- **provided** by the roster source (it may be a password the student already uses elsewhere):
  checked exactly, and only its hash is ever stored.

Only Argon2id hashes travel to the labs (inside the sealed package). The kind is kept in front
of the hash ("g$" / "p$") so the master knows how to compare what the student types.
"""

import secrets
from enum import StrEnum

import nacl.exceptions
import nacl.pwhash.argon2id as argon2id

GENERATED_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
GENERATED_LENGTH = 8
MAX_PASSWORD_CHARS = 128
# Light enough for 48 students signing in at once on a lab master (each check ~16 MiB, a few
# tens of ms); the hashes only exist inside packages encrypted to that master.
OPSLIMIT = argon2id.OPSLIMIT_INTERACTIVE
MEMLIMIT = 16 * 1024 * 1024


class PasswordKind(StrEnum):
    GENERATED = "g"
    PROVIDED = "p"


def generate_exam_password() -> str:
    chars = "".join(secrets.choice(GENERATED_ALPHABET) for _ in range(GENERATED_LENGTH))
    return f"{chars[:4]}-{chars[4:]}"


def normalize_generated(typed: str) -> str:
    return "".join(typed.split()).replace("-", "").upper()


def hash_exam_password(password: str, kind: PasswordKind) -> str:
    if not password or len(password) > MAX_PASSWORD_CHARS:
        raise ValueError(f"a password is 1 to {MAX_PASSWORD_CHARS} characters")
    secret = normalize_generated(password) if kind is PasswordKind.GENERATED else password
    digest = argon2id.str(secret.encode(), opslimit=OPSLIMIT, memlimit=MEMLIMIT).decode()
    return f"{kind.value}${digest}"


def verify_exam_password(stored: str, typed: str) -> bool:
    """True only if `typed` is the password. Never raises on bad input."""
    if not typed or len(typed) > MAX_PASSWORD_CHARS or "$" not in stored:
        return False
    kind, _, digest = stored.partition("$")
    if kind == PasswordKind.GENERATED.value:
        attempt = normalize_generated(typed)
    elif kind == PasswordKind.PROVIDED.value:
        attempt = typed
    else:
        return False
    try:
        return argon2id.verify(digest.encode(), attempt.encode())
    except (nacl.exceptions.InvalidkeyError, nacl.exceptions.CryptoError, ValueError):
        return False
