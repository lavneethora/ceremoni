from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth import (
    get_login_url,
    handle_callback,
    forget_admin_token,
    get_admin_token,
    require_admin,
    clear_failures,
    record_failure,
    require_role,
    take_flow,
    TIMING_DECOY,
    too_many_failures,
    verify_password,
)
from app.db import get_session
from app.models import (
    ROLE_ADMIN, ROLE_READER, Student, Recording, GraduationEvent, User,
)
from app.services.announcements import (
    AnnouncementNotReady,
    announcement_state,
    announcement_status,
    effective_college,
    effective_major,
    get_ready_entry,
    start_generation,
)
from app.services.checkin_links import (
    make_card_code,
    parse_card_code,
)
from app.services.config_loader import (
    any_sessions_loaded,
    get_session_options,
    known_session,
)
from app.services.roster_import import RosterImportError, clear_roster, import_roster
from app.services.storage_cleanup import delete_orphans
from app.services.announce_order import (
    AnnounceOrderConflict,
    assign_announce_order,
)
from app.services.session_queue import get_session_mode, load_session_rows, reset_session, set_played

router = APIRouter(prefix="/admin")

MAX_ROSTER_BYTES = 2 * 1024 * 1024


def _announcement(row, roster: bool) -> str | None:
    return announcement_state(row.entry, row.student) if roster and row.entry else None


def _student_payload(row, roster: bool = False) -> dict:
    student = row.student
    recordings = student.recordings
    return {
        "id": student.id,
        # Lets the dashboard play one announcement to check it, without
        # going through the queue or marking anyone as announced.
        "entry_id": row.entry.id if row.entry else None,
        "typed_name": student.typed_name,
        "college": student.college,
        "major": row.major,
        "degree_level": student.degree_level,
        "played": row.played,
        "sort_order": student.sort_order,
        "announce_order": row.announce_order,
        "honors_level": row.honors_level,
        "status": recordings[0].processing_status if recordings else "no_recording",
        "has_audio": bool(recordings and recordings[0].generated_audio_url),
        "has_recording": bool(recordings),
        "announcement": _announcement(row, roster),
    }


def _queue_payload(row, roster: bool = False) -> dict:
    student = row.student
    return {
        "id": student.id,
        "typed_name": student.typed_name,
        "college": student.college,
        "major": row.major,
        "announce_order": row.announce_order,
        "honors_level": row.honors_level,
        "has_audio": bool(student.recordings and student.recordings[0].generated_audio_url),
        "announcement": _announcement(row, roster),
    }


# --- Auth routes ---

@router.get("/login")
async def login(request: Request):
    redirect_uri = str(request.url_for("auth_callback"))
    url, state = get_login_url(redirect_uri)
    request.session["auth_state"] = state
    return RedirectResponse(url)


@router.get("/auth/callback", name="auth_callback")
async def auth_callback(request: Request):
    """Microsoft sends both admins and students back here, so it is registered once in Azure."""
    state = request.query_params.get("state", "")
    record = take_flow(state)
    if not record:
        raise HTTPException(400, "Invalid or expired auth session. Please try logging in again.")

    # An admin login must finish in the browser that started it
    if request.session.get("auth_state") != state:
        raise HTTPException(400, "Invalid or expired auth session. Please try logging in again.")
    user = await handle_callback(request, record)
    # No password of ours to version, so nothing to check per request. Said
    # out loud rather than left to be inferred from an absent key.
    user["kind"] = "microsoft"
    request.session["user"] = user
    request.session.pop("auth_state", None)
    return RedirectResponse("/admin/dashboard")


