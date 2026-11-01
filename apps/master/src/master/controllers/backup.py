"""Backups with SQLite's online backup API (safe while the master runs; copies WAL contents).

During a wave the master is the only copy of the students' answers (the kiosks keep only what
the master hasn't confirmed yet). So besides the proctor's "Back up now", the ticker takes an
automatic copy every few minutes while a wave is open or closing, and one more when it ends.
Point MASTER_BACKUP_DIR at a second disk so a failed disk doesn't take the copies with it.
"""

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

MANUAL_PREFIX = "master-"
AUTO_PREFIX = "master-auto-"


def _backup(source: Path, target: Path) -> None:
    src = sqlite3.connect(source)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()


async def backup_database(
    source: Path, backup_dir: Path, now: datetime, prefix: str = MANUAL_PREFIX
) -> Path:
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = backup_dir / f"{prefix}{now:%Y%m%d-%H%M%S}.db"
    await asyncio.to_thread(_backup, source, target)
    target.chmod(0o600)
    return target


def latest_backup_time(backup_dir: Path) -> datetime | None:
    """When the newest copy (manual or automatic) was written, or None if there is none."""
    times = [p.stat().st_mtime for p in backup_dir.glob(f"{MANUAL_PREFIX}*.db")]
    return datetime.fromtimestamp(max(times), UTC) if times else None


class AutoBackup:
    """Called by the ticker. Copies every `every` while a wave runs, once more when it stops,
    and keeps the newest `keep` automatic copies (the proctor's manual ones are never pruned)."""

    def __init__(
        self,
        source: Path,
        backup_dir: Path,
        *,
        every: timedelta,
        keep: int,
        mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.source, self.backup_dir = source, backup_dir
        self.every, self.keep, self.mono = every.total_seconds(), keep, mono
        self.last: float | None = None
        self.was_running = False

    async def tick(self, *, running: bool, now: datetime) -> Path | None:
        if self.every <= 0:
            return None
        ending = self.was_running and not running
        self.was_running = running
        due = running and (self.last is None or self.mono() - self.last >= self.every)
        if not (due or ending):
            return None
        target = await backup_database(self.source, self.backup_dir, now, AUTO_PREFIX)
        self.last = self.mono()
        self._prune()
        logger.info("backup.automatic %s", target.name)
        return target

    def _prune(self) -> None:
        copies = sorted(self.backup_dir.glob(f"{AUTO_PREFIX}*.db"))
        for old in copies[: max(0, len(copies) - self.keep)]:
            old.unlink(missing_ok=True)
