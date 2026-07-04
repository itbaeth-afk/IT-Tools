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

    # === Collector server-authenticity signing (anti-piracy) ===
    # Base64-encoded PEM RSA private key (base64'd so a multi-line PEM block
    # -- literal newlines and all -- survives being pasted as a single .env
    # / docker-compose environment value without corruption). Decoded on use
    # in auth_api.verify_server(). /api/auth/verify-server signs a
    # client-supplied nonce with this key; the collector .exe verifies the
    # signature against a public key baked in at build time (see
    # client/config.json's serverPublicKeyModulus/Exponent). This lets the
    # .exe refuse to talk to any server that isn't yours -- a look-alike
    # backend someone stands up to dodge licensing has no way to produce a
    # valid signature without this private key, unlike a shared API token
    # (which is just a string embedded in the .exe and trivially copied
    # into a fake server that doesn't even bother checking it). Empty by
    # default so local dev doesn't require generating a key pair; the
    # endpoint 500s if a request arrives with this unset. Generate one with
    # the one-liner in CLAUDE.md under "Server-authenticity signing".
    server_signing_private_key_b64: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
