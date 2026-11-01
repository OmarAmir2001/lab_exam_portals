"""Distributor database backups (docs/BACKUPS.md): encrypted, signed archives that can be
verified, test-restored and restored.

- `export_database`: pg_dump streams straight into an archive (exam_core.archive) sealed to the
  configured restore keys and signed with the distributor's key. No plaintext dump touches the
  disk. Written private (0600), atomically (a `.partial` file renamed on success), and old
  archives are pruned after DISTRIBUTOR_BACKUP_KEEP_DAYS.
- `restore_test`: restores an archive into a throwaway database, checks it, drops it, and
  records the result for monitoring. This is how we know the backups work.
- `restore_database`: replaces the live database from an archive, only when nothing else is
  connected, after taking a fresh archive of what is there now.

The database password reaches pg_dump/pg_restore through their environment, never their
command line (visible to other users in `ps`). Plaintext is only ever in a pipe.
"""

import asyncio
import json
import logging
import os
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from exam_core.archive import (
    ArchiveError,
    ArchiveFacts,
    ArchiveInfo,
    ArchiveWriter,
    decrypt_archive,
    verify_archive,
)
from nacl.public import PrivateKey, PublicKey
from nacl.signing import SigningKey, VerifyKey
from sqlalchemy import func, select, table, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from distributor.controllers.ops import BackupStatus

logger = logging.getLogger(__name__)

PREFIX = "distributor-"
SUFFIX = ".mbk"
RESTORE_TEST_STATE = "restore-test.json"
RESTORE_LOG = "restores.jsonl"
READ_SIZE = 256 * 1024
# a restored database must hold these, or it isn't one of ours
REQUIRED_TABLES = ("users", "subjects", "questions", "labs", "exams", "results_files", "audit_log")


class BackupError(RuntimeError):
    pass


def _libpq(database_url: str, database: str | None = None) -> tuple[str, dict[str, str]]:
    """A libpq URL without the password, and the environment that carries it."""
    url = make_url(database_url)
    # Rebuilt from parts: `url.set(password=None)` keeps the password in SQLAlchemy 2.1.
    libpq = URL.create(
        "postgresql",
        username=url.username,
        host=url.host,
        port=url.port,
        database=database or url.database,
        query=url.query,
    ).render_as_string(hide_password=False)
    return libpq, {"PGPASSWORD": str(url.password or "")}


def dump_command(database_url: str, pg_dump: str) -> tuple[list[str], dict[str, str]]:
    libpq, env = _libpq(database_url)
    return [pg_dump, "--format=custom", "--no-owner", "--no-privileges", libpq], env


def restore_command(
    database_url: str, pg_restore: str, database: str | None = None, *, clean: bool = False
) -> tuple[list[str], dict[str, str]]:
    libpq, env = _libpq(database_url, database)
    argv = [pg_restore, "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction"]
    if clean:
        argv += ["--clean", "--if-exists"]
    return [*argv, f"--dbname={libpq}"], env


def _missing_tool(tool: str) -> BackupError:
    return BackupError(
        f"{tool!r} not found: install the PostgreSQL client tools of the server's major "
        "version, or set DISTRIBUTOR_PG_BIN_DIR"
    )


def archive_name(now: datetime) -> str:
    return f"{PREFIX}{now:%Y%m%d-%H%M%S}{SUFFIX}"


def latest_archive(folder: Path) -> Path | None:
    archives = sorted(folder.glob(f"{PREFIX}*{SUFFIX}"))
    return archives[-1] if archives else None


# ---- export -------------------------------------------------------------------------------------


