"""Application settings, loaded from environment / .env file."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Database. SQLite by default for easy local dev; docker-compose sets a
    # postgres URL, e.g. postgresql+psycopg2://user:pass@db:5432/itasset
    database_url: str = "sqlite:///./itasset.db"

    # Shared secret the PowerShell collector sends (replaces the Apps Script
    # SECRET_TOKEN). The client must send the same value.
    api_token: str = "CHANGE_ME_TO_A_LONG_RANDOM_STRING_AT_LEAST_32_CHARS"

    # Web dashboard login (single shared IT account for now).
    admin_username: str = "admin"
    admin_password: str = "admin"
    session_secret: str = "dev-session-secret-change-me"

    # Ticket code prefix -> RT-2026-0001
    ticket_prefix: str = "RT"

    # Telegram bot token (used in Phase 3).
    telegram_bot_token: str = ""

    app_name: str = "IT Asset & Repair Platform"

    # === Authentication hardening (Tier 1) ===
    # External-facing app URL — used to build absolute links in password-reset
    # emails. In production set to https://your-truenas-host/. For dev with
    # default uvicorn port, the http://127.0.0.1:8765 fallback is fine.
    app_url: str = "http://127.0.0.1:8765"

    # Auto-unlock policy. Wrong-password attempts up to `lockout_attempts`
    # silently arm `User.locked_until = now + lockout_minutes`; after the
    # window passes the user can try again. Admin-set `User.is_locked`
    # bypasses this and stays locked until manually cleared.
    lockout_attempts: int = 5
    lockout_minutes: int = 15

    # Web session idle timeout (in minutes). The session middleware refreshes
    # `last_activity` on every request; if the gap exceeds this value the
    # session is invalidated on the next request and the user is bounced to
    # /login. Does NOT affect /exec or /api (token auth).
    session_idle_minutes: int = 30

    # Password complexity floor — see auth.validate_password_strength().
    # Min length is also enforced in <input minlength="...">.
    min_password_length: int = 8

    # === SMTP for password-reset email (optional) ===
    # When `smtp_host` is empty, the forgot-password flow shows
    # "ระบบส่งอีเมลยังไม่ได้ตั้งค่า — ติดต่อแอดมิน". Set host to enable.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "it-tools@localhost"
    smtp_use_tls: bool = True   # STARTTLS on port 587; set False for 25/465+SSL
    smtp_use_ssl: bool = False  # implicit SSL (port 465)

    # Password-reset token lifetime
    reset_token_minutes: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
