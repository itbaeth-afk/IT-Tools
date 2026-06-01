"""DB-backed runtime configuration.

Settings the user manages from the web (Settings → ระบบ tab) live in the
`Setting` key/value table. This module is the only place that reads them,
with **env-var fallback** for backwards compat and dev defaults:

    DB row exists with non-empty value → that wins.
    DB row missing or empty             → fall back to env-var (.env) value.

Booleans are stored as the strings 'true' / 'false'. Ints are stored as
their decimal string form. None of this is encrypted — the SQLite/Postgres
DB on TrueNAS is already in the trust boundary (it stores password
hashes + TOTP secrets already).

Hot-swap policy:
  * Telegram bot worker — call `restart_telegram_bot()` after writing.
  * SMTP — `email_sender.send_password_reset_email()` reads via this
    module on every send, so no restart needed.
  * App URL / app name — read at request time, no restart needed.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .config import get_settings
from .models import Setting

_env = get_settings()

# Keys stored in the Setting table. Keep flat (no prefix) for forward-compat
# with the existing assignment_mode / *_seeded entries.
KEY_TELEGRAM_TOKEN = "telegram_bot_token"

KEY_SMTP_HOST = "smtp_host"
KEY_SMTP_PORT = "smtp_port"
KEY_SMTP_USER = "smtp_user"
KEY_SMTP_PASSWORD = "smtp_password"
KEY_SMTP_FROM = "smtp_from"
KEY_SMTP_USE_TLS = "smtp_use_tls"
KEY_SMTP_USE_SSL = "smtp_use_ssl"

KEY_APP_URL = "app_url"
KEY_APP_NAME = "app_name"


# === low-level read/write ==================================================
def get_value(db: Session, key: str, default: str = "") -> str:
    row = db.get(Setting, key)
    return row.value if (row and row.value is not None) else default


def set_value(db: Session, key: str, value: str | None) -> None:
    """Upsert. Pass value=None or '' to clear (we keep the row with ''
    so the DB-empty-string still means 'use env fallback')."""
    row = db.get(Setting, key)
    val = "" if value is None else str(value)
    if row:
        row.value = val
    else:
        db.add(Setting(key=key, value=val))


def _as_bool(s: str, default: bool) -> bool:
    if s == "":
        return default
    return s.lower() in ("1", "true", "yes", "on")


def _as_int(s: str, default: int) -> int:
    if s == "":
        return default
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


# === typed getters: DB-first, env-fallback =================================
def telegram_token(db: Session) -> str:
    return get_value(db, KEY_TELEGRAM_TOKEN) or _env.telegram_bot_token


def app_url(db: Session) -> str:
    return get_value(db, KEY_APP_URL) or _env.app_url


def app_name(db: Session) -> str:
    return get_value(db, KEY_APP_NAME) or _env.app_name


def smtp_config(db: Session) -> dict[str, Any]:
    """All SMTP settings as one dict for the email sender to consume.

    `host` empty means SMTP is not configured — caller should refuse
    to send and surface "ระบบส่งอีเมลยังไม่ได้ตั้งค่า".
    """
    return {
        "host":     get_value(db, KEY_SMTP_HOST)     or _env.smtp_host,
        "port":     _as_int(get_value(db, KEY_SMTP_PORT), _env.smtp_port),
        "user":     get_value(db, KEY_SMTP_USER)     or _env.smtp_user,
        "password": get_value(db, KEY_SMTP_PASSWORD) or _env.smtp_password,
        "from":     get_value(db, KEY_SMTP_FROM)     or _env.smtp_from,
        "use_tls":  _as_bool(get_value(db, KEY_SMTP_USE_TLS),
                             _env.smtp_use_tls),
        "use_ssl":  _as_bool(get_value(db, KEY_SMTP_USE_SSL),
                             _env.smtp_use_ssl),
    }
