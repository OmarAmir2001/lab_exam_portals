"""Distributor backups: encrypted, signed archives straight from pg_dump; restore tests and
restores that refuse to run unsafely.

A stand-in pg_dump writes known bytes to stdout (the real one needs a PostgreSQL client
install). The full restore tests need the real pg_dump and pg_restore of the test server's major
version: put them on PATH or set MOMTAHAN_TEST_PG_BIN_DIR, otherwise those tests are skipped.
"""

import io
import os
import shutil
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from distributor.backup import (
    BackupError,
    dump_command,
    export_database,
    other_connections,
    prune,
    read_restore_test,
    restore_database,
    restore_test,
)
from exam_core.archive import ArchiveFacts, RestoreKey, decrypt_archive, verify_archive
from exam_core.keys import KeyRole, generate_key_bundle
from sqlalchemy import text
from sqlalchemy.engine import make_url

URL = "postgresql+asyncpg://exam:s3cret-pass@db.internal:5432/exam_prod"
SIGNER = generate_key_bundle(KeyRole.DISTRIBUTOR, "distributor")
KEY = RestoreKey.generate()
FACTS = ArchiveFacts(
    kind="distributor-database",
    source_id="distributor",
    content="pg_dump-custom",
    schema_revision="test",
    app_version="0.1.0",
)
NOW = datetime(2026, 11, 2, 3, tzinfo=UTC)
PG_BIN = os.environ.get("MOMTAHAN_TEST_PG_BIN_DIR")


def _tool(name: str) -> str | None:
    return str(Path(PG_BIN) / name) if PG_BIN else shutil.which(name)


def _fake_pg_dump(tmp_path: Path, *, fail: bool = False) -> Path:
    script = tmp_path / "pg_dump"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        f"if {fail!r}: print('pg_dump: connection refused', file=sys.stderr); sys.exit(1)\n"
        "sys.stdout.buffer.write(('DUMP ' + ' '.join(sys.argv[1:]) + ' pw=' + "
        "os.environ.get('PGPASSWORD', '')).encode() * 500)\n"
    )
    script.chmod(0o755)
    return script


async def _export(tmp_path: Path, folder: Path, **kw) -> Path:
    return await export_database(
        kw.pop("url", URL),
        folder,
        facts=kw.pop("facts", FACTS),
        recipients=kw.pop("recipients", [KEY.public_key]),
        signer=SIGNER.signing_key(),
        pg_dump=kw.pop("pg_dump", None) or str(_fake_pg_dump(tmp_path)),
        now=kw.pop("now", NOW),
        keep_days=kw.pop("keep_days", 30),
    )


def test_the_password_goes_in_the_environment_never_on_the_command_line() -> None:
    argv, env = dump_command(URL, "pg_dump")
    assert "s3cret-pass" not in " ".join(argv)
    assert env["PGPASSWORD"] == "s3cret-pass"
    assert argv[-1] == "postgresql://exam@db.internal:5432/exam_prod"
    assert "--format=custom" in argv


async def test_an_archive_is_private_encrypted_signed_and_complete(tmp_path: Path) -> None:
    target = await _export(tmp_path, tmp_path / "backups")
    assert target.name == "distributor-20261102-030000.mbk"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    data = target.read_bytes()
    assert b"DUMP" not in data and b"s3cret-pass" not in data  # nothing readable inside
    info = verify_archive(io.BytesIO(data), [SIGNER.public().verify_key()])
    assert info.facts == FACTS
    out = io.BytesIO()
    decrypt_archive(io.BytesIO(data), [SIGNER.public().verify_key()], KEY.private_key, out.write)
    assert (
        out.getvalue().startswith(b"DUMP --format=custom") and b"pw=s3cret-pass" in out.getvalue()
    )
    assert not list(target.parent.glob("*.partial"))


async def test_no_restore_key_means_no_backup(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="restore key"):
        await _export(tmp_path, tmp_path / "b", recipients=[])
    assert not (tmp_path / "b").exists()


async def test_a_failed_dump_leaves_nothing_behind_and_says_why(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    with pytest.raises(BackupError, match="connection refused"):
        await _export(tmp_path, folder, pg_dump=str(_fake_pg_dump(tmp_path, fail=True)))
    assert list(folder.iterdir()) == []


async def test_a_missing_pg_dump_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="pg_dump"):
        await _export(tmp_path, tmp_path / "b", pg_dump="/nonexistent/pg_dump")


def test_pruning_removes_only_our_old_archives_and_never_the_newest(tmp_path: Path) -> None:
    old = [tmp_path / f"distributor-2020010{i}-000000.mbk" for i in (1, 2)]
    for path in old:
        path.write_bytes(b"x")
        os.utime(path, (time.time() - 400 * 86400,) * 2)
    unrelated = tmp_path / "notes.txt"
    unrelated.write_text("keep me")
    os.utime(unrelated, (time.time() - 400 * 86400,) * 2)
    removed = prune(tmp_path, 30)
    assert removed == [old[0]]  # the newest stays even when it is old: never zero backups
    assert old[1].exists() and unrelated.exists()


