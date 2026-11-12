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

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from .config import get_settings
from .models import Branding, Setting

_env = get_settings()

# Keys stored in the Setting table. Keep flat (no prefix) for forward-compat
# with the existing assignment_mode / *_seeded entries.
KEY_TELEGRAM_TOKEN = "telegram_bot_token"
KEY_TELEGRAM_BOT_USERNAME = "telegram_bot_username"

KEY_SMTP_HOST = "smtp_host"
KEY_SMTP_PORT = "smtp_port"
KEY_SMTP_USER = "smtp_user"
KEY_SMTP_PASSWORD = "smtp_password"
KEY_SMTP_FROM = "smtp_from"
KEY_SMTP_USE_TLS = "smtp_use_tls"
KEY_SMTP_USE_SSL = "smtp_use_ssl"

KEY_APP_URL = "app_url"

# Shared secret the Endpoint Smart Guard dashboard authenticates with (see CLAUDE.md "Endpoint
# Smart Guard: single unified program" -> "Generate Api Key"). Deliberately ONE value shared by
# every device, not per-device -- explicit user decision: regenerating invalidates the previous
# value everywhere at once (an org-wide "kill switch" if a device's key file ever leaks), and
# every device just re-imports whatever file was most recently generated. Checked ALONGSIDE (not
# instead of) the static .env API_TOKEN wherever device auth happens, so already-deployed
# PowerShell collector .exe builds (which only know the static token) keep working untouched.
KEY_ENDPOINT_API_TOKEN = "endpoint_api_token"
# ISO datetime string + username, stamped every time KEY_ENDPOINT_API_TOKEN is (re)generated --
# purely informational (lets a Manager see "generated ... by ... " on the settings page),
# never read for any auth/expiry decision.
KEY_ENDPOINT_API_TOKEN_GENERATED_AT = "endpoint_api_token_generated_at"
KEY_ENDPOINT_API_TOKEN_GENERATED_BY = "endpoint_api_token_generated_by"
KEY_APP_NAME = "app_name"

# Look-and-feel of the app name shown in the sidebar / login / QR pages.
# All optional; empty means "use the theme default" so an untouched install
# looks exactly as it did before these existed. `font` is a full CSS
# font-family stack (a fixed dropdown of web-safe/system fonts, no external
# load); `effect` is one of BRAND_EFFECTS; colours are #rrggbb or "".
KEY_BRAND_FONT = "brand_font"
KEY_BRAND_COLOR = "brand_color"
KEY_BRAND_COLOR2 = "brand_color2"  # 2nd stop, gradient effect only
KEY_BRAND_EFFECT = "brand_effect"
KEY_BRAND_SIZE = "brand_size"          # px; "" = per-context default
KEY_BRAND_BOLD = "brand_bold"          # 'true'/'false'
KEY_BRAND_UNDERLINE = "brand_underline"
KEY_BRAND_ITALIC = "brand_italic"
# Bumped on every logo/font upload/delete. Appended as ?v= to the
# /branding/logo <img> src and the /branding/font @font-face url so the
# browser can cache them aggressively (no re-fetch = no flicker when
# navigating between pages) yet still pick up a change immediately, since the
# URL itself changes.
KEY_BRAND_LOGO_VER = "brand_logo_ver"
KEY_BRAND_FONT_VER = "brand_font_ver"

DEFAULT_BRAND_FONT = "'Sarabun', sans-serif"
BRAND_EFFECTS = ("none", "gradient", "glow", "shadow", "outline")

# Which supervisor's name/signature prints as "ผู้ตรวจสอบ" on the F-IT-01 --
# the org-wide default for every ticket, unless a Manager has explicitly
# overridden it for one specific ticket (Ticket.verified_by_user_id, set
# via the "ตั้งผู้ตรวจสอบเป็นตัวเอง" button on ticket_detail.html). See
# web.py's `_resolve_ticket_verifier()`.
KEY_VERIFIER_SIGNATURE_USER_ID = "verifier_signature_user_id"

# AI Mode (similar-case search) — provider restricted to Gemini/OpenAI only,
# since Claude/Kimi don't expose an embedding API. One provider is "active"
# at a time and handles both jobs AI Mode needs: embedding text for the
# similarity search, and the occasional chat-completion call used to guess
# an Excel import's column mapping.
KEY_AI_ENABLED = "ai_mode_enabled"
KEY_AI_PROVIDER = "ai_provider"  # "gemini" | "openai"

