"""Join a form submission to the student's roster place, by hand.

    python local_scripts/ceremoni/link_submission.py

For a submission that sync could not match to the roster, because the name,
email and R number typed on the form share nothing with the roster's. Pick
the submission, pick the roster place, check both, type link.

The recording and the form response move onto the roster record, and the
separate record the submission made is deleted. The roster record keeps its
own name, majors, honors level and college, which are the ones announced.
Nothing in storage is touched.

Afterwards click Generate announcements on the dashboard.

It asks for the production DATABASE_URL and never prints it. The names it
prints stay on this screen, so do not paste them anywhere.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio

from sqlalchemy import delete, select, update

from app.config import settings
from app.models import CeremonySession, Recording, SessionEntry, Student


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


def _pick(rows: list, label: str):
    """One of rows, chosen by typing part of a name and then a number."""
    while True:
        part = input(f"\nPart of the {label}'s name (Enter to stop): ").strip()
        if not part:
            return None
        found = [s for s in rows if part.casefold() in s.typed_name.casefold()]
        if not found:
            print("  Nobody matched.")
            continue
        for i, s in enumerate(found, start=1):
            print(f"  {i}  {s.typed_name}   <{s.email or '-'}>   ({s.id[:8]})")
        pick = input("Which number? ").strip()
        if pick.isdigit() and 1 <= int(pick) <= len(found):
            return found[int(pick) - 1]
        print("  Not one of those.")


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
            sessions = (await db.execute(select(CeremonySession.id, CeremonySession.label))).all()
            medallion = [s for s in sessions if "medallion" in s.label.lower()]
            if len(medallion) != 1:
                print("Which session? Found: " + ", ".join(s.label for s in sessions))
                return
            session_id = medallion[0].id

            students = (await db.execute(select(Student))).scalars().all()
            on_any = set((await db.execute(select(SessionEntry.student_id))).scalars().all())
            on_medallion = set((await db.execute(
                select(SessionEntry.student_id).where(SessionEntry.session_id == session_id)
            )).scalars().all())
            with_recording = set((await db.execute(select(Recording.student_id))).scalars().all())

            # A submission on no session, and a roster place with no recording
            loose = [s for s in students if s.id not in on_any and (s.ms_form_response_id or "").strip()]
            places = [s for s in students if s.id in on_medallion and s.id not in with_recording]
            print(f"\n{len(loose)} submissions on no session, "
                  f"{len(places)} roster places on {medallion[0].label} with no recording.")

            submission = _pick(loose, "submission")
            if submission is None:
                return
            place = _pick(places, "roster place")
            if place is None:
                return

            print(f"\n  Submission:   {submission.typed_name}   <{submission.email or '-'}>   "
                  f"response {submission.ms_form_response_id}")
            print(f"  Roster place: {place.typed_name}   <{place.email or '-'}>   "
                  f"{place.college or 'no college'}")
            print("\n  The recording moves to the roster place and keeps the roster's name.")
            if input("  Type link to do it, anything else to stop: ").strip().lower() != "link":
                print("  Stopped. Nothing was changed.")
                return

            response_id = submission.ms_form_response_id
            # One transaction, so it either all happens or none of it does
            await db.execute(
                update(Recording).where(Recording.student_id == submission.id).values(student_id=place.id)
            )
            await db.execute(
                update(Student).where(Student.id == submission.id).values(ms_form_response_id=None)
            )
            await db.flush()
            values = {"ms_form_response_id": response_id}
            if not (place.r_number or "").strip() and (submission.r_number or "").strip():
                values["r_number"] = submission.r_number
            await db.execute(update(Student).where(Student.id == place.id).values(**values))
            await db.execute(delete(SessionEntry).where(SessionEntry.student_id == submission.id))
            await db.execute(delete(Student).where(Student.id == submission.id))
            await db.commit()
            print(f"  Linked. {place.typed_name} now has the recording. Click Generate announcements.")
    except Exception as e:
        print(f"\n{type(e).__name__}: {redact(str(e), url)}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
