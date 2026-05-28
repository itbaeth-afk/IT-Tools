"""Auth helpers.

The web dashboard uses a session cookie (handled by SessionMiddleware in
main.py), but identity itself comes from the `users` table now. This module
holds the bcrypt password helpers and the small `authenticate()` function the
login route calls — it also handles the failed-attempt counter and the lockout
flip so the route stays focused on Form handling and templates.

The /exec and /api endpoints still use the legacy shared API_TOKEN env var; a
later commit replaces that with per-user session tokens (so the portable .exe
authenticates as a real IT user).
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime

import bcrypt
from fastapi import Header, HTTPException
from sqlalchemy.orm import Session

from .config import get_settings
from .models import MAX_FAILED_ATTEMPTS, User

settings = get_settings()


# --- password hashing ------------------------------------------------------
def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    if not plain or not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# --- authentication --------------------------------------------------------
@dataclass
class AuthResult:
    user: User | None
    error: str | None
    must_change_password: bool = False


def authenticate(db: Session, username: str, password: str) -> AuthResult:
    """Verify (username, password) against the users table.

    On wrong password we bump `failed_attempts` and, once it hits
    MAX_FAILED_ATTEMPTS, flip `is_locked` so the next attempt fails fast
    even with the right password. On success we reset the counter and
    stamp `last_login_at`. The caller commits the session.
    """
    u = (username or "").strip()
    p = password or ""
    if not u or not p:
        return AuthResult(None, "กรอกชื่อผู้ใช้และรหัสผ่าน")

    user = db.query(User).filter(User.username == u).first()
    if not user:
        # Don't leak whether the username exists — always the same message.
        return AuthResult(None, "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    if not user.is_active:
        return AuthResult(None, "บัญชีถูกปิดการใช้งาน — ติดต่อแอดมิน")
    if user.is_locked:
        return AuthResult(None, "บัญชีถูกล็อก (ใส่รหัสผิดเกินกำหนด) — ติดต่อแอดมินเพื่อปลดล็อก")

    if not verify_password(p, user.password_hash):
        user.failed_attempts = (user.failed_attempts or 0) + 1
        if user.failed_attempts >= MAX_FAILED_ATTEMPTS:
            user.is_locked = True
            db.commit()
            return AuthResult(None, f"ใส่รหัสผิดครบ {MAX_FAILED_ATTEMPTS} ครั้ง — บัญชีถูกล็อกแล้ว")
        remaining = MAX_FAILED_ATTEMPTS - user.failed_attempts
        db.commit()
        return AuthResult(None, f"รหัสผ่านไม่ถูกต้อง (เหลืออีก {remaining} ครั้งก่อนถูกล็อก)")

    user.failed_attempts = 0
    user.last_login_at = datetime.utcnow()
    db.commit()
    return AuthResult(user, None, must_change_password=user.must_change_password)


# --- /exec + /api token auth (still used by legacy collector) --------------
def require_api_token(x_api_token: str | None = Header(default=None)) -> None:
    """Dependency for REST /api routes. Constant-time compare."""
    if not x_api_token or not secrets.compare_digest(x_api_token, settings.api_token):
        raise HTTPException(status_code=401, detail="Unauthorized")
