"""Alembic environment.

The database url is never written into alembic.ini. That file is committed
and the repository is public, so the url comes from DATABASE_URL in the
environment, or from .env through the app's own settings, exactly like the
app itself. Pass it for one command with:

    DATABASE_URL=... alembic upgrade head
"""

import asyncio
import os
import ssl
import sys
from logging.config import fileConfig
from urllib.parse import parse_qsl, urlsplit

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


# A database reached over the internet gets a verified TLS connection. Only
# these are allowed to go without one.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


def _raw_url() -> str:
    url = os.environ.get("DATABASE_URL") or settings.database_url
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


def _url() -> str:
    """The url with its query removed.

    sslmode and pgbouncer are libpq options that asyncpg rejects outright,
    so they cannot be left on the url. They are not simply discarded:
    _connect_args reads them back off the original and turns them into the
    asyncpg equivalents.
    """
    return _raw_url().split("?")[0]


def _connect_args() -> dict:
    """asyncpg connect arguments, with TLS decided on the parsed host.

    Not on substrings of the whole url: a password happening to contain
    "supabase" would enable TLS by accident, and a host that does not
    contain it would silently disable it, which is the dangerous
    direction. And not with ssl="require", which encrypts without
    checking the certificate or the hostname and so does nothing against
    a machine in the middle.
    """
    raw = _raw_url()
    if raw.startswith("sqlite"):
        return {}

    from sqlalchemy.engine import make_url

    parsed = make_url(raw)
    host = (parsed.host or "").lower()
    params = dict(parse_qsl(urlsplit(raw).query))
    sslmode = params.get("sslmode", "").lower()

    if host in LOCAL_HOSTS:
        return {}

    if sslmode == "disable":
        raise RuntimeError(
            f"DATABASE_URL asks for sslmode=disable against {host}, which is not"
            " local. Refusing to send credentials and student data in the clear."
        )

    # Always verified, whatever sslmode said, with no way to turn it off
    # from the url. sslmode=require asks for encryption as a minimum, not
    # for verification to be skipped, and Supabase's own copyable strings
    # carry it, so treating it as "do not verify" would quietly disable
    # this for the one database it exists to protect. A verified
    # connection satisfies require; the reverse is not true.
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    args: dict = {"ssl": context}
    # Transaction pooling does not support prepared statements, so asyncpg's
    # statement cache has to be off. Keyed off the host and the explicit
    # flag rather than the whole url.
    if "pooler" in host or "supabase" in host or params.get("pgbouncer") == "true":
        args["statement_cache_size"] = 0
    return args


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
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _url()

    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=_connect_args(),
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
