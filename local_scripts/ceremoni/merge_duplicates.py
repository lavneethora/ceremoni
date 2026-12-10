"""Merge the duplicate students that check_duplicates.py reports.

    python merge_duplicates.py

Prints exactly what it intends to do and does nothing until you type the
word merge. Local only, like the report, because it takes the production
connection string as a prompt.

The grouping and the choice of which record to keep both come from
check_duplicates, so the two cannot drift apart: whatever the report says
to keep is what this keeps.

Within a group the keeper takes any roster entry the losers hold and the
losers are deleted, with their recordings. Files in object storage are
never touched. A deleted recording row leaves its audio behind in the
bucket, which costs a few cents and is reversible; deleting the audio is
not, and the keeper may be pointing at the same file.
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

from sqlalchemy import delete, select, update

from app.models import CeremonySession, Recording, SessionEntry, Student

from check_duplicates import _host_only, _link, _normalise, _short, review


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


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
                Student.college,
            ))).all()
            recordings =(await db.execute(select(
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
                SessionEntry.honors_level,
                SessionEntry.major,
                SessionEntry.major_2,
                SessionEntry.announce_order,
                SessionEntry.announcement_key,
                SessionEntry.announcement_audio_path,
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

    entries_by_student: dict[str, list] = {}
    session_labels: dict[str, list[str]] = {}
    for e in entries:
        entries_by_student.setdefault(e.student_id, []).append(e)
        session_labels.setdefault(e.student_id, []).append(
            session_label.get(e.session_id, f"<gone {_short(e.session_id)}>")
        )

    groups = _link(students)
    print(f"\n{len(students)} students, {len(groups)} duplicate group(s)")

    # What to do, worked out and printed before anything is written.
    INHERITED = ("honors_level", "major", "major_2", "announce_order", "announcement_key", "announcement_audio_path")
    # The college is on the student, not the roster entry, so it would go
    # with a deleted roster record. The roster's college is the one that is
    # announced, so the record kept takes it.
    set_college: list[tuple[str, str, str]] = []         # keeper id, college, name
    move_entries: list[tuple[str, str, str]] = []        # entry id, to student, label
    fill_entries: list[tuple[str, dict, str]] = []       # keeper entry id, values, why
    drop_entries: list[tuple[str, str]] = []             # entry id, why
    drop_recordings: list[str] = []
    drop_students: list[tuple[str, str, str]] = []       # id, name, response id
    orphaned_audio: list[str] = []
    skipped: list[tuple[list, list[str]]] = []

    for group in sorted(groups, key=lambda g: g[0].typed_name.lower()):
        keeper, losers, blockers = review(group, rec_counts, session_labels)
        if blockers:
            skipped.append((group, blockers))
            continue

        keeper_entries = {e.session_id: e for e in entries_by_student.get(keeper.id, [])}

        for loser in losers:
            for e in entries_by_student.get(loser.id, []):
                label = session_label.get(e.session_id, f"<gone {_short(e.session_id)}>")
                mine = keeper_entries.get(e.session_id)
                if mine is None:
                    # The roster entry moves intact, which is how a stub's
                    # honors level, majors and announce order reach the record kept.
                    move_entries.append((e.id, keeper.id, label))
                    keeper_entries[e.session_id] = e
                    continue
                # Both are on this session, so one entry has to go. Anything
                # the surviving entry has not got is taken from the other
                # first, rather than quietly lost with it.
                takes = {
                    f: getattr(e, f) for f in INHERITED
                    if getattr(mine, f) is None and getattr(e, f) is not None
                }
                if takes:
                    fill_entries.append((mine.id, takes, f"{label}: {', '.join(sorted(takes))}"))
                drop_entries.append((e.id, f"{label}, where the record kept is already on the roster"))

            for r in recs_by_student.get(loser.id, []):
                drop_recordings.append(r.id)
                for u in (r.original_audio_url, r.cleaned_audio_url, r.generated_audio_url):
                    if u:
                        orphaned_audio.append(u)

            if (
                not (loser.ms_form_response_id or "").strip()
                and (loser.college or "").strip()
                and loser.college != keeper.college
            ):
                set_college.append((keeper.id, loser.college, keeper.typed_name))

            drop_students.append((loser.id, loser.typed_name, loser.ms_form_response_id or "-"))

        print(f"\n  {keeper.typed_name}")
        print(f"    keep  {_short(keeper.id)}  response={keeper.ms_form_response_id or '-'}"
              f"  sessions={', '.join(session_labels.get(keeper.id, [])) or 'none'}")
        for loser in losers:
            print(f"    drop  {_short(loser.id)}  response={loser.ms_form_response_id or '-'}"
                  f"  sessions={', '.join(session_labels.get(loser.id, [])) or 'none'}")

    if skipped:
        print(f"\n\nLeaving {_plural(len(skipped), 'group', 'groups')} alone:")
        for group, blockers in skipped:
            print(f"\n  {group[0].typed_name}")
            for b in blockers:
                print(f"    {b}")

    print("\n" + "=" * 72)
    if not drop_students:
        print("Nothing to merge.")
        await engine.dispose()
        return

    print(f"Delete   {_plural(len(drop_students), 'student record', 'student records')}")
    print(f"Delete   {_plural(len(drop_recordings), 'recording row', 'recording rows')}")
    print(f"Move     {_plural(len(move_entries), 'roster entry', 'roster entries')} to the record being kept")
    filled_fields = sum(len(v) for _, v, _ in fill_entries)
    print(f"Fill     {_plural(filled_fields, 'blank field', 'blank fields')}"
          f" across {_plural(len(fill_entries), 'kept roster entry', 'kept roster entries')}")
    print(f"Delete   {_plural(len(drop_entries), 'duplicate roster entry', 'duplicate roster entries')}")
    print(f"Leaves   {len(students) - len(drop_students)} students")
    print(f"\n{_plural(len(orphaned_audio), 'audio file', 'audio files')} in storage stop being referenced.")
    print("They are NOT deleted. Nothing in this script touches the bucket.")
    print("=" * 72)

    if move_entries:
        print("\nRoster entries that move:")
        for entry_id, to_student, label in move_entries:
            print(f"  {_short(entry_id)}  to {_short(to_student)}  on {label}")
    if fill_entries:
        print("\nFields taken from the entry being removed:")
        for entry_id, _, why in fill_entries:
            print(f"  {_short(entry_id)}  {why}")
    if set_college:
        print("\nCollege taken from the roster record:")
        for student_id, college, name in set_college:
            print(f"  {_short(student_id)}  {name}: {college}")
    if drop_entries:
        print("\nRoster entries that go:")
        for entry_id, why in drop_entries:
            print(f"  {_short(entry_id)}  {why}")

    print("\nType merge to apply, anything else to stop.")
    if input("> ").strip().lower() != "merge":
        print("Stopped. Nothing was changed.")
        await engine.dispose()
        return

    # One transaction: a half-finished merge is worse than none, because the
    # report would then describe something that no longer exists.
    async with Session() as db:
        # Remove the duplicate entries before copying anything off them. A
        # announce order is unique per session, so taking it while the entry that
        # holds it is still there breaks the constraint and rolls the whole
        # merge back. The values were read into the plan already.
        if drop_entries:
            await db.execute(
                delete(SessionEntry).where(SessionEntry.id.in_([e for e, _ in drop_entries]))
            )
        for entry_id, values, _ in fill_entries:
            await db.execute(
                update(SessionEntry).where(SessionEntry.id == entry_id).values(**values)
            )
        for entry_id, to_student, _ in move_entries:
            await db.execute(
                update(SessionEntry).where(SessionEntry.id == entry_id).values(student_id=to_student)
            )
        for student_id, college, _ in set_college:
            await db.execute(update(Student).where(Student.id == student_id).values(college=college))
        if drop_recordings:
            await db.execute(delete(Recording).where(Recording.id.in_(drop_recordings)))
        # Entries belonging to a student being deleted go too. ON DELETE
        # CASCADE is declared, but SQLite does not enforce it unless foreign
        # keys are switched on, so do it explicitly rather than rely on it.
        losing_ids = [sid for sid, _, _ in drop_students]
        await db.execute(delete(SessionEntry).where(SessionEntry.student_id.in_(losing_ids)))
        await db.execute(delete(Student).where(Student.id.in_(losing_ids)))
        await db.commit()

    async with Session() as db:
        left = (await db.execute(select(
            Student.id,
            Student.typed_name,
            Student.r_number,
            Student.email,
            Student.ms_form_response_id,
        ))).all()
        rec_left = (await db.execute(select(Recording.id))).all()
        ent_left = (await db.execute(select(SessionEntry.id))).all()

    await engine.dispose()

    remaining = _link(left)
    print(f"\nDone. {len(left)} students, {len(rec_left)} recordings, {len(ent_left)} roster entries.")
    print(f"{len(remaining)} duplicate group(s) left"
          + (" (the ones listed above as needing a human)." if remaining else "."))

    if orphaned_audio:
        # .csv because .gitignore already covers that, so a list of storage
        # paths cannot end up committed to a public repo by accident.
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "orphaned_audio.csv")
        with open(path, "w") as fh:
            fh.write("storage_path\n" + "\n".join(orphaned_audio) + "\n")
        print(f"\nThe {len(orphaned_audio)} now-unreferenced audio paths are listed in")
        print(f"{path}, in case the bucket is ever tidied up. Nothing was deleted from it.")


if __name__ == "__main__":
    if not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_duplicates.py")):
        sys.exit("check_duplicates.py has to be in the same folder: this reuses its grouping.")
    asyncio.run(main())
