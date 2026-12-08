"""Compare the major a student typed on the Form against the one the
Honors College's roster gave for them.

    python local_scripts/ttuhonorscollege/check_majors.py

Reads and prints, nothing else. The two values live in different places:
Student.major is what the student typed, SessionEntry.major and major_2 are
what the roster said, and the announcement uses the roster's whenever it has
any (effective_major in app/services/announcements.py). So a disagreement is
silent: the clip says the roster's major and nobody finds out the student
wrote something else.

A double major on the roster is compared as the one phrase the announcement
will actually say, "X and Y".

Only exact disagreements are worth a human's time, so answers that differ
in ways that do not matter are sorted out of the way rather than listed:
casing, spacing, punctuation, a degree suffix like ", B.S.", and one
answer being a longer form of the other.
"""

import os
import sys

# These tools read .env and the sqlite database by relative path, and the
# project root is where those are. Moving to it means the script behaves
# the same whichever directory it is started from.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio  # noqa: E402
import getpass  # noqa: E402
import re  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.dburl import connect_args, normalize, parsed_url, redact  # noqa: E402
from app.models import CeremonySession, SessionEntry, Student  # noqa: E402

# A degree named alongside the subject is not a different answer to the
# same question, so it is removed before comparing. Matched as a whole
# phrase at the front or an abbreviation at the end, never word by word:
# dropping "science" wherever it appears turns Computer Science into
# Computer, and then Computer Engineering looks like a longer form of it.
DEGREE_PREFIX = re.compile(r"^(?:bachelor|master)s?\s+of\s+\w+\s+in\s+")
DEGREE_SUFFIX = re.compile(
    r"[\s,(\[]+"
    r"(?:b\.?s\.?e?|b\.?a|b\.?b\.?a|b\.?f\.?a|b\.?sc|m\.?s|m\.?a|m\.?b\.?a|ph\.?d)"
    r"\.?[)\]]?\s*$"
)


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


def normalise_major(value: str) -> str:
    """Lowercased, degree wrapper gone, punctuation gone, words sorted.

    Sorting the words means "Mathematics and Physics" and "Physics and
    Mathematics" come out the same, which they are.
    """
    text = " ".join((value or "").lower().split())
    text = DEGREE_PREFIX.sub("", text)
    while True:
        stripped = DEGREE_SUFFIX.sub("", text)
        if stripped == text:
            break
        text = stripped
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return " ".join(sorted(w for w in text.split() if w and w != "and"))


def compare(roster: str | None, typed: str | None) -> tuple[str, str]:
    """(verdict, why). Verdict is one of: same, close, one-sided, differs."""
    r, t = normalise_major(roster or ""), normalise_major(typed or "")

    if not (roster or "").strip() and not (typed or "").strip():
        return "one-sided", "neither side has a major"
    if not (roster or "").strip():
        return "one-sided", "only the student answered"
    if not (typed or "").strip():
        return "one-sided", "only the roster has one"

    if r == t:
        return "same", ""

    rw, tw = set(r.split()), set(t.split())
    if rw <= tw or tw <= rw:
        return "close", "one is a longer form of the other"
    if r in t or t in r:
        return "close", "one contains the other"

    return "differs", "no words in common" if not (rw & tw) else "partly overlapping"


async def main() -> None:
    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        url = getpass.getpass("DATABASE_URL (not echoed): ").strip()
        if not url:
            print("Nothing to connect to.")
            return
        print(f"Database: {_host_only(url)}")

    try:
        parsed_url(url)
    except RuntimeError as e:
        print(f"\n{redact(str(e), url)}")
        return

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(
        normalize(url), connect_args=connect_args(url), hide_parameters=True
    )
    # expire_on_commit=False, as app/db.py has: otherwise reading any
    # attribute after a commit reloads the row, and a lazy load there
    # is IO where asyncio cannot do it, which raises MissingGreenlet.
    Session = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with Session() as db:
            rows = (
                await db.execute(
                    select(
                        CeremonySession.label,
                        Student.typed_name,
                        Student.r_number,
                        SessionEntry.major,
                        SessionEntry.major_2,
                        Student.major,
                    )
                    .join(SessionEntry, SessionEntry.student_id == Student.id)
                    .join(CeremonySession, CeremonySession.id == SessionEntry.session_id)
                    .order_by(CeremonySession.label, Student.typed_name)
                )
            ).all()
    except Exception as e:
        print(f"\nCould not read from {_host_only(url)}:\n  {type(e).__name__}: {redact(str(e), url)}")
        return
    finally:
        await engine.dispose()

    if not rows:
        print("\nNo students on any roster. Import one first.")
        return

    def roster_major(row) -> str:
        """The roster's majors as the announcement will say them."""
        return " and ".join(m.strip() for m in (row[3], row[4]) if m and m.strip())

    buckets: dict[str, list] = {"differs": [], "one-sided": [], "close": [], "same": []}
    for row in rows:
        verdict, why = compare(roster_major(row), row[5])
        buckets[verdict].append((row, why))

    print(f"\n{len(rows)} students on a roster")
    print(f"  {len(buckets['same']):4} agree")
    print(f"  {len(buckets['close']):4} agree once a degree suffix or a longer form is allowed for")
    print(f"  {len(buckets['one-sided']):4} have a major on only one side")
    print(f"  {len(buckets['differs']):4} disagree")

    def show(title: str, items: list, note: str) -> None:
        if not items:
            return
        print("\n" + "=" * 72)
        print(title)
        print(note)
        print("=" * 72)
        for row, why in items:
            label, name, r_number, typed = row[0], row[1], row[2], row[5]
            roster = roster_major(row)
            print(f"\n  {name}   R={r_number or '-'}   [{label}]")
            print(f"    roster says:  {roster or '(nothing)'}")
            print(f"    student says: {typed or '(nothing)'}")
            if why:
                print(f"    {why}")
            print(f"    announced as: {roster or typed or '(nothing, so no clip is made)'}")

    show(
        "DISAGREE",
        buckets["differs"],
        "The clip says the roster's major. Check which is right before the day.",
    )
    show(
        "ONLY ONE SIDE",
        buckets["one-sided"],
        "A student with neither gets no clip at all, because the Medallion\n"
        "session requires a major.",
    )
    show(
        "CLOSE ENOUGH, SHOWN SO YOU CAN DISAGREE",
        buckets["close"],
        "Treated as agreeing. Listed in case one of them is not.",
    )

    print("\n" + "=" * 72)
    print("Nothing was changed. Fix a wrong major in the Honors College's CSV")
    print("and import it again, or on the Form and sync, then regenerate.")
    print("=" * 72)


if __name__ == "__main__":
    asyncio.run(main())
