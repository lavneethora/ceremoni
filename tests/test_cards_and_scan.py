"""Card codes, the card sheet, and scanning a card at the stage."""

import pytest

from app.db import async_session
from app.models import SessionEntry, Student
from app.services import announcements
from app.services.checkin_links import make_card_code, parse_card_code
from helpers import (
    add_entry,
    add_ready_entry,
    add_student,
    client,
    db_test,
    login,
    make_session,
    make_user,
    scan,
)


def test_a_card_code_names_its_student_and_session():
    code = make_card_code("session-1", "student-1")
    assert code.startswith("CRMNI1:")
    assert parse_card_code(code) == ("session-1", "student-1")
    assert parse_card_code("  " + code + "\n") == ("session-1", "student-1")


def test_a_card_code_cannot_be_edited_to_point_at_someone_else():
    code = make_card_code("session-1", "student-1")
    prefix, session_id, student_id, signature = code.split(":")
    forged = [
        ":".join([prefix, session_id, "student-2", signature]),
        ":".join([prefix, "session-2", student_id, signature]),
        ":".join([prefix, session_id, student_id, "0" * len(signature)]),
        ":".join(["OTHER", session_id, student_id, signature]),
        code + ":extra",
        "",
        "not a card",
    ]
    assert all(parse_card_code(c) is None for c in forged)
    assert parse_card_code(None) is None


@db_test
async def test_scanning_gives_places_in_the_order_cards_arrive():
    session_id = await make_session()
    ann, _ = await add_ready_entry(session_id, "Ann Example")
    bo, _ = await add_ready_entry(session_id, "Bo Example")
    await make_user("stage")

    async with client() as c:
        await login(c, "stage")
        first = (await scan(c, session_id, bo)).json()
        second = (await scan(c, session_id, ann)).json()
        again = (await scan(c, session_id, bo)).json()

    assert (first["typed_name"], first["position"], first["already_played"]) == ("Bo Example", 1, False)
    assert (second["typed_name"], second["position"], second["already_played"]) == ("Ann Example", 2, False)
    # The same card twice changes nothing: same place, flagged as already announced.
    assert (again["position"], again["already_played"]) == (1, True)
    assert second["audio_url"].startswith("/audio/announcement/")


@db_test
async def test_a_reset_starts_the_order_over():
    session_id = await make_session()
    ann, _ = await add_ready_entry(session_id, "Ann Example")
    bo, _ = await add_ready_entry(session_id, "Bo Example")
    await make_user("stage")

    async with client() as c:
        await login(c, "stage")
        await scan(c, session_id, bo)
        await scan(c, session_id, ann)
        assert (await c.post(f"/admin/api/ceremony/reset?session_id={session_id}")).status_code == 200
        after = (await scan(c, session_id, ann)).json()

    # Not number 2: the rehearsal's order must not carry into the real thing.
    assert (after["position"], after["already_played"]) == (1, False)


@db_test
async def test_a_student_without_a_current_clip_is_refused_not_announced_from_their_spelling():
    session_id = await make_session()
    student_id = await add_student("Quinn Example")
    await add_entry(session_id, student_id, major="Biology")
    await make_user("stage")

    async with client() as c:
        await login(c, "stage")
        resp = await scan(c, session_id, student_id)

    assert resp.status_code == 409 and "Quinn Example" in resp.json()["detail"]


@db_test
async def test_a_clip_that_has_gone_stale_is_refused():
    session_id = await make_session()
    student_id, entry_id = await add_ready_entry(session_id, "Pat Example")
    await make_user("stage")
    async with async_session() as db:
        (await db.get(SessionEntry, entry_id)).major = "Chemistry"
        await db.commit()

    async with client() as c:
        await login(c, "stage")
        resp = await scan(c, session_id, student_id)

    assert resp.status_code == 409 and "out of date" in resp.json()["detail"]


@db_test
async def test_a_clip_missing_a_required_distinction_is_refused():
    session_id = await make_session()
    student_id, _ = await add_ready_entry(session_id, "Pat Example", honors=None)
    await make_user("stage")

    async with client() as c:
        await login(c, "stage")
        resp = await scan(c, session_id, student_id)

    assert resp.status_code == 409 and "an honors level" in resp.json()["detail"]


