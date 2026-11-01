"""Encrypted, signed backup archives (docs/BACKUPS.md).

A database backup leaves the server, so it must be useless to whoever finds it and impossible
to forge. Each archive is:

- **encrypted** with a fresh random key, in chunks (libsodium secretstream,
  XChaCha20-Poly1305), streamed so the plaintext never has to sit on disk. The last chunk is
  tagged, so a cut-off archive is detected. Every chunk is bound to the header's hash;
- **sealed** to one or more *restore keys* (X25519): the file key is wrapped for each
  recipient. A restore key's private half is kept off the server, protected by a passphrase
  (Argon2id), so even a fully compromised server can't read its old backups;
- **signed** by the service that made it (its Ed25519 key), over every byte. A restore checks
  the signature against keys it already trusts *before* decrypting anything.

Layout (big-endian lengths):

    MAGIC (16) | u32 n | header JSON (n) | stream header (24)
    | { 0x01 | u32 n | chunk ciphertext (n) }* | 0x02 | u32 n | trailer JSON (n)
    | Ed25519 signature (64) over SHA-256 of everything before it
"""

import base64
import hashlib
import json
import os
import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Literal, Self

from nacl import bindings as sodium
from nacl import pwhash
from nacl.exceptions import BadSignatureError, CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.secret import SecretBox
from nacl.signing import SigningKey, VerifyKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from exam_core.keys import fingerprint

FORMAT_VERSION = 1
MAGIC = b"MOMTAHAN-BACKUP\n"
SIGNATURE_DOMAIN = b"momtahan-backup-v1\x00"
DEFAULT_CHUNK = 1024 * 1024
MAX_CHUNK = 4 * 1024 * 1024
MAX_HEADER = 64 * 1024
MAX_TRAILER = 4 * 1024
MAX_RECIPIENTS = 8
MIN_PASSPHRASE = 16
_CHUNK, _TRAILER = b"\x01", b"\x02"
_ABYTES = sodium.crypto_secretstream_xchacha20poly1305_ABYTES
_STREAM_HEADER = sodium.crypto_secretstream_xchacha20poly1305_HEADERBYTES
_TAG_MESSAGE = sodium.crypto_secretstream_xchacha20poly1305_TAG_MESSAGE
_TAG_FINAL = sodium.crypto_secretstream_xchacha20poly1305_TAG_FINAL


class ArchiveError(ValueError):
    """The archive (or restore key) can't be trusted or opened; the message says why."""


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ArchiveFacts(_Strict):
    """What the archive holds, as its maker describes it (signed with everything else)."""

    kind: Literal["distributor-database", "master-database"]
    source_id: str = Field(min_length=1, max_length=64)  # "distributor" or the lab ID
    content: Literal["pg_dump-custom", "sqlite"]
    schema_revision: str | None = Field(default=None, max_length=64)  # alembic revision
    app_version: str = Field(max_length=32)


class _Recipient(_Strict):
    fingerprint: str
    sealed_key: str  # base64 SealedBox(file key)


class _Header(_Strict):
    format_version: Literal[1]
    created_at: datetime
    facts: ArchiveFacts
    chunk_size: int = Field(ge=1024, le=MAX_CHUNK)
    recipients: list[_Recipient] = Field(min_length=1, max_length=MAX_RECIPIENTS)
    signer_fingerprint: str


class _Trailer(_Strict):
    chunks: int = Field(ge=1)
    plaintext_bytes: int = Field(ge=0)
    plaintext_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class ArchiveInfo:
    """A verified archive's description (verify_archive / decrypt_archive)."""

    facts: ArchiveFacts
    created_at: datetime
    signer_fingerprint: str
    recipient_fingerprints: list[str]
    chunks: int
    plaintext_bytes: int
    plaintext_sha256: str
    digest: bytes  # SHA-256 of the signed bytes


def _signature_digest(signed: bytes | Iterable[bytes]) -> bytes:
    h = hashlib.sha256()
    for part in [signed] if isinstance(signed, bytes) else signed:
        h.update(part)
    return SIGNATURE_DOMAIN + h.digest()


def _json(model: BaseModel) -> bytes:
    return json.dumps(model.model_dump(mode="json"), sort_keys=True).encode()


# ---- writing ----------------------------------------------------------------------------------


