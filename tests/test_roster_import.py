"""Importing the Honors College's roster. Every name, number and email here is
made up: this repository is public and holds no student data."""

import pytest
from sqlalchemy import select

from app.db import async_session
from app.models import SessionEntry, Student
from app.services.roster_import import (
    clear_roster,
    import_roster,
    map_columns,
    normalize_honors,
)
from helpers import add_entry, add_student, db_test, make_session


@pytest.mark.parametrize(
    "header, canonical",
    [
        ("Major", "major"),
        ("Major 1", "major"),
        ("major1", "major"),
        ("MAJOR_ONE", "major"),
        ("First Major", "major"),
        ("Major 2", "major_2"),
        ("major-2", "major_2"),
        ("Second Major", "major_2"),
        ("E-mail", "email"),
        ("TTU Email", "email"),
        ("Email Address", "email"),
        ("R Number", "r_number"),
        ("Honors Level", "honors"),
    ],
)
def test_header_spellings_the_college_might_use(header, canonical):
    assert map_columns(["Name", header]).get(canonical) == header


def test_a_header_is_matched_whole_so_major_1_never_lands_in_plain_major():
    columns = map_columns(["Name", "Major 1", "Major 2", "Honors"])
    assert columns["major"] == "Major 1"
    assert columns["major_2"] == "Major 2"
    # Not an alias of anything, so it maps to nothing rather than to "major".
    assert "major" not in map_columns(["Name", "Major 12"])


@pytest.mark.parametrize(
    "value, expected",
    [
        ("Honors", "honors"),
        ("with honors", "honors"),
        ("  HONOR ", "honors"),
        ("Highest Honors", "highest_honors"),
        ("with highest honors", "highest_honors"),
        ("highest", "highest_honors"),
        ("summa", None),
        ("", None),
    ],
)
def test_honors_values(value, expected):
    assert normalize_honors(value) == expected


async def _import(session_id, csv_text):
    async with async_session() as db:
        return await import_roster(db, session_id, csv_text.encode("utf-8"))


async def _entries(session_id):
    async with async_session() as db:
        rows = await db.execute(
            select(Student, SessionEntry)
            .join(SessionEntry, SessionEntry.student_id == Student.id)
            .where(SessionEntry.session_id == session_id)
        )
        return {student.typed_name: entry for student, entry in rows.all()}


@db_test
async def test_a_row_matches_a_student_by_r_number_first():
    session_id = await make_session()
    await add_student("Pat Example", r_number="R00000001")

    result = await _import(
        session_id, "Name,R Number,Honors\nPatricia Ann Example,R00000001,Honors\n"
    )

    assert result["matched_existing"] == 1
    assert result["created_stubs"] == []
    assert list(await _entries(session_id)) == ["Pat Example"]


@db_test
async def test_a_row_matches_by_email_when_the_r_number_does_not():
    session_id = await make_session()
    await add_student("Pat Example", r_number="R00000009", email="pat@example.test")

    result = await _import(
        session_id,
        "Name,R Number,Email,Honors\nPatricia Ann Example,R00000001,PAT@example.test,Honors\n",
    )

    assert result["matched_existing"] == 1 and result["created_stubs"] == []


@db_test
async def test_without_an_email_column_a_mistyped_r_number_splits_the_student_in_two():
    """The case the handoff describes: the form says "Pat Example", the roster
    says the full name, and the R number was mistyped. No exact name match, so
    the roster row becomes a stub with no recording."""
    session_id = await make_session()
    await add_student("Pat Example", r_number="R00000009", ipa="ˈpæt")

    result = await _import(
        session_id, "Name,R Number,Honors\nPatricia Ann Example,R00000001,Honors\n"
    )

    assert result["created_stubs"] == ["Patricia Ann Example"]
    assert result["matched_existing"] == 0


