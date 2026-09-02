"""Auth helpers.

The web dashboard uses a session cookie (handled by SessionMiddleware in
main.py), but identity itself comes from the `users` table now. This module
holds the bcrypt password helpers, the login flow (`authenticate()` with
silent time-based lockout + audit log), password-strength validation, and
TOTP helpers used by the second-factor flow.

Two auth paths exist in the system, deliberately separate:

 1. **Web session** (this module's `authenticate` / lockout / TOTP) —
    every web route is session-protected.
 2. **Legacy /exec + /api token** (`require_api_token`) — the portable
    `.exe` collector sends a static `API_TOKEN` and never touches the
    User table. Lockout, password reset, and TOTP from this module do
    NOT apply to that path; they're web-only by design.

When Phase B lands (the .exe gets per-user auth tied to the User table),
the lockout policy here will apply automatically. TOTP and email reset
will stay web-only per the explicit product decision.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

import bcrypt
import pyotp
from fastapi import Header, HTTPException
from sqlalchemy.orm import Session

from .config import get_settings
from .models import (
    AuthAttempt,
    LoginQrToken,
    Notification,
    NotificationKind,
    NotificationOutbox,
    PasswordResetToken,
    TotpRecoveryCode,
    User,
    WebNotificationKind,
)

settings = get_settings()

# Universal failure message for any login problem (wrong username, wrong
# password, currently locked, disabled). Identical wording prevents user
# enumeration: an attacker can't tell whether their guessed username
# exists, was just locked, or has the wrong password.
GENERIC_FAIL_MSG = "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง"

# Top-N most common passwords blocked at registration / reset time. Keep
# tight; the list is a quick filter, not a full HIBP lookup. Anyone trying
# anything sophisticated will hit the complexity rules below.
_COMMON_PASSWORDS = {
    "password", "123456", "12345678", "qwerty", "abc123", "password1",
    "admin", "admin123", "letmein", "welcome", "monkey", "111111",
    "1234567", "1234567890", "iloveyou", "1q2w3e4r", "qwerty123",
    "password123", "654321", "000000", "p@ssw0rd",
}


# === password hashing =====================================================
def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    if not plain or not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# === password strength ====================================================
def validate_password_strength(password: str, username: str = "") -> str | None:
    """Returns an error string if `password` fails the policy, else None.

    Policy:
      * At least `settings.min_password_length` chars (default 8)
      * At least one letter AND one digit
      * Not equal to the username (case-insensitive)
      * Not in the small common-passwords blocklist
    """
    if not password:
        return "ใส่รหัสผ่าน"
    n = settings.min_password_length
    if len(password) < n:
        return f"รหัสผ่านต้องมีอย่างน้อย {n} ตัวอักษร"
    if not re.search(r"[A-Za-zก-๙]", password):
        return "รหัสผ่านต้องมีตัวอักษรอย่างน้อย 1 ตัว"
    if not re.search(r"\d", password):
        return "รหัสผ่านต้องมีตัวเลขอย่างน้อย 1 ตัว"
    if username and password.lower() == username.lower():
        return "รหัสผ่านต้องไม่เหมือนชื่อผู้ใช้"
    if password.lower() in _COMMON_PASSWORDS:
        return "รหัสผ่านนี้ถูกใช้บ่อยเกินไป — กรุณาเลือกใหม่"
    return None


# === audit log ============================================================
def log_attempt(
    db: Session, username: str, ip: str | None, user_agent: str | None,
    success: bool, reason: str,
) -> None:
    """Append one row to auth_attempts. Called from the login route on
    every attempt (success or failure). Caller commits.
    """
    db.add(AuthAttempt(
        username=(username or "")[:100],
        ip=(ip or "")[:64],
        user_agent=(user_agent or "")[:300],
        success=success,
        reason=reason[:60],
    ))


# === account-lockout notification =========================================
def _notify_account_locked(db: Session, user: User) -> None:
    """Fired the instant this specific account's own failed-attempt
    counter just tripped the lockout threshold (`locked_until` freshly
    set) -- from either a wrong password (`authenticate()`) or a wrong
    TOTP code (`authenticate_totp()`).

    Deliberately reaches the affected account directly via Telegram (if
    linked), not the web bell alone -- the whole point is telling them
    *while they're still locked out and can't log in to see the bell*.
    Unlike `assignment.web_notify()`'s generic mirror, this bypasses
    `user.notify_telegram` on purpose: that toggle is a preference for
    routine notifications, and a possible-brute-force alert isn't
    something to let someone opt out of. See CLAUDE.md "Account-lockout
    notification + TOTP recovery codes" for why this exists instead of
    switching lockout to a per-IP/per-machine scheme (which a distributed
    attacker rotating source IPs would trivially defeat).

    Still adds a `Notification` bell row too (WebNotificationKind.SYSTEM,
    already reserved for exactly this) so the account has a record of it
    once they're unlocked and back in, even though they can't see it yet.
    """
    title = "บัญชีของคุณถูกล็อกชั่วคราว"
    body = (
        f"มีการพยายามเข้าสู่ระบบผิดพลาดหลายครั้งติดต่อกัน บัญชี \"{user.username}\" "
        f"จึงถูกล็อกชั่วคราว {settings.lockout_minutes} นาที "
        "หากไม่ใช่คุณ แนะนำให้เปลี่ยนรหัสผ่านทันทีที่กลับเข้าระบบได้"
        + (
            " และตรวจสอบว่าไม่มีใครเข้าถึงแอป Authenticator ของคุณ"
            if user.totp_enabled else
            " และเปิดใช้งานยืนยันตัวตน 2 ขั้น (2FA) เพื่อความปลอดภัยเพิ่มเติม"
        )
    )
    db.add(Notification(
        user_id=user.id, kind=WebNotificationKind.SYSTEM,
        title=title, body=body,
    ))
    if user.telegram_chat_id:
        db.add(NotificationOutbox(
            kind=NotificationKind.BELL_MIRROR,
            chat_id=user.telegram_chat_id,
            payload=json.dumps({"title": title, "body": body}, ensure_ascii=False),
        ))


# === authentication =======================================================
@dataclass
class AuthResult:
    """user is None on failure (with `error` set to the generic message).
    On success, user is the User row and totp_required is True when the
    account has TOTP enabled — the caller must then route to the
    /totp-challenge step before granting the full session.
    """
    user: User | None
    error: str | None
    must_change_password: bool = False
    totp_required: bool = False
    # Set only by authenticate_recovery_code() on success -- how many
    # recovery codes this user has left, so the login route can nudge
    # them to regenerate once running low.
    recovery_codes_remaining: int | None = None


def authenticate(
    db: Session, username: str, password: str,
    ip: str | None = None, user_agent: str | None = None,
) -> AuthResult:
    """Verify (username, password) against the users table.

    Lockout policy:
      * Wrong password bumps `failed_attempts`. After
        `settings.lockout_attempts` (default 5), `locked_until` is set
        to `now + lockout_minutes`; further attempts fail silently
        until the window passes.
      * `is_locked = True` (admin-set) is a permanent lock; only an
        admin /users/{id}/unlock clears it.
      * On success, `failed_attempts` and `locked_until` are cleared.

    Failure response is identical regardless of the cause — no
    enumeration. Successful login may still report TOTP-required so the
    caller knows to demand a second factor before granting the session.
    """
    u = (username or "").strip()
    p = password or ""
    now = datetime.utcnow()

    def fail(reason: str) -> AuthResult:
        log_attempt(db, u, ip, user_agent, success=False, reason=reason)
        db.commit()
        return AuthResult(None, GENERIC_FAIL_MSG)

    if not u or not p:
        return fail("blank_field")

    user = db.query(User).filter(User.username == u).first()
    if not user:
        return fail("unknown_user")
    if not user.is_active:
        return fail("disabled")
    if user.is_locked:
        return fail("admin_locked")
    if user.locked_until and user.locked_until > now:
        return fail("temp_locked")

    # Either no auto-lockout, or the window already passed. Clear the
    # stale state so a fresh round of failed attempts starts clean.
    if user.locked_until and user.locked_until <= now:
        user.locked_until = None
        user.failed_attempts = 0

    if not verify_password(p, user.password_hash):
        user.failed_attempts = (user.failed_attempts or 0) + 1
        if user.failed_attempts >= settings.lockout_attempts:
            user.locked_until = now + timedelta(minutes=settings.lockout_minutes)
            user.failed_attempts = 0   # reset; the gate is now locked_until
            _notify_account_locked(db, user)
            return fail("locked_now")
        return fail("wrong_password")

    # Password OK -- but if TOTP is on, we're only halfway. Don't reset
    # failed_attempts yet (we still want to count failed TOTP codes as
    # "attempts" on the same account so an attacker can't endlessly
    # brute-force the second factor either). last_login_at also waits
    # until the second factor passes; that's a real login moment.
    if user.totp_enabled:
        log_attempt(db, u, ip, user_agent, success=False, reason="pw_ok_totp_pending")
        db.commit()
        return AuthResult(
            user, None,
            must_change_password=user.must_change_password,
            totp_required=True,
        )

    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    log_attempt(db, u, ip, user_agent, success=True, reason="ok")
    db.commit()
    return AuthResult(
        user, None, must_change_password=user.must_change_password,
    )


def authenticate_totp(
    db: Session, user: User, code: str,
    ip: str | None = None, user_agent: str | None = None,
) -> AuthResult:
    """Verify the 6-digit TOTP code for a user who just passed password.

    Wrong codes bump the same `failed_attempts` counter as wrong
    passwords — so an attacker who got the password right but doesn't
    have the phone still hits the lockout. Same generic error message.
    """
    if not user or not user.totp_enabled or not user.totp_secret:
        return AuthResult(None, GENERIC_FAIL_MSG)
    code = (code or "").strip().replace(" ", "").replace("-", "")
    totp = pyotp.TOTP(user.totp_secret)
    # valid_window=1 accepts the previous and next 30s step too — covers
    # phone clock drift without weakening security materially.
    if not totp.verify(code, valid_window=1):
        user.failed_attempts = (user.failed_attempts or 0) + 1
        now = datetime.utcnow()
        if user.failed_attempts >= settings.lockout_attempts:
            user.locked_until = now + timedelta(minutes=settings.lockout_minutes)
            user.failed_attempts = 0
            _notify_account_locked(db, user)
            log_attempt(db, user.username, ip, user_agent,
                        success=False, reason="totp_locked_now")
        else:
            log_attempt(db, user.username, ip, user_agent,
                        success=False, reason="totp_failed")
        db.commit()
        return AuthResult(None, GENERIC_FAIL_MSG)

    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = datetime.utcnow()
    log_attempt(db, user.username, ip, user_agent, success=True, reason="ok_totp")
    db.commit()
    return AuthResult(
        user, None, must_change_password=user.must_change_password,
    )


def authenticate_recovery_code(
    db: Session, user: User, code: str,
    ip: str | None = None, user_agent: str | None = None,
) -> AuthResult | None:
    """Redeem a recovery code as a substitute for a live TOTP code on
    /totp-challenge -- for someone who's lost their authenticator device.
    Same session-granting shape as authenticate_totp() on success.

    Returns None (not an AuthResult) when `code` doesn't match any unused
    recovery code of this user's -- the caller should then fall through
    to authenticate_totp() for the normal wrong-code/lockout handling.
    Deliberately does NOT touch failed_attempts itself on a non-match, so
    a mistyped/reused recovery code doesn't burn the lockout counter
    twice (once here, once in the authenticate_totp() fallback the
    caller makes next).
    """
    if not user or not user.totp_enabled:
        return None
    remaining = consume_recovery_code(db, user, code)
    if remaining is None:
        return None
    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = datetime.utcnow()
    log_attempt(db, user.username, ip, user_agent, success=True, reason="ok_recovery_code")
    db.commit()
    return AuthResult(
        user, None, must_change_password=user.must_change_password,
        recovery_codes_remaining=remaining,
    )


# === TOTP setup helpers ===================================================
def generate_totp_secret() -> str:
    """A fresh base32 secret used by TOTP setup. ~160 bits of entropy."""
    return pyotp.random_base32()


def totp_provisioning_uri(secret: str, username: str, issuer: str) -> str:
    """The `otpauth://...` URI to encode into a QR for the user's phone."""
    return pyotp.totp.TOTP(secret).provisioning_uri(
        name=username, issuer_name=issuer,
    )


