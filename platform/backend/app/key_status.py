"""Live "does this key/credential work" checks for the Settings page badges.

Each check returns {"state": "online" | "offline" | "unset", "detail": str}. Results are cached
for a few minutes so opening Settings doesn't call Telegram/Google/OpenAI/the mail server on
every page load; saving a setting drops its cache entry. Details never echo the secret itself.

RustDesk can only be checked loosely: the key must be a well-formed 32-byte public key and the
saved server must answer on its port once. Whether the key belongs to that server is not checked
(user's choice, 2026-11-13).
"""
import base64
import json
import smtplib
import socket
import ssl
import time
import urllib.error
import urllib.request

from sqlalchemy.orm import Session

from . import ai_providers, remote_support, runtime_config

CACHE_SECONDS = 300
TIMEOUT = 8
NAMES = ("telegram", "smtp", "gemini", "openai", "rustdesk")

_cache: dict[str, tuple[float, dict]] = {}


def _result(state: str, detail: str = "") -> dict:
    return {"state": state, "detail": detail}


def invalidate(name: str) -> None:
    _cache.pop(name, None)


def check(db: Session, name: str, force: bool = False) -> dict:
    hit = _cache.get(name)
    if hit and not force and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    result = _CHECKS[name](db)
    _cache[name] = (time.monotonic(), result)
    return result


def _telegram(db: Session) -> dict:
    token = runtime_config.telegram_token(db)
    if not token:
        return _result("unset")
    url = f"https://api.telegram.org/bot{urllib.parse.quote(token, safe=':')}/getMe"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 404):
            return _result("offline", "Token ไม่ถูกต้อง")
        return _result("offline", f"Telegram ตอบกลับผิดปกติ ({e.code})")
    except (urllib.error.URLError, TimeoutError, OSError):
        return _result("offline", "ติดต่อ Telegram ไม่ได้")
    if not data.get("ok"):
        return _result("offline", "Token ไม่ถูกต้อง")
    username = (data.get("result") or {}).get("username") or ""
    return _result("online", f"@{username}" if username else "")


def _smtp(db: Session) -> dict:
    cfg = runtime_config.smtp_config(db)
    if not cfg["host"]:
        return _result("unset")
    try:
        if cfg["use_ssl"]:
            server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ssl.create_default_context(),
                                      timeout=TIMEOUT)
        else:
            server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=TIMEOUT)
        with server as s:
            if not cfg["use_ssl"] and cfg["use_tls"]:
                s.starttls(context=ssl.create_default_context())
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"])
    except smtplib.SMTPAuthenticationError:
        return _result("offline", "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    except (smtplib.SMTPException, ssl.SSLError):
        return _result("offline", "เซิร์ฟเวอร์อีเมลปฏิเสธการเชื่อมต่อ")
    except (OSError, TimeoutError):
        return _result("offline", "ติดต่อเซิร์ฟเวอร์อีเมลไม่ได้")
    return _result("online")


def _ai(provider: str):
    def run(db: Session) -> dict:
        key = runtime_config.ai_config(db)[provider]["key"]
        if not key:
            return _result("unset")
        try:
            ai_providers.list_models(provider, key, timeout=TIMEOUT)
        except ai_providers.AiProviderError:
            return _result("offline", "API key ใช้งานไม่ได้ หรือติดต่อผู้ให้บริการไม่ได้")
        return _result("online")
    return run


def _rustdesk_key_ok(key: str) -> bool:
    try:
        return len(base64.b64decode(key, validate=True)) == 32
    except ValueError:
        return False


def _rustdesk(db: Session) -> dict:
    cfg = remote_support.get_config(db)
    if not (cfg["host"] and cfg["key"]):
        return _result("unset")
    if not _rustdesk_key_ok(cfg["key"]):
        return _result("offline")
    host, _, port = cfg["host"].partition(":")
    try:
        with socket.create_connection((host, int(port or 21116)), timeout=4):
            pass
    except (OSError, ValueError):
        return _result("offline")
    return _result("online")


_CHECKS = {
    "telegram": _telegram,
    "smtp": _smtp,
    "gemini": _ai("gemini"),
    "openai": _ai("openai"),
    "rustdesk": _rustdesk,
}
