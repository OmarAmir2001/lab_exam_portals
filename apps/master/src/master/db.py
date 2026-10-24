"""The one database-specific file: SQLite (WAL) via SQLAlchemy async + aiosqlite.

Two engines on the same file:
- the *writer* has a single connection and starts every transaction with BEGIN IMMEDIATE, so
  writes queue inside this process instead of failing with "database is locked";
- the *reader* uses deferred transactions; WAL lets reads run while a write is in progress.
Every connection gets WAL, foreign_keys=ON, busy_timeout and synchronous=NORMAL.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

BUSY_TIMEOUT_MS = 5000
MIN_SQLITE = (3, 37, 0)  # STRICT tables


def _apply_pragmas(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def _engine(path: Path, *, writer: bool) -> AsyncEngine:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}",
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1 if writer else 4,
        max_overflow=0,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _connect(dbapi_connection: Any, record: Any) -> None:
        _apply_pragmas(dbapi_connection, record)
        dbapi_connection.isolation_level = None  # we emit BEGIN ourselves

    @event.listens_for(engine.sync_engine, "begin")
    def _begin(conn: Any) -> None:
        conn.exec_driver_sql("BEGIN IMMEDIATE" if writer else "BEGIN")

    return engine


@dataclass
class Database:
    path: Path
    writer_engine: AsyncEngine
    reader_engine: AsyncEngine
    writer: async_sessionmaker[AsyncSession]
    reader: async_sessionmaker[AsyncSession]

    async def close(self) -> None:
        await self.writer_engine.dispose()
        await self.reader_engine.dispose()

    async def ping(self) -> None:
        async with self.reader_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))


def check_sqlite_version() -> None:
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        raise RuntimeError(
            f"SQLite {sqlite3.sqlite_version} is too old; STRICT tables need "
            f"{'.'.join(map(str, MIN_SQLITE))}+"
        )


def open_database(path: Path) -> Database:
    check_sqlite_version()
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = _engine(path, writer=True)
    reader = _engine(path, writer=False)
    return Database(
        path=path,
        writer_engine=writer,
        reader_engine=reader,
        writer=async_sessionmaker(writer, expire_on_commit=False),
        reader=async_sessionmaker(reader, expire_on_commit=False),
    )
