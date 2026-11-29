"""Alembic environment.

The database url is never written into alembic.ini. That file is committed
and the repository is public, so the url comes from DATABASE_URL in the
environment, or from .env through the app's own settings, exactly like the
app itself. Pass it for one command with:

    DATABASE_URL=... alembic upgrade head
"""

import asyncio
import hashlib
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
# these are allowed to go without one. An empty host is deliberately not
# among them: it means the url could not be parsed, and treating that as
# local would hand an unreadable url the one path that skips TLS.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

HERE = os.path.dirname(os.path.abspath(__file__))
# Supabase's pooler presents a certificate signed by Supabase's own CA,
# which is in no system trust store, so verification needs their CA file.
# It is a public certificate, not a secret, and belongs in the repo.
# Download it from the Supabase dashboard: Project Settings, Database,
# SSL Configuration.
DEFAULT_CA_FILE = os.path.join(os.path.dirname(HERE), "certs", "supabase-ca.crt")


# certs/supabase-ca.crt, the Supabase Root 2021 CA. Pinned so that a swapped
# file is noticed rather than trusted: adding a CA is adding something whose
# certificates we will believe, and a bad merge is enough to change a file.
EXPECTED_CA_SHA256 = "700723581420dd1ac98fd7e9ac529f0ef210eadcaf87fc868a3ad7d114c2f3b7"


def _ca_file() -> str | None:
    """The extra CA to trust, or None.

    DATABASE_CA_FILE is the operator saying which CA to use and is taken at
    its word; anyone able to set it could set DATABASE_URL instead and point
    this at their own database, so checking it would protect nothing. The
    file committed to the repository is checked, because nobody chose it
    deliberately at the point of use.
    """
    explicit = os.environ.get("DATABASE_CA_FILE")
    if explicit:
        return explicit
    if not os.path.exists(DEFAULT_CA_FILE):
        return None

    with open(DEFAULT_CA_FILE, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    if digest != EXPECTED_CA_SHA256:
        raise RuntimeError(
            f"{DEFAULT_CA_FILE} is not the certificate this expects.\n"
            f"  expected sha256 {EXPECTED_CA_SHA256}\n"
            f"  found    sha256 {digest}\n"
            "Refusing to trust it. If Supabase rotated their CA, download the"
            " new one and update EXPECTED_CA_SHA256 in alembic/env.py."
        )
    return DEFAULT_CA_FILE


def _ssl_context() -> ssl.SSLContext:
    """A verifying TLS context, using Supabase's CA when it is available.

    There is no way to turn verification off. An escape hatch lived here
    briefly, for the case where the certificate could not be obtained, and
    it is gone: the CA file is in the repository, so the case it existed
    for cannot arise, and an encrypt-without-verifying option is the first
    thing anyone reaches for when a handshake fails.
    """
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    ca_file = _ca_file()
    if ca_file:
        # Added to the system CAs, not substituted for them. Passing cafile
        # to create_default_context replaces the default store entirely, so
        # trusting Supabase's CA would stop every ordinary certificate from
        # verifying, and this tool can be pointed at any database.
        context.load_verify_locations(cafile=ca_file)
    return context


CERT_HELP = """
The server's certificate could not be verified.

Supabase's pooler uses Supabase's own certificate authority, which is not in
any system trust store, so the CA file is needed:

  1. Supabase dashboard, Project Settings, Database, SSL Configuration
  2. Download certificate
  3. Save it as certs/supabase-ca.crt in this repository

Then run this again. If you keep the file somewhere else, point
DATABASE_CA_FILE at it.
"""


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

    if not host:
        raise RuntimeError(
            "DATABASE_URL has no host that could be parsed, so there is no way"
            " to tell whether TLS is needed. Refusing rather than guessing."
        )

    if host in LOCAL_HOSTS:
        return {}

    if sslmode == "disable":
        raise RuntimeError(
            f"DATABASE_URL asks for sslmode=disable against {host}, which is not"
            " local. Refusing to send credentials and student data in the clear."
        )

    args: dict = {"ssl": _ssl_context()}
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
    try:
        asyncio.run(run_async_migrations())
    except ssl.SSLCertVerificationError as e:
        # Otherwise this arrives as sixty frames of driver internals with
        # the one actionable line buried at the bottom.
        raise SystemExit(f"{e}\n{CERT_HELP}")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