def verify_totp_code(secret: str, code: str) -> bool:
    """Standalone verify used by the setup-wizard's confirm step
    (before flipping totp_enabled=True). Same valid_window as login.
    """
    if not secret or not code:
        return False
    code = code.strip().replace(" ", "").replace("-", "")
    try:
        return pyotp.TOTP(secret).verify(code, valid_window=1)
    except Exception:
        return False


# === password reset tokens ================================================
# We never store the raw token in the DB; only its SHA-256 hash. A DB leak
# alone doesn't let an attacker hijack open reset emails (they'd need the
# original token from the user's inbox too).

def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_password_reset_token(db: Session, user: User) -> str:
    """Issue a fresh single-use token for `user`. Returns the raw token
    string — the caller must put this in the email link.
    """
    raw = secrets.token_urlsafe(32)
    expires = datetime.utcnow() + timedelta(minutes=settings.reset_token_minutes)
    db.add(PasswordResetToken(
        user_id=user.id,
        token_hash=_hash_token(raw),
        expires_at=expires,
    ))
    return raw


def consume_password_reset_token(db: Session, raw: str) -> User | None:
    """Validate a reset token + return the User it belongs to.

    Marks the token as used. Returns None if the token is unknown,
    expired, or already used. Caller commits.
    """
    if not raw:
        return None
    h = _hash_token(raw)
    row = (db.query(PasswordResetToken)
           .filter(PasswordResetToken.token_hash == h)
           .first())
    if not row:
        return None
    if row.used_at:
        return None
    if row.expires_at <= datetime.utcnow():
        return None
    row.used_at = datetime.utcnow()
    return row.user


