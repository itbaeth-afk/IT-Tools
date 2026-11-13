"""Live "does this key/credential work" checks for the Settings page badges.

Each check returns {"state": "online" | "offline" | "unset", "detail": str}. Results are cached
for a few minutes so opening Settings doesn't call Telegram/Google/OpenAI/the mail server on
every page load; saving a setting drops its cache entry. Details never echo the secret itself.

RustDesk is checked by asking its server directly, so the web server itself must be able to
reach the RustDesk server; when it can't, the badge says the key could not be checked.
"""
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


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7


def _fields(buf: bytes) -> dict[int, int | bytes]:
    out: dict[int, int | bytes] = {}
    i = 0
    while i < len(buf):
        tag, i = _varint(buf, i)
        number, wire = tag >> 3, tag & 7
        if wire == 0:
            out[number], i = _varint(buf, i)
        elif wire == 2:
            size, i = _varint(buf, i)
            out[number] = buf[i:i + size]
            i += size
        elif wire in (1, 5):
            i += 8 if wire == 1 else 4
        else:
            raise ValueError("unsupported wire type")
    return out


def _len_field(number: int, data: bytes) -> bytes:
    size, out = len(data), b""
    while size > 0x7F:
        out += bytes([size & 0x7F | 0x80])
        size >>= 7
    return bytes([number << 3 | 2]) + out + bytes([size]) + data


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


# hbbs answers a punch-hole request whose licence_key differs from its own key with
# PunchHoleResponse.failure = LICENSE_MISMATCH, before looking at the ID at all. Asking for an
# ID that cannot exist therefore checks the key without contacting any machine.
_PROBE_ID = b"it-tools-key-check"
_LICENSE_MISMATCH = 3


def _rustdesk(db: Session) -> dict:
    cfg = remote_support.get_config(db)
    if not (cfg["host"] and cfg["key"]):
        return _result("unset")
    host, _, port = cfg["host"].partition(":")
    request = _len_field(8, _len_field(1, _PROBE_ID) + _len_field(3, cfg["key"].encode()))
    size = len(request)
    head_len = 1 if size <= 0x3F else 2 if size <= 0x3FFF else 3
    frame = ((size << 2) | (head_len - 1)).to_bytes(head_len, "little") + request
    try:
        with socket.create_connection((host, int(port or 21116)), timeout=4) as sock:
            sock.settimeout(TIMEOUT)
            sock.sendall(frame)
            first = _recv_exact(sock, 1)
            head = first + _recv_exact(sock, first[0] & 3)
            reply = _recv_exact(sock, int.from_bytes(head, "little") >> 2)
    except (OSError, ValueError, ConnectionError):
        return _result("offline", "ติดต่อเซิร์ฟเวอร์ RustDesk ไม่ได้ จึงตรวจ Key ไม่ได้")
    try:
        response = _fields(reply).get(11)
        failure = _fields(response).get(3, 0) if isinstance(response, bytes) else None
    except (ValueError, IndexError):
        failure = None
    if failure is None:
        return _result("offline", "เซิร์ฟเวอร์ตอบกลับไม่ใช่รูปแบบของ RustDesk")
    if failure == _LICENSE_MISMATCH:
        return _result("offline", "Key ไม่ถูกต้อง")
    return _result("online", "Key ถูกต้อง")


_CHECKS = {
    "telegram": _telegram,
    "smtp": _smtp,
    "gemini": _ai("gemini"),
    "openai": _ai("openai"),
    "rustdesk": _rustdesk,
}
