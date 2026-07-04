"""Phase B authentication router.

Issues long-lived Bearer tokens to the PowerShell `.exe` collector tied
to a User row. Replaces (over time) the static `?token=API_TOKEN` query
auth on /exec.

Tokens are random 256-bit values transported as opaque base64url strings.
Only the sha256 hash is stored — DB leak doesn't expose live tokens.

Lockout policy from app.auth applies (5 failed attempts → 15 min lock).
TOTP is NOT required for API auth — explicit product decision: the USB
collector can't reasonably prompt for a TOTP code, so the second factor
stays web-only. The /exec attack surface is mitigated by IP allowlist +
short-lived tokens + admin disable.
"""
from datetime import datetime, timedelta
import base64
import hashlib
import secrets

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..auth import authenticate
from ..config import get_settings
from ..database import get_db
from ..models import ApiToken, User

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Default token lifetime — 90 days. Admin can shorten by revoking from
# the staff page. Long enough that a USB stick at the back of a drawer
# still works after a vacation; short enough that an old token isn't
# living forever.
TOKEN_LIFETIME = timedelta(days=90)


def _hash_token(raw: str) -> str:
    """sha256 hex digest. 64 chars; fits Column(String(128))."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _gen_token() -> tuple[str, str]:
    """Returns (raw_token, sha256_hash).

    Raw is base64url, ~43 chars. Caller returns raw to the client and
    persists hash. There is no way to recover the raw token from the DB.
    """
    raw = secrets.token_urlsafe(32)
    return raw, _hash_token(raw)


def resolve_bearer(db: Session, raw_token: str | None) -> User | None:
    """Look up a User by raw Bearer token. Returns None on invalid /
    expired / revoked. Bumps last_used_at as a side effect on hit.

    Used by both the auth router (for /api/auth/me) and the legacy
    /exec middleware (to accept Bearer alongside the legacy ?token=).
    """
    if not raw_token:
        return None
    token_hash = _hash_token(raw_token.strip())
    row = (db.query(ApiToken)
           .filter(ApiToken.token_hash == token_hash,
                   ApiToken.revoked_at.is_(None))
           .first())
    if not row:
        return None
    if row.expires_at and row.expires_at <= datetime.utcnow():
        return None
    user = db.get(User, row.user_id)
    if not user or not user.is_active:
        return None
    row.last_used_at = datetime.utcnow()
    db.commit()
    return user


@router.post("/verify-server")
async def verify_server(request: Request):
    """Proves this server's identity to the collector via an RSA signature
    (PKCS1v15 + SHA256) over a client-chosen nonce.

    Deliberately unauthenticated -- signing an attacker-chosen nonce with
    a private key leaks nothing about that key (that's the whole point of
    RSA), so there's no auth gate to add before this handshake. The
    collector treats a failed/missing signature identically to a plain
    unreachable-server error (see ITAssetSync.ps1's Test-ServerAuthentic)
    so a fake backend someone stands up to dodge the licensing check gets
    no signal telling them *why* the connection was refused.

    A shared static token (like `?token=API_TOKEN` on /exec) can't serve
    this purpose -- it's just a string embedded in the .exe, and a
    look-alike server the attacker controls has no obligation to check it
    at all. This private key never leaves the server, so a fake server has
    no way to produce a signature the collector's embedded public key will
    accept, no matter how much of the .exe they've reverse-engineered.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    try:
        nonce = base64.b64decode(body.get("nonce") or "", validate=True)
    except Exception:
        return JSONResponse({"error": "Invalid nonce"}, status_code=400)

    settings = get_settings()
    if not settings.server_signing_private_key_b64:
        raise RuntimeError(
            "SERVER_SIGNING_PRIVATE_KEY_B64 is not configured -- generate a "
            "key pair (see CLAUDE.md 'Server-authenticity signing') before "
            "shipping a collector build that checks it."
        )
    private_key = serialization.load_pem_private_key(
        base64.b64decode(settings.server_signing_private_key_b64), password=None,
    )
    signature = private_key.sign(nonce, padding.PKCS1v15(), hashes.SHA256())
    return {"signature": base64.b64encode(signature).decode("ascii")}


@router.post("/login")
async def login(request: Request, db: Session = Depends(get_db)):
    """username + password → opaque Bearer token.

    Accepts JSON body `{username, password, label?}`. The label is a
    free-text marker the client should pass (e.g. machine hostname) so
    admin can later identify which device is which when revoking.

    Returns:
      200: {token, expires_at, user: {id, username, full_name, role}}
      401: {error: "Unauthorized"} — fail-open identical message regardless
           of cause (no enumeration; see auth.GENERIC_FAIL_MSG)
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    label = (body.get("label") or "").strip()[:120] or None

    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
          or (request.client.host if request.client else "")) or None
    ua = request.headers.get("user-agent")

    result = authenticate(db, username, password, ip=ip, user_agent=ua)
    if not result.user:
        # `authenticate` already logged + committed the failed attempt
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    # TOTP is web-only. result.requires_totp is intentionally ignored
    # here per the product decision.

    raw, h = _gen_token()
    expires = datetime.utcnow() + TOKEN_LIFETIME
    db.add(ApiToken(
        user_id=result.user.id, token_hash=h, label=label,
        expires_at=expires, last_used_at=datetime.utcnow(),
        last_used_ip=ip,
    ))
    # Clear failed_attempts on the User row — `authenticate` did this for
    # the web path, but we end-run the TOTP gate so do it here too.
    result.user.failed_attempts = 0
    result.user.locked_until = None
    result.user.last_login_at = datetime.utcnow()
    db.commit()

    return {
        "token": raw,
        "expires_at": expires.isoformat() + "Z",
        "user": {
            "id": result.user.id,
            "username": result.user.username,
            "full_name": result.user.full_name,
            "role": result.user.role,
        },
    }


@router.get("/me")
def me(authorization: str | None = Header(default=None),
       db: Session = Depends(get_db)):
    """Validate the Bearer + return current user info. Client uses this
    on startup to check whether the cached token is still good."""
    raw = (authorization or "").removeprefix("Bearer ").strip() if authorization else None
    user = resolve_bearer(db, raw)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return {"id": user.id, "username": user.username,
            "full_name": user.full_name, "role": user.role,
            "is_active": user.is_active}


@router.post("/logout")
def logout(authorization: str | None = Header(default=None),
           db: Session = Depends(get_db)):
    """Revoke the Bearer that called this endpoint. Idempotent.

    Returns 200 even if the token was already invalid — the client just
    wants to know "this token is now dead, clear my cache."
    """
    raw = (authorization or "").removeprefix("Bearer ").strip() if authorization else None
    if raw:
        token_hash = _hash_token(raw)
        row = (db.query(ApiToken)
               .filter(ApiToken.token_hash == token_hash,
                       ApiToken.revoked_at.is_(None))
               .first())
        if row:
            row.revoked_at = datetime.utcnow()
            db.commit()
    return {"ok": True}