class ArchiveWriter:
    """Streams plaintext in, writes the archive to `out`. Use as a context manager: leaving the
    block normally finishes and signs it; an exception leaves it unfinished (and unsigned)."""

    def __init__(
        self,
        out: BinaryIO,
        facts: ArchiveFacts,
        *,
        recipients: list[PublicKey],
        signer: SigningKey,
        chunk_size: int = DEFAULT_CHUNK,
        created_at: datetime | None = None,
    ) -> None:
        if not 1 <= len(recipients) <= MAX_RECIPIENTS:
            raise ArchiveError(f"give 1 to {MAX_RECIPIENTS} restore keys")
        self._out, self._signer, self._chunk_size = out, signer, chunk_size
        self._digest = hashlib.sha256()
        self._plain = hashlib.sha256()
        self._plain_bytes = self._chunks = 0
        self._buffer = bytearray()
        key = sodium.crypto_secretstream_xchacha20poly1305_keygen()
        header = _Header(
            format_version=FORMAT_VERSION,
            created_at=created_at or datetime.now(UTC),
            facts=facts,
            chunk_size=chunk_size,
            recipients=[
                _Recipient(
                    fingerprint=fingerprint(bytes(r)),
                    sealed_key=base64.b64encode(SealedBox(r).encrypt(key)).decode(),
                )
                for r in recipients
            ],
            signer_fingerprint=fingerprint(bytes(signer.verify_key)),
        )
        header_bytes = _json(header)
        self._ad = hashlib.sha256(header_bytes).digest()  # every chunk is bound to this header
        self._state = sodium.crypto_secretstream_xchacha20poly1305_state()
        stream_header = sodium.crypto_secretstream_xchacha20poly1305_init_push(self._state, key)
        self._emit(MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes + stream_header)

    def _emit(self, data: bytes) -> None:
        self._out.write(data)
        self._digest.update(data)

    def _push(self, plain: bytes, tag: int) -> None:
        cipher = sodium.crypto_secretstream_xchacha20poly1305_push(
            self._state, plain, self._ad, tag
        )
        self._emit(_CHUNK + struct.pack(">I", len(cipher)) + cipher)
        self._chunks += 1

    def write(self, data: bytes) -> None:
        self._plain.update(data)
        self._plain_bytes += len(data)
        self._buffer += data
        while len(self._buffer) > self._chunk_size:  # keep at least one byte for the final chunk
            self._push(bytes(self._buffer[: self._chunk_size]), _TAG_MESSAGE)
            del self._buffer[: self._chunk_size]

    def finish(self) -> None:
        self._push(bytes(self._buffer), _TAG_FINAL)
        self._buffer.clear()
        trailer = _json(
            _Trailer(
                chunks=self._chunks,
                plaintext_bytes=self._plain_bytes,
                plaintext_sha256=self._plain.hexdigest(),
            )
        )
        self._emit(_TRAILER + struct.pack(">I", len(trailer)) + trailer)
        message = SIGNATURE_DOMAIN + self._digest.digest()
        self._out.write(self._signer.sign(message).signature)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, *_: object) -> None:
        if exc_type is None:
            self.finish()


# ---- reading ----------------------------------------------------------------------------------


class _Reader:
    def __init__(self, src: BinaryIO) -> None:
        self.src = src
        self.digest = hashlib.sha256()

    def take(self, n: int, what: str) -> bytes:
        data = self.src.read(n)
        if len(data) != n:
            raise ArchiveError(f"the archive ends early (in the {what}): it is incomplete")
        self.digest.update(data)
        return data

    def length(self, limit: int, what: str) -> int:
        (n,) = struct.unpack(">I", self.take(4, what))
        if n > limit:
            raise ArchiveError(f"the {what} is larger than any archive we write")
        return n


