"""Backups of the master's database (docs/BACKUPS.md).

Local copies, with SQLite's online backup API (safe while the master runs; copies WAL
contents). During a wave the master is the only copy of the students' answers (the kiosks keep
only what the master hasn't confirmed yet). So besides the proctor's "Back up now", the ticker
takes an automatic copy every few minutes while a wave is open or closing, and one more when it
ends. Every copy is integrity-checked as soon as it is written; a bad copy is deleted and
reported. Point MASTER_BACKUP_DIR at a second disk so a failed disk doesn't take the copies
with it.

Archives (`lab-master-admin backup export`), for copies that leave the machine: encrypted to
the restore keys and signed by this master's key (exam_core.archive). They can be verified,
test-restored and restored (`verify`, `test`, `restore`).
"""

import asyncio
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from exam_core.archive import (
    ArchiveFacts,
    ArchiveInfo,
    ArchiveWriter,
    decrypt_archive,
    verify_archive,
)
from nacl.public import PrivateKey, PublicKey
from nacl.signing import SigningKey, VerifyKey

logger = logging.getLogger(__name__)

MANUAL_PREFIX = "master-"
AUTO_PREFIX = "master-auto-"
SAFETY_PREFIX = "master-before-restore-"
ARCHIVE_SUFFIX = ".mbk"
RESTORE_LOG = "restores.jsonl"
READ_SIZE = 256 * 1024
# a master database must hold these, or it isn't one of ours
REQUIRED_TABLES = ("meta", "packages", "waves", "roster", "sessions", "answers", "outbox", "events")


class BackupError(RuntimeError):
    pass


def _backup(source: Path, target: Path) -> None:
    src = sqlite3.connect(source)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()


@dataclass(frozen=True)
class CopyFacts:
    schema_revision: str | None
    rows: dict[str, int]


