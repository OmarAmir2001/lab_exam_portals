"""Alembic environment (async). The database URL comes from the distributor's settings."""

import asyncio

from alembic import context
from distributor.models.tables import Base
from distributor.settings import DatabaseSettings
from sqlalchemy.ext.asyncio import create_async_engine

target_metadata = Base.metadata


def _url() -> str:
    override = context.config.attributes.get("database_url")
    return override or DatabaseSettings().DATABASE_URL.get_secret_value()  # type: ignore[call-arg]


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
