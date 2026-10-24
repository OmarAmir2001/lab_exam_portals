"""Alembic environment for the lab master (SQLite, async). Batch mode: SQLite's ALTER is limited."""

import asyncio

from alembic import context
from master.models.tables import Base
from master.settings import DatabaseSettings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.types import TypeDecorator

target_metadata = Base.metadata


def _url() -> str:
    override = context.config.attributes.get("database_url")
    if override:
        return override
    return f"sqlite+aiosqlite:///{DatabaseSettings().sqlite_path}"  # type: ignore[call-arg]


def _render_item(type_: str, obj: object, autogen_context: object) -> str | bool:
    """Render our TypeDecorators as their storage type (TEXT / INTEGER), so migrations never
    import application classes and stay valid when those classes change."""
    if type_ == "type" and isinstance(obj, TypeDecorator):
        return f"sa.{type(obj.impl).__name__}()"
    return False


def _configure(**kwargs) -> None:
    context.configure(
        target_metadata=target_metadata,
        render_as_batch=True,
        render_item=_render_item,
        **kwargs,
    )


def run_migrations_offline() -> None:
    _configure(url=_url(), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url())
    async with engine.begin() as connection:  # commits; a bare connect() would roll back
        await connection.execute(text("PRAGMA foreign_keys=ON"))
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
