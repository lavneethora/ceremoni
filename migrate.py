"""Run Alembic against a database, without the url touching shell history.

    python migrate.py

Alembic takes its url from DATABASE_URL. Typing that on a command line puts
the production password in your shell history, and putting it in .env points
local development at production, which is worse. So this asks for it, keeps
it in the environment of the Alembic subprocess only, and never prints it.

Local only, like the other maintenance scripts.
"""

import getpass
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ALEMBIC = os.path.join(HERE, ".venv", "bin", "alembic")

# The first revision, describing what create_all produced. Fixed forever.
BASELINE = "a57752377067"

ACTIONS = {
    "0": ("connect", None,
          "Open a connection with the app's own settings and run SELECT 1."
          " Tests what the deployed app will do, before deploying it"),
    "1": ("current", ["current", "--verbose"],
          "Which revision this database is at"),
    "2": ("history", ["history", "--indicate-current"],
          "Every revision, marking where this database is"),
    "3": ("check", ["check"],
          "Compare the database against the models and report any drift"),
    "4": ("upgrade", ["upgrade", "head"],
          "Apply every migration not yet applied. THIS CHANGES THE SCHEMA"),
    # Deliberately the baseline, not head. A database that create_all built
    # has the baseline schema and nothing after it, so stamping it at head
    # would mark every later migration as applied and they would never run.
    "5": ("stamp", ["stamp", BASELINE],
          "Record the database as being at the BASELINE, without running"
          " anything. For a database create_all built, which then needs"
          " option 4 to apply everything since"),
    "6": ("downgrade", ["downgrade", "-1"],
          "Undo the most recent migration. THIS CHANGES THE SCHEMA"),
}

WRITES = {"upgrade", "stamp", "downgrade"}


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


def _redact(text: str, url: str) -> str:
    """Take the password out of anything on its way to the terminal.

    Measured: neither SQLAlchemy nor asyncpg puts the url in the errors
    these paths raise today. This is so that a version which starts to
    cannot print a production password into a terminal, and from there
    into a pasted bug report.
    """
    if "@" not in url or "//" not in url:
        return text
    userinfo = url.split("@")[0].split("//", 1)[-1]
    for secret in (url, userinfo, userinfo.split(":", 1)[-1]):
        if secret and len(secret) > 3:
            text = text.replace(secret, "***")
    return text


def _test_connection(url: str) -> None:
    """Connect exactly the way app/db.py will, and say what happened.

    The point is to find out before a deploy whether the app's own TLS
    settings reach this database, because getting that wrong means the app
    cannot reach the database at all, and the only symptom is a page that
    loads forever.
    """
    import asyncio
    import ssl

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.dburl import CERT_HELP, ca_file, connect_args, normalize

    try:
        args = connect_args(url)
    except Exception as e:
        # Not just RuntimeError: a malformed url raises ValueError or
        # SQLAlchemy's ArgumentError from the parse, and those escaped as a
        # raw traceback.
        print(f"\nRefused before connecting:\n  {type(e).__name__}: {_redact(str(e), url)}")
        sys.exit(1)

    if "ssl" in args:
        extra = ca_file()
        print("\n  TLS:              certificate and hostname verified")
        print(f"  extra CA:         {extra or 'none, system trust store only'}")
    else:
        print("\n  TLS:              none, the host is local")
    print(f"  statement cache:  {'off' if args.get('statement_cache_size') == 0 else 'default'}")

    async def go() -> str:
        engine = create_async_engine(
            normalize(url),
            connect_args=args,
            # Keeps query parameter values out of error messages.
            hide_parameters=True,
        )
        try:
            async with engine.connect() as conn:
                # select 1 proves the connection; the version is only worth
                # printing, and version() is Postgres-only.
                await conn.execute(text("select 1"))
                if engine.dialect.name == "postgresql":
                    return (await conn.execute(text("select version()"))).scalar_one()
                return engine.dialect.name
        finally:
            await engine.dispose()

    try:
        version = asyncio.run(go())
    except ssl.SSLCertVerificationError as e:
        print(f"\n  FAILED on the certificate: {_redact(str(e), url)}\n{CERT_HELP}")
        sys.exit(1)
    except Exception as e:
        print(f"\n  FAILED: {type(e).__name__}: {_redact(str(e), url)}")
        sys.exit(1)

    print(f"\n  Connected. Server says: {version[:60]}")
    print("  These are the settings the deployed app will use.")


def main() -> None:
    if not os.path.exists(ALEMBIC):
        sys.exit("alembic is not installed in .venv. Run: .venv/bin/pip install alembic")

    from app.config import settings

    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        url = getpass.getpass("DATABASE_URL (not echoed): ").strip()
        if not url:
            print("Nothing to connect to.")
            return
        print(f"Database: {_host_only(url)}")

    print()
    for key, (name, _, blurb) in ACTIONS.items():
        print(f"  {key}. {name:10} {blurb}")
    print("\nBlank to stop.")
    choice = input("  choice: ").strip()
    if choice not in ACTIONS:
        print("Stopped. Nothing was run.")
        return

    name, args, _ = ACTIONS[choice]

    if name == "connect":
        _test_connection(url)
        return

    if name in WRITES:
        print(f"\n{name} against {_host_only(url)}.")
        if name == "stamp":
            print(f"This records the database as being at {BASELINE}, the")
            print("baseline. It writes only the alembic_version table and makes")
            print("no schema change. Follow it with option 4 to apply every")
            print("migration since.")
        else:
            print("This changes the schema. There is no backup on the Supabase")
            print("free plan, so take a pg_dump first if you want one.")
        print(f"\nType {name} to go ahead, anything else to stop.")
        if input("> ").strip().lower() != name:
            print("Stopped. Nothing was run.")
            return

    env = dict(os.environ, DATABASE_URL=url)
    print()
    result = subprocess.run([ALEMBIC, *args], cwd=HERE, env=env)
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
