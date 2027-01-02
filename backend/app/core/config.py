from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Values come from environment variables / .env (never committed)."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="MDA_", extra="ignore")

    database_url: str = "postgresql+psycopg://mda@localhost:5432/mda"
    # Separate database for pytest; it is wiped and re-migrated on each test run.
    test_database_url: str = "postgresql+psycopg://mda@localhost:5432/mda_test"
    timezone: str = "Asia/Jerusalem"

    # Sessions: approved 30-day inactivity expiry.
    session_idle_days: int = 30
    # Avoid a DB write on every request: refresh last_activity_at at most this often.
    session_touch_minutes: int = 5
    # Remember Me (checked by default). Checked: up to 30 days from sign-in, idle timeout the same.
    # Unchecked: a shorter session, ending 12 hours after sign-in or after 12 hours without activity.
    session_remember_days: int = 30
    session_short_hours: int = 12
    cookie_secure: bool = False  # MUST be true behind HTTPS in any shared deployment
    session_cookie_name: str = "mda_session"
    csrf_cookie_name: str = "mda_csrf"

    # Login rate limit (per process, per email+IP).
    login_max_failures: int = 8
    login_window_minutes: int = 15
    # Simultaneous argon2 hash/verify operations (64 MiB each). Bounds API memory (D-52).
    password_hash_concurrency: int = 2

    # Reminders. (The "registration closing soon" reminder was removed by decision 2026-10-12.)
    draft_idle_minutes: int = 10

    # Notification channel. "none" = no phone provider connected; messages are marked
    # "simulated" and only shown in-app. Never reported as delivered.
    push_channel: str = "none"
    # Delay between worker passes. Bounded so dates open within about a minute of their configured time (D-85).
    worker_poll_seconds: int = Field(default=30, ge=5, le=60)

    # Web Push (VAPID). The private key lives outside Git and outside temporary folders; only the public key
    # is exposed to the browser. Empty = Web Push not configured (the test action then says so).
    vapid_public_key: str = ""
    vapid_private_key_path: str = ""
    vapid_subject: str = "mailto:admin@example.com"  # contact for the push services; must be a real-looking domain (not *.test)
    push_test_interval_seconds: int = 30

    # Email (password reset). "resend" is the only live provider: Resend's HTTPS API, sending from the verified domain.
    # "capture" writes each message to a local folder for development and the e2e stack; it must never be used live.
    # "off" sends nothing; requests are still answered neutrally.
    email_mode: str = "off"  # "resend" for live use, "capture" (local), "off"
    resend_api_key: str = ""  # Resend key with sending access only; never logged or returned
    email_from_address: str = ""  # on the verified sending domain, e.g. notifications@youthrishon.com
    email_from_name: str = "נוער מדא"
    email_capture_dir: str = ""
    # Capture writes live reset links to disk. It only works when this is switched on (local development and e2e).
    email_capture_allowed: bool = False
    public_base_url: str = ""  # the trusted address of the app, e.g. http://localhost:5173 or https://host
    reset_token_minutes: int = 60

    # Scheduling-proposal agent (docs/SCHEDULING_AGENT_PLAN.md). "off" builds nothing: queued proposals fail with
    # "agent_off". "claude" calls the Anthropic API; the key comes from ANTHROPIC_API_KEY (never in Git). Synthetic
    # data only until Adi decides on real data (plan, open question 4).
    agent_mode: str = "off"
    agent_model: str = "claude-opus-5-5"
    agent_effort: str = "high"
    # "openrouter" (testing with synthetic data only): an OpenRouter model through its OpenAI-compatible API. Free
    # (":free") endpoints may keep prompts and outputs and are limited to 20 requests/minute and 50 or 1,000 a day.
    # The key comes from MDA_OPENROUTER_API_KEY (never in Git).
    openrouter_api_key: str = ""
    openrouter_model: str = "nvidia/nemotron-3.5-super-vl:free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_timeout_seconds: float = 180.0

    # Google sign-in (OpenID Connect). Enabled only when both values are set.
    google_client_id: str = ""
    google_client_secret: str = ""
    oauth_state_minutes: int = 10
    # A Google registration waits this long for the weekday and phone before it must start again.
    sso_draft_minutes: int = 15
    switch_offer_minutes: int = 15  # how long a "switch to Google sign-in" offer stays open

    @field_validator("database_url", "test_database_url")
    @classmethod
    def _psycopg_driver(cls, url: str) -> str:
        """Managed databases (e.g. DigitalOcean's ${db.DATABASE_URL}) hand out postgres:// or
        postgresql:// URLs; SQLAlchemy needs the psycopg 3 driver named explicitly."""
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
