"""Sealed exam packages: written test-first (brief §8)."""

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from exam_core.enums import QuestionType
from exam_core.keys import KeyRole, generate_key_bundle
from exam_core.package import (
    PackageMeta,
    PackagePool,
    PackageRejected,
    PackageRejection,
    PackageWaveMeta,
    PoolEntry,
    RosterEntry,
    WrongWaveCode,
    open_meta,
    open_pool,
    seal_package,
    verify_package,
)
from exam_core.recipe import Recipe, RecipeRule
from exam_core.wavecode import KdfParams, generate_wave_code

from tests.exam_core.factories import mcq, true_false

FAST_KDF = KdfParams.interactive()
NOW = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
MAX_BYTES = 10 * 1024 * 1024


@pytest.fixture(scope="module")
def keys():
    return {
        "distributor": generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor"),
        "lab": generate_key_bundle(KeyRole.LAB_MASTER, "lab-2305"),
        "other_lab": generate_key_bundle(KeyRole.LAB_MASTER, "lab-2306"),
        "rogue": generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor"),
    }


def _meta() -> PackageMeta:
    return PackageMeta(
        exam_id="exam-cs101-mid",
        exam_title="CS101 Midterm",
        subject="CS101",
        lab_id="lab-2305",
        duration_seconds=900,
        recipe=Recipe(
            rules=(
                RecipeRule(type=QuestionType.MCQ, count=1),
                RecipeRule(type=QuestionType.TRUE_FALSE, count=1),
            )
        ),
        waves=(PackageWaveMeta(number=1), PackageWaveMeta(number=2)),
        roster=(
            RosterEntry(student_id="20260001", name="طالب تجريبي", wave=1),
            RosterEntry(student_id="20260002", name="Test Student", wave=2),
        ),
    )


POOL = PackagePool(  # built once: option IDs are random per materialize
    entries=(
        PoolEntry(rule_index=0, question=mcq().question),
        PoolEntry(rule_index=1, question=true_false().question),
    ),
    images={},
)


def _pool() -> PackagePool:
    return POOL


@pytest.fixture(scope="module")
def sealed(keys):
    codes = {1: generate_wave_code(), 2: generate_wave_code()}
    data = seal_package(
        meta=_meta(),
        pool=_pool(),
        lab_keys=keys["lab"].public(),
        distributor_keys=keys["distributor"],
        wave_codes=codes,
        valid_from=NOW,
        valid_until=NOW + timedelta(days=3),
        kdf=FAST_KDF,
    )
    return data, codes


def _verify(data, keys, *, lab_id="lab-2305", now=NOW - timedelta(days=2), floor=FAST_KDF):
    return verify_package(
        data,
        distributor_key=keys["distributor"].public(),
        lab_id=lab_id,
        now=now,
        max_bytes=MAX_BYTES,
        min_kdf=floor,
    )


def test_round_trip_meta_then_pool_per_wave(sealed, keys) -> None:
    data, codes = sealed
    header = _verify(data, keys)
    assert (header.lab_id, header.exam_id) == ("lab-2305", "exam-cs101-mid")
    assert [w.number for w in header.waves] == [1, 2]

    meta = open_meta(header, keys["lab"])
    assert meta == _meta()
    for number, code in codes.items():
        assert open_pool(header, keys["lab"], number, code) == _pool()


def test_wave_code_is_per_wave_and_typed_forms_work(sealed, keys) -> None:
    data, codes = sealed
    header = _verify(data, keys)
    with pytest.raises(WrongWaveCode):
        open_pool(header, keys["lab"], 1, codes[2])
    with pytest.raises(WrongWaveCode):
        open_pool(header, keys["lab"], 1, generate_wave_code())
    typed = codes[1].lower().replace("-", " ")
    assert open_pool(header, keys["lab"], 1, typed) == _pool()
    with pytest.raises(PackageRejected) as exc:
        open_pool(header, keys["lab"], 3, codes[1])
    assert exc.value.reason is PackageRejection.UNKNOWN_WAVE


def test_another_master_cannot_open_it(sealed, keys) -> None:
    data, codes = sealed
    with pytest.raises(PackageRejected) as exc:
        _verify(data, keys, lab_id="lab-2306")
    assert exc.value.reason is PackageRejection.WRONG_LAB
    header = _verify(data, keys)  # even ignoring the lab check, the other key cannot decrypt
    with pytest.raises(PackageRejected) as exc:
        open_meta(header, keys["other_lab"])
    assert exc.value.reason is PackageRejection.CANNOT_DECRYPT
    with pytest.raises(PackageRejected):
        open_pool(header, keys["other_lab"], 1, codes[1])


