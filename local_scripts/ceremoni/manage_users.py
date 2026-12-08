"""Create, list, rename-by-replacing and delete the accounts that sign in
with a username and password.

Deliberately a script rather than a page: there will be two or three of these
and no reason to put account creation on the public internet.

    python manage_users.py

Reads DATABASE_URL from the environment or .env, or asks. Nothing is written
to disk, and the password is never echoed.
"""

import asyncio
import getpass
import os
import sys

from sqlalchemy import select

# These tools read .env and write beside the project, and the project root
# is where those belong. Moving to it means the script behaves the same
# whichever directory it is started from.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

from app.auth import hash_password
from app.models import ROLES, ROLE_READER, User


def _normalise(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


async def main() -> None:
    from app.config import settings

    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {url.split('@')[-1] if '@' in url else url}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        url = _normalise(input("DATABASE_URL: ").strip())

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.dburl import connect_args, normalize

    # The shared settings: TLS verified against the pinned Supabase CA,
    # and the pooler's statement cache off. This was a copy here that
    # said ssl="require", which encrypts without checking who answers.
    engine = create_async_engine(
        normalize(url), connect_args=connect_args(url), hide_parameters=True
    )
    # expire_on_commit=False, as app/db.py has: otherwise reading any
    # attribute after a commit reloads the row, and a lazy load there
    # is IO where asyncio cannot do it, which raises MissingGreenlet.
    Session = async_sessionmaker(engine, expire_on_commit=False)

    from app.db import Base

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with Session() as db:
        existing = (await db.execute(select(User).order_by(User.username))).scalars().all()
        print(f"\n{len(existing)} account(s):")
        for u in existing:
            print(f"  {u.username:20} {u.role}")

        print("\nUsername to add, or an existing one to give a new password.")
        print("Blank to stop.")
        username = input("  username: ").strip().lower()
        if not username:
            await engine.dispose()
            return

        account = next((u for u in existing if u.username == username), None)

        role = account.role if account else None
        if account:
            shown = account.display_name or account.username
            print(f"  '{username}' exists as {account.role}, shown as {shown!r}.")
            print("    p  give it a new password")
            print("    n  change the name shown on screen")
            print("    d  delete it")
            choice = input("  choose [p]: ").strip().lower() or "p"
            if choice == "d":
                # Typed again rather than a yes, because a yes is easy to
                # give to the wrong line.
                if input(f"  type '{username}' again to delete it: ").strip().lower() != username:
                    print("  That did not match. Nothing changed.")
                    await engine.dispose()
                    return
                await db.delete(account)
                await db.commit()
                print(f"\n  Deleted {username}.")
                print("  Anyone signed in as it is signed out on their next")
                print("  request: the account is checked every time now.")
                await engine.dispose()
                return
            if choice == "n":
                # Only the display name, so nobody is signed out for it.
                name = input(f"  shown as [{shown}]: ").strip()
                account.display_name = name or None
                # Read before the commit, not after, so the message does not
                # depend on the row still being loaded.
                now_shown = account.display_name or username
                await db.commit()
                print(f"\n  {username} is now shown as {now_shown!r}.")
                await engine.dispose()
                return
            if choice != "p":
                print("  Nothing changed.")
                await engine.dispose()
                return
            print("  Setting a new password.")
        else:
            print(f"  role {ROLES}")
            role = input(f"  role [{ROLE_READER}]: ").strip().lower() or ROLE_READER
            if role not in ROLES:
                print(f"  '{role}' is not a role. Nothing changed.")
                await engine.dispose()
                return
            # The username is a login. This is what goes in the corner of
            # the page, so it can be "Texas Tech Honors College".
            display_name = input(f"  shown on screen [{username}]: ").strip() or None

        password = getpass.getpass("  password (hidden): ")
        if len(password) < 12:
            print("  Too short. Use at least 12 characters. Nothing changed.")
            await engine.dispose()
            return
        if getpass.getpass("  again: ") != password:
            print("  They do not match. Nothing changed.")
            await engine.dispose()
            return

        if account:
            account.password_hash = hash_password(password)
            # Ends every session that signed in with the old password. A
            # session carries the version it signed in with, so raising this
            # makes the ones already out there stop matching.
            account.password_version += 1
            await db.commit()
            # Whoever forgot the password has usually been guessing at it, and
            # the throttle does not know the password changed.
            print(f"\n  New password set for {username}.")
            print("  Anyone signed in as it is signed out on their next request.")
            print("  If sign-in was being refused, that was the fifteen minute")
            print("  lockout from wrong guesses. It clears on its own, or")
            print("  immediately if the server restarts.")
        else:
            db.add(User(
                username=username,
                password_hash=hash_password(password),
                role=role,
                display_name=display_name,
            ))
            await db.commit()
            print(f"\n  Created {username} as {role}.")

    await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped, nothing changed.")
        sys.exit(1)
