"""Delete the student records that came from one Form.

    python delete_form_records.py

For when a Form's responses have been deleted in Microsoft Forms and the
records they created are left behind. Those records still hold their
response ids, so if Forms restarts numbering the next real submission can
collide with a stale id: sync matches a workbook row to a student by
response id, and would either skip that student or attach their recording
to whoever held the id before.

Local only, like the other two. Prints what it will remove and does
nothing until you type delete. Nothing is removed from object storage; the
paths that stop being referenced are written to a csv instead.
"""

import os
import sys

# These tools read .env and the sqlite database by relative path, and the
# project root is where those are. Moving to it means the script behaves the
# same whichever directory it is started from: run from here instead, .env
# is not found, Supabase config silently vanishes and the storage backend
# quietly becomes the local disk.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio

from sqlalchemy import delete, select

from app.models import CeremonySession, Recording, SessionEntry, Student

from check_duplicates import _describe, _host_only, _normalise, _short, form_key


async def main() -> None:
    from app.config import settings

    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        import getpass

        url = getpass.getpass("DATABASE_URL (not echoed): ").strip()
        if not url:
            print("Nothing to connect to.")
            return
        print(f"Database: {_host_only(url)}")

    try:
        url = _normalise(url)
    except RuntimeError as e:
        print(f"\n{e}")
        return

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.dburl import connect_args, normalize, redact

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

    try:
        async with Session() as db:
            students = (await db.execute(select(
                Student.id,
                Student.typed_name,
                Student.r_number,
                Student.email,
                Student.ms_form_response_id,
            ))).all()
            recordings = (await db.execute(select(
                Recording.id,
                Recording.student_id,
                Recording.original_audio_url,
                Recording.cleaned_audio_url,
                Recording.generated_audio_url,
            ))).all()
            entries = (await db.execute(select(
                SessionEntry.id,
                SessionEntry.session_id,
                SessionEntry.student_id,
            ))).all()
            sessions = (await db.execute(select(
                CeremonySession.id,
                CeremonySession.label,
            ))).all()
    except Exception as e:
        await engine.dispose()
        print(f"\nCould not read from {_host_only(url)}:\n  {type(e).__name__}: {redact(str(e), url)}")
        return

    session_label = {c.id: c.label for c in sessions}
    rec_counts: dict[str, int] = {}
    recs_by_student: dict[str, list] = {}
    for r in recordings:
        rec_counts[r.student_id] = rec_counts.get(r.student_id, 0) + 1
        recs_by_student.setdefault(r.student_id, []).append(r)

    session_labels: dict[str, list[str]] = {}
    entries_by_student: dict[str, list] = {}
    for e in entries:
        entries_by_student.setdefault(e.student_id, []).append(e)
        session_labels.setdefault(e.student_id, []).append(
            session_label.get(e.session_id, f"<gone {_short(e.session_id)}>")
        )

    # Only records that came from a Form. A roster stub has no response id
    # and belongs to whoever imported the roster, not to a Form.
    from_forms = [s for s in students if (s.ms_form_response_id or "").strip()]
    by_key: dict[str, list] = {}
    for s in from_forms:
        by_key.setdefault(form_key(s), []).append(s)

    if not by_key:
        print("\nNo records came from a Form.")
        await engine.dispose()
        return

    print(f"\n{len(students)} students. Records by Form:")
    for key in sorted(by_key):
        rostered = sum(1 for s in by_key[key] if session_labels.get(s.id))
        print(f"  {key:12} {len(by_key[key]):3} record(s), {rostered} on a roster")
    print("\n  (a bare response id counts as "
          f"{settings.ms_form_key}, which is the Form the environment points at)")

    print("\nWhich Form's records should go? Blank to stop.")
    key = input("  form key: ").strip()
    if not key:
        print("Stopped. Nothing was changed.")
        await engine.dispose()
        return
    if key not in by_key:
        print(f"No records from {key!r}. Nothing was changed.")
        await engine.dispose()
        return

    doomed = by_key[key]
    orphaned_audio = [
        u
        for s in doomed
        for r in recs_by_student.get(s.id, [])
        for u in (r.original_audio_url, r.cleaned_audio_url, r.generated_audio_url)
        if u
    ]
    rec_ids = [r.id for s in doomed for r in recs_by_student.get(s.id, [])]
    entry_ids = [e.id for s in doomed for e in entries_by_student.get(s.id, [])]

    print(f"\nFrom Form {key!r}:")
    for s in sorted(doomed, key=lambda s: s.typed_name.lower()):
        print(_describe(s, rec_counts.get(s.id, 0), session_labels.get(s.id, [])))

    print("\n" + "=" * 72)
    print(f"Delete   {len(doomed)} student record(s)")
    print(f"Delete   {len(rec_ids)} recording row(s)")
    print(f"Delete   {len(entry_ids)} roster entry(s)")
    print(f"Leaves   {len(students) - len(doomed)} students")
    print(f"\n{len(orphaned_audio)} audio file(s) in storage stop being referenced.")
    print("They are NOT deleted. Nothing in this script touches the bucket.")
    if entry_ids:
        print("\nSome of these are on a roster, so check that is what you want:")
        for s in doomed:
            if session_labels.get(s.id):
                print(f"  {_short(s.id)}  {s.typed_name}  on {', '.join(session_labels[s.id])}")
    print("=" * 72)
    print("\nThis cannot be undone. Type delete to apply, anything else to stop.")
    if input("> ").strip().lower() != "delete":
        print("Stopped. Nothing was changed.")
        await engine.dispose()
        return

    doomed_ids = [s.id for s in doomed]
    async with Session() as db:
        if entry_ids:
            await db.execute(delete(SessionEntry).where(SessionEntry.id.in_(entry_ids)))
        if rec_ids:
            await db.execute(delete(Recording).where(Recording.id.in_(rec_ids)))
        # Belt and braces: SQLite only honours ON DELETE CASCADE when foreign
        # keys are switched on, so anything still pointing here goes by hand.
        await db.execute(delete(SessionEntry).where(SessionEntry.student_id.in_(doomed_ids)))
        await db.execute(delete(Recording).where(Recording.student_id.in_(doomed_ids)))
        await db.execute(delete(Student).where(Student.id.in_(doomed_ids)))
        await db.commit()

    async with Session() as db:
        left = (await db.execute(select(Student.id))).all()
        left_from_key = (await db.execute(
            select(Student.id).where(Student.ms_form_response_id.like(f"{key}:%"))
        )).all()

    await engine.dispose()
    print(f"\nDone. {len(left)} students, {len(left_from_key)} still carrying a {key}: id.")

    if orphaned_audio:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "orphaned_audio.csv")
        with open(path, "w") as fh:
            fh.write("storage_path\n" + "\n".join(orphaned_audio) + "\n")
        print(f"\nThe {len(orphaned_audio)} now-unreferenced audio paths are in")
        print(f"{path}. Nothing was deleted from the bucket.")


if __name__ == "__main__":
    asyncio.run(main())
