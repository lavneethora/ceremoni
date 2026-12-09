"""
Load ceremony setup from ceremony.yaml into the database.

Events are matched by name and sessions by (event name, session label), so
their IDs stay stable across restarts and reloads. A session removed from the
YAML is deleted only when no entries reference it.
"""

import os

import yaml
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.db import async_session
from app.models import (
    CeremonySession,
    GraduationEvent,
    SessionCollege,
    SessionEntry,
)


CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "ceremony.yaml")

VALID_ENROLL = (None, "form")
VALID_REQUIRES = ("major", "honors", "college")

_session_options: dict[str, dict] = {}


def get_session_options(session_id: str) -> dict:
    """Per-session YAML options ("roster", "form", "enroll", "requires"), rebuilt on every load."""
    return _session_options.get(
        session_id,
        {"roster": False, "form": None, "enroll": None, "requires": []},
    )


def any_sessions_loaded() -> bool:
    """Whether ceremony.yaml loaded at all.

    A config that failed to validate leaves this empty, and then every
    session looks unknown, which is a different problem from a stale id.
    """
    return bool(_session_options)


def known_session(session_id: str) -> bool:
    """Whether this id belongs to a session the loaded config knows about.

    Lets callers tell "this session uses the default Form" apart from "this
    id means nothing", so a stale id from an open tab fails loudly instead of
    quietly syncing whichever Form the environment names.
    """
    return session_id in _session_options


def session_forms() -> list[dict]:
    """Every Form named by a session, for finding one by its key."""
    return [o["form"] for o in _session_options.values() if o.get("form")]


def _form_options(session_data: dict) -> dict | None:
    """Which Microsoft Form this session syncs from, or None for the default.

    A ceremony that collects its own submissions gets its own Form, which means
    its own response workbook and its own upload folder. Sessions that say
    nothing here keep using the Form named in the environment, so adding a
    second one is a YAML change rather than a redeploy.
    """
    form = session_data.get("form")
    if not form:
        return None
    return {
        "key": form.get("key"),
        "workbook": form.get("workbook"),
        "folder": form.get("folder"),
    }


def _validate(config: dict) -> str | None:
    seen_events = set()
    # key -> (workbook, folder), so the same key never names two different
    # Forms. Seeded with the environment's Form, since a session reusing that
    # key for a different workbook collides just as badly as two sessions do.
    forms_by_key: dict[str, tuple] = {
        settings.ms_form_key: (settings.ms_workbook_name, settings.ms_forms_folder)
    }
    keys_by_form: dict[tuple, str] = {v: k for k, v in forms_by_key.items()}
    for event_data in config["events"]:
        name = event_data.get("name")
        if not name:
            return "Every event needs a name"
        if name in seen_events:
            return f"Duplicate event name: {name}"
        seen_events.add(name)

        seen_labels = set()
        for session_data in event_data.get("sessions", []):
            label = session_data.get("label")
            if not label:
                return f"A session in '{name}' has no label"
            if label in seen_labels:
                return f"Duplicate session label '{label}' in '{name}'"
            seen_labels.add(label)
            if session_data.get("order") is not None:
                # Refused rather than ignored. order: seating used to mean
                # "announce only students who have taken a seat, in seat
                # order", and accepting it now would read as still doing
                # something.
                return (
                    f"Session '{label}' sets an order. That option is gone:"
                    " card scanning decides the order students are announced."
                )

            requires = session_data.get("requires") or []
            if not isinstance(requires, list):
                return f"Session '{label}' has a requires that is not a list"
            unknown = [r for r in requires if r not in VALID_REQUIRES]
            if unknown:
                return (
                    f"Session '{label}' requires {', '.join(unknown)}, which is not "
                    f"something an announcement has (allowed: {', '.join(VALID_REQUIRES)})"
                )

            enroll = session_data.get("enroll")
            if enroll not in VALID_ENROLL:
                return f"Session '{label}' has an invalid enroll (allowed: form)"
            if enroll == "form" and not session_data.get("form"):
                return (
                    f"Session '{label}' enrolls from its form but names no form. "
                    "Without one there is nothing to decide who submitted."
                )

            form = session_data.get("form")
            if form is not None:
                missing = [f for f in ("key", "workbook", "folder") if not form.get(f)]
                if missing:
                    return (
                        f"Session '{label}' has a form without {', '.join(missing)}. "
                        "All three are needed: the key scopes response ids, and the "
                        "workbook and folder are matched exactly in OneDrive."
                    )
                shape = (form["workbook"], form["folder"])
                if forms_by_key.setdefault(form["key"], shape) != shape:
                    return (
                        f"Session '{label}' reuses form key '{form['key']}' for a "
                        "different workbook or folder. Response ids are numbered from "
                        "1 per form and scoped by this key, so two forms sharing one "
                        "key would silently skip each other's submissions. If this key "
                        "matches MS_FORM_KEY, the environment names a different "
                        "workbook than this session does."
                    )
                if keys_by_form.setdefault(shape, form["key"]) != form["key"]:
                    return (
                        f"Session '{label}' gives form key '{form['key']}' to the same "
                        f"workbook already keyed '{keys_by_form[shape]}'. One Form under "
                        "two keys imports every response twice, once under each."
                    )
    return None


