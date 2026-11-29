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

ACTIONS = {
    "1": ("current", ["current", "--verbose"],
          "Which revision this database is at"),
    "2": ("history", ["history", "--indicate-current"],
          "Every revision, marking where this database is"),
    "3": ("check", ["check"],
          "Compare the database against the models and report any drift"),
    "4": ("upgrade", ["upgrade", "head"],
          "Apply every migration not yet applied. THIS CHANGES THE SCHEMA"),
    "5": ("stamp", ["stamp", "head"],
          "Record the database as being at the latest revision WITHOUT running"
          " any migration. For a database create_all already built"),
    "6": ("downgrade", ["downgrade", "-1"],
          "Undo the most recent migration. THIS CHANGES THE SCHEMA"),
}

WRITES = {"upgrade", "stamp", "downgrade"}


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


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

    if name in WRITES:
        print(f"\n{name} against {_host_only(url)}.")
        if name == "stamp":
            print("This writes only the alembic_version table. No schema change.")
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