@db_test
async def test_a_real_code_for_a_student_not_on_the_roster_is_a_404():
    session_id = await make_session()
    stranger = await add_student("Sam Stranger", ipa="ˈsæm")
    await make_user("stage")

    async with client() as c:
        await login(c, "stage")
        resp = await scan(c, session_id, stranger)

    assert resp.status_code == 404


@db_test
async def test_a_forged_or_unreadable_code_is_a_400():
    await make_user("stage")
    async with client() as c:
        await login(c, "stage")
        forged = make_card_code("s", "t")[:-1] + "0"
        for code in (forged, "garbage", ""):
            resp = await c.post("/admin/api/ceremony/scan", json={"code": code})
            assert resp.status_code == 400
        assert (await c.post("/admin/api/ceremony/scan", json=["not", "an", "object"])).status_code == 400


@db_test
async def test_scanning_needs_a_sign_in():
    async with client() as c:
        resp = await c.post("/admin/api/ceremony/scan", json={"code": make_card_code("s", "t")})
    assert resp.status_code == 401


@db_test
async def test_a_reader_account_can_scan_but_nothing_else():
    session_id = await make_session()
    student_id, _ = await add_ready_entry(session_id, "Pat Example")
    await make_user("reader", role="reader")

    async with client() as c:
        await login(c, "reader")
        assert (await scan(c, session_id, student_id)).status_code == 200
        assert (await c.get(f"/admin/api/sessions/{session_id}/cards")).status_code == 403
        assert (await c.get("/admin/api/students")).status_code == 403
        assert (await c.post("/admin/api/sync")).status_code == 403
        assert (await c.post(f"/admin/api/ceremony/reset?session_id={session_id}")).status_code == 403
        assert (await c.delete(f"/admin/api/sessions/{session_id}/roster")).status_code == 403


@db_test
async def test_the_card_sheet_has_a_code_only_for_students_with_a_clip():
    session_id = await make_session()
    ready, _ = await add_ready_entry(session_id, "Ann Example")
    waiting = await add_student("Quinn Example")
    await add_entry(session_id, waiting)
    await make_user("admin1")

    async with client() as c:
        await login(c, "admin1")
        cards = {x["typed_name"]: x for x in (await c.get(f"/admin/api/sessions/{session_id}/cards")).json()["cards"]}

    assert cards["Ann Example"]["ready"] is True
    assert parse_card_code(cards["Ann Example"]["code"]) == (session_id, ready)
    # Still on the sheet, so nobody is missing from the stack, but nothing to scan.
    assert cards["Quinn Example"]["ready"] is False and cards["Quinn Example"]["code"] is None


@db_test
async def test_the_card_sheet_only_exists_for_a_roster_session():
    session_id = await make_session(label="By college", roster=False)
    await make_user("admin1")
    async with client() as c:
        await login(c, "admin1")
        resp = await c.get(f"/admin/api/sessions/{session_id}/cards")
    assert resp.status_code == 400


@db_test
async def test_the_printed_card_carries_the_college_even_without_a_recording():
    session_id = await make_session()
    student_id = await add_student("Pat Example")
    await add_entry(session_id, student_id, major="Biology")
    async with async_session() as db:
        (await db.get(Student, student_id)).college = "College of Arts"
        await db.commit()
    await make_user("organizer", role="admin")

    async with client() as c:
        await login(c, "organizer")
        card = (await c.get(f"/admin/api/sessions/{session_id}/cards")).json()["cards"][0]

    assert card["college"] == "College of Arts" and card["code"] is None


@db_test
async def test_a_scan_returns_the_college_the_reader_shows_beside_the_major():
    session_id = await make_session()
    student_id, _ = await add_ready_entry(session_id, "Pat Example")
    async with async_session() as db:
        (await db.get(Student, student_id)).college = "College of Arts"
        await db.commit()
        # The college is part of what the clip says, so the clip is made again
        for entry in await announcements._load_entries(db, session_id):
            entry.announcement_key = announcements.announcement_key(entry, entry.student)
        await db.commit()
    await make_user("stage")

    async with client() as c:
        await login(c, "stage")
        body = (await scan(c, session_id, student_id)).json()

    assert body["major"] == "Biology" and body["college"] == "College of Arts"
