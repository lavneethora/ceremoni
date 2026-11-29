"""
Signed values for the printed cards.

A card carries an HMAC of what it unlocks, so one cannot be guessed or
edited to point at another student or another session. The key is derived
from the session secret with a label, so it is never the same key that
signs login cookies.

There used to be signed links and a short lived confirm token here too,
for students checking themselves in from their phones. Card scanning
replaced that, and nothing signed here expires.
"""

import hashlib
import hmac

from app.config import settings


def _secret() -> bytes:
    secret = settings.session_secret or settings.ms_client_secret
    if not secret:
        raise RuntimeError("SESSION_SECRET must be set")
    return secret.encode()


def _key(label: str) -> bytes:
    return hmac.new(_secret(), label.encode(), hashlib.sha256).digest()


def _sign(label: str, message: str) -> str:
    return hmac.new(_key(label), message.encode(), hashlib.sha256).hexdigest()[:32]


# A card is printed weeks before the ceremony and has to survive a roster
# re-import, so it signs the student rather than their roster entry: entries are
# deleted and recreated by import_roster, student ids are not. Nothing here
# expires, unlike the confirm token.
CARD_PREFIX = "CRMNI1"


def card_signature(session_id: str, student_id: str) -> str:
    return _sign("student-card-v1", f"card:{session_id}:{student_id}")


def make_card_code(session_id: str, student_id: str) -> str:
    """What goes in the QR: deliberately not a URL.

    A URL would mean a phone that scans a dropped card opens a page naming a
    student. This shows an opaque string instead, and the Reader decodes it
    locally without asking the network who it belongs to.
    """
    return f"{CARD_PREFIX}:{session_id}:{student_id}:{card_signature(session_id, student_id)}"


def parse_card_code(code: str) -> tuple[str, str] | None:
    """The (session_id, student_id) a card names, or None if it is not ours."""
    parts = (code or "").strip().split(":")
    if len(parts) != 4 or parts[0] != CARD_PREFIX:
        return None
    _prefix, session_id, student_id, signature = parts
    if not hmac.compare_digest(card_signature(session_id, student_id), signature):
        return None
    return session_id, student_id
