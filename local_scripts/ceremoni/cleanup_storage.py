"""Delete audio in the Supabase bucket that no database row points at.

    python cleanup_storage.py

Deleting a student does not remove their audio, and nothing reconciles the
two, so files pile up. This is the same check the dashboard exposes at
POST /admin/api/storage/cleanup, run from a terminal instead of a browser
console, because deleting objects from a bucket cannot be undone and that
is a poor thing to trigger with a pasted one-liner.

It reports first and always waits for the word delete.

THE GUARD THAT MATTERS: the database decides what is referenced, and the
bucket is shared by every environment. Point this at a local database
while the bucket is the real one and every production recording looks
unreferenced, so it would offer to delete all of them. It refuses that
combination outright.
"""

import os
import sys

# These tools read .env and the sqlite database by relative path, and the
# project root is where those are. Moving to it means the script behaves the
# same whichever directory it is started from: run from here instead, .env
# is not found, Supabase config silently vanishes and the storage backend
# quietly becomes the local disk.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import asyncio

from app.config import settings
from app.services.storage_cleanup import PREFIX, _referenced_keys, _stored_keys
from app.services.storage import storage

from check_duplicates import _host_only, _normalise


def _is_local(url: str) -> bool:
    return url.startswith("sqlite") or "localhost" in url or "127.0.0.1" in url


async def main() -> None:
    # This only knows how to list a Supabase bucket, and storage.py picks its
    # backend off the same two settings, so without them there is nothing to
    # compare against and delete_from_path would be aiming somewhere else.
    if not (settings.supabase_url and settings.supabase_service_key):
        print("Supabase is not configured here, so there is no bucket to clean.")
        return

    url = os.environ.get("DATABASE_URL") or settings.database_url
    print(f"Database: {_host_only(url)}")
    print(f"Bucket:   {settings.supabase_bucket}")
    if input("Is that the pair you mean? [y/N] ").strip().lower() != "y":
        import getpass

        url = getpass.getpass("DATABASE_URL (not echoed): ").strip()
        if not url:
            print("Nothing to connect to.")
            return
        print(f"Database: {_host_only(url)}")

    try:
        url = _normalise(url)
    except RuntimeError as e:
        print(f"\n{e}")
        return

    if _is_local(url) and settings.supabase_bucket:
        print(
            "\nRefusing to run. That is a local database and a shared bucket, so"
            "\nevery recording the real database knows about would look"
            "\nunreferenced and this would offer to delete all of it."
            "\n\nRun it with the production DATABASE_URL, or not at all."
        )
        return

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.dburl import connect_args, normalize

    # The shared settings: TLS verified against the pinned Supabase CA,
    # and the pooler's statement cache off. This was a copy here that
    # said ssl="require", which encrypts without checking who answers.
    engine = create_async_engine(
        normalize(url), connect_args=connect_args(url), hide_parameters=True
    )
    # expire_on_commit=False, as app/db.py has: otherwise reading any
    # attribute after a commit reloads the row, and a lazy load there
    # is IO where asyncio cannot do it, which raises MissingGreenlet.
    Session = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with Session() as db:
            referenced = await _referenced_keys(db)
    except Exception as e:
        await engine.dispose()
        print(f"\nCould not read from {_host_only(url)}:\n  {type(e).__name__}: {e}")
        return
    finally:
        await engine.dispose()

    print(f"\n{len(referenced)} file(s) are referenced by the database.")
    stored = _stored_keys()
    print(f"{len(stored)} file(s) are in the bucket.")

    orphans = sorted(key for key in stored if key not in referenced)
    # A referenced key that is not in the bucket is the opposite problem and
    # worth knowing about: a row pointing at audio that is not there plays
    # nothing, and no amount of cleaning up fixes it.
    missing = sorted(key for key in referenced if key not in stored)

    if missing:
        print(f"\n{len(missing)} file(s) the database expects are NOT in the bucket:")
        for key in missing[:20]:
            print(f"  {key}")
        if len(missing) > 20:
            print(f"  and {len(missing) - 20} more")
        print("Those rows point at audio that does not exist. Nothing here fixes that.")

    if not orphans:
        print("\nNothing unreferenced. The bucket and the database agree.")
        return

    folders: dict[str, int] = {}
    for key in orphans:
        folders[key.split("/")[0]] = folders.get(key.split("/")[0], 0) + 1

    print(f"\n{len(orphans)} unreferenced file(s) across {len(folders)} student folder(s):")
    for key in orphans[:30]:
        print(f"  {key}")
    if len(orphans) > 30:
        print(f"  and {len(orphans) - 30} more")

    print("\n" + "=" * 72)
    print(f"Delete {len(orphans)} file(s) from bucket {settings.supabase_bucket!r}.")
    print("This cannot be undone. There is no copy of this audio anywhere else,")
    print("and for anyone whose Form response has been deleted there is nothing")
    print("left to re-sync from either.")
    print("=" * 72)
    print("\nType delete to apply, anything else to stop.")
    if input("> ").strip().lower() != "delete":
        print("Stopped. Nothing was deleted.")
        return

    deleted = 0
    failed = []
    for key in orphans:
        try:
            if await storage.delete_from_path(PREFIX + key):
                deleted += 1
            else:
                failed.append(key)
        except Exception as e:
            failed.append(f"{key}: {e}")

    print(f"\nDeleted {deleted} of {len(orphans)} file(s).")
    if failed:
        print(f"{len(failed)} could not be deleted:")
        for item in failed[:20]:
            print(f"  {item}")


if __name__ == "__main__":
    asyncio.run(main())
