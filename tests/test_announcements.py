"""Which major is announced, when a clip goes stale, and what gets generated."""

import asyncio
import os

import pytest
from sqlalchemy import select

from app.db import async_session
from app.models import Recording, SessionEntry, Student
from app.services import announcements, tts_generator
from app.services.announcements import (
    AnnouncementNotReady,
    announcement_key,
    announcement_state,
    effective_major,
    effective_majors,
    get_ready_entry,
    missing_required,
)
from helpers import add_entry, add_ready_entry, add_student, db_test, make_session


def _student(typed="Pat Example", major=None, ipa="ˈpæt", college=None):
    student = Student(id="s1", typed_name=typed, major=major, college=college)
    student.recordings = [Recording(id="r1", ipa_representation=ipa)] if ipa else []
    return student


def _entry(major=None, major_2=None, honors="honors"):
    return SessionEntry(major=major, major_2=major_2, honors_level=honors)


@pytest.mark.parametrize(
    "roster, roster_2, typed, expected",
    [
        ("Biology", None, "Chemistry", ["Biology"]),  # the roster wins over the form
        ("Biology", "Chemistry", "Physics", ["Biology", "Chemistry"]),
        ("Biology", None, "Biology and Chemistry", ["Biology"]),  # taken whole, even if they typed two
        (None, None, "Chemistry", ["Chemistry"]),  # typed answer only when the roster gives nothing
        ("  ", None, "Chemistry", ["Chemistry"]),  # a blank cell counts as nothing
        (None, "Chemistry", "Physics", ["Chemistry"]),
        (None, None, None, []),
        (None, None, "   ", []),
    ],
)
def test_effective_majors(roster, roster_2, typed, expected):
    assert effective_majors(_entry(roster, roster_2), _student(major=typed)) == expected


def test_a_double_major_is_read_as_one_phrase():
    assert effective_major(_entry("Biology", "Chemistry"), _student()) == "Biology and Chemistry"
    assert effective_major(_entry(), _student()) is None


def test_the_key_is_stable_and_changes_with_every_input_that_changes_the_clip():
    base = announcement_key(_entry("Biology"), _student())
    assert base == announcement_key(_entry("Biology"), _student())
    assert base == announcement_key(_entry(" Biology "), _student())  # spacing is not a change

    changed = {
        "major": announcement_key(_entry("Chemistry"), _student()),
        "second major": announcement_key(_entry("Biology", "Chemistry"), _student()),
        "college": announcement_key(_entry("Biology"), _student(college="College of Arts & Sciences")),
        "name": announcement_key(_entry("Biology"), _student(typed="Patricia Example")),
        "pronunciation": announcement_key(_entry("Biology"), _student(ipa="ˈpɑːt")),
    }
    assert base not in changed.values()
    assert len(set(changed.values())) == len(changed)


def test_a_clip_is_ready_only_while_its_key_matches():
    student = _student()
    entry = _entry("Biology")
    assert announcement_state(entry, student) == "missing"

    entry.announcement_audio_path = "clip.mp3"
    entry.announcement_key = announcement_key(entry, student)
    assert announcement_state(entry, student) == "ready"

    entry.major = "Chemistry"
    assert announcement_state(entry, student) == "stale"


def test_a_session_can_insist_on_a_major_and_a_distinction():
    required = ["major", "honors"]
    assert missing_required(_entry("Biology"), _student(), required) == []
    assert missing_required(_entry(None), _student(), required) == ["major"]
    assert missing_required(_entry("Biology", honors=None), _student(), required) == ["honors"]
    # A value the importer did not recognise lands as None, so it is a gap too.
    assert missing_required(_entry("Biology", honors="summa"), _student(), required) == ["honors"]
    # The form's typed major satisfies the requirement when the roster has none.
    assert missing_required(_entry(None), _student(major="Chemistry"), required) == []


def test_the_distinction_is_not_spoken_so_changing_it_leaves_the_clip_alone():
    assert announcement_key(_entry("Biology"), _student()) == announcement_key(
        _entry("Biology", honors="highest_honors"), _student()
    )


def test_a_session_can_insist_on_a_college():
    required = ["major", "honors", "college"]
    assert missing_required(_entry("Biology"), _student(college="Arts"), required) == []
    assert missing_required(_entry("Biology"), _student(), required) == ["college"]
    assert missing_required(_entry("Biology"), _student(college="  "), required) == ["college"]


@db_test
async def test_only_a_current_clip_can_be_announced():
    session_id = await make_session()
    student_id, entry_id = await add_ready_entry(session_id, "Pat Example")

    async with async_session() as db:
        assert (await get_ready_entry(db, session_id, student_id)).id == entry_id

    async with async_session() as db:
        entry = await db.get(SessionEntry, entry_id)
        entry.major = "Chemistry"
        await db.commit()
    async with async_session() as db:
        with pytest.raises(AnnouncementNotReady, match="out of date"):
            await get_ready_entry(db, session_id, student_id)


@db_test
async def test_a_student_not_on_the_roster_cannot_be_announced():
    session_id = await make_session()
    student_id = await add_student("Pat Example", ipa="ˈpæt")
    async with async_session() as db:
        with pytest.raises(LookupError):
            await get_ready_entry(db, session_id, student_id)


