"""The account at the stage can hear both kinds of clip, and nobody else can."""

import pytest

from app.db import async_session
from app.models import Recording
from helpers import add_recording, add_student, client, login, make_user, run


async def _recording_with_clip(tmp_path) -> str:
    clip = tmp_path / "clip.mp3"
    clip.write_bytes(b"audio-bytes")
    student_id = await add_student("Pat Example")
    recording_id = await add_recording(student_id, ipa="\u02c8p\u00e6t")
    async with async_session() as db:
        rec = await db.get(Recording, recording_id)
        rec.generated_audio_url = str(clip)
        await db.commit()
    return recording_id


@pytest.mark.parametrize("role", ["admin", "reader"])
def test_both_roles_can_play_a_recordings_clip(tmp_path, role):
    async def go():
        recording_id = await _recording_with_clip(tmp_path)
        await make_user("someone", role=role)
        async with client() as c:
            await login(c, "someone")
            r = await c.get(f"/audio/{recording_id}")
            assert r.status_code == 200 and r.content == b"audio-bytes"

    run(go)


def test_audio_needs_a_sign_in(tmp_path):
    async def go():
        recording_id = await _recording_with_clip(tmp_path)
        async with client() as c:
            assert (await c.get(f"/audio/{recording_id}")).status_code == 401

    run(go)
