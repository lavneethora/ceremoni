"""Correct how one student's name is said, by ear.

    python local_scripts/ceremoni/fix_pronunciation.py

Pick a student, hear their announcement, type how a word SHOULD sound in plain
letters (capitals for the stressed part, like WAIR-tuh), hear it again, and
repeat until it is right. Nothing is written until you say save, and you see
the old and new sound first.

Needs the OpenAI and Azure keys in .env (the same ones the app uses) and a
production DATABASE_URL, which it asks for and never prints. The names it
prints stay on this screen, so do not paste them anywhere.

Afterwards click "Generate announcements" on the dashboard. Do not press the
re-process button for a student fixed here, or it goes back to how the
recording was heard.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio
import subprocess
import tempfile

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models import CeremonySession, Recording, SessionEntry, Student
from app.services import announcements, tts_generator
from app.services.phonetic_converter import (
    AZURE_EN_US_IPA,
    IPA_REGROUP_MODEL,
    _extract_ipa,
    _get_client,
)


def _host_only(url: str) -> str:
    return url.split("@")[-1] if "@" in url else url


def respell_to_ipa(respelling: str, name: str) -> str:
    """IPA for a respelling like "WAIR-tuh", or "" if the answer was not IPA.

    Asked up to three times, because this model thinks before it answers and
    a short allowance can be used up thinking, leaving an empty reply.
    """
    last = ""
    for _ in range(3):
        last = _ask(respelling, name)
        ipa = _extract_ipa(last)
        if ipa:
            return ipa
    print(f"  The model answered: {last[:80]!r}" if last else "  The model gave no answer.")
    return ""


def _ask(respelling: str, name: str) -> str:
    response = _get_client().chat.completions.create(
        model=IPA_REGROUP_MODEL,
        max_completion_tokens=3000,
        messages=[
            {"role": "system", "content": (
                "You turn an English respelling of how a name sounds into IPA. "
                "Capital letters mark the stressed syllable. Hyphens separate syllables. "
                "Use ONLY these symbols:\n" + AZURE_EN_US_IPA + "\n"
                "Put ˈ before the stressed syllable. Use t for a plain T sound, and never "
                "θ or ð unless the respelling spells TH. Put one space between words of "
                "the respelling and none inside a word. Reply with the IPA and nothing else."
            )},
            {"role": "user", "content": f"The name is {name}.\nRespelling: {respelling}"},
        ],
    )
    return (response.choices[0].message.content or "").strip()


def hear(entry, student, ipa: str) -> None:
    """The whole announcement, made the way Generate makes it."""
    audio = tts_generator._generate_announcement_sync(
        student.typed_name,
        ipa,
        announcements.effective_major(entry, student),
        announcements.effective_college(student),
    )
    path = os.path.join(tempfile.mkdtemp(prefix="ceremoni_fix_"), "clip.mp3")
    with open(path, "wb") as f:
        f.write(audio)
    if os.environ.get("CEREMONI_NO_PLAY"):
        return
    try:
        subprocess.run(["afplay", path], check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print(f"  (could not play it here; the file is {path})")


def show(student, ipa: str) -> None:
    words, sounds = student.typed_name.split(), ipa.split()
    if len(words) == len(sounds):
        for i, (word, sound) in enumerate(zip(words, sounds), start=1):
            print(f"    {i}  {word:<20} {sound}")
    else:
        print(f"    {student.typed_name}   {ipa}")


def edit(student, ipa: str, command: str) -> str | None:
    """The new IPA for what was typed, or None if it could not be made."""
    words, sounds = student.typed_name.split(), ipa.split()
    if command.lower().startswith("ipa "):
        return command[4:].strip()

    head, _, rest = command.partition(" ")
    if head.isdigit() and rest.strip():
        n = int(head)
        if len(words) != len(sounds) or not 1 <= n <= len(words):
            print("  Word numbers only work when the name and its sounds have the same number of words.")
            return None
        rest = rest.strip()
        if rest.lower().startswith("ipa "):
            made = rest[4:].strip().replace(" ", "")
        else:
            made = respell_to_ipa(rest, words[n - 1]).replace(" ", "")
        if not made:
            print("  That did not turn into sounds. Try spelling it differently.")
            return None
        sounds[n - 1] = made
        return " ".join(sounds)

    made = respell_to_ipa(command, student.typed_name)
    if not made:
        print("  That did not turn into sounds. Try spelling it differently.")
    return made or None


HELP = """  How to answer:
    2 WAIR-tuh      say word 2 like that (capitals are the stressed part)
    2 ipa ˈwiːliː   give word 2's sounds yourself
    WAIR-tuh        or type the whole name like that
    ipa ˈwɛrtə      or give the sounds yourself
    r               hear it again
    u               go back to how it was
    s               save this
    b               leave this student without saving"""


async def fix_one(db, entry) -> None:
    student = entry.student
    original = announcements._ipa_for(student)
    ipa = original
    print(f"\n{student.typed_name}   ({announcements.effective_major(entry, student)}, "
          f"{announcements.effective_college(student)})")
    show(student, ipa)
    print(HELP)
    hear(entry, student, ipa)

    while True:
        command = input("\n> ").strip()
        if not command or command == "r":
            hear(entry, student, ipa)
        elif command == "?":
            print(HELP)
        elif command == "u":
            ipa = original
            print("  Back to how it was.")
            show(student, ipa)
            hear(entry, student, ipa)
        elif command == "b":
            print("  Left as it was.")
            return
        elif command == "s":
            if ipa == original:
                print("  Nothing has changed.")
                continue
            print(f"\n  Was: {original}\n  Now: {ipa}")
            if input("  Save this for " + student.typed_name + "? [y/N] ").strip().lower() != "y":
                continue
            recording = next(
                r for r in sorted(student.recordings, key=lambda r: r.id) if (r.ipa_representation or "").strip()
            )
            recording.ipa_representation = ipa
            await db.commit()
            print("  Saved. Click Generate announcements on the dashboard, and do not press re-process for them.")
            return
        else:
            try:
                made = edit(student, ipa, command)
            except Exception as e:
                print(f"  Could not do that: {type(e).__name__}: {e}")
                continue
            if made:
                ipa = made
                show(student, ipa)
                hear(entry, student, ipa)


async def main() -> None:
    if not settings.openai_api_key or not settings.azure_speech_key:
        print("The OpenAI and Azure keys are not in .env, so this cannot make or play sounds.")
        return
    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    if input("Is that the one you mean? [y/N] ").strip().lower() != "y":
        import getpass

        url = getpass.getpass("DATABASE_URL (not echoed): ").strip()
        if not url:
            print("Nothing to connect to.")
            return
        print(f"Database: {_host_only(url)}")

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.dburl import connect_args, normalize, redact

    url = url.split("?")[0]
    engine = create_async_engine(normalize(url), connect_args=connect_args(url), hide_parameters=True)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with Session() as db:
            sessions = (await db.execute(select(CeremonySession.id, CeremonySession.label))).all()
            medallion = [s for s in sessions if "medallion" in s.label.lower()] or sessions
            if len(medallion) != 1:
                print("Which session? Found: " + ", ".join(s.label for s in sessions))
                return
            while True:
                entries = (await db.execute(
                    select(SessionEntry)
                    .where(SessionEntry.session_id == medallion[0].id)
                    .options(selectinload(SessionEntry.student).selectinload(Student.recordings))
                )).scalars().all()
                have = sorted(
                    (e for e in entries if announcements._ipa_for(e.student)),
                    key=lambda e: e.student.typed_name.casefold(),
                )
                print(f"\n{medallion[0].label}: {len(have)} students with a pronunciation")
                for i, e in enumerate(have, start=1):
                    print(f"  {i:>3}  {e.student.typed_name}")
                pick = input("\nNumber or part of a name (Enter to finish): ").strip()
                if not pick:
                    return
                if pick.isdigit() and 1 <= int(pick) <= len(have):
                    chosen = [have[int(pick) - 1]]
                else:
                    chosen = [e for e in have if pick.casefold() in e.student.typed_name.casefold()]
                if len(chosen) != 1:
                    print("  That matched " + ("nobody." if not chosen else f"{len(chosen)} students, be more specific."))
                    continue
                await fix_one(db, chosen[0])
    except Exception as e:
        print(f"\n{type(e).__name__}: {redact(str(e), url)}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
