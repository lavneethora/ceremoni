"""The public website is served from the same app, and must never get in the
way of the app's own pages."""

import os

from fastapi import FastAPI

from app.site_mount import serve_site_or_login
from helpers import client, run


def test_the_website_is_served_at_the_root():
    async def go():
        async with client() as c:
            home = await c.get("/")
            assert home.status_code == 200 and home.text == "SITE HOME"
            demo = await c.get("/demo/")
            assert demo.status_code == 200 and demo.text == "SITE DEMO"
            robots = await c.get("/robots.txt")
            assert robots.status_code == 200

    run(go)


def test_the_app_wins_over_a_website_page_with_the_same_name():
    async def go():
        async with client() as c:
            admin = await c.get("/admin")
            assert admin.status_code == 200
            assert "SITE ADMIN" not in admin.text
            health = await c.get("/health")
            assert health.json() == {"ok": True}
            # Not behind a sign-in, and not the website either
            reader = await c.get("/admin/reader")
            assert reader.status_code == 401
            assert "SITE" not in reader.text

    run(go)


def test_the_website_is_the_last_thing_the_app_looks_at():
    from app.api.main import app

    names = [getattr(r, "name", None) for r in app.routes]
    assert names[-1] == "site", "the website must be mounted after every route"
    assert names.count("site") == 1


def test_an_unknown_address_is_not_found():
    async def go():
        async with client() as c:
            assert (await c.get("/no-such-page")).status_code == 404
            assert (await c.get("/api/no-such-route")).status_code == 404

    run(go)


def test_the_apps_pages_are_kept_out_of_search_and_the_website_is_not():
    async def go():
        async with client() as c:
            for path in ("/admin", "/admin/reader", "/api/no-such-route"):
                r = await c.get(path)
                assert r.headers.get("x-robots-tag") == "noindex, nofollow", path
            assert "x-robots-tag" not in (await c.get("/")).headers
            assert "x-robots-tag" not in (await c.get("/demo/")).headers

    run(go)


def test_without_the_website_the_app_still_starts_and_the_root_signs_in(tmp_path):
    import httpx

    app = FastAPI()
    assert serve_site_or_login(app, str(tmp_path / "missing")) is False

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/", follow_redirects=False)
            assert r.status_code in (302, 307) and r.headers["location"] == "/admin"

    run(go)


def test_an_empty_site_folder_counts_as_missing(tmp_path):
    # A submodule that was not checked out leaves an empty folder
    (tmp_path / "public").mkdir()
    assert serve_site_or_login(FastAPI(), str(tmp_path / "public")) is False


def test_no_app_route_is_hidden_by_a_name_the_real_website_uses():
    """Checked against the real website when it is there (CI checks it out)."""
    from app.api.main import app
    from app.site_mount import DEFAULT_SITE_DIR

    if not os.path.isfile(os.path.join(DEFAULT_SITE_DIR, "index.html")):
        return
    site_names = {n.removesuffix("/") for n in os.listdir(DEFAULT_SITE_DIR)}
    for route in app.routes:
        path = getattr(route, "path", "")
        if getattr(route, "name", None) == "site" or path in ("", "/"):
            continue
        first = path.strip("/").split("/")[0]
        assert first not in site_names, f"the website has a {first!r} that the app route {path} shares"
