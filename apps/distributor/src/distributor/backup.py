"""Distributor database backups: `distributor-admin backup`, run nightly by the server's scheduler.

The dump holds answer keys and student results, so it is written private (0600, folder 0700),
atomically (a `.partial` file renamed when pg_dump succeeds: a half-written dump never looks
complete), and pruned after DISTRIBUTOR_BACKUP_KEEP_DAYS. Keep that no longer than the results
retention period, and store the folder on an encrypted disk. The database password reaches
pg_dump through its environment, never its command line (visible to other users in `ps`).
"""

import asyncio
import os
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import URL, make_url

PREFIX = "distributor-"
SUFFIX = ".dump"


class BackupError(RuntimeError):
    pass


def dump_command(database_url: str, target: Path, pg_dump: str) -> tuple[list[str], dict[str, str]]:
    url = make_url(database_url)
    password = url.password or ""
    # Rebuilt from parts: `url.set(password=None)` keeps the password in SQLAlchemy 2.1.
    libpq = URL.create(
        "postgresql",
        username=url.username,
        host=url.host,
        port=url.port,
        database=url.database,
        query=url.query,
    ).render_as_string(hide_password=False)
    argv = [pg_dump, "--format=custom", "--no-owner", "--file", str(target), libpq]
    return argv, {"PGPASSWORD": str(password)}


async def backup_database(
    database_url: str, folder: Path, *, keep_days: int, pg_dump: str, now: datetime
) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"{PREFIX}{now:%Y%m%d-%H%M%S}{SUFFIX}"
    partial = target.with_name(target.name + ".partial")
    argv, extra_env = dump_command(database_url, partial, pg_dump)
    old_umask = os.umask(0o077)  # pg_dump creates the file: private from the first byte
    try:
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                env={**os.environ, **extra_env},
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise BackupError(
                f"{pg_dump!r} not found: install the PostgreSQL client tools (pg_dump) of the "
                "server's major version, or pass --pg-dump /path/to/pg_dump"
            ) from exc
        _, stderr = await process.communicate()
    finally:
        os.umask(old_umask)
    if process.returncode != 0:
        partial.unlink(missing_ok=True)
        message = stderr.decode(errors="replace").strip() or f"exit {process.returncode}"
        raise BackupError(f"pg_dump failed: {message}")
    partial.chmod(0o600)
    partial.replace(target)
    prune(folder, keep_days)
    return target


def prune(folder: Path, keep_days: int) -> list[Path]:
    """Delete our own dumps older than keep_days (by file time). Nothing else in the folder."""
    cutoff = time.time() - keep_days * 86400
    removed = []
    for path in folder.glob(f"{PREFIX}*{SUFFIX}"):
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed.append(path)
    return removed
