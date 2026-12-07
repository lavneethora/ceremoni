"""Small builders and a runner shared by the tests.

Every database test runs on one event loop, start to finish, against fresh
tables, and releases its connections afterwards. A connection left in the
pool by one loop and picked up by the next is what makes async sqlite tests
flaky, so nothing is left behind.
"""

import asyncio
import contextlib
import functools

import httpx

from app.auth import hash_password
from app.db import Base, async_session, engine
from app.models import (
    CeremonySession,
    GraduationEvent,
    Recording,
    SessionEntry,
    Student,
    User,
)
from app.services import announcements, config_loader
from app.services.checkin_links import make_card_code

PASSWORD = "a-test-password"


def run(coro_fn):
    async def main():
        config_loader._session_options.clear()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            return await coro_fn()
        finally:
            await engine.dispose()

    return asyncio.run(main())


def db_test(fn):
    """Run an async test body against a fresh database."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return run(lambda: fn(*args, **kwargs))

    return wrapper


async def make_session(label="Honors Medallion", roster=True, requires=("major", "honors")) -> str:
    async with async_session() as db:
        event = GraduationEvent(name=f"Event for {label}", active=True)
        db.add(event)
        await db.flush()
        session = CeremonySession(
            event_id=event.id, label=label, date="2026-12-10", time="11:00 AM", session_order=1
        )
        db.add(session)
        await db.commit()
        session_id = session.id
    config_loader._session_options[session_id] = {
        "roster": roster,
        "form": None,
        "enroll": None,
        "requires": list(requires),
    }
    return session_id


async def add_student(
    name, *, r_number=None, email=None, major=None, ipa=None, response_id=None, status="complete"
) -> str:
    async with async_session() as db:
        student = Student(
            typed_name=name,
            r_number=r_number,
            email=email,
            major=major,
            ms_form_response_id=response_id,
        )
        db.add(student)
        await db.flush()
        if ipa is not None:
            db.add(Recording(student_id=student.id, ipa_representation=ipa, processing_status=status))
        await db.commit()
        return student.id


async def add_recording(student_id, *, ipa=None, status="complete") -> str:
    async with async_session() as db:
        recording = Recording(student_id=student_id, ipa_representation=ipa, processing_status=status)
        db.add(recording)
        await db.commit()
        return recording.id


async def add_entry(
    session_id, student_id, *, honors="honors", major=None, major_2=None, played=False
) -> str:
    async with async_session() as db:
        entry = SessionEntry(
            session_id=session_id,
            student_id=student_id,
            honors_level=honors,
            major=major,
            major_2=major_2,
            played=played,
        )
        db.add(entry)
        await db.commit()
        return entry.id


async def add_ready_entry(
    session_id, name, *, ipa="ˈtɛst", honors="honors", major="Biology"
) -> tuple[str, str]:
    """A student with a current clip, as if announcements had been generated."""
    student_id = await add_student(name, ipa=ipa)
    entry_id = await add_entry(session_id, student_id, honors=honors, major=major)
    async with async_session() as db:
        for entry in await announcements._load_entries(db, session_id):
            if entry.id == entry_id:
                entry.announcement_key = announcements.announcement_key(entry, entry.student)
                entry.announcement_audio_path = f"clip-{entry_id}.mp3"
        await db.commit()
    return student_id, entry_id


async def make_user(username, role="admin") -> None:
    async with async_session() as db:
        db.add(User(username=username, password_hash=hash_password(PASSWORD), role=role))
        await db.commit()


@contextlib.asynccontextmanager
async def client():
    """The real app, called in process, with no network and no startup hooks."""
    from app.api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def login(c, username):
    resp = await c.post("/admin/login/local", data={"username": username, "password": PASSWORD})
    assert resp.status_code == 303 and "failed" not in resp.headers["location"], resp.text
    return resp


async def scan(c, session_id, student_id):
    return await c.post(
        "/admin/api/ceremony/scan", json={"code": make_card_code(session_id, student_id)}
    )
