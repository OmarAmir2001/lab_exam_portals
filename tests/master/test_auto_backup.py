"""Automatic master backups while a wave is running (the master is the only copy of answers)."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from master.controllers.backup import (
    AUTO_PREFIX,
    REQUIRED_TABLES,
    AutoBackup,
    backup_database,
)


def _database(path: Path) -> Path:
    """A stand-in with the tables every master database has (copies are checked for them)."""
    with sqlite3.connect(path) as db:
        for table in REQUIRED_TABLES:
            if table != "answers":
                db.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE answers (id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO answers (value) VALUES ('kept')")
    return path


class Mono:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


async def test_backups_run_only_while_a_wave_runs_on_schedule_and_once_at_the_end(
    tmp_path: Path,
) -> None:
    source = _database(tmp_path / "master.db")
    folder = tmp_path / "backups"
    mono = Mono()
    auto = AutoBackup(source, folder, every=timedelta(minutes=5), keep=3, mono=mono)
    now = datetime(2026, 11, 1, 8, tzinfo=UTC)

    assert await auto.tick(running=False, now=now) is None  # no wave: nothing
    first = await auto.tick(running=True, now=now)
    assert first is not None and first.name.startswith(AUTO_PREFIX)
    with sqlite3.connect(first) as copy:
        assert copy.execute("SELECT value FROM answers").fetchone() == ("kept",)
    assert first.stat().st_mode & 0o777 == 0o600

    mono.value += 60
    assert await auto.tick(running=True, now=now + timedelta(minutes=1)) is None  # too soon
    mono.value += 300
    assert await auto.tick(running=True, now=now + timedelta(minutes=6)) is not None
    mono.value += 30
    final = await auto.tick(running=False, now=now + timedelta(minutes=7))
    assert final is not None  # the wave ended: one last copy with everything sealed
    assert await auto.tick(running=False, now=now + timedelta(minutes=8)) is None


async def test_old_automatic_backups_are_pruned_and_manual_ones_kept(tmp_path: Path) -> None:
    source = _database(tmp_path / "master.db")
    folder = tmp_path / "backups"
    start = datetime(2026, 11, 1, 8, tzinfo=UTC)
    manual = await backup_database(source, folder, start)
    mono = Mono()
    auto = AutoBackup(source, folder, every=timedelta(minutes=5), keep=2, mono=mono)
    for i in range(5):
        mono.value += 400
        await auto.tick(running=True, now=start + timedelta(minutes=10 * (i + 1)))
    automatic = sorted(p.name for p in folder.glob(f"{AUTO_PREFIX}*.db"))
    assert len(automatic) == 2 and automatic[-1].endswith("085000.db")  # the newest two
    assert manual.exists()


async def test_zero_minutes_turns_automatic_backups_off(tmp_path: Path) -> None:
    source = _database(tmp_path / "master.db")
    auto = AutoBackup(source, tmp_path / "b", every=timedelta(0), keep=2, mono=Mono())
    assert await auto.tick(running=True, now=datetime(2026, 11, 1, tzinfo=UTC)) is None
    assert not (tmp_path / "b").exists()
