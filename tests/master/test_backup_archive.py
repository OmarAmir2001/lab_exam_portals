"""Master backups: every copy is checked, archives are encrypted and signed, and a restore only
runs with the master stopped, after copying what is there now."""

import sqlite3
from datetime import UTC, datetime

import pytest
from exam_core.archive import ArchiveError, RestoreKey
from exam_core.keys import KeyRole, generate_key_bundle
from master.controllers.backup import (
    BackupError,
    backup_database,
    check_archive,
    check_copy,
    export_archive,
    restore_database,
)
from master.controllers.packages import PackageImporter
from master.lock import LockHeld, exclusive

from tests.master.conftest import LAB, LAB_ID, make_package, proctor_client

KEY = RestoreKey.generate()
NOW = datetime(2026, 11, 2, 9, tzinfo=UTC)
TRUSTED = [LAB.public().verify_key()]


async def _with_data(env) -> None:
    await PackageImporter(env.runtime).import_package(make_package().data)


def _export(env, folder, **kw):
    return export_archive(
        env.settings.sqlite_path,
        folder,
        lab_id=kw.pop("lab_id", LAB_ID),
        app_version="0.1.0",
        recipients=kw.pop("recipients", [KEY.public_key]),
        signer=kw.pop("signer", LAB.signing_key()),
        now=NOW,
    )


def _packages(path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT count(*) FROM packages").fetchone()[0]
    finally:
        conn.close()


async def test_a_copy_is_checked_and_a_damaged_one_is_not_kept(env, tmp_path) -> None:
    await _with_data(env)
    copy = await backup_database(env.settings.sqlite_path, tmp_path / "b", NOW)
    assert check_copy(copy).rows["packages"] == 1

    not_a_db = tmp_path / "junk.db"
    not_a_db.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    with pytest.raises(BackupError):
        await backup_database(not_a_db, tmp_path / "c", NOW)
    assert not list((tmp_path / "c").glob("*.db"))  # nothing half-good is left to trust


async def test_the_proctor_hears_when_a_copy_fails_its_check(env, monkeypatch) -> None:
    def broken(_path):
        raise BackupError("damaged")

    monkeypatch.setattr("master.controllers.backup.check_copy", broken)
    client = await proctor_client(env.runtime)
    page = await client.get("/system")
    token = page.text.split('name="csrf-token" content="')[1].split('"')[0]
    response = await client.post("/backup", data={"csrf_token": token})
    assert "error=backup_failed" in response.headers["location"]


async def test_an_archive_is_encrypted_signed_and_passes_its_restore_test(env, tmp_path) -> None:
    await _with_data(env)
    archive = _export(env, tmp_path)
    assert archive.name == f"master-{LAB_ID}-20261102-090000.mbk"
    assert b"SQLite format 3" not in archive.read_bytes()
    info, facts = check_archive(
        archive, trusted=TRUSTED, restore_key=KEY.private_key, lab_id=LAB_ID, scratch=tmp_path
    )
    assert info.facts.source_id == LAB_ID and facts.rows["packages"] == 1
    assert not list(tmp_path.glob(".restore-*"))  # the scratch copy is gone


async def test_archives_of_another_lab_or_signer_or_without_a_key_are_refused(
    env, tmp_path
) -> None:
    with pytest.raises(BackupError, match="restore key"):
        _export(env, tmp_path, recipients=[])
    other = generate_key_bundle(KeyRole.LAB_MASTER, "lab-2399")
    forged = _export(env, tmp_path / "f", signer=other.signing_key())
    with pytest.raises(ArchiveError, match="signed by"):
        check_archive(
            forged, trusted=TRUSTED, restore_key=KEY.private_key, lab_id=LAB_ID, scratch=tmp_path
        )
    elsewhere = _export(env, tmp_path / "e", lab_id="lab-2399")
    with pytest.raises(BackupError, match="not lab"):
        check_archive(
            elsewhere,
            trusted=TRUSTED,
            restore_key=KEY.private_key,
            lab_id=LAB_ID,
            scratch=tmp_path,
        )


def test_one_master_per_data_folder(tmp_path) -> None:
    with exclusive(tmp_path), pytest.raises(LockHeld), exclusive(tmp_path):
        pass
    with exclusive(tmp_path):  # free again once the first one ends
        pass


async def test_a_restore_needs_the_master_stopped_and_keeps_a_copy_of_before(env, tmp_path) -> None:
    archive = _export(env, tmp_path / "a")  # no packages yet
    await _with_data(env)  # then a package arrives
    db_path = env.settings.sqlite_path
    await env.runtime.db.close()  # the master stops

    common = dict(
        db_path=db_path,
        backup_dir=env.settings.backup_dir,
        lab_id=LAB_ID,
        trusted=TRUSTED,
        restore_key=KEY.private_key,
        now=NOW,
        actor="test",
    )
    with pytest.raises(BackupError, match="lab ID"):
        restore_database(archive, confirm="lab-wrong", **common)
    with exclusive(env.settings.DATA_DIR):
        safety = restore_database(archive, confirm=LAB_ID, **common)
    assert _packages(db_path) == 0  # back to the archive
    assert safety is not None and _packages(safety) == 1  # what was there is kept
    log = (env.settings.backup_dir / "restores.jsonl").read_text()
    assert archive.name in log and safety.name in log

    # a local plain copy restores the same way (no key needed): the fast path mid-exam
    restored = restore_database(safety, confirm=LAB_ID, **{**common, "restore_key": None})
    assert _packages(db_path) == 1 and restored is not None


async def test_after_a_distributor_restore_acknowledged_results_go_out_again(env) -> None:
    from datetime import timedelta

    from master.models import tables as t
    from master.models.repositories import OutboxRepo

    package_id = (await PackageImporter(env.runtime).import_package(make_package().data)).package_id
    now = env.runtime.clock.now()
    async with env.runtime.db.writer() as session, session.begin():
        for wave, (made, acked) in enumerate(
            [(now - timedelta(days=2), True), (now - timedelta(hours=1), True)],
            start=1,
        ):
            session.add(
                t.OutboxItem(
                    results_id=f"r{wave}",
                    package_id=package_id,
                    wave=wave,
                    data=b"x",
                    sha256="0" * 64,
                    created_at=made,
                    next_attempt_at=made,
                    receipt=b"r" if acked else None,
                    acknowledged_at=made if acked else None,
                )
            )
    async with env.runtime.db.writer() as session, session.begin():
        count = await OutboxRepo(session).mark_for_resend(now - timedelta(hours=12), now)
    assert count == 1  # only what was sealed after the distributor's backup
    async with env.runtime.db.reader() as session:
        due = {item.results_id for item in await OutboxRepo(session).due(now)}
    assert due == {"r2"}  # r1 reached the distributor before its backup: it stays done
