"""The addresses the app answers, and a few it no longer does."""

from helpers import client, run


def test_the_root_goes_to_the_sign_in():
    async def go():
        async with client() as c:
            r = await c.get("/", follow_redirects=False)
            assert r.status_code in (302, 307) and r.headers["location"] == "/admin"

    run(go)


def test_the_apps_pages_are_kept_out_of_search():
    async def go():
        async with client() as c:
            for path in ("/admin", "/admin/reader", "/api/no-such-route"):
                r = await c.get(path)
                assert r.headers.get("x-robots-tag") == "noindex, nofollow", path

    run(go)


def test_an_unknown_address_is_not_found():
    async def go():
        async with client() as c:
            assert (await c.get("/no-such-page")).status_code == 404
            assert (await c.get("/api/no-such-route")).status_code == 404

    run(go)


def test_the_unused_upload_and_debug_addresses_are_gone():
    async def go():
        async with client() as c:
            for method, path in (
                ("POST", "/upload"),
                ("POST", "/process/none"),
                ("POST", "/approve/none"),
                ("GET", "/admin/api/debug/excel"),
            ):
                assert (await c.request(method, path)).status_code == 404, path

    run(go)