async def load_ceremony_config():
    """Read ceremony.yaml and sync it to the database."""
    path = os.path.abspath(CONFIG_PATH)
    if not os.path.exists(path):
        return {"status": "error", "message": f"ceremony.yaml not found at {path}"}

    with open(path) as f:
        config = yaml.safe_load(f)

    if not config or "events" not in config:
        return {"status": "error", "message": "ceremony.yaml has no events defined"}

    error = _validate(config)
    if error:
        return {"status": "error", "message": error}

    options: dict[str, dict] = {}
    keep_event_ids: set[str] = set()
    keep_session_ids: set[str] = set()
    sessions_total = 0
    removed = 0

    async with async_session() as session:
        result = await session.execute(
            select(GraduationEvent).options(selectinload(GraduationEvent.sessions))
        )
        events_by_name = {e.name: e for e in result.scalars().all()}

        for event_data in config["events"]:
            event = events_by_name.get(event_data["name"])
            if event is None:
                event = GraduationEvent(name=event_data["name"])
                session.add(event)
                sessions_by_label = {}
            else:
                sessions_by_label = {s.label: s for s in event.sessions}
            event.active = event_data.get("active", False)
            await session.flush()
            keep_event_ids.add(event.id)

            for i, session_data in enumerate(event_data.get("sessions", []), start=1):
                ceremony_session = sessions_by_label.get(session_data["label"])
                if ceremony_session is None:
                    ceremony_session = CeremonySession(
                        event_id=event.id,
                        label=session_data["label"],
                        date=session_data["date"],
                        time=session_data["time"],
                        session_order=i,
                    )
                    session.add(ceremony_session)
                else:
                    ceremony_session.date = session_data["date"]
                    ceremony_session.time = session_data["time"]
                    ceremony_session.session_order = i
                await session.flush()
                keep_session_ids.add(ceremony_session.id)
                sessions_total += 1

                await session.execute(
                    delete(SessionCollege).where(SessionCollege.session_id == ceremony_session.id)
                )
                for j, college_name in enumerate(session_data.get("colleges", []), start=1):
                    session.add(
                        SessionCollege(
                            session_id=ceremony_session.id,
                            college=college_name,
                            college_order=j,
                        )
                    )

                options[ceremony_session.id] = {
                    "roster": bool(session_data.get("roster", False)),
                    "form": _form_options(session_data),
                    "enroll": session_data.get("enroll"),
                    "requires": list(session_data.get("requires") or []),
                }

        stale = await session.execute(
            select(CeremonySession).where(CeremonySession.id.notin_(keep_session_ids))
        )
        for stale_session in stale.scalars().all():
            has_entries = await session.execute(
                select(SessionEntry.id).where(SessionEntry.session_id == stale_session.id).limit(1)
            )
            if has_entries.first() is not None:
                print(f"Config: keeping session '{stale_session.label}' (not in YAML, but it has entries)")
                continue
            await session.execute(delete(SessionCollege).where(SessionCollege.session_id == stale_session.id))
            await session.execute(delete(CeremonySession).where(CeremonySession.id == stale_session.id))
            removed += 1

        stale_events = await session.execute(
            select(GraduationEvent).where(GraduationEvent.id.notin_(keep_event_ids))
        )
        for stale_event in stale_events.scalars().all():
            has_sessions = await session.execute(
                select(CeremonySession.id).where(CeremonySession.event_id == stale_event.id).limit(1)
            )
            if has_sessions.first() is None:
                await session.execute(delete(GraduationEvent).where(GraduationEvent.id == stale_event.id))

        await session.commit()

    _session_options.clear()
    _session_options.update(options)

    return {
        "status": "ok",
        "events": len(keep_event_ids),
        "sessions": sessions_total,
        "removed": removed,
    }
