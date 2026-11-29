"""
Allocating the order students are announced in.

SessionEntry.seat_position holds it, and the name is a leftover: this began
as assigned seating, where a student's seat decided when they were read
out. No ceremony uses assigned seats any more. Scanning a card at the
stage appends the next number, so the order is the order they arrive.

Numbers are only ever appended, so one already given out never changes.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SessionEntry

MAX_APPEND_ATTEMPTS = 5


class SeatingConflict(Exception):
    """The request cannot be applied to the current seating."""


async def _entry_for(db: AsyncSession, session_id: str, student_id: str) -> SessionEntry | None:
    result = await db.execute(
        select(SessionEntry).where(
            SessionEntry.session_id == session_id, SessionEntry.student_id == student_id
        )
    )
    return result.scalar_one_or_none()


async def _next_position(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        select(SessionEntry.seat_position)
        .where(SessionEntry.session_id == session_id, SessionEntry.seat_position.is_not(None))
        .order_by(SessionEntry.seat_position.desc())
        .limit(1)
    )
    return (result.scalar_one_or_none() or 0) + 1


async def _entry(db: AsyncSession, session_id: str, student_id: str) -> SessionEntry:
    """The student's roster entry. Raises LookupError if they have none.

    It used to create one for a college based session, where a student
    belonged by their college rather than by being on a roster. Scanning is
    the only caller now and it refuses a session without a roster before
    reaching here, so that branch was unreachable.
    """
    entry = await _entry_for(db, session_id, student_id)
    if entry is None:
        raise LookupError("Student is not on this session's roster")
    return entry


async def seat_student(db: AsyncSession, session_id: str, student_id: str) -> tuple[SessionEntry, bool]:
    """Seat a student at the end of the line. Returns (entry, newly_seated).

    Seating someone who already has a seat changes nothing, so a double tap is harmless.
    Two ushers seating at the same moment may pick the same number, so the unique
    constraint decides and the loser retries with a fresh number.
    """
    for _ in range(MAX_APPEND_ATTEMPTS):
        entry = await _entry(db, session_id, student_id)
        if entry.seat_position is not None:
            return entry, False

        entry.seat_position = await _next_position(db, session_id)
        entry.checked_in_at = datetime.utcnow()
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            continue
        return entry, True

    raise SeatingConflict("Could not find a free seat number, try again")
