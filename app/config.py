from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "sqlite+aiosqlite:///./ceremoni.db"
    openai_api_key: str = ""
    azure_speech_key: str = ""
    azure_speech_region: str = "eastus"
    storage_path: str = "./storage"
    # Azure's multilingual voices handle non-English names far better than the
    # older ones. Shortlisted by ear against the same recording: Derek chosen,
    # Steffan the runner up (en-US-SteffanMultilingualNeural) if this is ever
    # revisited. Changing this restamps every clip's filename, so a switch means
    # regenerating the stored audio.
    tts_voice: str = "en-US-DerekMultilingualNeural"
    # Models tried in order for audio to IPA, first usable answer wins. Pinned
    # to dated snapshots so OpenAI cannot move them under a running ceremony.
    ipa_models: str = "gpt-audio-2025-08-28,gpt-audio-1.5"

    # Microsoft Graph API (Forms sync)
    ms_tenant_id: str = ""
    ms_client_id: str = ""
    ms_client_secret: str = ""
    # A new Form gets its own workbook and upload folder, so pointing at one is
    # a config change rather than a code change.
    ms_workbook_name: str = "Ceremoni - Graduation Name Pronunciation.xlsx"
    ms_forms_folder: str = "Ceremoni - Graduation Name Pronunciation"
    # Which form a response id belongs to. Forms number their responses from 1
    # each, so without this a new form's response 1 looks like the old form's
    # response 1 and every early submission is skipped as already synced.
    ms_form_key: str = "form1"

    # Admin auth
    admin_emails: str = ""  # comma-separated
    session_secret: str = ""  # signs admin session cookies; falls back to ms_client_secret
    # Send the session cookie over HTTPS only. Set SESSION_COOKIE_SECURE=false for
    # local development in a browser that will not keep a Secure cookie on http.
    session_cookie_secure: bool = True
    # How long a sign-in lasts. Twelve hours covers a ceremony day, where
    # the fourteen day default did not. This used to be the only way to end
    # a session, because a signed cookie cannot be revoked; the account is
    # now checked on every request against users.password_version, so
    # changing a password, changing a role or deleting an account ends that
    # session on its next request and this is just an upper bound.
    session_max_age_seconds: int = 12 * 60 * 60

    # Supabase (optional — uses local storage if not set)
    supabase_url: str = ""
    supabase_service_key: str = ""
    supabase_bucket: str = "ceremoni-audio"

    # Where the public website's pages are. Empty means the `site` folder.
    site_dir: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
