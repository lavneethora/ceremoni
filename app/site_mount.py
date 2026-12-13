"""Serve the public website from this app, after every route of its own.

The website lives in its own repository and is pulled in as the `site`
folder. It is added last on purpose: a route added after it would never be
reached, so the website would answer for /admin and /health instead of the
app. When the folder is missing the app still starts and "/" goes to the
sign-in page, which is how it behaved before the website was added.
"""

import os

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Where the website's pages are inside the `site` submodule
DEFAULT_SITE_DIR = os.path.join(ROOT, "site", "public")


def serve_site_or_login(app: FastAPI, directory: str) -> bool:
    """Mount the website at "/" if it is there, else send "/" to /admin.

    Call this after every other route is registered. Returns whether the
    website is being served.
    """
    if os.path.isfile(os.path.join(directory, "index.html")):
        app.mount("/", StaticFiles(directory=directory, html=True), name="site")
        return True

    print(f"Site: no index.html in {directory}, so the website is not served")

    @app.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/admin")

    return False