@db_test
async def test_with_an_email_column_the_same_mistake_is_caught():
    session_id = await make_session()
    await add_student("Pat Example", r_number="R00000009", email="pat@example.test", ipa="ˈpæt")

    result = await _import(
        session_id,
        "Name,R Number,Email,Honors\nPatricia Ann Example,R00000001,pat@example.test,Honors\n",
    )

    assert result["created_stubs"] == []
    assert list(await _entries(session_id)) == ["Pat Example"]


@db_test
async def test_an_unmatched_row_becomes_a_stub_carrying_its_roster_details():
    session_id = await make_session()

    result = await _import(
        session_id, "Name,R Number,Major 1,Honors\nSam Sample,R00000002,Biology,Highest Honors\n"
    )

    assert result["created_stubs"] == ["Sam Sample"] and result["added"] == 1
    entry = (await _entries(session_id))["Sam Sample"]
    assert entry.honors_level == "highest_honors" and entry.major == "Biology"


@db_test
async def test_both_majors_are_stored_for_a_double_major():
    session_id = await make_session()

    await _import(
        session_id,
        "Name,R Number,Major 1,Major 2,Honors\nSam Sample,R00000002,Biology,Chemistry,Honors\n",
    )

    entry = (await _entries(session_id))["Sam Sample"]
    assert (entry.major, entry.major_2) == ("Biology", "Chemistry")


@db_test
async def test_a_reimport_updates_instead_of_adding():
    session_id = await make_session()
    csv_text = "Name,R Number,Honors\nSam Sample,R00000002,Honors\n"

    first = await _import(session_id, csv_text)
    second = await _import(session_id, csv_text)

    assert first["added"] == 1 and second["added"] == 0 and second["updated"] == 1
    assert len(await _entries(session_id)) == 1


@db_test
async def test_a_major_cleared_in_the_file_is_cleared_but_a_missing_column_is_left_alone():
    session_id = await make_session()
    await _import(session_id, "Name,R Number,Major 1,Honors\nSam Sample,R00000002,Biology,Honors\n")

    await _import(session_id, "Name,R Number,Honors\nSam Sample,R00000002,Honors\n")
    assert (await _entries(session_id))["Sam Sample"].major == "Biology"

    await _import(session_id, "Name,R Number,Major 1,Honors\nSam Sample,R00000002,,Honors\n")
    assert (await _entries(session_id))["Sam Sample"].major is None


@db_test
async def test_a_row_with_an_unrecognised_honors_value_is_reported_not_dropped():
    session_id = await make_session()

    result = await _import(
        session_id,
        "Name,R Number,Honors\nSam Sample,R00000002,Cum Laude\nTy Test,R00000003,Honors\n",
    )

    assert result["rejected"] == [{"row": 2, "reason": "Unrecognized honors value 'Cum Laude'"}]
    assert result["added"] == 1


@db_test
async def test_a_row_matching_two_students_is_rejected_rather_than_guessed():
    session_id = await make_session()
    await add_student("Pat Example", r_number="R00000001")
    await add_student("Pat Example", r_number="R00000001")

    result = await _import(session_id, "Name,R Number,Honors\nPat Example,R00000001,Honors\n")

    assert result["added"] == 0
    assert "more than one existing student" in result["rejected"][0]["reason"]


@db_test
async def test_a_file_without_an_honors_column_is_refused():
    from app.services.roster_import import RosterImportError

    session_id = await make_session()
    with pytest.raises(RosterImportError):
        await _import(session_id, "Name,R Number\nSam Sample,R00000002\n")


@db_test
async def test_clearing_the_roster_keeps_the_students():
    session_id = await make_session()
    student_id = await add_student("Pat Example", ipa="ˈpæt")
    await add_entry(session_id, student_id)

    async with async_session() as db:
        result = await clear_roster(db, session_id)

    assert result["removed"] == 1
    assert await _entries(session_id) == {}
    async with async_session() as db:
        assert (await db.get(Student, student_id)) is not None
