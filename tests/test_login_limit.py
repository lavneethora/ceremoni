"""Guessing is limited by the visitor's real address, not one they make up."""

import contextlib

import httpx
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import auth
from helpers import PASSWORD, make_user, run


@contextlib.asynccontextmanager
async def client():
    """The app behind the same proxy setting as the Dockerfile, which is what
    lets a made up X-Forwarded-For become request.client."""
    from app.api.main import app

    behind_proxy = ProxyHeadersMiddleware(app, trusted_hosts="*")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=behind_proxy), base_url="http://test") as c:
        yield c


def _forget_failures():
    auth._FAILS_BY_ACCOUNT.clear()
    auth._FAILS_BY_ADDRESS.clear()


async def _try(c, password, address, forwarded):
    headers = {"x-forwarded-for": forwarded}
    if address:
        headers["cf-connecting-ip"] = address
    r = await c.post("/admin/login/local", data={"username": "someone", "password": password}, headers=headers)
    return "failed" not in r.headers["location"]


def test_changing_the_forwarded_header_does_not_reset_the_count():
    async def go():
        _forget_failures()
        await make_user("someone")
        async with client() as c:
            for i in range(auth.FAIL_LIMIT):
                assert not await _try(c, "wrong", "203.0.113.5", f"198.51.100.{i}")
            # Even the right password is refused from that address now
            assert not await _try(c, PASSWORD, "203.0.113.5", "198.51.100.200")
        _forget_failures()

    run(go)


def test_one_address_failing_does_not_lock_out_another():
    async def go():
        _forget_failures()
        await make_user("someone")
        async with client() as c:
            for _ in range(auth.FAIL_LIMIT):
                await _try(c, "wrong", "203.0.113.5", "198.51.100.1")
            assert await _try(c, PASSWORD, "203.0.113.9", "198.51.100.1")
        _forget_failures()

    run(go)


def test_a_failed_sign_in_logs_the_address_and_not_what_was_typed(capsys):
    async def go():
        _forget_failures()
        async with client() as c:
            await c.post(
                "/admin/login/local",
                data={"username": "typed-a-secret-here", "password": "x"},
                headers={"cf-connecting-ip": "203.0.113.5"},
            )
        _forget_failures()

    run(go)
    out = capsys.readouterr().out
    assert "Sign-in failed from 203.0.113.5" in out and "typed-a-secret-here" not in out