@router.post("/login/local")
async def login_local(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Sign in with a username and password.

    For the people who need Reader and nothing else, and for whom a
    university account is neither available nor appropriate. Syncing the Form
    still needs the Microsoft sign-in, because only that produces a Graph
    token.
    """
    form = await request.form()
    username = (form.get("username") or "").strip().lower()
    password = form.get("password") or ""

    client = request.client.host if request.client else "unknown"
    if too_many_failures(username, client):
        # Refused before the hash, so guessing cannot be used to keep the
        # server busy either.
        return RedirectResponse("/admin?failed=1", status_code=303)

    account = (
        await session.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()

    # One message for a bad username and a bad password, so the form cannot be
    # used to find out which accounts exist. The password is still checked
    # against a throwaway hash when there is no account, so the two paths take
    # roughly the same time and cannot be told apart by how long they take.
    if account is None or not verify_password(password, account.password_hash):
        if account is None:
            verify_password(password, TIMING_DECOY)
        record_failure(username, client, account is not None)
        return RedirectResponse("/admin?failed=1", status_code=303)

    clear_failures(username, client)
    # Start a fresh session rather than adding to whatever was there, so a
    # cookie set before signing in cannot survive into the signed-in one.
    request.session.clear()
    # kind says which sign-in this was, so the per-request check in main.py
    # exempts the Microsoft path deliberately rather than by noticing that
    # some key is missing. pv is the account's password version at the moment
    # of signing in; raising it in manage_users ends this session.
    request.session["user"] = {
        # name is for display. uid is the identity the per-request check
        # uses, because a username can be deleted and made again, and the
        # new row would start at version 1 with the same role, so a session
        # held by an idle browser would start matching a different account
        # that happens to share the name. An id cannot be recreated.
        "name": account.display_name or account.username,
        "uid": account.id,
        "role": account.role,
        "kind": "local",
        "pv": account.password_version,
    }
    return RedirectResponse(
        "/admin/reader" if account.role == ROLE_READER else "/admin/dashboard",
        status_code=303,
    )


@router.get("/logout")
async def logout(request: Request):
    forget_admin_token(request)
    request.session.clear()
    return RedirectResponse("/admin")


# --- Graduation Events (read-only, configured via ceremony.yaml) ---

@router.get("/api/events")
async def list_events(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    require_role(request, ROLE_ADMIN, ROLE_READER)
    result = await session.execute(
        select(GraduationEvent).options(selectinload(GraduationEvent.sessions))
    )
    events = result.scalars().all()
    return [
        {
            "id": e.id,
            "name": e.name,
            "active": e.active,
            "sessions": [
                {
                    "id": s.id,
                    "label": s.label,
                    "date": s.date,
                    "time": s.time,
                    "session_order": s.session_order,
                    **get_session_options(s.id),
                }
                for s in e.sessions
            ],
        }
        for e in events
    ]


@router.post("/api/reload-config")
async def reload_config(request: Request):
    """Reload ceremony.yaml into the database."""
    require_admin(request)
    from app.services.config_loader import load_ceremony_config
    result = await load_ceremony_config()
    return result


# --- Students ---

@router.get("/api/students")
async def list_students(
    request: Request,
    session_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    require_admin(request)

    loaded = await load_session_rows(session, session_id)
    return [_student_payload(row, loaded.mode.roster) for row in loaded.rows]


@router.patch("/api/students/reorder")
async def reorder_students(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    require_admin(request)
    body = await request.json()
    for item in body["order"]:
        student = await session.get(Student, item["id"])
        if student:
            student.sort_order = item["sort_order"]
    await session.commit()
    return {"status": "ok"}


@router.post("/api/students/{student_id}/reprocess")
async def reprocess_student(student_id: str, request: Request):
    """Re-download this student's audio from OneDrive and re-run the full pipeline."""
    require_admin(request)
    access_token = get_admin_token(request)
    if not access_token:
        raise HTTPException(401, "No access token, please log out and log back in")

    from app.services.forms_sync import reprocess_single_student
    try:
        return await reprocess_single_student(access_token, student_id)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"status": "error", "message": str(e)}


# --- Ceremony Playback ---

@router.get("/api/ceremony/next")
async def next_student(
    request: Request,
    session_id: str,
    session: AsyncSession = Depends(get_session),
):
    require_admin(request)

    loaded = await load_session_rows(session, session_id)
    queue = loaded.queue()
    if not queue:
        return {"done": True}

    return _queue_payload(queue[0], loaded.mode.roster)


@router.get("/api/ceremony/upcoming")
async def upcoming_students(
    request: Request,
    session_id: str,
    limit: int = 4,
    session: AsyncSession = Depends(get_session),
):
    """Return the next N unplayed students for a session (for Reader Mode preview)."""
    require_role(request, ROLE_ADMIN, ROLE_READER)

    if limit < 1:
        limit = 1
    if limit > 50:
        limit = 50

    loaded = await load_session_rows(session, session_id)
    queue = loaded.queue()

    return {
        "queue": [_queue_payload(row, loaded.mode.roster) for row in queue[:limit]],
        "total_remaining": len(queue),
    }