# === TOTP recovery codes ===================================================
# Numeric-only on purpose -- deliberately NOT hex/alphanumeric -- so the
# existing 6-digit-code input on /totp-challenge (inputmode="numeric",
# digits-only keypad on mobile) works for these too with just a wider
# maxlength/pattern, no separate field or input-mode switch needed. A
# wrong recovery-code guess falls through to the normal authenticate_totp()
# check, so it's already covered by the same lockout counter as a wrong
# live code -- no separate rate limit needed for guessing these.
_RECOVERY_CODE_COUNT = 10


def _new_recovery_code() -> str:
    return f"{secrets.randbelow(10 ** 10):010d}"


def format_recovery_code(raw: str) -> str:
    """Display-only grouping ("12345-67890") -- purely cosmetic, the
    hyphen is stripped again before hashing/comparing."""
    return f"{raw[:5]}-{raw[5:]}"


def generate_recovery_codes(db: Session, user: User, count: int = _RECOVERY_CODE_COUNT) -> list[str]:
    """Issue a fresh set of single-use recovery codes for `user`, deleting
    every prior row for them first -- old codes stop working the instant
    new ones are issued, same "regenerating invalidates everything old"
    precedent as the Endpoint Smart Guard Api Key. Returns the raw codes;
    the caller must show them to the user exactly once (only the hash is
    ever persisted) and never log or re-display them again.
    """
    db.query(TotpRecoveryCode).filter(TotpRecoveryCode.user_id == user.id).delete()
    raw_codes = []
    for _ in range(count):
        raw = _new_recovery_code()
        raw_codes.append(raw)
        db.add(TotpRecoveryCode(user_id=user.id, code_hash=_hash_token(raw)))
    return raw_codes


