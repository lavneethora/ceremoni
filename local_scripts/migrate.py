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

# The project root, not this script's folder. alembic has to run from the
# directory holding alembic.ini, and the venv and the backups live there
# too, so everything below is relative to the root however this is invoked.
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
    # Appended rather than slotted in next to the schema changes, so that
    # 4 and 6 keep the numbers they have had. Those are the two that change
    # the schema and are the worst ones to mistype.
    "7": ("backup", None,
          "pg_dump this database to a file outside the repository. Do this"
          " before anything that changes the schema"),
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


def _backup(url: str) -> None:
    """pg_dump to a file outside the repository.

    Nothing sensitive goes in the command line. pg_dump accepts a
    connection url as an argument, and an argument is visible in the
    process list to every other user on the machine, so the host, user,
    password and database go through the environment and pg_dump is given
    no url at all.

    The dump holds student names, R numbers, emails, announcement paths
    and password hashes. It is written to ceremoni-backups/ inside the
    project, which .gitignore covers, as it does any .sql anywhere, so a
    dump cannot be swept into a public repository by a git add -A.
    """
    import shutil
    from datetime import datetime

    from sqlalchemy.engine import make_url

    from app.dburl import ca_file, normalize

    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        print("\npg_dump is not installed. brew install libpq, or brew install postgresql")
        return

    try:
        parsed = make_url(normalize(url))
    except Exception as e:
        print(f"\nCould not read that url: {type(e).__name__}: {_redact(str(e), url)}")
        return

    if parsed.get_backend_name() != "postgresql":
        print(f"\n{_host_only(url)} is not PostgreSQL. Nothing to dump.")
        return

    # Owner only. The default umask would leave the directory 0755 and the
    # file 0644, and this holds student names, R numbers, emails and
    # password hashes. makedirs applies the umask to its mode, so the chmod
    # is what actually settles it, including for a directory that already
    # exists from an earlier run.
    out_dir = os.path.join(HERE, "ceremoni-backups")
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    os.chmod(out_dir, 0o700)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = os.path.join(out_dir, f"ceremoni-{stamp}.sql")
    # Created here, 0600, before pg_dump opens it, so there is no moment
    # where it exists readable by anyone else. O_EXCL also means a name
    # collision stops rather than overwriting an earlier backup.
    try:
        os.close(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        print(f"\n{out} already exists. Not overwriting it.")
        return

    env = dict(os.environ)
    env.update(
        PGHOST=parsed.host or "",
        PGPORT=str(parsed.port or 5432),
        PGUSER=parsed.username or "",
        PGPASSWORD=parsed.password or "",
        PGDATABASE=parsed.database or "postgres",
        # Verified, like every other connection this project makes.
        PGSSLMODE="verify-full",
    )
    # ca_file(), not the path directly: that is what checks the committed
    # certificate against its sha256 and honours DATABASE_CA_FILE. Reaching
    # past it would have left the backup trusting a certificate every other
    # connection in the project refuses.
    try:
        extra_ca = ca_file()
    except RuntimeError as e:
        print(f"\n{e}")
        return
    if extra_ca:
        env["PGSSLROOTCERT"] = extra_ca

    print(f"\n  from:  {parsed.host}:{parsed.port or 5432}/{parsed.database}")
    print(f"  to:    {out}")
    print("  TLS:   verify-full, using certs/supabase-ca.crt")
    print("\nRunning pg_dump. This reads everything, it changes nothing.")

    result = subprocess.run(
        [pg_dump, "--no-owner", "--no-privileges", "--file", out],
        env=env,
    )
    if result.returncode != 0:
        print("\n  pg_dump failed.")
        print("  If it complains about prepared statements or a transaction")
        print("  pooler, use the direct connection string instead of the")
        print("  pooler one: Supabase dashboard, Connect, Direct connection.")
        if os.path.exists(out):
            if os.path.getsize(out) == 0:
                os.remove(out)
            else:
                # A half written dump restores into a half populated
                # database, which is worse than having no backup, because it
                # looks like one.
                partial = out + ".partial"
                os.replace(out, partial)
                print(f"\n  What it did write is at {partial}.")
                print("  It is incomplete. Do not restore from it.")
        return

    size = os.path.getsize(out)
    print(f"\n  Wrote {size:,} bytes to {out}")
    print("  It contains student names, R numbers and emails. Keep it off the")
    print("  repository and off anywhere public.")
    print(f"\n  To restore into an empty database: psql <url> -f {out}")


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
        return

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
        return
    except Exception as e:
        print(f"\n  FAILED: {type(e).__name__}: {_redact(str(e), url)}")
        return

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

    # Checked once, here, rather than letting an unreadable url travel into
    # the alembic subprocess and surface as a traceback from importing
    # app.db, which is where it used to land.
    from app.dburl import normalize, parsed_url

    try:
        parsed_url(url)
    except RuntimeError as e:
        # Redacted as well as the message being url-free at source, because
        # this one is printed straight to a terminal.
        print(f"\n{_redact(str(e), url)}")
        sys.exit(1)
    url = normalize(url)

    # One paste covers the whole session. Asking again per action meant
    # taking a backup and then applying a migration were two runs and two
    # pastes, and only the second one being wrong is a confusing way to
    # find out that it was.
    while True:
        print()
        for key, (name, _, blurb) in ACTIONS.items():
            print(f"  {key}. {name:10} {blurb}")
        print("\nBlank to stop.")
        choice = input("  choice: ").strip()
        if choice not in ACTIONS:
            print("Stopped.")
            return

        name, args, _ = ACTIONS[choice]

        if name == "connect":
            _test_connection(url)
            continue

        if name == "backup":
            _backup(url)
            continue

        if name in WRITES:
            print(f"\n{name} against {_host_only(url)}.")
            if name == "stamp":
                print(f"This records the database as being at {BASELINE}, the")
                print("baseline. It writes only the alembic_version table and makes")
                print("no schema change. Follow it with option 4 to apply every")
                print("migration since.")
            else:
                print("This changes the schema. There is no backup on the Supabase")
                print("free plan, so take one with option 7 first if you want one.")
            print(f"\nType {name} to go ahead, anything else to stop.")
            if input("> ").strip().lower() != name:
                print("Stopped. Nothing was run.")
                continue

        env = dict(os.environ, DATABASE_URL=url)
        print()
        subprocess.run([ALEMBIC, *args], cwd=HERE, env=env)


if __name__ == "__main__":
    main()
