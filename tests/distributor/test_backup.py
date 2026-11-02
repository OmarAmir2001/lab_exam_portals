"""`distributor-admin backup`: pg_dump to a private file, written atomically, old copies pruned.

A stand-in pg_dump records how it was called (the real one needs a PostgreSQL client install)."""

import json
import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from distributor.backup import BackupError, backup_database, dump_command

URL = "postgresql+asyncpg://exam:s3cret-pass@db.internal:5432/exam_prod"


def _fake_pg_dump(tmp_path: Path, *, fail: bool = False) -> Path:
    script = tmp_path / "pg_dump"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        f"if {fail!r}: print('pg_dump: connection refused', file=sys.stderr); sys.exit(1)\n"
        "target = args[args.index('--file') + 1]\n"
        "open(target, 'w').write(json.dumps({'args': args, "
        "'password': os.environ.get('PGPASSWORD')}))\n"
    )
    script.chmod(0o755)
    return script


def test_the_password_goes_in_the_environment_never_on_the_command_line() -> None:
    argv, env = dump_command(URL, Path("/backups/x.dump"), "pg_dump")
    assert "s3cret-pass" not in " ".join(argv)
    assert env["PGPASSWORD"] == "s3cret-pass"
    assert argv[-1] == "postgresql://exam@db.internal:5432/exam_prod"
    assert "--format=custom" in argv


async def test_a_backup_is_private_complete_and_old_ones_are_pruned(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    folder.mkdir(mode=0o700)
    old = folder / "distributor-20200101-000000.dump"
    old.write_text("old")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    unrelated = folder / "notes.txt"
    unrelated.write_text("keep me")
    os.utime(unrelated, (time.time() - 400 * 86400,) * 2)

    target = await backup_database(
        URL,
        folder,
        keep_days=30,
        pg_dump=str(_fake_pg_dump(tmp_path)),
        now=datetime(2026, 11, 2, 3, tzinfo=UTC),
    )
    assert target.name == "distributor-20261102-030000.dump"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    recorded = json.loads(target.read_text())
    assert recorded["password"] == "s3cret-pass"
    assert not old.exists() and unrelated.exists()  # only our own old dumps are pruned
    assert not list(folder.glob("*.partial"))


async def test_a_failed_dump_leaves_nothing_behind_and_says_why(tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    with pytest.raises(BackupError, match="connection refused"):
        await backup_database(
            URL,
            folder,
            keep_days=30,
            pg_dump=str(_fake_pg_dump(tmp_path, fail=True)),
            now=datetime(2026, 11, 2, tzinfo=UTC),
        )
    assert list(folder.iterdir()) == []


async def test_a_missing_pg_dump_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="pg_dump"):
        await backup_database(
            URL, tmp_path, keep_days=30, pg_dump="/nonexistent/pg_dump", now=datetime.now(UTC)
        )
