"""Shared setup for the tests.

The settings are chosen here, before anything imports the app, because
app.db and app.services.storage read them once at import. They point at a
throwaway sqlite file and a throwaway storage folder, and every key a real
.env could supply is blanked. Environment variables outrank .env, so a
developer's own .env cannot reach Supabase, OpenAI, Azure or Microsoft from
a test run. The check at the bottom refuses to run at all if that failed.
"""

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

_TMP = tempfile.mkdtemp(prefix="ceremoni_tests_")

# A stand-in for the public website, so the tests do not depend on the real
# one. It has pages that share a name with the app's own routes, which is the
# case the mount has to get right: the app must win for /admin and /health.
_SITE = os.path.join(_TMP, "site")
for _path, _text in {
    "index.html": "SITE HOME",
    "demo/index.html": "SITE DEMO",
    "admin/index.html": "SITE ADMIN MUST NOT BE SERVED",
    "health/index.html": "SITE HEALTH MUST NOT BE SERVED",
    "robots.txt": "User-agent: *",
}.items():
    _full = os.path.join(_SITE, _path)
    os.makedirs(os.path.dirname(_full), exist_ok=True)
    with open(_full, "w", encoding="utf-8") as _f:
        _f.write(_text)

os.environ.update(
    {
        "DATABASE_URL": f"sqlite+aiosqlite:///{_TMP}/test.db",
        "STORAGE_PATH": f"{_TMP}/storage",
        "SESSION_SECRET": "test-session-secret",
        "SITE_DIR": _SITE,
        "SESSION_COOKIE_SECURE": "false",
        # Blank, not unset: an unset variable would let .env fill it in.
        "SUPABASE_URL": "",
        "SUPABASE_SERVICE_KEY": "",
        "OPENAI_API_KEY": "",
        "AZURE_SPEECH_KEY": "",
        "MS_TENANT_ID": "",
        "MS_CLIENT_ID": "",
        "MS_CLIENT_SECRET": "",
        "ADMIN_EMAILS": "",
        # The defaults, so the form checks do not depend on a local .env.
        "MS_FORM_KEY": "form1",
        "MS_WORKBOOK_NAME": "Ceremoni - Graduation Name Pronunciation.xlsx",
        "MS_FORMS_FOLDER": "Ceremoni - Graduation Name Pronunciation",
        "TTS_VOICE": "en-US-DerekMultilingualNeural",
    }
)

from app.config import settings  # noqa: E402
from app.services.storage import LocalStorage, storage  # noqa: E402

if _TMP not in settings.database_url or not isinstance(storage, LocalStorage):
    raise RuntimeError(
        "The test settings did not take effect, so a test could touch a real "
        "database or real storage. Refusing to run."
    )
if settings.openai_api_key or settings.azure_speech_key or settings.supabase_url:
    raise RuntimeError("A real service key is set during tests. Refusing to run.")
