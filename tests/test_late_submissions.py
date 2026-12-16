"""A student who submits after the roster import takes their own place on it."""

import pytest
from sqlalchemy import select

from app.db import async_session
from app.models import Recording, SessionEntry, Student
from app.services import audio_processor, forms_sync, phonetic_converter, tts_generator
from app.services.roster_import import import_roster
from helpers import db_test, make_session

COLUMNS = {"form_response_id": 0, "name": 1, "email": 2, "submitter_email": 3}


@pytest.fixture
def form(monkeypatch):
    rows = []

    async def workbook(*a, **k):
        return "workbook-id"

    async def read(*a, **k):
        return [], rows, COLUMNS

    async def files(*a, **k):
        return {}

    async def fetch(*a, **k):
        return b"audio" * 50, ".m4a"

    async def clean(raw, file_format="wav"):
        return raw

    async def ipa(audio, name, hint=None):
        return "ˈnuː"

    async def tts(name, ipa=None):
        return b"mp3"

    monkeypatch.setattr(forms_sync, "_find_workbook_id", workbook)
    monkeypatch.setattr(forms_sync, "_read_workbook_rows", read)
    monkeypatch.setattr(forms_sync, "_find_audio_files", files)
    monkeypatch.setattr(forms_sync, "_fetch_audio_for_row", fetch)
    monkeypatch.setattr(audio_processor, "clean_audio", clean)
    monkeypatch.setattr(phonetic_converter, "to_ipa", ipa)
    monkeypatch.setattr(tts_generator, "generate_tts", tts)
    return rows


async def _roster(*people):
    session_id = await make_session()
    rows = "".join(f"{name},{email},Honors,Biology,Arts\n" for name, email in people)
    async with async_session() as db:
        await import_roster(db, session_id, ("Name,Email,Honors,Major 1,College 1\n" + rows).encode())
    return session_id


async def _state(session_id):
    """Every student: whether they are on the roster and how many recordings."""
    async with async_session() as db:
        students = (await db.execute(select(Student))).scalars().all()
        listed = set(
            (await db.execute(select(SessionEntry.student_id).where(SessionEntry.session_id == session_id))).scalars()
        )
        recorded = [r.student_id for r in (await db.execute(select(Recording))).scalars()]
    return sorted((s.typed_name, s.id in listed, recorded.count(s.id)) for s in students)


@pytest.mark.parametrize(
    "submitted_name, typed, sender",
    [
        ("Pat Example", "pat@ttu.edu", "pat@ttu.edu"),
        ("Pat Q Example", "PAT@ttu.edu", ""),  # a middle name, and capitals
        ("Pat Different", "pat@ttu.edu", "pat@ttu.edu"),  # their own account: one word will do
        ("Pat Example", "pat.personal@mail.com", "pat@ttu.edu"),  # the sender's address
        ("Pat Example", "pat@ttu.edu", "organizer@ttu.edu"),  # filled in for them
    ],
)
def test_a_late_submission_takes_its_roster_place(form, submitted_name, typed, sender):
    @db_test
    async def check():
        session_id = await _roster(("Pat Example", "pat@ttu.edu"))
        form.append(["1", submitted_name, typed, sender])

        result = await forms_sync.sync("token", session_id=session_id)

        assert result["synced"] == 1
        assert await _state(session_id) == [("Pat Example", True, 1)]

    check()


@pytest.mark.parametrize(
    "typed, sender",
    [
        ("pat@ttu.edu", ""),  # only typed, so only a claim
        ("pat@ttu.edu", "other@ttu.edu"),  # someone else typing Pat's address
        ("", "pat@ttu.edu"),
        ("pat.personal@mail.com", "pat@ttu.edu"),
    ],
)
def test_a_shared_first_name_is_not_enough_without_their_own_address(form, typed, sender):
    @db_test
    async def check():
        session_id = await _roster(("Pat Example", "pat@ttu.edu"))
        form.append(["1", "Pat Different", typed, sender])

        await forms_sync.sync("token", session_id=session_id)

        assert await _state(session_id) == [("Pat Different", False, 1), ("Pat Example", True, 0)]

    check()


@db_test
async def test_a_form_filled_in_for_someone_else_does_not_take_the_senders_place(form):
    session_id = await _roster(("Lee Organizer", "organizer@ttu.edu"))
    form.append(["1", "Sam Poe", "", "organizer@ttu.edu"])

    await forms_sync.sync("token", session_id=session_id)

    assert await _state(session_id) == [("Lee Organizer", True, 0), ("Sam Poe", False, 1)]


@db_test
async def test_submitting_twice_claims_the_place_once(form):
    session_id = await _roster(("Pat Example", "pat@ttu.edu"))
    form.extend([["1", "Pat Example", "pat@ttu.edu", ""], ["2", "Pat Example", "pat@ttu.edu", ""]])

    await forms_sync.sync("token", session_id=session_id)

    assert await _state(session_id) == [("Pat Example", False, 1), ("Pat Example", True, 1)]


@db_test
async def test_syncing_again_changes_nothing(form):
    session_id = await _roster(("Pat Example", "pat@ttu.edu"))
    form.append(["1", "Pat Example", "pat@ttu.edu", ""])

    await forms_sync.sync("token", session_id=session_id)
    again = await forms_sync.sync("token", session_id=session_id)

    assert again["synced"] == 0 and again["skipped"] == 1
    assert await _state(session_id) == [("Pat Example", True, 1)]


def test_the_log_never_carries_an_r_number_or_a_recording_link(form, monkeypatch, capsys):
    monkeypatch.setitem(COLUMNS, "r_number", 4)
    monkeypatch.setitem(COLUMNS, "voice_recording", 5)

    @db_test
    async def check():
        session_id = await make_session()
        async with async_session() as db:
            rows = "Name,R Number,Honors,Major 1,College 1\nPat Example,R00000001,Honors,Biology,Arts\n"
            await import_roster(db, session_id, rows.encode())
        # A different last name on that R number is the case that gets logged
        form.append(["1", "Sam Poe", "", "", "R00000001", "https://files.example/sam-voice.m4a"])

        await forms_sync.sync("token", session_id=session_id)

    check()
    out = capsys.readouterr().out
    assert "was submitted as" in out, "the case that used to log the number did not happen"
    assert "R00000001" not in out and "files.example" not in out
