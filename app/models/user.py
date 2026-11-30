import uuid
from datetime import datetime

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

ROLE_ADMIN = "admin"
ROLE_READER = "reader"
ROLES = (ROLE_ADMIN, ROLE_READER)


class User(Base):
    """An account that signs in with a username and a password.

    Separate from the Microsoft sign-in, which stays for the one person who
    needs a Graph token to sync the Form. These exist so the machine at the
    stage can be handed to Honors College staff with access to Reader and
    nothing else, without sharing anyone's university account.

    A reader is not read-only: announcing marks students played and scanning
    a card writes a position, so the role is about which endpoints are
    reachable, not about whether they write.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default=ROLE_READER)
    # What to show in the corner of the page. The username is a login, not
    # a name: "ttuhonorscollege" is the right thing to type and the wrong
    # thing to read. Falls back to the username when unset.
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Bumped whenever the password changes. A signed-in browser carries the
    # version it signed in with, so raising this ends every session that
    # account already had. Without it, deleting an account or changing a
    # password only took effect when the cookie expired, which the twelve
    # hour session lifetime was standing in for.
    password_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)