# ---- restores (need the test PostgreSQL) -------------------------------------------------------


async def test_a_restore_needs_the_database_name_typed_and_nobody_connected(db, settings) -> None:
    url = settings.DATABASE_URL.get_secret_value()
    exports: list[int] = []

    async def safety() -> Path:
        exports.append(1)
        raise AssertionError("must not be reached")

    kwargs = dict(
        trusted=[SIGNER.public().verify_key()],
        restore_key=KEY.private_key,
        database_url=url,
        pg_restore="pg_restore",
        safety_export=safety,
        log_dir=Path("/nonexistent"),
        actor="test",
    )
    archive = Path("/nonexistent/a.mbk")
    with pytest.raises(BackupError, match="type the database name"):
        await restore_database(archive, confirm="wrong", **kwargs)
    async with db.engine.connect():  # a service is still connected
        busy = await other_connections(url)
        assert busy
    assert exports == []


needs_pg_tools = pytest.mark.skipif(
    not (_tool("pg_dump") and _tool("pg_restore")),
    reason="pg_dump/pg_restore not installed (set MOMTAHAN_TEST_PG_BIN_DIR)",
)


@needs_pg_tools
async def test_a_real_backup_passes_its_restore_test_and_a_damaged_one_fails(
    db, settings, tmp_path: Path
) -> None:
    url = settings.DATABASE_URL.get_secret_value()
    folder = tmp_path / "backups"
    async with db.engine.connect() as conn:
        revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
    facts = FACTS.model_copy(update={"schema_revision": revision})
    archive = await _export(tmp_path, folder, url=url, pg_dump=_tool("pg_dump"), facts=facts)
    common = dict(
        trusted=[SIGNER.public().verify_key()],
        restore_key=KEY.private_key,
        database_url=url,
        server_url=None,
        pg_restore=_tool("pg_restore"),
        state_dir=folder,
    )
    result = await restore_test(archive, now=datetime.now(UTC), **common)
    assert result.ok, result.error
    assert result.rows["users"] >= 0 and result.schema_revision
    assert read_restore_test(folder)["ok"] is True

    damaged = folder / "distributor-20261103-000000.mbk"
    data = bytearray(archive.read_bytes())
    data[len(data) // 2] ^= 0xFF
    damaged.write_bytes(bytes(data))
    failed = await restore_test(damaged, now=datetime.now(UTC), **common)
    assert not failed.ok and "signature" in failed.error
    assert read_restore_test(folder)["ok"] is False  # monitoring sees the failure


@needs_pg_tools
async def test_a_restore_brings_back_the_archived_data_after_a_safety_copy(
    db, settings, tmp_path: Path
) -> None:
    url = settings.DATABASE_URL.get_secret_value()
    folder = tmp_path / "backups"
    async with db.engine.connect() as conn:
        revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
    facts = FACTS.model_copy(update={"schema_revision": revision})
    archive = await _export(tmp_path, folder, url=url, pg_dump=_tool("pg_dump"), facts=facts)
    async with db.engine.begin() as conn:  # a change made after the backup
        await conn.execute(
            text(
                "INSERT INTO subjects (id, code, title, chapters) "
                "VALUES (gen_random_uuid(), 'ZZ9', 'Later', ARRAY[1])"
            )
        )
    await db.engine.dispose()  # the services are stopped: nothing else is connected

    async def safety() -> Path:
        return await _export(
            tmp_path,
            folder,
            url=url,
            pg_dump=_tool("pg_dump"),
            facts=facts,
            now=datetime(2026, 11, 2, 4, tzinfo=UTC),
            keep_days=None,
        )

    database = make_url(url).database
    info, safety_archive = await restore_database(
        archive,
        trusted=[SIGNER.public().verify_key()],
        restore_key=KEY.private_key,
        database_url=url,
        confirm=database,
        pg_restore=_tool("pg_restore"),
        safety_export=safety,
        log_dir=folder,
        actor="test",
    )
    assert info.facts.schema_revision == revision
    async with db.engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM subjects WHERE code = 'ZZ9'")) == 0
    async with db.engine.connect() as conn:
        subjects_now = await conn.scalar(text("SELECT count(*) FROM subjects"))
    await db.engine.dispose()
    checked = await restore_test(  # the safety copy holds the database as it was: one more
        safety_archive,
        trusted=[SIGNER.public().verify_key()],
        restore_key=KEY.private_key,
        database_url=url,
        server_url=None,
        pg_restore=_tool("pg_restore"),
        now=datetime.now(UTC),
        state_dir=None,
    )
    assert checked.ok and checked.rows["subjects"] == subjects_now + 1
    log = (folder / "restores.jsonl").read_text().splitlines()
    assert len(log) == 1 and archive.name in log[0]