def _walk(
    src: BinaryIO, on_chunk: Callable[[bytes], None] | None
) -> tuple[_Header, bytes, bytes, _Trailer, bytes, bytes]:
    """Read the whole archive once, checking its structure. Returns (header, header bytes,
    stream header, trailer, digest of the signed bytes, signature)."""
    r = _Reader(src)
    if r.take(len(MAGIC), "start") != MAGIC:
        raise ArchiveError("not a Momtahan backup archive")
    header_bytes = r.take(r.length(MAX_HEADER, "header"), "header")
    try:
        header = _Header.model_validate_json(header_bytes)
    except ValidationError as exc:
        raise ArchiveError(
            f"the archive header is not valid ({exc.error_count()} problems)"
        ) from exc
    stream_header = r.take(_STREAM_HEADER, "stream header")
    max_chunk = header.chunk_size + _ABYTES
    chunks = 0
    while True:
        kind = r.take(1, "record type")
        if kind == _CHUNK:
            cipher = r.take(r.length(max_chunk, "chunk"), "chunk")
            chunks += 1
            if on_chunk is not None:
                on_chunk(cipher)
        elif kind == _TRAILER:
            trailer_bytes = r.take(r.length(MAX_TRAILER, "trailer"), "trailer")
            break
        else:
            raise ArchiveError("the archive is damaged (unknown record)")
    try:
        trailer = _Trailer.model_validate_json(trailer_bytes)
    except ValidationError as exc:
        raise ArchiveError("the archive trailer is not valid") from exc
    if trailer.chunks != chunks:
        raise ArchiveError("the archive's chunk count doesn't match its trailer")
    digest = r.digest.digest()
    signature = src.read(64)
    if len(signature) != 64:
        raise ArchiveError("the archive ends early (no signature): it is incomplete")
    if src.read(1):
        raise ArchiveError("the archive has extra bytes after its signature")
    return header, header_bytes, stream_header, trailer, digest, signature


def verify_archive(src: BinaryIO, trusted: Iterable[VerifyKey]) -> ArchiveInfo:
    """Check structure and signature. Needs no restore key; decrypts nothing."""
    header, _hb, _sh, trailer, digest, signature = _walk(src, None)
    signer = next((k for k in trusted if fingerprint(bytes(k)) == header.signer_fingerprint), None)
    if signer is None:
        raise ArchiveError(
            f"signed by {header.signer_fingerprint}, which is not a key this service trusts"
        )
    try:
        signer.verify(SIGNATURE_DOMAIN + digest, signature)
    except BadSignatureError as exc:
        raise ArchiveError("the signature doesn't match: the archive was changed") from exc
    return ArchiveInfo(
        facts=header.facts,
        created_at=header.created_at,
        signer_fingerprint=header.signer_fingerprint,
        recipient_fingerprints=[r.fingerprint for r in header.recipients],
        chunks=trailer.chunks,
        plaintext_bytes=trailer.plaintext_bytes,
        plaintext_sha256=trailer.plaintext_sha256,
        digest=digest,
    )


def decrypt_archive(
    src: BinaryIO,
    trusted: Iterable[VerifyKey],
    restore_key: PrivateKey,
    sink: Callable[[bytes], None],
) -> ArchiveInfo:
    """Verify the whole archive first, then stream its plaintext to `sink`.

    `src` must be seekable (it is read twice). If a later check fails, ArchiveError is raised
    after some plaintext was already sent: the receiver must treat the restore as failed (the
    callers restore inside one transaction, or into a file renamed only on success)."""
    trusted = list(trusted)
    info = verify_archive(src, trusted)
    src.seek(0)
    header, header_bytes, stream_header, _t, _d, _s = _walk(src, None)  # cheap re-parse
    mine = fingerprint(bytes(restore_key.public_key))
    entry = next((r for r in header.recipients if r.fingerprint == mine), None)
    if entry is None:
        raise ArchiveError(
            f"this restore key ({mine}) can't open the archive; it was sealed for "
            + ", ".join(info.recipient_fingerprints)
        )
    try:
        key = SealedBox(restore_key).decrypt(base64.b64decode(entry.sealed_key))
    except CryptoError as exc:
        raise ArchiveError("this restore key can't open the archive") from exc
    state = sodium.crypto_secretstream_xchacha20poly1305_state()
    sodium.crypto_secretstream_xchacha20poly1305_init_pull(state, stream_header, key)
    ad = hashlib.sha256(header_bytes).digest()
    plain = hashlib.sha256()
    seen = {"bytes": 0, "chunks": 0, "final": False}

    def pull(cipher: bytes) -> None:
        if seen["final"]:
            raise ArchiveError("the archive has data after its last chunk")
        try:
            data, tag = sodium.crypto_secretstream_xchacha20poly1305_pull(state, cipher, ad)
        except CryptoError as exc:
            raise ArchiveError(
                "a chunk failed its integrity check: the archive is damaged"
            ) from exc
        seen["chunks"] += 1
        seen["final"] = tag == _TAG_FINAL
        plain.update(data)
        seen["bytes"] += len(data)
        sink(data)

    src.seek(0)
    _h, _hb, _sh, trailer, digest, _sig = _walk(src, pull)
    if digest != info.digest:
        raise ArchiveError("the archive changed while it was being read")
    if not seen["final"]:
        raise ArchiveError("the archive's last chunk is missing: it is incomplete")
    if seen["bytes"] != trailer.plaintext_bytes or plain.hexdigest() != trailer.plaintext_sha256:
        raise ArchiveError("the restored data doesn't match the archive's checksum")
    return info


