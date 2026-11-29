"""Rename seat_position to announce_order

Written by hand. Autogenerate sees a rename as a column dropped and a
column added, and running that would throw away every number already
given out.

The column holds the order a student is announced in, set when their
card is scanned. It was named for assigned seating, which no ceremony
uses and which has been removed.

Revision ID: 797a13ec034b
Revises: cdda01c616ca
Create Date: 2026-11-29 02:32:21.200857

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '797a13ec034b'
down_revision: Union[str, Sequence[str], None] = 'cdda01c616ca'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.alter_column("session_entries", "seat_position", new_column_name="announce_order")
        # Metadata only on Postgres, no table rewrite.
        op.execute(
            "ALTER TABLE session_entries"
            " RENAME CONSTRAINT uq_session_entry_seat"
            " TO uq_session_entry_announce_order"
        )
        return

    # SQLite cannot rename a constraint, and batch mode rebuilds the table
    # using the names it reflected, so renaming the column alone would
    # leave the constraint called uq_session_entry_seat and the schema no
    # longer matching the model.
    #
    # Three separate batches, because a batch is applied as one rebuild and
    # dropping then creating the same constraint inside one of them leaves
    # neither.
    with op.batch_alter_table("session_entries", schema=None) as batch_op:
        batch_op.alter_column("seat_position", new_column_name="announce_order")
    with op.batch_alter_table("session_entries", schema=None) as batch_op:
        batch_op.drop_constraint("uq_session_entry_seat", type_="unique")
    with op.batch_alter_table("session_entries", schema=None) as batch_op:
        batch_op.create_unique_constraint(
            "uq_session_entry_announce_order", ["session_id", "announce_order"]
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "ALTER TABLE session_entries"
            " RENAME CONSTRAINT uq_session_entry_announce_order"
            " TO uq_session_entry_seat"
        )
        op.alter_column("session_entries", "announce_order", new_column_name="seat_position")
        return

    with op.batch_alter_table("session_entries", schema=None) as batch_op:
        batch_op.alter_column("announce_order", new_column_name="seat_position")
    with op.batch_alter_table("session_entries", schema=None) as batch_op:
        batch_op.drop_constraint("uq_session_entry_announce_order", type_="unique")
    with op.batch_alter_table("session_entries", schema=None) as batch_op:
        batch_op.create_unique_constraint(
            "uq_session_entry_seat", ["session_id", "seat_position"]
        )
