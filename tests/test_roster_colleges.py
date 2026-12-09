"""The college comes from the Honors College list, and is read as one phrase."""

import pytest
from sqlalchemy import select

from app.db import async_session
from app.models import Student
from app.services.roster_import import import_roster
from helpers import add_student, db_test, make_session

HEADER = "Name,Email,Honors,Major 1,Major 2,College 1,College 2\n"


async def _import(session_id, rows, header=HEADER):
    async with async_session() as db:
        return await import_roster(db, session_id, (header + rows).encode())


async def _colleges():
    async with async_session() as db:
        return {s.typed_name: s.college for s in (await db.execute(select(Student))).scalars()}


@pytest.mark.parametrize(
    "cells, expected",
    [
        ("Engineering,", "Engineering"),
        ("Engineering,Visual Arts", "Engineering and Visual Arts"),
        ("Arts & Sciences,Arts & Sciences", "Arts & Sciences"),  # named once
        (",", None),
    ],
)
def test_colleges_are_stored_as_one_phrase(cells, expected):
    @db_test
    async def check():
        session_id = await make_session()
        await _import(session_id, f"Pat Example,pat@ttu.edu,Honors,Biology,,{cells}\n")
        assert (await _colleges())["Pat Example"] == expected

    check()


@db_test
async def test_the_list_replaces_the_college_a_student_typed():
    session_id = await make_session()
    student_id = await add_student("Pat Example", email="pat@ttu.edu", ipa="ˈpæt")
    async with async_session() as db:
        (await db.get(Student, student_id)).college = "something typed on the form"
        await db.commit()

    await _import(session_id, "Pat Example,pat@ttu.edu,Honors,Biology,,Arts,\n")
    assert (await _colleges())["Pat Example"] == "Arts"


@db_test
async def test_a_file_without_a_college_column_leaves_the_college_alone():
    session_id = await make_session()
    await _import(session_id, "Pat Example,pat@ttu.edu,Honors,Biology,,Arts,\n")
    await _import(session_id, "Pat Example,pat@ttu.edu,Honors\n", header="Name,Email,Honors\n")
    assert (await _colleges())["Pat Example"] == "Arts"