# ---- restore keys -----------------------------------------------------------------------------


class _PublicFile(_Strict):
    format_version: Literal[1]
    kind: Literal["momtahan-restore-key-public"]
    public: str
    fingerprint: str


class _PrivateFile(_Strict):
    format_version: Literal[1]
    kind: Literal["momtahan-restore-key-locked"]
    fingerprint: str
    kdf: Literal["argon2id13"]
    opslimit: int = Field(ge=1)
    memlimit: int = Field(ge=8192)
    salt: str
    secret: str  # SecretBox(nonce + ciphertext) of the X25519 private key


def _write_private(path: Path, data: bytes) -> None:
    """0600 from the first byte; never replaces an existing key file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


@dataclass(frozen=True)
class RestoreKey:
    """The key that opens backups. Make it once, keep the private file off the server."""

    private_key: PrivateKey

    def __repr__(self) -> str:
        return f"RestoreKey({self.fingerprint})"

    @property
    def public_key(self) -> PublicKey:
        return self.private_key.public_key

    @property
    def fingerprint(self) -> str:
        return fingerprint(bytes(self.public_key))

    @classmethod
    def generate(cls) -> Self:
        return cls(PrivateKey.generate())

    def save(
        self,
        private_path: Path,
        public_path: Path,
        passphrase: str,
        *,
        opslimit: int = pwhash.argon2id.OPSLIMIT_MODERATE,
        memlimit: int = pwhash.argon2id.MEMLIMIT_MODERATE,
    ) -> None:
        if len(passphrase) < MIN_PASSPHRASE:
            raise ArchiveError(f"the passphrase needs at least {MIN_PASSPHRASE} characters")
        salt = os.urandom(pwhash.argon2id.SALTBYTES)
        box_key = pwhash.argon2id.kdf(
            SecretBox.KEY_SIZE, passphrase.encode(), salt, opslimit=opslimit, memlimit=memlimit
        )
        locked = _PrivateFile(
            format_version=1,
            kind="momtahan-restore-key-locked",
            fingerprint=self.fingerprint,
            kdf="argon2id13",
            opslimit=opslimit,
            memlimit=memlimit,
            salt=base64.b64encode(salt).decode(),
            secret=base64.b64encode(SecretBox(box_key).encrypt(bytes(self.private_key))).decode(),
        )
        public = _PublicFile(
            format_version=1,
            kind="momtahan-restore-key-public",
            public=base64.b64encode(bytes(self.public_key)).decode(),
            fingerprint=self.fingerprint,
        )
        _write_private(private_path, json.dumps(locked.model_dump(), indent=2).encode())
        public_path.write_text(json.dumps(public.model_dump(), indent=2) + "\n")

    @classmethod
    def load(cls, path: Path, passphrase: str) -> Self:
        try:
            locked = _PrivateFile.model_validate_json(path.read_bytes())
        except (OSError, ValidationError) as exc:
            raise ArchiveError(f"{path} is not a restore key file") from exc
        box_key = pwhash.argon2id.kdf(
            SecretBox.KEY_SIZE,
            passphrase.encode(),
            base64.b64decode(locked.salt),
            opslimit=locked.opslimit,
            memlimit=locked.memlimit,
        )
        try:
            raw = SecretBox(box_key).decrypt(base64.b64decode(locked.secret))
        except CryptoError as exc:
            raise ArchiveError("wrong passphrase for this restore key") from exc
        key = cls(PrivateKey(raw))
        if key.fingerprint != locked.fingerprint:
            raise ArchiveError("the restore key file is damaged (fingerprint mismatch)")
        return key


def load_restore_public(path: Path) -> PublicKey:
    try:
        public = _PublicFile.model_validate_json(path.read_bytes())
        key = PublicKey(base64.b64decode(public.public))
    except (OSError, ValidationError, ValueError, CryptoError) as exc:
        raise ArchiveError(f"{path} is not a restore key's public file") from exc
    if fingerprint(bytes(key)) != public.fingerprint:
        raise ArchiveError(f"{path} is damaged (fingerprint mismatch)")
    return key
