"""
Allocating the order students are announced in.

Scanning a card at the stage appends the next number, so the order is the
order students arrive in. Numbers are only ever appended, so one already
given out never changes under someone.

This began as assigned seating, where a student's seat decided when they
were read out, which is where the old names came from: the module was
seating, the column seat_position, the function seat_student.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SessionEntry

MAX_APPEND_ATTEMPTS = 5


class AnnounceOrderConflict(Exception):
    """No free number could be taken."""


async def _entry_for(db: AsyncSession, session_id: str, student_id: str) -> SessionEntry | None:
    result = await db.execute(
        select(SessionEntry).where(
            SessionEntry.session_id == session_id, SessionEntry.student_id == student_id
        )
    )
    return result.scalar_one_or_none()


async def _next_position(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        select(SessionEntry.announce_order)
        .where(SessionEntry.session_id == session_id, SessionEntry.announce_order.is_not(None))
        .order_by(SessionEntry.announce_order.desc())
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


async def assign_announce_order(
    db: AsyncSession, session_id: str, student_id: str
) -> tuple[SessionEntry, bool]:
    """Give a student the next number. Returns (entry, newly_assigned).

    A student who already has one keeps it, so scanning the same card twice
    changes nothing. Two cards scanned at the same moment may pick the same
    number, so the unique constraint decides and the loser takes a fresh
    one.
    """
    for _ in range(MAX_APPEND_ATTEMPTS):
        entry = await _entry(db, session_id, student_id)
        if entry.announce_order is not None:
            return entry, False

        entry.announce_order = await _next_position(db, session_id)
        entry.checked_in_at = datetime.utcnow()
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            continue
        return entry, True

    raise AnnounceOrderConflict("Could not find a free announce number, try again")
