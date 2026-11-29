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
from app.dburl import CERT_HELP, connect_args, normalize  # noqa: E402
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


def _raw_url() -> str:
    return os.environ.get("DATABASE_URL") or settings.database_url


def run_migrations_offline() -> None:
    context.configure(
        url=normalize(_raw_url()),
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
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = normalize(_raw_url())

    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args(_raw_url()),
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    try:
        asyncio.run(run_async_migrations())
    except __import__('ssl').SSLCertVerificationError as e:
        # Otherwise this arrives as sixty frames of driver internals with
        # the one actionable line buried at the bottom.
        raise SystemExit(f"{e}\n{CERT_HELP}")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
