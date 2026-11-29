"""How to connect to the database, in one place.

This used to be two copies, one in app/db.py and one in alembic/env.py, and
they said the same wrong thing: ssl="require", which encrypts without
checking the certificate or the hostname and so does nothing against a
machine in the middle. Fixing one copy left the other, so there is now only
one.

Nothing here can be told to skip verification. A remote host is verified or
the connection does not happen.
"""

import hashlib
import os
import ssl
from urllib.parse import parse_qsl, urlsplit

# Only these may go without TLS. An empty host is deliberately not among
# them: it means the url could not be parsed, and treating that as local
# would hand an unreadable url the one path that skips TLS.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CA_FILE = os.path.join(os.path.dirname(HERE), "certs", "supabase-ca.crt")

# certs/supabase-ca.crt, the Supabase Root 2021 CA. Pinned so that a swapped
# file is noticed rather than trusted: adding a CA is adding something whose
# certificates we will believe, and a bad merge is enough to change a file.
EXPECTED_CA_SHA256 = "700723581420dd1ac98fd7e9ac529f0ef210eadcaf87fc868a3ad7d114c2f3b7"

CERT_HELP = """
The server's certificate could not be verified.

Supabase's pooler uses Supabase's own certificate authority, which is not in
any system trust store, so the CA file is needed:

  1. Supabase dashboard, Project Settings, Database, SSL Configuration
  2. Download certificate
  3. Save it as certs/supabase-ca.crt in this repository

If you keep the file somewhere else, point DATABASE_CA_FILE at it.
"""


def redact(text: str, url: str) -> str:
    """Take the password out of anything on its way to a terminal.

    Measured: neither SQLAlchemy nor asyncpg puts the url in the errors
    these paths raise today. This is so that a version which starts to
    cannot print a production password into a terminal, and from there
    into a pasted bug report.
    """
    if "@" not in url or "//" not in url:
        return text
    userinfo = url.split("@")[0].split("//", 1)[-1]
    for secret in (url, userinfo, userinfo.split(":", 1)[-1]):
        if secret and len(secret) > 3:
            text = text.replace(secret, "***")
    return text


def normalize(url: str) -> str:
    """The url in the form asyncpg wants, with its query removed.

    sslmode and pgbouncer are libpq options that asyncpg rejects outright,
    so they cannot be left on. They are not discarded: connect_args reads
    them back off the original url and turns them into its equivalents.
    """
    # Surrounding whitespace and quotes come from pasting, and mean nothing.
    url = url.strip().strip('"').strip("'").strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url.split("?")[0]


def parsed_url(url: str):
    """The url parsed, or a RuntimeError saying what is wrong with it.

    SQLAlchemy's own message is "Could not parse SQLAlchemy URL from given
    URL string", which does not say what to look at. The usual cause is
    pasting more than the url: Supabase's Connect dialog shows the string
    wrapped as psql "postgresql://...", and copying the whole line brings
    the command and the quotes along with it.
    """
    from sqlalchemy.engine import make_url

    cleaned = normalize(url)
    try:
        return make_url(cleaned)
    except Exception as e:
        hint = ""
        if cleaned.startswith(("psql ", "psql\t")):
            hint = (
                "\nIt starts with psql, so the command came along with the url."
                "\nPaste only the part from postgresql:// onwards."
            )
        elif "://" not in cleaned:
            hint = "\nThere is no scheme in it. It should start with postgresql://"
        # The parser's own message is not repeated. It does not contain the
        # url today, but it is not ours, and a url in an error reaches a
        # terminal and from there a pasted bug report, password and all.
        raise RuntimeError(
            f"That is not a url this can read ({type(e).__name__}).{hint}"
        ) from None


def ca_file() -> str | None:
    """The extra CA to trust, or None.

    DATABASE_CA_FILE is the operator saying which CA to use and is taken at
    its word; anyone able to set it could set DATABASE_URL instead and point
    us at their own database, so checking it would protect nothing. The file
    committed to the repository is checked, because nobody chose it
    deliberately at the point of use.
    """
    explicit = os.environ.get("DATABASE_CA_FILE")
    if explicit:
        return explicit
    if not os.path.exists(DEFAULT_CA_FILE):
        return None

    with open(DEFAULT_CA_FILE, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    if digest != EXPECTED_CA_SHA256:
        raise RuntimeError(
            f"{DEFAULT_CA_FILE} is not the certificate this expects.\n"
            f"  expected sha256 {EXPECTED_CA_SHA256}\n"
            f"  found    sha256 {digest}\n"
            "Refusing to trust it. If Supabase rotated their CA, download the"
            " new one and update EXPECTED_CA_SHA256 in app/dburl.py."
        )
    return DEFAULT_CA_FILE


def ssl_context() -> ssl.SSLContext:
    """A context that verifies the certificate and the hostname."""
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    extra = ca_file()
    if extra:
        # Added to the system CAs, not substituted for them. Passing cafile
        # to create_default_context replaces the default store outright, so
        # trusting Supabase's CA would stop every ordinary certificate
        # verifying.
        context.load_verify_locations(cafile=extra)
    return context


def connect_args(url: str) -> dict:
    """asyncpg connect arguments, with TLS decided on the parsed host.

    Not on substrings of the whole url, which is what this did before: a
    password happening to contain "supabase" would have enabled TLS by
    accident, and a host that did not contain it disabled TLS entirely,
    which is the dangerous direction.
    """
    if normalize(url).startswith("sqlite"):
        return {}

    host = (parsed_url(url).host or "").lower()
    params = dict(parse_qsl(urlsplit(url).query))

    if not host:
        raise RuntimeError(
            "DATABASE_URL has no host that could be parsed, so there is no way"
            " to tell whether TLS is needed. Refusing rather than guessing."
        )

    if host in LOCAL_HOSTS:
        return {}

    if params.get("sslmode", "").lower() == "disable":
        raise RuntimeError(
            f"DATABASE_URL asks for sslmode=disable against {host}, which is"
            " not local. Refusing to send credentials and student data in the"
            " clear."
        )

    args: dict = {"ssl": ssl_context()}
    # Transaction pooling does not support prepared statements, so asyncpg's
    # statement cache has to be off or every query fails.
    if "pooler" in host or "supabase" in host or params.get("pgbouncer") == "true":
        args["statement_cache_size"] = 0
    return args