def _tamper_body(data: bytes) -> bytes:
    envelope = json.loads(data)
    body = bytearray(base64.b64decode(envelope["body"]))
    body[len(body) // 2] ^= 0x01
    envelope["body"] = base64.b64encode(bytes(body)).decode()
    return json.dumps(envelope).encode()


def test_tampered_or_foreign_signed_packages_are_rejected(sealed, keys) -> None:
    data, codes = sealed
    with pytest.raises(PackageRejected) as exc:
        _verify(_tamper_body(data), keys)
    assert exc.value.reason is PackageRejection.BAD_SIGNATURE

    forged = seal_package(
        meta=_meta(),
        pool=_pool(),
        lab_keys=keys["lab"].public(),
        distributor_keys=keys["rogue"],
        wave_codes=codes,
        valid_from=NOW,
        valid_until=NOW + timedelta(days=3),
        kdf=FAST_KDF,
    )
    with pytest.raises(PackageRejected) as exc:
        _verify(forged, keys)
    assert exc.value.reason is PackageRejection.BAD_SIGNATURE


@pytest.mark.parametrize(
    "data, reason",
    [
        (b"{not json", PackageRejection.MALFORMED),
        (b'{"format_version": 2}', PackageRejection.MALFORMED),
        (  # a package built before student passwords (format 1): rebuild it
            b'{"format_version": 1, "body": "", "signature": ""}',
            PackageRejection.WRONG_FORMAT_VERSION,
        ),
        (
            b'{"format_version": 3, "body": "", "signature": ""}',
            PackageRejection.WRONG_FORMAT_VERSION,
        ),
        (b"x" * (MAX_BYTES + 1), PackageRejection.TOO_LARGE),
    ],
)
def test_malformed_files_are_rejected_before_parsing(data, reason, keys) -> None:
    with pytest.raises(PackageRejected) as exc:
        _verify(data, keys)
    assert exc.value.reason is reason


def test_expired_and_weak_kdf_are_rejected(sealed, keys) -> None:
    data, _ = sealed
    with pytest.raises(PackageRejected) as exc:
        _verify(data, keys, now=NOW + timedelta(days=4))
    assert exc.value.reason is PackageRejection.EXPIRED
    strong_floor = KdfParams(opslimit=FAST_KDF.opslimit + 1, memlimit=FAST_KDF.memlimit)
    with pytest.raises(PackageRejected) as exc:
        _verify(data, keys, floor=strong_floor)
    assert exc.value.reason is PackageRejection.WEAK_KDF


def test_header_window_checks_for_opening_a_wave(sealed, keys) -> None:
    data, _ = sealed
    header = _verify(data, keys)
    assert not header.is_open_at(NOW - timedelta(minutes=1))
    assert header.is_open_at(NOW + timedelta(hours=1))
    assert not header.is_open_at(NOW + timedelta(days=3, seconds=1))


def test_no_answer_keys_or_wave_codes_in_the_file(sealed, keys) -> None:
    data, codes = sealed
    for code in codes.values():
        assert code.encode() not in data and code.replace("-", "").encode() not in data
    pool_json = open_pool(_verify(data, keys), keys["lab"], 1, codes[1]).model_dump_json()
    assert "correct" not in pool_json


def test_seal_refuses_inconsistent_inputs(keys) -> None:
    with pytest.raises(ValueError, match="wave"):
        seal_package(
            meta=_meta(),
            pool=_pool(),
            lab_keys=keys["lab"].public(),
            distributor_keys=keys["distributor"],
            wave_codes={1: generate_wave_code()},
            valid_from=NOW,
            valid_until=NOW + timedelta(days=1),
            kdf=FAST_KDF,
        )
    with pytest.raises(ValueError, match="lab"):
        seal_package(
            meta=_meta(),
            pool=_pool(),
            lab_keys=keys["other_lab"].public(),
            distributor_keys=keys["distributor"],
            wave_codes={1: generate_wave_code(), 2: generate_wave_code()},
            valid_from=NOW,
            valid_until=NOW + timedelta(days=1),
            kdf=FAST_KDF,
        )
    with pytest.raises(ValueError, match="valid"):
        seal_package(
            meta=_meta(),
            pool=_pool(),
            lab_keys=keys["lab"].public(),
            distributor_keys=keys["distributor"],
            wave_codes={1: generate_wave_code(), 2: generate_wave_code()},
            valid_from=NOW,
            valid_until=NOW,
            kdf=FAST_KDF,
        )
