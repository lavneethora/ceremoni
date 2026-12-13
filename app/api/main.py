import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.db import async_session, init_db
from app.api.routes import reader_router, router
from app.api.admin_routes import router as admin_router
from app.auth import admin_or_reader, require_admin


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    # Load ceremony config from ceremony.yaml on startup; a bad config must not stop the site
    from app.services.config_loader import load_ceremony_config
    try:
        result = await load_ceremony_config()
        print(f"Ceremony config loaded: {result}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"Ceremony config FAILED to load, starting without reload: {e}")
    yield


app = FastAPI(title="Ceremoni", version="0.1.0", lifespan=lifespan)

_session_secret = settings.session_secret or settings.ms_client_secret
if not _session_secret:
    raise RuntimeError(
        "SESSION_SECRET (or MS_CLIENT_SECRET) must be set — refusing to start "
        "with a forgeable session key. Generate one: python -c 'import secrets; print(secrets.token_hex(32))'"
    )
@app.middleware("http")
async def end_sessions_for_changed_accounts(request: Request, call_next):
    """Stop honouring a local sign-in whose account changed or went away.

    Added before SessionMiddleware on purpose. Starlette runs the most
    recently added middleware outermost, so SessionMiddleware wraps this
    one and request.session is populated by the time this runs.

    This is the one place it can go. require_role is called inline in
    twenty six routes and is synchronous, so a lookup there would mean
    changing every call site; here it costs one lookup by indexed username
    on requests that carry a local session, and nothing polls the server
    often enough for that to matter.

    A session with kind "microsoft" has no password of ours to version. A
    session with neither kind nor pv predates this and ages out within the
    session lifetime.
    """
    user = request.session.get("user") or {}
    if user.get("kind") == "local":
        uid = user.get("uid")
        if not uid:
            # A local session from before accounts were identified by id.
            # Cleared rather than exempted, so the window where the check
            # could be skipped does not outlive this deploy.
            request.session.clear()
            return await call_next(request)

        from sqlalchemy import select

        from app.models import User

        async with async_session() as db:
            row = (
                await db.execute(
                    select(User.password_version, User.role).where(User.id == uid)
                )
            ).first()

        # No row means the account was deleted, and looking it up by id
        # rather than by name means a recreated username is a different
        # account rather than the same one. A different version means the
        # password changed. A different role means it was changed under
        # them, and carrying on with the old one would be wrong in the
        # permissive direction.
        if row is None or row.password_version != user.get("pv") or row.role != user.get("role"):
            request.session.clear()

    return await call_next(request)


@app.middleware("http")
async def keep_private_paths_out_of_search(request: Request, call_next):
    """Ask search engines to skip the app's own pages.

    The website at / is meant to be found. Everything below is the dashboard,
    the sign-in and the audio, none of which belongs in a search result.
    """
    response = await call_next(request)
    if request.url.path.startswith(("/admin", "/audio", "/api", "/auth")):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret,
    https_only=settings.session_cookie_secure,
    max_age=settings.session_max_age_seconds,
)

app.include_router(router)
app.include_router(reader_router)
app.include_router(admin_router)

# Static files and templates
static_dir = os.path.join(os.path.dirname(__file__), "..", "static")
templates_dir = os.path.join(os.path.dirname(__file__), "..", "templates")
os.makedirs(static_dir, exist_ok=True)
os.makedirs(templates_dir, exist_ok=True)

app.mount("/static", StaticFiles(directory=static_dir), name="static")
templates = Jinja2Templates(directory=templates_dir)


def _static_version() -> str:
    """A token that changes whenever a stylesheet or script does.

    Templates append it to every /static URL. Without it a browser keeps
    serving the css and js it cached before the last deploy, which looks like
    the deploy not having happened: the page is new, the behaviour is old, and
    the only cure is knowing to hard refresh.
    """
    newest = 0.0
    for root, _dirs, files in os.walk(static_dir):
        for name in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, name)))
            except OSError:
                continue
    return str(int(newest))


templates.env.globals["static_version"] = _static_version()


@app.get("/admin/dashboard")
async def dashboard(request: Request):
    user = require_admin(request)
    return templates.TemplateResponse(request, "dashboard.html", {"user": user})


@app.get("/admin/reader")
async def reader(request: Request):
    user = admin_or_reader(request)
    return templates.TemplateResponse(request, "reader.html", {"user": user})


@app.get("/admin/cards")
async def student_cards(request: Request):
    require_admin(request)
    return templates.TemplateResponse(request, "cards.html", {})


@app.get("/health")
async def health():
    """Liveness check that runs one real query, so it doubles as a keep-alive.

    Supabase pauses a free project after seven days with no database activity,
    and a request that only renders a page does not count: "/" redirects and
    "/admin" returns a template, neither of which touches Postgres. This sends
    SELECT 1 through the pool, which does count, and it fails loudly when the
    database is unreachable, so a scheduled ping is a canary on the whole path
    rather than only a way of keeping the timer from running out.

    Unauthenticated on purpose. It reveals nothing beyond the fact that the
    site is up, and anything that needs a login cannot serve as a keep-alive.
    """
    from sqlalchemy import text

    async with async_session() as session:
        await session.execute(text("SELECT 1"))
    return {"ok": True}


@app.get("/admin")
async def login_page(request: Request):
    # If already logged in, go to dashboard
    if request.session.get("user"):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/admin/dashboard")
    # failed=1 comes back from a rejected local sign-in, which redirects
    # rather than rendering, so a refresh cannot repost the password.
    failed = request.query_params.get("failed") == "1"
    return templates.TemplateResponse(request, "login.html", {"failed": failed})


# Added last, after every route above, so the website cannot shadow one.
from app.site_mount import DEFAULT_SITE_DIR, serve_site_or_login  # noqa: E402

serve_site_or_login(app, settings.site_dir or DEFAULT_SITE_DIR)