async def export_database(
    database_url: str,
    folder: Path,
    *,
    facts: ArchiveFacts,
    recipients: list[PublicKey],
    signer: SigningKey,
    pg_dump: str,
    now: datetime,
    keep_days: int | None,
) -> Path:
    if not recipients:
        raise BackupError(
            "no restore key: set DISTRIBUTOR_BACKUP_RESTORE_KEYS to the public file(s) from "
            "`distributor-admin backup-key create` (backups are never written unencrypted)"
        )
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / archive_name(now)
    partial = target.with_name(target.name + ".partial")
    argv, extra_env = dump_command(database_url, pg_dump)
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            env={**os.environ, **extra_env},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise _missing_tool(pg_dump) from exc
    if process.stdout is None or process.stderr is None:  # pragma: no cover - PIPE was asked
        raise BackupError("pg_dump started without its pipes")
    stderr_task = asyncio.create_task(process.stderr.read())
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            writer = ArchiveWriter(out, facts, recipients=recipients, signer=signer, created_at=now)
            while chunk := await process.stdout.read(READ_SIZE):
                writer.write(chunk)
            if await process.wait() != 0:
                message = (await stderr_task).decode(errors="replace").strip()
                raise BackupError(f"pg_dump failed: {message or f'exit {process.returncode}'}")
            writer.finish()
            out.flush()
            os.fsync(out.fileno())
        partial.replace(target)
    except BaseException:
        if process.returncode is None:
            process.kill()
        partial.unlink(missing_ok=True)
        raise
    finally:
        stderr_task.cancel()
    if keep_days is not None:
        prune(folder, keep_days)
    logger.info("backup.exported", extra={"archive": target.name, "bytes": target.stat().st_size})
    return target


def prune(folder: Path, keep_days: int) -> list[Path]:
    """Delete our own archives older than keep_days (by file time), always keeping the newest.
    Nothing else in the folder is touched."""
    cutoff = time.time() - keep_days * 86400
    archives = sorted(folder.glob(f"{PREFIX}*{SUFFIX}"))
    removed = []
    for path in archives[:-1]:
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed.append(path)
    return removed


# ---- piping an archive into pg_restore -------------------------------------------------------


def _pipe_into(
    archive: Path,
    trusted: list[VerifyKey],
    restore_key: PrivateKey,
    argv: list[str],
    env: dict[str, str],
) -> ArchiveInfo:
    """Decrypt into pg_restore's stdin (runs in a thread: plain blocking pipes)."""
    try:
        process = subprocess.Popen(  # noqa: S603 - argv is ours; no shell
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env={**os.environ, **env},
        )
    except FileNotFoundError as exc:
        raise _missing_tool(argv[0]) from exc
    if process.stdin is None or process.stderr is None:  # pragma: no cover - PIPE was asked
        raise BackupError("pg_restore started without its pipes")
    try:
        with archive.open("rb") as src:
            info = decrypt_archive(src, trusted, restore_key, process.stdin.write)
        process.stdin.close()
    except BaseException:
        process.kill()  # half a restore inside --single-transaction is rolled back
        process.wait()
        raise
    stderr = process.stderr.read().decode(errors="replace").strip()
    if process.wait() != 0:
        raise BackupError(f"pg_restore failed: {stderr or f'exit {process.returncode}'}")
    return info


# ---- restore test -------------------------------------------------------------------------------


@dataclass
class RestoreTestResult:
    archive: str
    at: str
    ok: bool
    error: str | None = None
    created_at: str | None = None
    schema_revision: str | None = None
    rows: dict[str, int] = field(default_factory=dict)


def _maintenance_url(database_url: str, server_url: str | None) -> str:
    return server_url or make_url(database_url).set(database="postgres").render_as_string(
        hide_password=False
    )


async def restore_test(
    archive: Path,
    *,
    trusted: list[VerifyKey],
    restore_key: PrivateKey,
    database_url: str,
    server_url: str | None,
    pg_restore: str,
    now: datetime,
    state_dir: Path | None,
) -> RestoreTestResult:
    """Restore into a throwaway database, check it holds a Momtahan database at the archive's
    schema revision, drop it. The result is also written to state_dir for monitoring."""
    result = RestoreTestResult(archive=archive.name, at=now.isoformat(), ok=False)
    scratch = f"momtahan_restore_test_{now:%Y%m%d%H%M%S}"
    admin = create_async_engine(
        _maintenance_url(database_url, server_url), isolation_level="AUTOCOMMIT"
    )
    created = False
    try:
        info = await asyncio.to_thread(verify_archive_file, archive, trusted)
        result.created_at = info.created_at.isoformat()
        if info.facts.kind != "distributor-database":
            raise BackupError(f"this archive holds a {info.facts.kind}, not the distributor's")
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{scratch}"'))
            created = True
        scratch_url = make_url(database_url).set(database=scratch)
        argv, env = restore_command(scratch_url.render_as_string(hide_password=False), pg_restore)
        await asyncio.to_thread(_pipe_into, archive, trusted, restore_key, argv, env)
        result.schema_revision, result.rows = await _inspect(
            scratch_url.render_as_string(hide_password=False)
        )
        if info.facts.schema_revision and result.schema_revision != info.facts.schema_revision:
            raise BackupError(
                f"restored schema is {result.schema_revision}, the archive says "
                f"{info.facts.schema_revision}"
            )
        result.ok = True
    except (ArchiveError, BackupError, OSError) as exc:
        result.error = str(exc)
    except Exception as exc:  # a database error: record it, the monitoring alert shows it
        result.error = f"{type(exc).__name__}: {exc}"
    finally:
        if created:
            async with admin.connect() as conn:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
        await admin.dispose()
    if state_dir is not None:
        _write_json(state_dir / RESTORE_TEST_STATE, asdict(result))
    logger.info(
        "backup.restore_test",
        extra={"archive": archive.name, "ok": result.ok, "error": result.error},
    )
    return result


