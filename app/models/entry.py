import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

if TYPE_CHECKING:
    from app.models.ceremony import CeremonySession
    from app.models.student import Student


class SessionEntry(Base):
    __tablename__ = "session_entries"
    __table_args__ = (
        UniqueConstraint("session_id", "student_id", name="uq_session_entry_student"),
        UniqueConstraint("session_id", "announce_order", name="uq_session_entry_announce_order"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ceremony_sessions.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True
    )
    honors_level: Mapped[str | None] = mapped_column(Text, nullable=True)  # "honors" or "highest_honors"
    # The majors the Honors College's own list gives for this student, which
    # override whatever they typed on the form. Most have one. A double major
    # fills both, and the announcement reads them as "X and Y".
    major: Mapped[str | None] = mapped_column(Text, nullable=True)
    major_2: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The order this student is announced in, 1, 2, 3... Set when their card
    # is scanned at the stage, so it is the order they actually arrive in,
    # and never changed once given. None until they are scanned.
    #
    # It was called seat_position, from when ceremonies assigned seats and
    # the seat decided the order. Renaming it needed a migration, which is
    # why it kept the old name for so long.
    announce_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_in_at: Mapped[datetime | None] = mapped_column(nullable=True)
    played: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    announcement_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    announcement_audio_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)

    session: Mapped["CeremonySession"] = relationship()
    student: Mapped["Student"] = relationship()
