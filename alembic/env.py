"""Alembic environment.

The database url is never written into alembic.ini. That file is committed
and the repository is public, so the url comes from DATABASE_URL in the
environment, or from .env through the app's own settings, exactly like the
app itself. Pass it for one command with:

    DATABASE_URL=... alembic upgrade head
"""

import asyncio
import os
import sys
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import (  # noqa: E402,F401  imported so every table is registered
    CeremonySession,
    GraduationEvent,
    Recording,
    SessionCollege,
    SessionEntry,
    SessionState,
    Student,
    User,
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    url = os.environ.get("DATABASE_URL") or settings.database_url
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    # sslmode and pgbouncer are libpq options that asyncpg rejects. The SSL
    # setting below covers what they were asking for.
    return url.split("?")[0]


def _connect_args(url: str) -> dict:
    # Same handling as app/db.py, so Alembic reaches the pooler the same way
    # the app does rather than failing where the app works.
    if "supabase" in url or "pooler" in url:
        return {"ssl": "require", "statement_cache_size": 0}
    return {}


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Without this, SQLite cannot ALTER a table at all and a column
        # change would fail locally while working on Postgres.
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    url = _url()
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = url

    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=_connect_args(url),
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