KEY_AI_GEMINI_KEY = "ai_gemini_api_key"
KEY_AI_GEMINI_EMBED_MODEL = "ai_gemini_embedding_model_id"
KEY_AI_GEMINI_CHAT_MODEL = "ai_gemini_chat_model_id"

KEY_AI_OPENAI_KEY = "ai_openai_api_key"
KEY_AI_OPENAI_EMBED_MODEL = "ai_openai_embedding_model_id"
KEY_AI_OPENAI_CHAT_MODEL = "ai_openai_chat_model_id"

# Remote Support (RustDesk): our own rendezvous/relay server, its public key, and the one
# permanent password every machine is set to. The version is bumped on every save so a
# device's Windows Service can tell a new config from one it already applied.
KEY_RUSTDESK_HOST = "rustdesk_host"
KEY_RUSTDESK_KEY = "rustdesk_key"
KEY_RUSTDESK_PASSWORD = "rustdesk_password"
KEY_RUSTDESK_CONFIG_VERSION = "rustdesk_config_version"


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


def endpoint_api_token(db: Session) -> str:
    """The current Endpoint Smart Guard shared key, or '' if none has ever
    been generated -- unlike telegram_token()/smtp_config() there is no env
    fallback here, since this value only ever exists as a Manager-generated
    DB row (see KEY_ENDPOINT_API_TOKEN's own doc comment)."""
    return get_value(db, KEY_ENDPOINT_API_TOKEN)


def endpoint_api_token_generated_at(db: Session) -> datetime | None:
    """When the current key was (re)generated, or None if never set /
    unparseable (e.g. a pre-existing token from before this column existed)."""
    raw = get_value(db, KEY_ENDPOINT_API_TOKEN_GENERATED_AT)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def endpoint_api_token_generated_by(db: Session) -> str:
    """Username of whoever last generated the key, or '' if never set (e.g.
    a pre-existing token from before this was tracked)."""
    return get_value(db, KEY_ENDPOINT_API_TOKEN_GENERATED_BY)


def telegram_bot_username(db: Session) -> str:
    """@username of the bot (no leading @), needed to build the
    t.me/<username>?start=<token> deep-link for the QR "Smart Login" page.
    Free-text, set once in Settings -> ระบบ next to the bot token -- not
    derivable from the token itself without an extra live API call."""
    return get_value(db, KEY_TELEGRAM_BOT_USERNAME)


def app_url(db: Session) -> str:
    return get_value(db, KEY_APP_URL) or _env.app_url


def app_name(db: Session) -> str:
    return get_value(db, KEY_APP_NAME) or _env.app_name


def brand_bundle(db: Session) -> dict[str, Any]:
    """Everything the templates need to render the branded app name + logo,
    in as few queries as possible (one IN() for the style strings, one
    existence check for the logo) since this rides on every page via ctx().

    `effect` is validated against BRAND_EFFECTS so a stale/garbage value in
    the DB can never emit an unknown CSS class. Colours pass through as-is
    (empty means "theme default"); the template only emits inline colour
    when non-empty, so an untouched install is visually unchanged.
    """
    keys = (KEY_APP_NAME, KEY_BRAND_FONT, KEY_BRAND_COLOR,
            KEY_BRAND_COLOR2, KEY_BRAND_EFFECT, KEY_BRAND_SIZE,
            KEY_BRAND_BOLD, KEY_BRAND_UNDERLINE, KEY_BRAND_ITALIC,
            KEY_BRAND_LOGO_VER, KEY_BRAND_FONT_VER)
    rows = dict(db.query(Setting.key, Setting.value)
                .filter(Setting.key.in_(keys)).all())
    effect = (rows.get(KEY_BRAND_EFFECT) or "none")
    if effect not in BRAND_EFFECTS:
        effect = "none"

    def _flag(k: str) -> bool:
        return (rows.get(k) or "").lower() in ("1", "true", "yes", "on")

    # size: keep only digits, clamp to a sane 8-96px; "" -> per-context default
    raw_size = "".join(ch for ch in (rows.get(KEY_BRAND_SIZE) or "") if ch.isdigit())
    size = ""
    if raw_size:
        size = str(max(8, min(96, int(raw_size))))
    # Only the existence flags + font mime -- NOT the blobs themselves, which
    # would otherwise load the logo/font bytes into memory on every page.
    b = db.query(Branding.logo.isnot(None),
                 Branding.font_file.isnot(None),
                 Branding.font_mime).filter(Branding.id == 1).first()
    has_logo = bool(b and b[0])
    has_font = bool(b and b[1])
    return {
        "name":   (rows.get(KEY_APP_NAME) or "").strip() or _env.app_name,
        "font":   (rows.get(KEY_BRAND_FONT) or "").strip() or DEFAULT_BRAND_FONT,
        "color":  (rows.get(KEY_BRAND_COLOR) or "").strip(),
        "color2": (rows.get(KEY_BRAND_COLOR2) or "").strip(),
        "effect": effect,
        "size": size,
        "bold": _flag(KEY_BRAND_BOLD),
        "underline": _flag(KEY_BRAND_UNDERLINE),
        "italic": _flag(KEY_BRAND_ITALIC),
        "has_logo": has_logo,
        "has_font": has_font,
        "logo_ver": (rows.get(KEY_BRAND_LOGO_VER) or "0"),
        "font_ver": (rows.get(KEY_BRAND_FONT_VER) or "0"),
        "font_format": _FONT_FORMATS.get((b[2] if b else None) or "", ""),
    }


