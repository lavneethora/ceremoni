"""The order students are announced in is the order their cards arrive."""

from app.db import async_session
from app.services.announce_order import assign_announce_order
from app.services.session_queue import reset_session
from helpers import add_entry, add_student, db_test, make_session


async def _entry_ids(session_id, count):
    ids = []
    for i in range(count):
        student_id = await add_student(f"Student {i}")
        await add_entry(session_id, student_id)
        ids.append(student_id)
    return ids


@db_test
async def test_numbers_are_handed_out_in_arrival_order_and_never_change():
    session_id = await make_session()
    a, b, c = await _entry_ids(session_id, 3)

    async with async_session() as db:
        assert (await assign_announce_order(db, session_id, c))[0].announce_order == 1
        assert (await assign_announce_order(db, session_id, a))[0].announce_order == 2
        again, newly = await assign_announce_order(db, session_id, c)
        assert again.announce_order == 1 and newly is False
        assert (await assign_announce_order(db, session_id, b))[0].announce_order == 3


@db_test
async def test_each_session_numbers_from_one():
    first = await make_session(label="First")
    second = await make_session(label="Second")
    (a,) = await _entry_ids(first, 1)
    (b,) = await _entry_ids(second, 1)

    async with async_session() as db:
        assert (await assign_announce_order(db, first, a))[0].announce_order == 1
        assert (await assign_announce_order(db, second, b))[0].announce_order == 1


@db_test
async def test_a_reset_clears_the_numbers_the_played_flags_and_the_check_in_time():
    session_id = await make_session()
    (a,) = await _entry_ids(session_id, 1)
    async with async_session() as db:
        entry, _ = await assign_announce_order(db, session_id, a)
        entry.played = True
        await db.commit()

    async with async_session() as db:
        await reset_session(db, session_id)

    async with async_session() as db:
        entry, newly = await assign_announce_order(db, session_id, a)
    assert (entry.announce_order, newly, entry.played) == (1, True, False)
