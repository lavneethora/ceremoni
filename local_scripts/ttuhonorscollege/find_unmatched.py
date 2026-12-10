"""Find form submissions that did not land on the roster, and recordings that
gave no pronunciation.

    python local_scripts/ttuhonorscollege/find_unmatched.py

Reads and prints, nothing else. The names it prints are on this screen only,
so do not paste them anywhere.

When the number of people who filled in the Form is bigger than the number of
students with a clip, it is one of two things: someone's submission became a
separate student who is not on the roster (their email and last name did not
match the Honors list), or their recording was received but gave no
pronunciation. This lists both.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio
import re

from sqlalchemy import select

from app.config import settings
from app.models import CeremonySession, Recording, SessionEntry, Student


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


def _words(name: str) -> set[str]:
    return set(re.split(r"[\s\-]+", (name or "").casefold())) - {""}


def _form_key(label: str) -> str:
    """The key of the Form a session collects from, as ceremony.yaml names it."""
    import yaml

    with open(os.path.join(_ROOT, "ceremony.yaml")) as f:
        config = yaml.safe_load(f)
    for event in config.get("events", []):
        for session in event.get("sessions", []):
            if session.get("label") == label and (session.get("form") or {}).get("key"):
                return session["form"]["key"]
    return "medallion"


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
            students = (await db.execute(select(
                Student.id, Student.typed_name, Student.email, Student.ms_form_response_id,
            ))).all()
            recordings = (await db.execute(select(
                Recording.student_id, Recording.ipa_representation, Recording.processing_status,
            ))).all()
            entries = (await db.execute(select(SessionEntry.session_id, SessionEntry.student_id))).all()
    except Exception as e:
        print(f"\nCould not read from {_host_only(url)}:\n  {type(e).__name__}: {redact(str(e), url)}")
        return
    finally:
        await engine.dispose()

    medallion = [s for s in sessions if "medallion" in s.label.lower()] or sessions
    if len(medallion) != 1:
        print("\nWhich session? Found: " + ", ".join(s.label for s in sessions))
        return
    session = medallion[0]
    on_roster = {e.student_id for e in entries if e.session_id == session.id}
    # Only this ceremony's own Form: the Demo Form's submissions carry another key
    key = _form_key(session.label)
    submitted = [s for s in students if (s.ms_form_response_id or "").startswith(key + ":")]
    by_id = {s.id: s for s in students}

    recs: dict[str, list] = {}
    for r in recordings:
        recs.setdefault(r.student_id, []).append(r)

    print(f"\nSession: {session.label}")
    print(f"{len(submitted)} students came from this ceremony's Form (\"{key}\"), {len(on_roster)} are on the roster")

    loose = [s for s in submitted if s.id not in on_roster]
    print(f"\n1. Submitted the Form but NOT on the roster: {len(loose)}")
    waiting = [by_id[i] for i in on_roster if not by_id[i].ms_form_response_id]
    for s in loose:
        print(f"\n   {s.typed_name}   <{s.email or 'no email'}>   response {s.ms_form_response_id}")
        near = [w for w in waiting if _words(w.typed_name) & _words(s.typed_name)]
        if near:
            print("   Roster places still waiting for a submission that share part of that name:")
            for w in near:
                print(f"      {w.typed_name}   <{w.email or 'no email'}>")
        else:
            print("   No roster place shares any part of that name.")

    broken = [
        by_id[i] for i in on_roster
        if i in recs and not any((r.ipa_representation or "").strip() for r in recs[i])
    ]
    print(f"\n2. On the roster with a recording that gave no pronunciation: {len(broken)}")
    for s in broken:
        status = ", ".join(sorted({r.processing_status for r in recs[s.id]}))
        print(f"   {s.typed_name}   <{s.email or 'no email'}>   status: {status}")

    if not loose and not broken:
        print("\nNothing unmatched. Everyone who submitted has a place and a pronunciation.")


if __name__ == "__main__":
    asyncio.run(main())
