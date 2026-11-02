"""Distributor tests run against real PostgreSQL (docker/compose.test.yml); skipped if it's down."""

import os
import re
import secrets
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from distributor.db import Database, open_database
from distributor.models.tables import Base
from distributor.settings import Settings
from exam_core.wavecode import KdfParams
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_URL = "postgresql+asyncpg://exam:exam-test-only@127.0.0.1:55432/exam_test"
DATABASE_URL = os.environ.get("TEST_DATABASE_URL", DEFAULT_URL)
CLIENT_ADDR = ("127.0.0.1", 50000)


def _reachable(url: str) -> bool:
    parts = urlsplit(url.replace("+asyncpg", ""))
    try:
        with socket.create_connection((parts.hostname, parts.port or 5432), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def migrated_url() -> str:
    if not _reachable(DATABASE_URL):
        pytest.skip("PostgreSQL is not running: docker compose -f docker/compose.test.yml up -d")
    config = Config(str(ROOT / "apps/distributor/alembic.ini"))
    config.attributes["database_url"] = DATABASE_URL
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    return DATABASE_URL


@pytest.fixture
def settings(migrated_url: str, tmp_path: Path) -> Settings:
    interactive = KdfParams.interactive()
    return Settings(
        DATABASE_URL=migrated_url,
        SESSION_COOKIE_SECURE=False,
        JWT_SECRET=secrets.token_urlsafe(48),  # made up per test run
        ARGON2_TIME_COST=1,
        ARGON2_MEMORY_COST_KIB=8192,
        WAVE_KDF_OPSLIMIT=interactive.opslimit,
        WAVE_KDF_MEMLIMIT=interactive.memlimit,
        POOL_FACTOR=2.0,
        DB_POOL_SIZE=2,
        _env_file=None,
    )


@pytest.fixture
async def db(settings: Settings) -> AsyncIterator[Database]:
    database = open_database(settings)
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with database.engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    yield database
    await database.close()


async def make_client(app, client_addr=CLIENT_ADDR) -> AsyncClient:
    transport = ASGITransport(app=app, client=client_addr)
    return AsyncClient(transport=transport, base_url="http://testserver")


CSRF_META = re.compile(r'<meta name="csrf-token" content="([^"]+)">')


def csrf_from(html: str) -> str:
    match = CSRF_META.search(html)
    assert match, "page has no CSRF token"
    return match.group(1)
