"""Change how one student's name is spelled and capitalised.

    python local_scripts/ceremoni/rename_student.py

Pick a student, type the name as it should be shown, check the before and
after, and confirm. Only the spelling changes. The recording, the roster
entry and the QR card are untouched, so a printed card still scans.

The announcement key includes the name, so the clip shows as Outdated
afterwards: click Generate announcements on the dashboard.

It asks for the production DATABASE_URL and never prints it. The names it
prints stay on this screen, so do not paste them anywhere.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio

from sqlalchemy import select

from app.config import settings
from app.models import Student


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


async def main() -> None:
    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        import getpass

        url = getpass.getpass("DATABASE_URL (not echoed): ").strip()
        if not url:
            print("Nothing to connect to.")
            return
        print(f"Database: {_host_only(url)}")

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.dburl import connect_args, normalize, redact

    url = url.split("?")[0]
    engine = create_async_engine(normalize(url), connect_args=connect_args(url), hide_parameters=True)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with Session() as db:
            while True:
                part = input("\nPart of the name to look for (Enter to finish): ").strip()
                if not part:
                    return
                found = (await db.execute(select(Student))).scalars().all()
                found = [s for s in found if part.casefold() in s.typed_name.casefold()]
                if not found:
                    print("  Nobody matched.")
                    continue
                for i, s in enumerate(found, start=1):
                    print(f"  {i}  {s.typed_name}   ({s.id[:8]})")
                pick = input("Which number? ").strip()
                if not pick.isdigit() or not 1 <= int(pick) <= len(found):
                    print("  Not one of those.")
                    continue
                student = found[int(pick) - 1]
                new = " ".join(input(f"New spelling for {student.typed_name}: ").split())
                if not new or new == student.typed_name:
                    print("  Nothing to change.")
                    continue
                print(f"\n  Was: {student.typed_name}\n  Now: {new}")
                if input("  Save? [y/N] ").strip().lower() != "y":
                    continue
                student.typed_name = new
                await db.commit()
                print("  Saved. Click Generate announcements on the dashboard.")
    except Exception as e:
        print(f"\n{type(e).__name__}: {redact(str(e), url)}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