@db_test
async def test_a_clip_made_without_a_required_distinction_is_refused_at_announce_time():
    """A clip generated before the rule existed would otherwise be read out
    with the distinction missing, which is the one thing it must not do."""
    session_id = await make_session()
    student_id, _ = await add_ready_entry(session_id, "Pat Example", honors=None)

    async with async_session() as db:
        with pytest.raises(AnnouncementNotReady, match="an honors level"):
            await get_ready_entry(db, session_id, student_id)


@pytest.fixture
def azure(monkeypatch):
    """Azure replaced; the markup it would have been given is kept."""
    spoken = []

    def speak(markup):
        spoken.append(markup)
        return b"mp3:" + markup.encode()

    monkeypatch.setattr(tts_generator, "_speak", speak)
    # The real slowing and joining need ffmpeg and are tested on their own
    monkeypatch.setattr(tts_generator, "_slow", lambda audio, tempo: audio)
    monkeypatch.setattr(tts_generator, "_join", lambda name, tail: name + b"|" + tail)
    monkeypatch.setattr(announcements, "THROTTLE_SECONDS", 0)
    return spoken


async def _generate(session_id):
    announcements._progress[session_id] = {"failed": []}
    announcements._running.add(session_id)
    await announcements._run(session_id)
    return announcements._progress[session_id]["failed"]


async def _entry_for(session_id, student_id):
    async with async_session() as db:
        for entry in await announcements._load_entries(db, session_id):
            if entry.student_id == student_id:
                return entry


@db_test
async def test_generation_makes_a_clip_for_those_who_can_have_one_and_says_why_for_the_rest(azure):
    session_id = await make_session()
    good = await add_student("Pat Example", ipa="ˈpæt")
    await add_entry(session_id, good, major="Biology", major_2="Chemistry", honors="highest_honors")
    async with async_session() as db:
        (await db.get(Student, good)).college = "College of Arts"
        await db.commit()
    no_recording = await add_student("Quinn Example")
    await add_entry(session_id, no_recording, major="Biology")
    unusable = await add_student("Sol Example", ipa="")
    await add_entry(session_id, unusable, major="Biology")
    no_honors = await add_student("Rae Example", ipa="ˈreɪ")
    await add_entry(session_id, no_honors, major="Biology", honors=None)

    failed = {f["name"]: f["message"] for f in await _generate(session_id)}

    entry = await _entry_for(session_id, good)
    assert announcement_state(entry, entry.student) == "ready"
    name_markup, tail_markup = azure[0], azure[1]
    assert 'ph="ˈpæt"' in name_markup and "Biology" not in name_markup
    assert "Biology and Chemistry" in tail_markup and "College of Arts" in tail_markup
    assert "honors" not in name_markup + tail_markup

    # Never a clip read off the spelling: no pronunciation means no clip.
    assert "Quinn Example" not in failed  # never submitted: expected, not a failure
    assert (await _entry_for(session_id, no_recording)).announcement_audio_path is None
    assert "Recording could not be processed" in failed["Sol Example"]
    assert (await _entry_for(session_id, unusable)).announcement_audio_path is None
    assert failed["Rae Example"] == "needs an honors level on the roster"
    assert (await _entry_for(session_id, no_honors)).announcement_audio_path is None
    assert len(azure) == 2  # only the one with a pronunciation was spoken: its name, then the rest


@db_test
async def test_students_without_a_recording_do_not_slow_the_run_down(azure, monkeypatch):
    pauses = []
    real_sleep = asyncio.sleep

    async def sleep(seconds, *a):
        pauses.append(seconds)
        await real_sleep(0)

    session_id = await make_session()
    ready = await add_student("Pat Example", ipa="ˈpæt")
    await add_entry(session_id, ready, major="Biology")
    for n in range(5):
        await add_entry(session_id, await add_student(f"Nobody {n}"), major="Biology")
    monkeypatch.setattr(announcements, "THROTTLE_SECONDS", 7.0)
    monkeypatch.setattr(announcements.asyncio, "sleep", sleep)

    await _generate(session_id)

    assert len(azure) == 2 and 7.0 not in pauses


@db_test
async def test_regenerating_a_changed_clip_removes_the_old_file(azure):
    session_id = await make_session()
    student_id = await add_student("Pat Example", ipa="ˈpæt")
    await add_entry(session_id, student_id, major="Biology")
    await _generate(session_id)
    old = (await _entry_for(session_id, student_id)).announcement_audio_path
    assert os.path.exists(old)

    async with async_session() as db:
        entry = (await db.execute(select(SessionEntry))).scalar_one()
        entry.major = "Chemistry"
        await db.commit()
    await _generate(session_id)

    new = (await _entry_for(session_id, student_id)).announcement_audio_path
    assert new != old and os.path.exists(new) and not os.path.exists(old)


@db_test
async def test_a_current_clip_is_not_generated_again(azure):
    session_id = await make_session()
    student_id = await add_student("Pat Example", ipa="ˈpæt")
    await add_entry(session_id, student_id, major="Biology")

    await _generate(session_id)
    await _generate(session_id)

    assert len(azure) == 2  # one clip, spoken as a name and the rest, and not again