# maps a stored font mime -> the @font-face src format() hint (best-effort;
# an unknown/empty mime just omits the hint and the browser sniffs).
_FONT_FORMATS = {
    "font/woff2": "woff2",
    "font/woff": "woff",
    "font/ttf": "truetype",
    "application/font-sfnt": "truetype",
    "font/otf": "opentype",
    "application/x-font-ttf": "truetype",
    "application/x-font-opentype": "opentype",
}


def logo_row(db: Session) -> "Branding | None":
    """The singleton branding row (id=1), or None if never created."""
    return db.get(Branding, 1)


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


def verifier_signature_user_id(db: Session) -> int | None:
    raw = get_value(db, KEY_VERIFIER_SIGNATURE_USER_ID)
    return int(raw) if raw else None


def ai_dialect_supported(db: Session) -> bool:
    """AI Mode's pgvector-backed embedding column only exists on
    PostgreSQL — see `ai_config()`'s own docstring."""
    return db.get_bind().dialect.name == "postgresql"


def ai_config(db: Session) -> dict[str, Any]:
    """AI Mode settings as one dict. `enabled` should only ever be True if
    the active provider actually has both a key and its two model ids set
    (enforced at save time in web.py, not re-checked here) — callers can
    trust `enabled` at face value.

    Also force-disables on any dialect other than PostgreSQL, regardless
    of the stored Setting value — AI Mode's `ticket_knowledge.embedding`
    column is a real pgvector column since the 2026-09-04 migration (see
    CLAUDE.md "AI Mode knowledge base"), and pgvector's `<=>` operator
    doesn't exist on MySQL (the documented rollback path) or SQLite (dev).
    A stale `ai_mode_enabled=true` left over from before a MySQL rollback
    would otherwise 500 the first time a ticket is opened, instead of the
    feature just quietly being unavailable on that dialect."""
    provider = get_value(db, KEY_AI_PROVIDER)
    enabled = _as_bool(get_value(db, KEY_AI_ENABLED), False) and ai_dialect_supported(db)
    return {
        "enabled": enabled,
        "provider": provider,
        "gemini": {
            "key": get_value(db, KEY_AI_GEMINI_KEY),
            "embed_model": get_value(db, KEY_AI_GEMINI_EMBED_MODEL),
            "chat_model": get_value(db, KEY_AI_GEMINI_CHAT_MODEL),
        },
        "openai": {
            "key": get_value(db, KEY_AI_OPENAI_KEY),
            "embed_model": get_value(db, KEY_AI_OPENAI_EMBED_MODEL),
            "chat_model": get_value(db, KEY_AI_OPENAI_CHAT_MODEL),
        },
    }


def ai_active_provider_config(db: Session) -> dict[str, str] | None:
    """The active provider's own key/embed_model/chat_model, or None if
    AI Mode isn't enabled or the active provider has no key set."""
    cfg = ai_config(db)
    if not cfg["enabled"] or cfg["provider"] not in ("gemini", "openai"):
        return None
    provider_cfg = cfg[cfg["provider"]]
    if not provider_cfg["key"]:
        return None
    return {"provider": cfg["provider"], **provider_cfg}
