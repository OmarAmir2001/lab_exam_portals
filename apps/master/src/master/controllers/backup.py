"""Backups with SQLite's online backup API (safe while the master runs; copies WAL contents)."""

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path


def _backup(source: Path, target: Path) -> None:
    src = sqlite3.connect(source)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()


async def backup_database(source: Path, backup_dir: Path, now: datetime) -> Path:
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = backup_dir / f"master-{now:%Y%m%d-%H%M%S}.db"
    await asyncio.to_thread(_backup, source, target)
    target.chmod(0o600)
    return target
