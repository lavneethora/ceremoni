"""Report the duplicate and orphaned rows in a Ceremoni database.

    python check_duplicates.py

Reads and prints. It runs nothing but SELECTs, never commits and never
calls create_all, so it is safe to point at production while a ceremony is
running. Merging is a separate step, deliberately, because what to merge
depends on what this prints.

Most duplicates have one cause: a roster import created a stub student for
someone who had not filled the Form, and their later submission became a
second record instead of attaching to the stub. The record with the
recording is the one worth keeping, since the recording is the expensive
part, and it needs the stub's roster entry, honors level and major.

The connection string is asked for rather than read from a file, so it is
never written to disk, and it is never echoed or printed back.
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
import getpass
import re
from collections import defaultdict

from sqlalchemy import select

from app.config import settings
from app.dburl import normalize
from app.models import CeremonySession, Recording, SessionEntry, Student

# Same normalisation the roster importer matches on, so a group found here
# is a group it would also have found.
from app.services.roster_import import normalize_name, normalize_r_number


def _normalise(url: str) -> str:
    """Shared with the app, so a paste that confuses one confuses all of
    them in the same way and says the same thing about it."""
    from app.dburl import parsed_url

    if not url.strip().startswith("sqlite"):
        parsed_url(url)  # raises a RuntimeError that says what is wrong
    return normalize(url)


def _host_only(url: str) -> str:
    """The part of a connection string that is safe to print back."""
    return url.split("@")[-1] if "@" in url else url


def _short(student_id: str) -> str:
    return student_id[:8]


def _describe(s, rec_count: int, sessions: list[str]) -> str:
    bits = [f"  {_short(s.id)}  {s.typed_name!r}"]
    bits.append(f"R={s.r_number or '-'}")
    bits.append(f"email={s.email or '-'}")
    bits.append(f"response={s.ms_form_response_id or '-'}")
    bits.append(f"recordings={rec_count}")
    bits.append(f"sessions={', '.join(sessions) if sessions else 'none'}")
    return "  ".join(bits)


def form_key(s) -> str:
    """Which Form a record came from.

    An id written before Forms were named per session carries a bare number
    and belongs to the Form the environment still points at, which is what
    from_form() in forms_sync assumes too. So a bare "5" and "form1:5" are
    the same submission, while "medallion:1" is a different one.
    """
    rid = (s.ms_form_response_id or "").strip()
    return rid.split(":", 1)[0] if ":" in rid else settings.ms_form_key


# Email is deliberately not a merge key. The mock run used one placeholder
# address for everybody, so linking on it folds every student into a single
# group. Shared addresses are reported further down instead.
MERGE_KEYS = {
    "R number within one Form": lambda s: (
        f"{normalize_r_number(s.r_number)}|{form_key(s)}" if s.r_number else ""
    ),
    "response id": lambda s: (s.ms_form_response_id or "").strip(),
}


def _buckets(students: list, key) -> list[list]:
    found: dict[str, list] = defaultdict(list)
    for s in students:
        k = key(s)
        if k:
            found[k].append(s)
    return [group for group in found.values() if len(group) > 1]


def _link(students: list) -> list[list]:
    """One group per person per Form, not one per matching column.

    A duplicate usually matches on several columns at once, so keying each
    one separately reports the same person two or three times. Grouping is
    scoped to a single Form on purpose: somebody who submitted the original
    Form and the Medallion Form has two records that are both real, and
    folding them together would throw one submission away.
    """
    parent = {s.id: s.id for s in students}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for key in MERGE_KEYS.values():
        for group in _buckets(students, key):
            for s in group[1:]:
                union(group[0].id, s.id)

    # A roster stub carries no response id, so it belongs to no Form and the
    # key above cannot reach it. Link it to every submission with its R
    # number instead. If that spans two Forms the group ends up holding two
    # submissions, which review() refuses to merge, and refusing is right:
    # there is nothing in a stub that says which Form it answers to.
    submissions_by_r: dict[str, list] = defaultdict(list)
    for s in students:
        if s.r_number and (s.ms_form_response_id or "").strip():
            submissions_by_r[normalize_r_number(s.r_number)].append(s)
    for s in students:
        if s.r_number and not (s.ms_form_response_id or "").strip():
            for sub in submissions_by_r.get(normalize_r_number(s.r_number), []):
                union(s.id, sub.id)

    components: dict[str, list] = defaultdict(list)
    for s in students:
        components[find(s.id)].append(s)
    return [g for g in components.values() if len(g) > 1]


def _shared_keys(group: list) -> str:
    """Which columns actually link this group, for reading the output."""
    return ", ".join(
        name for name, key in MERGE_KEYS.items()
        if any(len(b) > 1 for b in _buckets(group, key))
    ) or "a chain of partial matches"


def submission(s) -> str:
    """Which Form submission a record came from, prefix differences aside.

    Audio cannot settle this. Every recording is saved under its own
    student id and recording id, so two copies of one submission never
    share a file and comparing urls proves nothing. The response id does
    settle it: a bare "5" and "form1:5" are both row 5 of the same
    workbook, which is one submission and therefore one piece of audio
    fetched twice.
    """
    rid = (s.ms_form_response_id or "").strip()
    if not rid:
        return ""
    row = rid.split(":", 1)[1] if ":" in rid else rid
    return f"{form_key(s)}:{row}"


def review(group: list, rec_counts: dict[str, int], session_labels: dict[str, list[str]]):
    """Which record of a group to keep, which to drop, and what to query.

    The plan assumed one record would be a roster stub with no recording,
    so the one with the recording simply won. Production is mostly a
    different case: every duplicate has its own recording, because the
    same submission was imported twice, once before response ids were
    scoped to a Form and once after. Both cases are handled, and they are
    told apart by whether a record carries a response id at all.

    A record with no response id came from a roster import, so it is a stub
    and never outranks a real submission. A blocker means the group is left
    alone rather than merged on a guess.
    """
    submissions = [s for s in group if (s.ms_form_response_id or "").strip()]
    stubs = [s for s in group if not (s.ms_form_response_id or "").strip()]

    def rank(s):
        return (
            # The recording is the only thing here that cannot be rebuilt.
            0 if rec_counts.get(s.id, 0) else 1,
            # A roster entry carries the honors level, the major and the
            # generated announcement, all of which move with it if needed.
            0 if session_labels.get(s.id) else 1,
            # A scoped id is the current one; a bare id predates scoping.
            0 if ":" in (s.ms_form_response_id or "") else 1,
            s.id,
        )

    # Only a submission can be kept when there is one, so a merge never
    # throws away the recording in favour of a stub.
    keeper = sorted(submissions or stubs, key=rank)[0]
    losers = [s for s in group if s.id != keeper.id]

    blockers = []
    distinct = {submission(s) for s in submissions}
    if len(distinct) > 1:
        blockers.append(
            "more than one submission to the same Form ("
            + ", ".join(sorted(distinct))
            + "), so these are different recordings and which to keep is a choice"
        )
    if len(stubs) > 1 and not submissions:
        blockers.append(f"{len(stubs)} roster rows and no submission, so nothing identifies a best record")

    return keeper, losers, blockers


def _report_groups(
    groups: list[list],
    rec_counts: dict[str, int],
    session_labels: dict[str, list[str]],
) -> int:
    clear = 0
    for group in sorted(groups, key=lambda g: g[0].typed_name.lower()):
        keeper, losers, blockers = review(group, rec_counts, session_labels)

        names = {s.typed_name for s in group}
        title = " / ".join(sorted(names))
        print(f"\n  {title}  ({len(group)} records, linked by {_shared_keys(group)})")
        if blockers:
            for b in blockers:
                print(f"  needs a human: {b}")
        else:
            clear += 1
            print(f"  keep {_short(keeper.id)}, drop {', '.join(_short(s.id) for s in losers)}")
        # Keeper first when there is one, so the row marked keep is never
        # printed below a row that is about to be deleted.
        for s in group if blockers else [keeper, *losers]:
            mark = "keep " if s.id == keeper.id and not blockers else "     "
            print(mark + _describe(s, rec_counts.get(s.id, 0), session_labels.get(s.id, [])))

    return clear


async def main() -> None:
    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        # getpass, because a pasted connection string carries the password.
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
    # Drop any query string: sslmode and pgbouncer are libpq options that
    # asyncpg rejects, and the SSL setting below covers what they asked for.
    url = url.split("?")[0]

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

    # Named columns rather than whole models on purpose. There are no
    # migrations, so a column the models have gained may not exist on a
    # table that was created before it. Asking for only what is printed
    # means a drifted column somewhere else cannot turn this report into
    # an error.
    try:
        async with Session() as db:
            await db.execute(select(Student.id).limit(1))
    except Exception as e:
        # A paused Supabase project and a wrong password look the same from
        # a traceback, so say which one it was and stop.
        await engine.dispose()
        print(f"\nCould not read from {_host_only(url)}:\n  {type(e).__name__}: {redact(str(e), url)}")
        print("\nIf the project is paused, restore it in the Supabase dashboard first.")
        return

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
                Recording.processing_status,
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
    finally:
        await engine.dispose()

    student_ids = {s.id for s in students}
    session_label = {c.id: c.label for c in sessions}

    rec_counts: dict[str, int] = defaultdict(int)
    for r in recordings:
        rec_counts[r.student_id] += 1

    session_labels: dict[str, list[str]] = defaultdict(list)
    for e in entries:
        session_labels[e.student_id].append(session_label.get(e.session_id, f"<gone {_short(e.session_id)}>"))

    print(
        f"\n{len(students)} students, {len(recordings)} recordings, "
        f"{len(entries)} roster entries, {len(sessions)} sessions"
    )

    print("\n" + "=" * 72)
    print("DUPLICATES")
    print("=" * 72)

    groups = _link(students)
    duplicated = sum(len(g) for g in groups)
    print(
        f"\n{len(groups)} group(s), {duplicated} records between them, "
        f"so {duplicated - len(groups)} rows more than there are people"
    )
    clear = _report_groups(groups, rec_counts, session_labels)

    # A shared name is worth seeing but is never a merge key on its own: two
    # people can have the same name, and the importer only falls back to a
    # name when nothing else matches. Only the ones no other column links,
    # since the rest are already above.
    # Which group each record ended up in, so "already covered above" means
    # the same group rather than merely somewhere in the list.
    group_of = {s.id: i for i, g in enumerate(groups) for s in g}

    def _already_covered(g: list) -> bool:
        ids = [group_of.get(s.id) for s in g]
        return ids[0] is not None and len(set(ids)) == 1

    by_name = [
        g for g in _buckets(students, lambda s: normalize_name(s.typed_name or ""))
        if not _already_covered(g)
    ]
    print(f"\n\nSame name, in different groups or none: {len(by_name)} group(s)")
    print("Not merged automatically. Two people can share a name.")
    for group in sorted(by_name, key=lambda g: g[0].typed_name.lower()):
        print(f"\n  {group[0].typed_name}  ({len(group)} records)")
        for s in group:
            print("     " + _describe(s, rec_counts.get(s.id, 0), session_labels.get(s.id, [])))

    # Email is not a merge key, so say what it would have done. One
    # placeholder address shared by the whole mock run is the reason: linking
    # on it put 23 different people in one group.
    email_groups = _buckets(students, lambda s: (s.email or "").strip().lower())
    shared = [g for g in email_groups if not _already_covered(g)]
    print(f"\n\nAddresses on records that are not in one group: {len(shared)}")
    for group in sorted(shared, key=lambda g: -len(g)):
        address = (group[0].email or "").strip().lower()
        people = len({group_of.get(s.id, s.id) for s in group})
        if len(group) > 4:
            print(f"\n  {address}  on {len(group)} records across {people} group(s)")
            print("  Looks like a placeholder, so not listed and not linked on.")
            continue
        print(f"\n  {address}  on {len(group)} records across {people} group(s)")
        for s in group:
            print("     " + _describe(s, rec_counts.get(s.id, 0), session_labels.get(s.id, [])))

    print("\n" + "=" * 72)
    print("OTHER THINGS WORTH KNOWING")
    print("=" * 72)

    # A response id written before Forms were named per session carries a bare
    # number, which collides with the same number from any other form.
    unscoped = [
        s for s in students
        if s.ms_form_response_id and not re.match(r"^[a-z0-9_]+:", s.ms_form_response_id)
    ]
    print(f"\nResponse ids with no form prefix: {len(unscoped)}")
    for s in sorted(unscoped, key=lambda s: s.typed_name.lower()):
        print(_describe(s, rec_counts.get(s.id, 0), session_labels.get(s.id, [])))

    many = [s for s in students if rec_counts.get(s.id, 0) > 1]
    print(f"\nStudents with more than one recording: {len(many)}")
    for s in sorted(many, key=lambda s: s.typed_name.lower()):
        print(_describe(s, rec_counts[s.id], session_labels.get(s.id, [])))

    lost_entries = [e for e in entries if e.student_id not in student_ids]
    print(f"\nRoster entries pointing at a student that is gone: {len(lost_entries)}")
    for e in lost_entries:
        print(f"  entry {_short(e.id)}  student {_short(e.student_id)}  session {session_label.get(e.session_id, '<gone>')}")

    lost_sessions = [e for e in entries if e.session_id not in session_label]
    print(f"\nRoster entries in a session that is gone: {len(lost_sessions)}")
    for e in lost_sessions:
        print(f"  entry {_short(e.id)}  session {_short(e.session_id)}  student {_short(e.student_id)}")

    lost_recordings = [r for r in recordings if r.student_id not in student_ids]
    print(f"\nRecordings pointing at a student that is gone: {len(lost_recordings)}")
    for r in lost_recordings:
        print(f"  recording {_short(r.id)}  student {_short(r.student_id)}  status {r.processing_status}")

    orphans = [s for s in students if not session_labels.get(s.id)]
    print(f"\nStudents on no session at all: {len(orphans)}")
    for s in sorted(orphans, key=lambda s: s.typed_name.lower()):
        print(_describe(s, rec_counts.get(s.id, 0), []))

    print("\n" + "=" * 72)
    print(f"{clear} of {len(groups)} duplicate group(s) have an unambiguous record")
    print("to keep. The rest are listed above with the reason they are not.")
    print("Nothing has been changed. The merge is a separate script.")
    print("=" * 72)


if __name__ == "__main__":
    asyncio.run(main())
