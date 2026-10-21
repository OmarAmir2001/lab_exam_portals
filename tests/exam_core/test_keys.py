import base64

import pytest
from exam_core.ids import validate_lab_id
from exam_core.keys import (
    KeyRole,
    PrivateKeyBundle,
    PublicKeyBundle,
    fingerprint,
    generate_key_bundle,
)
from nacl.public import Box
from pydantic import ValidationError


def test_fingerprint_is_stable_and_grouped() -> None:
    key = bytes(range(32))
    fp = fingerprint(key)
    assert fp == fingerprint(key)
    groups = fp.split("-")
    assert all(len(g) == 4 for g in groups[:-1])
    assert fp != fingerprint(bytes(32))


def test_bundle_round_trip_keeps_keys_working() -> None:
    lab = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2305")
    restored = PrivateKeyBundle.model_validate_json(lab.model_dump_json())
    assert restored == lab

    public = PublicKeyBundle.model_validate_json(lab.public().model_dump_json())
    signed = restored.signing_key().sign(b"results")
    assert public.verify_key().verify(signed) == b"results"

    distributor = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
    sealed = Box(distributor.decryption_key(), public.encryption_key()).encrypt(b"package")
    opened = Box(restored.decryption_key(), distributor.public().encryption_key()).decrypt(sealed)
    assert opened == b"package"


def test_private_bundle_repr_hides_secrets() -> None:
    lab = generate_key_bundle(KeyRole.LAB_MASTER, "lab-1")
    seed_b64 = base64.b64encode(lab.signing_seed).decode()
    assert seed_b64 not in repr(lab)
    assert seed_b64 not in str(lab)


@pytest.mark.parametrize(
    "role, owner",
    [
        (KeyRole.DISTRIBUTOR, "lab-1"),
        (KeyRole.LAB_MASTER, "distributor/../x"),
        (KeyRole.LAB_MASTER, ""),
    ],
)
def test_owner_must_match_role(role: KeyRole, owner: str) -> None:
    with pytest.raises(ValidationError):
        generate_key_bundle(role, owner)


@pytest.mark.parametrize("bad", ["not base64!", base64.b64encode(b"short").decode()])
def test_public_bundle_rejects_bad_keys(bad: str) -> None:
    good = generate_key_bundle(KeyRole.LAB_MASTER, "lab-1").public().model_dump()
    good["signing_public"] = bad
    with pytest.raises(ValidationError):
        PublicKeyBundle.model_validate(good)


def test_public_bundle_rejects_unknown_fields_and_versions() -> None:
    data = generate_key_bundle(KeyRole.LAB_MASTER, "lab-1").public().model_dump()
    with pytest.raises(ValidationError):
        PublicKeyBundle.model_validate({**data, "extra": 1})
    with pytest.raises(ValidationError):
        PublicKeyBundle.model_validate({**data, "format_version": 2})


@pytest.mark.parametrize("good", ["lab1", "LAB-2305", "a_b-c"])
def test_lab_id_accepts(good: str) -> None:
    assert validate_lab_id(good) == good


@pytest.mark.parametrize("bad", ["", "-lab", "lab/1", "../lab", "lab 1", "x" * 33, "مختبر"])
def test_lab_id_rejects(bad: str) -> None:
    with pytest.raises(ValidationError):
        validate_lab_id(bad)


def test_fingerprints_match_is_lenient_on_format_strict_on_content() -> None:
    from exam_core.keys import fingerprints_match

    public = generate_key_bundle(KeyRole.LAB_MASTER, "lab-1").public()
    sign, enc = public.signing_fingerprint, public.encryption_fingerprint
    assert fingerprints_match(public, sign.lower().replace("-", " "), enc)
    assert not fingerprints_match(public, enc, sign)
    assert not fingerprints_match(public, sign[:-1] + ("A" if sign[-1] != "A" else "B"), enc)
