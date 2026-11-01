"""Backup archives: readable only with a restore key, trusted only with the right signer, and
any change, truncation, reordering or swap is refused before a byte of plaintext is used."""

import io
import json
import os
import struct

import pytest
from exam_core.archive import (
    ArchiveError,
    ArchiveFacts,
    ArchiveWriter,
    RestoreKey,
    decrypt_archive,
    load_restore_public,
    verify_archive,
)
from exam_core.keys import KeyRole, generate_key_bundle

SIGNER = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
OTHER_SIGNER = generate_key_bundle(KeyRole.LAB_MASTER, "lab-101")
PASSPHRASE = "correct horse battery staple 42"
FAST = {"opslimit": 2, "memlimit": 8 * 1024 * 1024}  # tests only; real keys use moderate limits


@pytest.fixture(scope="module")
def restore_key() -> RestoreKey:
    return RestoreKey.generate()


def _facts() -> ArchiveFacts:
    return ArchiveFacts(
        kind="distributor-database",
        source_id="distributor",
        content="pg_dump-custom",
        schema_revision="f1c3a5e7b902",
        app_version="0.1.0",
    )


def _archive(payload: bytes, recipients, chunk_size: int = 1024) -> bytes:
    out = io.BytesIO()
    with ArchiveWriter(
        out, _facts(), recipients=recipients, signer=SIGNER.signing_key(), chunk_size=chunk_size
    ) as writer:
        for i in range(0, len(payload), 700):  # writes don't line up with chunks
            writer.write(payload[i : i + 700])
    return out.getvalue()


def _trusted():
    return [SIGNER.public().verify_key()]


def _restore(data: bytes, key: RestoreKey, trusted=None) -> bytes:
    sink = io.BytesIO()
    decrypt_archive(io.BytesIO(data), trusted or _trusted(), key.private_key, sink.write)
    return sink.getvalue()


def test_a_round_trip_returns_the_same_bytes_and_facts(restore_key) -> None:
    payload = os.urandom(5000)
    data = _archive(payload, [restore_key.public_key])
    info = verify_archive(io.BytesIO(data), _trusted())
    assert info.facts == _facts() and info.plaintext_bytes == 5000
    assert _restore(data, restore_key) == payload
    assert payload[:64] not in data  # encrypted


def test_an_empty_payload_still_round_trips(restore_key) -> None:
    assert _restore(_archive(b"", [restore_key.public_key]), restore_key) == b""


def test_any_of_several_restore_keys_opens_it(restore_key) -> None:
    second = RestoreKey.generate()
    data = _archive(b"abc" * 1000, [restore_key.public_key, second.public_key])
    assert _restore(data, restore_key) == _restore(data, second) == b"abc" * 1000


def test_a_key_that_is_not_a_recipient_is_refused(restore_key) -> None:
    data = _archive(b"secret", [restore_key.public_key])
    with pytest.raises(ArchiveError, match="restore key"):
        _restore(data, RestoreKey.generate())


def test_an_untrusted_signer_is_refused_before_decrypting(restore_key) -> None:
    data = _archive(b"secret", [restore_key.public_key])
    with pytest.raises(ArchiveError, match="signed by"):
        verify_archive(io.BytesIO(data), [OTHER_SIGNER.public().verify_key()])
    with pytest.raises(ArchiveError, match="signed by"):
        _restore(data, restore_key, trusted=[OTHER_SIGNER.public().verify_key()])


@pytest.mark.parametrize("where", [20, 120, 400, 1500, -80, -10])
def test_any_flipped_byte_is_refused_and_nothing_is_output(restore_key, where) -> None:
    data = bytearray(_archive(os.urandom(3000), [restore_key.public_key]))
    data[where] ^= 0x01
    sink = io.BytesIO()
    with pytest.raises(ArchiveError):
        decrypt_archive(io.BytesIO(bytes(data)), _trusted(), restore_key.private_key, sink.write)
    assert sink.getvalue() == b""  # the signature is checked before any plaintext is produced


@pytest.mark.parametrize("cut", [1, 64, 100, 2000])
def test_a_truncated_archive_is_refused(restore_key, cut) -> None:
    data = _archive(os.urandom(3000), [restore_key.public_key])
    with pytest.raises(ArchiveError):
        verify_archive(io.BytesIO(data[:-cut]), _trusted())


def test_bytes_after_the_signature_are_refused(restore_key) -> None:
    data = _archive(b"x" * 100, [restore_key.public_key])
    with pytest.raises(ArchiveError):
        verify_archive(io.BytesIO(data + b"\0"), _trusted())


def test_a_resigned_archive_with_a_swapped_header_is_still_bound_to_its_key(restore_key) -> None:
    """Even someone holding a signing key can't splice one archive's chunks under another's
    header: the chunks are authenticated under the file key sealed in the original header."""
    a = _archive(b"A" * 3000, [restore_key.public_key])
    b = _archive(b"B" * 3000, [restore_key.public_key])
    head_len = 16 + 4 + struct.unpack(">I", a[16:20])[0] + 24
    spliced = bytearray(a[:head_len] + b[head_len:-64])
    from exam_core.archive import _signature_digest

    spliced += SIGNER.signing_key().sign(_signature_digest(bytes(spliced))).signature
    with pytest.raises(ArchiveError):
        _restore(bytes(spliced), restore_key)


def test_an_oversized_header_is_refused_without_reading_it(restore_key) -> None:
    data = bytearray(_archive(b"x", [restore_key.public_key]))
    data[16:20] = struct.pack(">I", 50_000_000)
    with pytest.raises(ArchiveError, match="header"):
        verify_archive(io.BytesIO(bytes(data)), _trusted())


def test_the_private_key_file_needs_its_passphrase(tmp_path, restore_key) -> None:
    private, public = tmp_path / "restore.private.json", tmp_path / "restore.public.json"
    restore_key.save(private, public, PASSPHRASE, **FAST)
    assert oct(private.stat().st_mode & 0o777) == "0o600"
    assert "private" not in public.read_text().lower().replace('"kind"', "")
    assert load_restore_public(public) == restore_key.public_key
    loaded = RestoreKey.load(private, PASSPHRASE)
    assert loaded.fingerprint == restore_key.fingerprint
    with pytest.raises(ArchiveError, match="passphrase"):
        RestoreKey.load(private, PASSPHRASE + "x")
    body = json.loads(private.read_text())
    assert restore_key.fingerprint not in json.dumps(body["secret"])


def test_a_short_passphrase_is_refused(tmp_path, restore_key) -> None:
    with pytest.raises(ArchiveError, match="passphrase"):
        restore_key.save(tmp_path / "a", tmp_path / "b", "short", **FAST)
