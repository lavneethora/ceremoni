"""The Forms sync and the re-process button, with Microsoft replaced.

Only the calls out to Microsoft, OpenAI and Azure are faked. The sync, the
pipeline, storage and the database are the real code.
"""

import os

import pytest
from sqlalchemy import select

from app.db import async_session
from app.models import Recording, Student
from app.services import audio_processor, forms_sync, phonetic_converter, tts_generator
from app.services.storage import storage
from helpers import add_recording, add_student, db_test


@pytest.fixture
def microsoft(monkeypatch):
    """A workbook the test fills in, and a download that can be made to fail."""
    state = {"rows": [], "download_works": True}

    async def workbook(*a, **k):
        return "workbook-id"

    async def rows(*a, **k):
        return [], state["rows"], {"form_response_id": 0, "name": 1}

    async def files(*a, **k):
        return {}

    async def fetch(*a, **k):
        return (b"new-audio" * 50, ".m4a") if state["download_works"] else (None, None)

    async def clean(raw, file_format="wav"):
        return raw

    async def ipa(audio, name, hint=None):
        return "ˈnuː"

    async def tts(name, ipa=None):
        return b"mp3"

    monkeypatch.setattr(forms_sync, "_find_workbook_id", workbook)
    monkeypatch.setattr(forms_sync, "_read_workbook_rows", rows)
    monkeypatch.setattr(forms_sync, "_find_audio_files", files)
    monkeypatch.setattr(forms_sync, "_fetch_audio_for_row", fetch)
    monkeypatch.setattr(audio_processor, "clean_audio", clean)
    monkeypatch.setattr(phonetic_converter, "to_ipa", ipa)
    monkeypatch.setattr(tts_generator, "generate_tts", tts)
    return state


async def _recordings(student_id):
    async with async_session() as db:
        result = await db.execute(select(Recording).where(Recording.student_id == student_id))
        return list(result.scalars().all())


async def _names():
    async with async_session() as db:
        return {s.typed_name for s in (await db.execute(select(Student))).scalars()}


@db_test
async def test_sync_carries_on_past_a_student_with_two_recordings(microsoft, capsys):
    """Two overlapping syncs can leave a student with two recordings. That used
    to raise out of the sync and stop every row after them."""
    dup = await add_student("Dup Example", response_id="form1:1")
    await add_recording(dup, status="processing")
    await add_recording(dup, status="processing")
    microsoft["rows"] = [["1", "Dup Example"], ["2", "Next Example"]]

    result = await forms_sync.sync("token")

    assert result["status"] == "ok"
    assert result["synced"] == 1
    assert result["skipped"] == 1
    assert "Next Example" in await _names()
    assert "Dup Example has 2 recordings, so skipping" in capsys.readouterr().out


@db_test
async def test_a_student_with_one_recording_is_skipped_without_a_warning(microsoft, capsys):
    done = await add_student("Done Example", ipa="ˈdʌn", response_id="form1:1")
    microsoft["rows"] = [["1", "Done Example"]]

    result = await forms_sync.sync("token")

    assert result["skipped"] == 1 and result["synced"] == 0
    assert len(await _recordings(done)) == 1
    assert "recordings, so skipping" not in capsys.readouterr().out


@db_test
async def test_a_new_submission_is_imported_once_and_not_again(microsoft):
    microsoft["rows"] = [["1", "New Example"]]

    first = await forms_sync.sync("token")
    second = await forms_sync.sync("token")

    assert first["synced"] == 1 and first["skipped"] == 0
    assert second["synced"] == 0 and second["skipped"] == 1
    async with async_session() as db:
        assert len((await db.execute(select(Recording))).scalars().all()) == 1


async def _student_with_a_working_recording():
    student_id = await add_student("Reproc Example", response_id="form1:4")
    async with async_session() as db:
        recording = Recording(student_id=student_id, ipa_representation="ˈoʊld", processing_status="complete")
        db.add(recording)
        await db.flush()
        recording.original_audio_url = await storage.save(
            student_id, f"{recording.id}_original.m4a", b"old-audio" * 50
        )
        await db.commit()
        return student_id, recording.original_audio_url


@db_test
async def test_reprocess_keeps_the_old_recording_when_the_download_fails(microsoft):
    """It used to delete first. An expired sign-in then took a working
    recording and its pronunciation with it."""
    student_id, old_path = await _student_with_a_working_recording()
    microsoft["rows"] = [["4", "Reproc Example"]]
    microsoft["download_works"] = False

    result = await forms_sync.reprocess_single_student("token", student_id)

    assert result["status"] == "error"
    recordings = await _recordings(student_id)
    assert [r.ipa_representation for r in recordings] == ["ˈoʊld"]
    assert os.path.exists(old_path)


@db_test
async def test_reprocess_replaces_the_recording_when_the_download_works(microsoft):
    student_id, _ = await _student_with_a_working_recording()
    microsoft["rows"] = [["4", "Reproc Example"]]

    result = await forms_sync.reprocess_single_student("token", student_id)

    assert result["status"] == "ok"
    assert [r.ipa_representation for r in await _recordings(student_id)] == ["ˈnuː"]


@db_test
async def test_reprocess_rebuilds_a_student_who_has_two_recordings(microsoft):
    """The recovery the duplicate warning points at."""
    student_id = await add_student("Dup Example", response_id="form1:1")
    await add_recording(student_id, status="processing")
    await add_recording(student_id, status="processing")
    microsoft["rows"] = [["1", "Dup Example"]]

    result = await forms_sync.reprocess_single_student("token", student_id)

    assert result["status"] == "ok"
    assert [r.ipa_representation for r in await _recordings(student_id)] == ["ˈnuː"]