def consume_recovery_code(db: Session, user: User, raw: str) -> int | None:
    """Redeem a recovery code as a substitute for a live TOTP code on
    /totp-challenge. Returns the number of recovery codes this user has
    left (so the caller can warn them to regenerate when running low), or
    None if `raw` doesn't match any unused code of theirs. Caller commits.
    """
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return None
    row = (db.query(TotpRecoveryCode)
           .filter(TotpRecoveryCode.user_id == user.id,
                   TotpRecoveryCode.code_hash == _hash_token(digits),
                   TotpRecoveryCode.used_at.is_(None))
           .first())
    if not row:
        return None
    row.used_at = datetime.utcnow()
    remaining = (db.query(TotpRecoveryCode)
                 .filter(TotpRecoveryCode.user_id == user.id,
                         TotpRecoveryCode.used_at.is_(None))
                 .count()) - 1  # this row isn't committed yet, so subtract it ourselves
    return remaining


# === QR "Smart Login" tokens (employee self-service, see CLAUDE.md) ======
# 3 minutes -- short enough that a photographed/screen-shared QR is
# useless by the time anyone else could act on it. Not admin-configurable;
# this is a security parameter, not a preference.
LOGIN_QR_TOKEN_MINUTES = 3


def create_login_qr_token(db: Session) -> str:
    """Issue a fresh single-use token. Returns the raw token string — the
    caller encodes it into the Telegram deep-link QR, never persists it."""
    raw = secrets.token_urlsafe(32)
    expires = datetime.utcnow() + timedelta(minutes=LOGIN_QR_TOKEN_MINUTES)
    db.add(LoginQrToken(token_hash=_hash_token(raw), expires_at=expires))
    return raw


def confirm_login_qr_token(db: Session, raw: str, chat_id: str) -> bool:
    """Called from the bot's `/start <token>` handler once it knows the
    scanning device's chat_id. Returns False (silently — no reason to leak
    *why* to whoever is messaging the bot) for an unknown/expired/already-
    confirmed token. Caller commits."""
    if not raw:
        return False
    row = (db.query(LoginQrToken)
           .filter(LoginQrToken.token_hash == _hash_token(raw))
           .first())
    if not row or row.confirmed_at or row.expires_at <= datetime.utcnow():
        return False
    row.confirmed_at = datetime.utcnow()
    row.confirmed_chat_id = chat_id
    return True


def resolve_login_qr_token(db: Session, raw: str) -> LoginQrToken | None:
    """Read-only lookup for the browser's polling endpoint -- does not
    consume the token; the caller decides what to do with the result."""
    if not raw:
        return None
    return (db.query(LoginQrToken)
            .filter(LoginQrToken.token_hash == _hash_token(raw))
            .first())


# === /exec + /api token auth (still used by legacy collector) =============
def require_api_token(x_api_token: str | None = Header(default=None)) -> None:
    """Dependency for REST /api routes. Constant-time compare.

    Untouched by the Tier-1/2/3 web hardening above: the .exe collector
    uses this static-token path and is unaffected by web lockouts,
    password resets, or TOTP.
    """
    if not x_api_token or not secrets.compare_digest(x_api_token, settings.api_token):
        raise HTTPException(status_code=401, detail="Unauthorized")
