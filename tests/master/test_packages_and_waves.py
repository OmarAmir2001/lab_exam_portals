"""Package import (verify, reject, replay, supersede) and wave opening."""

import base64
import json
import sqlite3
from datetime import timedelta

import pytest
from exam_core.keys import KeyRole, generate_key_bundle
from master.controllers.exam import ExamService
from master.controllers.packages import ALREADY_USED, WAVE_ALREADY_RAN, PackageImporter
from master.enums import WaveState
from master.models.repositories import EventRepo, WaveRepo
from master.signals import Signal, SignalError

from tests.master.conftest import OTHER_LAB, T0, make_package


def test_every_master_table_is_strict(env) -> None:
    conn = sqlite3.connect(env.settings.sqlite_path)
    tables = {
        name: sql
        for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
        if name != "alembic_version" and not name.startswith("sqlite_")
    }
    conn.close()
    assert tables and all(sql.rstrip().endswith("STRICT") for sql in tables.values())


async def test_valid_package_imports_with_roster_and_waves(env) -> None:
    sealed = make_package()
    outcome = await PackageImporter(env.runtime).import_package(sealed.data)
    assert outcome.accepted
    async with env.runtime.db.reader() as session:
        waves = await WaveRepo(session).for_package(outcome.package_id)
    assert [(w.number, w.state) for w in waves] == [
        (1, WaveState.SCHEDULED),
        (2, WaveState.SCHEDULED),
    ]


def _tampered(data: bytes) -> bytes:
    envelope = json.loads(data)
    body = bytearray(base64.b64decode(envelope["body"]))
    body[100] ^= 1
    envelope["body"] = base64.b64encode(bytes(body)).decode()
    return json.dumps(envelope).encode()


@pytest.mark.parametrize(
    "make, reason",
    [
        (lambda: _tampered(make_package().data), "bad_signature"),
        (lambda: make_package(lab_keys=OTHER_LAB).data, "wrong_lab"),
        (lambda: make_package(valid_until=T0 - timedelta(minutes=1)).data, "expired"),
        (
            lambda: (
                make_package(signer=generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")).data
            ),
            "bad_signature",
        ),
        (lambda: b"not a package", "malformed"),
    ],
)
async def test_bad_packages_are_rejected_and_logged(env, make, reason) -> None:
    outcome = await PackageImporter(env.runtime).import_package(make())
    assert (outcome.accepted, outcome.reason) == (False, reason)
    async with env.runtime.db.reader() as session:
        kinds = [e.kind for e in await EventRepo(session).latest()]
    assert "package_rejected" in kinds


async def test_replayed_package_is_rejected(env) -> None:
    sealed = make_package()
    importer = PackageImporter(env.runtime)
    assert (await importer.import_package(sealed.data)).accepted
    again = await importer.import_package(sealed.data)
    assert (again.accepted, again.reason) == (False, ALREADY_USED)


async def test_a_rebuilt_package_supersedes_until_a_wave_has_run(env) -> None:
    importer = PackageImporter(env.runtime)
    first = make_package()
    assert (await importer.import_package(first.data)).accepted
    second = make_package()
    second_outcome = await importer.import_package(second.data)
    assert second_outcome.accepted  # nothing ran yet: the newer build replaces the older

    await ExamService(env.runtime).open_wave(second_outcome.package_id, 1, second.codes[1])
    third = await importer.import_package(make_package().data)
    assert (third.accepted, third.reason) == (False, WAVE_ALREADY_RAN)


async def test_opening_a_wave_needs_its_code(env) -> None:
    sealed = make_package()
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    exam = ExamService(env.runtime)
    with pytest.raises(SignalError) as exc:
        await exam.open_wave(package_id, 1, sealed.codes[2])  # wave 2's code
    assert exc.value.signal is Signal.WAVE_CODE_WRONG
    await exam.open_wave(package_id, 1, sealed.codes[1].lower().replace("-", " "))
    async with env.runtime.db.reader() as session:
        wave = await WaveRepo(session).get(package_id, 1)
    assert wave.state is WaveState.OPEN
    assert wave.cutoff == T0 + timedelta(seconds=900, minutes=10)
    with pytest.raises(SignalError) as exc:
        await exam.open_wave(package_id, 2, sealed.codes[2])
    assert exc.value.signal is Signal.ANOTHER_WAVE_RUNNING


async def test_a_wave_cannot_open_outside_the_package_window(env) -> None:
    sealed = make_package(valid_from=T0 + timedelta(hours=2))
    package_id = (await PackageImporter(env.runtime).import_package(sealed.data)).package_id
    with pytest.raises(SignalError) as exc:
        await ExamService(env.runtime).open_wave(package_id, 1, sealed.codes[1])
    assert exc.value.signal is Signal.OUTSIDE_WINDOW