@router.post("/api/ceremony/play/{student_id}")
async def play_student(
    student_id: str,
    request: Request,
    session_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    require_role(request, ROLE_ADMIN, ROLE_READER)

    # A roster session only ever plays a current announcement clip, checked before anything is marked played
    entry = None
    if get_session_mode(session_id).roster:
        try:
            entry = await get_ready_entry(session, session_id, student_id)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except AnnouncementNotReady as e:
            raise HTTPException(409, str(e))

    try:
        student = await set_played(session, session_id, student_id, True)
    except LookupError as e:
        raise HTTPException(404, str(e))

    if entry is not None:
        return {
            "id": student.id,
            "typed_name": student.typed_name,
            "audio_url": f"/audio/announcement/{entry.id}",
        }

    result = await session.execute(
        select(Recording).where(Recording.student_id == student_id, Recording.generated_audio_url.isnot(None))
    )
    recording = result.scalar_one_or_none()

    return {
        "id": student.id,
        "typed_name": student.typed_name,
        "audio_url": f"/audio/{recording.id}" if recording else None,
    }


@router.post("/api/ceremony/unplay/{student_id}")
async def unplay_student(
    student_id: str,
    request: Request,
    session_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    require_role(request, ROLE_ADMIN, ROLE_READER)
    try:
        student = await set_played(session, session_id, student_id, False)
    except LookupError as e:
        raise HTTPException(404, str(e))

    return {"id": student.id, "typed_name": student.typed_name, "played": False}


@router.post("/api/ceremony/reset")
async def reset_ceremony(
    request: Request,
    session_id: str,
    session: AsyncSession = Depends(get_session),
):
    require_admin(request)
    await reset_session(session, session_id)
    return {"status": "reset"}


# --- Roster sessions: import and announcement clips ---

def _require_roster_session(session_id: str) -> None:
    if not get_session_mode(session_id).roster:
        raise HTTPException(400, "This session does not use a roster")


@router.post("/api/sessions/{session_id}/roster/import")
async def import_session_roster(
    session_id: str,
    request: Request,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
):
    require_admin(request)
    _require_roster_session(session_id)

    data = await file.read()
    if len(data) > MAX_ROSTER_BYTES:
        raise HTTPException(400, "The file is larger than 2 MB")
    try:
        return await import_roster(session, session_id, data)
    except RosterImportError as e:
        raise HTTPException(400, str(e))


@router.delete("/api/sessions/{session_id}/roster")
async def clear_session_roster(
    session_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Empty the roster, keeping the students, their recordings and their IPA."""
    require_admin(request)
    _require_roster_session(session_id)
    return await clear_roster(session, session_id)


@router.get("/api/sessions/{session_id}/cards")
async def session_cards(
    session_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Every student on the roster, with a card code for those we can announce.

    A student with no usable announcement still appears, without a code, so the
    printed sheet covers the whole roster and the announcer reads those names
    from the card instead of scanning them.
    """
    require_admin(request)
    _require_roster_session(session_id)

    loaded = await load_session_rows(session, session_id)
    cards = []
    for row in loaded.rows:
        ready = _announcement(row, True) == "ready"
        cards.append({
            "student_id": row.student.id,
            "typed_name": row.student.typed_name,
            "major": row.major,
            "college": effective_college(row.student),
            "honors_level": row.honors_level,
            "ready": ready,
            "code": make_card_code(session_id, row.student.id) if ready else None,
        })
    return {"session_id": session_id, "cards": cards}


@router.post("/api/ceremony/scan")
async def scan_card(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Announce whoever the scanned card names.

    The session comes from the code rather than the caller, so this cannot fall
    through to the legacy per student audio the way /play does when it is given
    no session_id.
    """
    require_role(request, ROLE_ADMIN, ROLE_READER)
    body = await request.json()
    parsed = parse_card_code(body.get("code") if isinstance(body, dict) else None)
    if parsed is None:
        raise HTTPException(400, "That is not a valid Ceremoni card")
    session_id, student_id = parsed

    if not get_session_mode(session_id).roster:
        raise HTTPException(400, "This card is not for a session that uses a roster")

    try:
        entry = await get_ready_entry(session, session_id, student_id)
    except LookupError:
        raise HTTPException(404, "This student is not on the roster for that ceremony")
    except AnnouncementNotReady as e:
        raise HTTPException(409, str(e))

    already_played = entry.played
    student = entry.student  # get_ready_entry eager loads this; the allocator does not

    # The first scan of a card gives this student their place in the order.
    # Scanning again keeps the number they already have.
    position = entry.announce_order
    if position is None:
        try:
            assigned, _new = await assign_announce_order(session, session_id, student_id)
            position = assigned.announce_order
        except (AnnounceOrderConflict, LookupError) as e:
            raise HTTPException(409, str(e))

    if not already_played:
        await set_played(session, session_id, student_id, True)

    return {
        "id": student.id,
        "typed_name": student.typed_name,
        "major": effective_major(entry, student),
        "college": effective_college(student),
        "honors_level": entry.honors_level,
        "position": position,
        "already_played": already_played,
        "audio_url": f"/audio/announcement/{entry.id}",
    }


@router.post("/api/sessions/{session_id}/announcements/generate")
async def generate_announcements(session_id: str, request: Request):
    require_admin(request)
    _require_roster_session(session_id)
    started = start_generation(session_id)
    return {"status": "started" if started else "already_running"}


@router.get("/api/sessions/{session_id}/announcements/status")
async def session_announcement_status(
    session_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    require_admin(request)
    _require_roster_session(session_id)
    return await announcement_status(session, session_id)


# --- Seating: usher check-in ---

# --- Storage housekeeping ---

@router.post("/api/storage/cleanup")
async def cleanup_storage(
    request: Request,
    apply: bool = False,
    session: AsyncSession = Depends(get_session),
):
    """Report audio no database row points at. Pass apply=true to delete it.

    Deleting a student does not remove their recordings from storage, and
    nothing else reconciles the two, so orphans build up over time.
    """
    require_admin(request)
    return await delete_orphans(session, dry_run=not apply)


# --- Debug: raw Excel data ---

@router.get("/api/debug/excel")
async def debug_excel(request: Request):
    """Show raw Excel data so we can debug voice recording URLs."""
    require_admin(request)
    access_token = get_admin_token(request)
    if not access_token:
        raise HTTPException(401, "No access token")

    import httpx
    headers = {"Authorization": f"Bearer {access_token}"}
    async with httpx.AsyncClient(timeout=60) as client:
        workbook_name = "Ceremoni — Graduation Name Pronunciation.xlsx"
        resp = await client.get(
            f"https://graph.microsoft.com/v1.0/me/drive/root:/{workbook_name}",
            headers=headers,
        )
        if resp.status_code != 200:
            return {"error": f"Workbook not found: {resp.status_code}"}

        workbook_id = resp.json()["id"]
        range_url = (
            f"https://graph.microsoft.com/v1.0/me/drive/items/{workbook_id}"
            f"/workbook/worksheets('Sheet1')/usedRange"
        )
        resp = await client.get(range_url, headers=headers)
        if resp.status_code != 200:
            return {"error": f"Could not read: {resp.status_code}"}

        data = resp.json()
        rows = data.get("values", [])
        return {"headers": rows[0] if rows else [], "rows": rows[1:] if len(rows) > 1 else []}


# --- Forms Sync ---

@router.post("/api/sync")
async def sync_forms(request: Request, s: str | None = None):
    require_admin(request)
    access_token = get_admin_token(request)
    if not access_token:
        raise HTTPException(401, "No access token — please log out and log back in")

    # Each session names the Form it collects from, so syncing while the
    # Medallion session is selected cannot pull the demo Form's responses.
    # An id the config does not know is refused rather than quietly falling
    # back to the environment's Form, which is what a stale tab would send
    # after a session is renamed.
    if s is not None and not known_session(s):
        # Tell the two cases apart. No sessions at all means ceremony.yaml
        # never loaded, and every sync would fail this way until it does.
        if not any_sessions_loaded():
            raise HTTPException(
                503,
                "No ceremony config is loaded, so no session has a Form. "
                "Press Reload Config, which reports what is wrong with it.",
            )
        raise HTTPException(404, "That session is not in the loaded config. Reload the page.")
    options = get_session_options(s) if s else {}
    form = options.get("form")

    from app.services.forms_sync import sync
    try:
        result = await sync(access_token, form, s, options.get("enroll"))
        return result
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"status": "error", "message": str(e)}