def check_copy(path: Path) -> CopyFacts:
    """A copy is usable only if SQLite finds it intact, its references hold, and it holds a
    master database. Raises BackupError otherwise."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        problems = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        if problems != ["ok"]:
            raise BackupError(f"{path.name} is damaged: {'; '.join(problems[:3])}")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BackupError(f"{path.name} has broken references")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in REQUIRED_TABLES if t not in tables]
        if missing:
            raise BackupError(f"{path.name} is not a master database (no {', '.join(missing)})")
        revision = (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()
            if "alembic_version" in tables
            else None
        )
        rows = {  # names from our constant, never from the file
            t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]  # noqa: S608
            for t in REQUIRED_TABLES
        }
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"{path.name} is not a readable SQLite database: {exc}") from exc
    finally:
        conn.close()
    return CopyFacts(revision[0] if revision else None, rows)


def _copy_and_check(source: Path, target: Path) -> None:
    try:
        _backup(source, target)
        target.chmod(0o600)
        check_copy(target)
    except sqlite3.DatabaseError as exc:
        target.unlink(missing_ok=True)
        raise BackupError(f"{source.name} could not be copied: {exc}") from exc
    except BackupError:
        target.unlink(missing_ok=True)
        raise


async def backup_database(
    source: Path, backup_dir: Path, now: datetime, prefix: str = MANUAL_PREFIX
) -> Path:
    """A checked local copy. Raises BackupError (and keeps nothing) if the copy is bad."""
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = backup_dir / f"{prefix}{now:%Y%m%d-%H%M%S}.db"
    await asyncio.to_thread(_copy_and_check, source, target)
    return target


def latest_backup_time(backup_dir: Path) -> datetime | None:
    """When the newest copy (manual or automatic) was written, or None if there is none."""
    times = [
        p.stat().st_mtime
        for p in backup_dir.glob(f"{MANUAL_PREFIX}*.db")
        if not p.name.startswith(SAFETY_PREFIX)
    ]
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
        try:
            target = await backup_database(self.source, self.backup_dir, now, AUTO_PREFIX)
        except BackupError:
            logger.exception("backup.check_failed")  # retried on the next tick
            return None
        self.last = self.mono()
        self._prune()
        logger.info("backup.automatic %s", target.name)
        return target

    def _prune(self) -> None:
        copies = sorted(self.backup_dir.glob(f"{AUTO_PREFIX}*.db"))
        for old in copies[: max(0, len(copies) - self.keep)]:
            old.unlink(missing_ok=True)


# ---- archives ---------------------------------------------------------------------------------


def _private_tempdir(near: Path) -> Path:
    """A 0700 folder on the same disk as `near` (atomic renames; plaintext stays private)."""
    near.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=".restore-", dir=near))


def export_archive(
    source: Path,
    folder: Path,
    *,
    lab_id: str,
    app_version: str,
    recipients: list[PublicKey],
    signer: SigningKey,
    now: datetime,
) -> Path:
    """A checked copy, encrypted and signed into folder/master-<lab>-<time>.mbk (0600)."""
    if not recipients:
        raise BackupError(
            "no restore key: set MASTER_BACKUP_RESTORE_KEYS to the public file(s) from "
            "`distributor-admin backup-key create`"
        )
    work = _private_tempdir(folder)
    target = folder / f"master-{lab_id}-{now:%Y%m%d-%H%M%S}{ARCHIVE_SUFFIX}"
    partial = target.with_name(target.name + ".partial")
    try:
        copy = work / "copy.db"
        _copy_and_check(source, copy)
        facts = ArchiveFacts(
            kind="master-database",
            source_id=lab_id,
            content="sqlite",
            schema_revision=check_copy(copy).schema_revision,
            app_version=app_version,
        )
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out, copy.open("rb") as src:
            with ArchiveWriter(
                out, facts, recipients=recipients, signer=signer, created_at=now
            ) as writer:
                while chunk := src.read(READ_SIZE):
                    writer.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return target


def verify_archive_file(archive: Path, trusted: list[VerifyKey]) -> ArchiveInfo:
    with archive.open("rb") as src:
        return verify_archive(src, trusted)


def _decrypt_to(
    archive: Path, target: Path, trusted: list[VerifyKey], restore_key: PrivateKey, lab_id: str
) -> ArchiveInfo:
    info = verify_archive_file(archive, trusted)
    if info.facts.kind != "master-database" or info.facts.source_id != lab_id:
        raise BackupError(
            f"this archive holds {info.facts.kind} from {info.facts.source_id}, not lab {lab_id}"
        )
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out, archive.open("rb") as src:
        decrypt_archive(src, trusted, restore_key, out.write)
    return info


def check_archive(
    archive: Path, *, trusted: list[VerifyKey], restore_key: PrivateKey, lab_id: str, scratch: Path
) -> tuple[ArchiveInfo, CopyFacts]:
    """Decrypt into a private scratch folder, check the database, delete it."""
    work = _private_tempdir(scratch)
    try:
        copy = work / "restored.db"
        info = _decrypt_to(archive, copy, trusted, restore_key, lab_id)
        facts = check_copy(copy)
        if info.facts.schema_revision != facts.schema_revision:
            raise BackupError(
                f"restored schema is {facts.schema_revision}, the archive says "
                f"{info.facts.schema_revision}"
            )
        return info, facts
    finally:
        shutil.rmtree(work, ignore_errors=True)


def restore_database(
    source: Path,
    *,
    db_path: Path,
    backup_dir: Path,
    lab_id: str,
    confirm: str,
    trusted: list[VerifyKey],
    restore_key: PrivateKey | None,
    now: datetime,
    actor: str,
) -> Path | None:
    """Replace the database with an archive (.mbk, needs the restore key) or a local copy
    (.db). The caller holds the master lock (the master is stopped). The current database is
    copied first; that copy's path is returned (None if there was no database)."""
    if confirm != lab_id:
        raise BackupError(f"type this master's lab ID to confirm: --confirm {lab_id}")
    work = _private_tempdir(db_path.parent)
    try:
        candidate = work / "restored.db"
        if source.suffix == ARCHIVE_SUFFIX:
            if restore_key is None:
                raise BackupError("an archive needs --restore-key")
            _decrypt_to(source, candidate, trusted, restore_key, lab_id)
        else:
            _backup(source, candidate)
            candidate.chmod(0o600)
        check_copy(candidate)
        safety = None
        if db_path.exists():
            safety = backup_dir / f"{SAFETY_PREFIX}{now:%Y%m%d-%H%M%S}.db"
            backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            _copy_and_check(db_path, safety)  # includes what was still in the WAL
        for leftover in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            leftover.unlink(missing_ok=True)  # an old WAL would be replayed onto the new file
        os.replace(candidate, db_path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    entry = {
        "at": now.isoformat(),
        "actor": actor,
        "source": source.name,
        "safety_copy": safety.name if safety else None,
    }
    fd = os.open(backup_dir / RESTORE_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(entry) + "\n")
    logger.warning("backup.restored", extra=entry)
    return safety
