from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import admin_only, admin_or_reader
from app.db import get_session
from app.models import Recording, SessionEntry
from app.services.storage import storage

# Audio playback. This router is admin only, and anything added to it
# inherits that without anyone having to remember.
#
# A route-level dependency does not replace a router-level one, both run, so
# the one thing the machine at the stage needs lives on its own router rather
# than trying to widen a route out of this one.
router = APIRouter(dependencies=[Depends(admin_only)])
reader_router = APIRouter(dependencies=[Depends(admin_or_reader)])


@router.get("/audio/{recording_id}")
async def get_audio(
    recording_id: str,
    session: AsyncSession = Depends(get_session),
):
    from fastapi.responses import RedirectResponse

    rec = await session.get(Recording, recording_id)
    if not rec:
        raise HTTPException(404, "Recording not found")
    if not rec.generated_audio_url:
        raise HTTPException(404, "No generated audio available")

    # If file is in Supabase, redirect to public URL
    public_url = storage.get_public_url(rec.generated_audio_url)
    if public_url:
        return RedirectResponse(public_url)

    return FileResponse(rec.generated_audio_url, media_type="audio/mpeg", filename="ceremony_audio.mp3")


@reader_router.get("/audio/announcement/{entry_id}")
async def get_announcement_audio(
    entry_id: str,
    session: AsyncSession = Depends(get_session),
):
    from fastapi.responses import RedirectResponse

    entry = await session.get(SessionEntry, entry_id)
    if not entry or not entry.announcement_audio_path:
        raise HTTPException(404, "No announcement audio available")

    public_url = storage.get_public_url(entry.announcement_audio_path)
    if public_url:
        return RedirectResponse(public_url)

    return FileResponse(entry.announcement_audio_path, media_type="audio/mpeg", filename="announcement.mp3")