async def _inspect(url: str) -> tuple[str | None, dict[str, int]]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            tables = set(
                (
                    await conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).scalars()
            )
            missing = [t for t in REQUIRED_TABLES if t not in tables]
            if missing:
                raise BackupError(f"the restored database lacks tables: {', '.join(missing)}")
            rows = {}
            for name in REQUIRED_TABLES:  # names from our constant, never from the archive
                count = await conn.scalar(select(func.count()).select_from(table(name)))
                rows[name] = int(count or 0)
    finally:
        await engine.dispose()
    return revision, rows


def verify_archive_file(archive: Path, trusted: list[VerifyKey]) -> ArchiveInfo:
    with archive.open("rb") as src:
        return verify_archive(src, trusted)


def backup_status(folder: Path) -> BackupStatus:
    """What monitoring needs: the newest archive's time and the last restore test."""
    newest = latest_archive(folder)
    test = read_restore_test(folder) or {}
    at = test.get("at")
    return BackupStatus(
        newest_archive=datetime.fromtimestamp(newest.stat().st_mtime, UTC) if newest else None,
        restore_test_at=datetime.fromisoformat(at) if at else None,
        restore_test_ok=test.get("ok") if at else None,
    )


def read_restore_test(state_dir: Path) -> dict | None:
    try:
        return json.loads((state_dir / RESTORE_TEST_STATE).read_text())
    except (OSError, ValueError):
        return None


def _write_json(path: Path, body: dict) -> None:
    partial = path.with_name(path.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(body, f, indent=2)
    partial.replace(path)


# ---- restore ------------------------------------------------------------------------------------


async def other_connections(database_url: str) -> list[str]:
    """Who else is connected to the database (application name and address)."""
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT coalesce(nullif(application_name, ''), 'unnamed') || ' from ' || "
                    "coalesce(host(client_addr), 'local socket') FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                )
            )
            return [str(r) for r in rows.scalars()]
    finally:
        await engine.dispose()


async def restore_database(
    archive: Path,
    *,
    trusted: list[VerifyKey],
    restore_key: PrivateKey,
    database_url: str,
    confirm: str,
    pg_restore: str,
    safety_export: Callable[[], Awaitable[Path]],
    log_dir: Path,
    actor: str,
) -> tuple[ArchiveInfo, Path]:
    """Replace the live database with the archive's. Refuses unless `confirm` is the database's
    name and nothing else is connected (stop distributor-web and distributor-sync first).
    Returns the archive's facts and the safety archive taken of the database before."""
    database = make_url(database_url).database
    if confirm != database:
        raise BackupError(f"type the database name to confirm: --confirm {database}")
    info = await asyncio.to_thread(verify_archive_file, archive, trusted)
    if info.facts.kind != "distributor-database":
        raise BackupError(f"this archive holds a {info.facts.kind}, not the distributor's")
    busy = await other_connections(database_url)
    if busy:
        raise BackupError(
            "stop the distributor services first; still connected: " + "; ".join(busy)
        )
    safety = await safety_export()  # what is there now, in case the restore was a mistake
    argv, env = restore_command(database_url, pg_restore, clean=True)
    await asyncio.to_thread(_pipe_into, archive, trusted, restore_key, argv, env)
    entry = {
        "at": datetime.now(UTC).isoformat(),
        "actor": actor,
        "archive": archive.name,
        "archive_created_at": info.created_at.isoformat(),
        "schema_revision": info.facts.schema_revision,
        "safety_archive": safety.name,
    }
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(log_dir / RESTORE_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(entry) + "\n")
    logger.warning("backup.restored", extra=entry)
    return info, safety
