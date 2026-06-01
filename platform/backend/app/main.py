"""FastAPI application entry point.

Wires up:
  * the database (create_all on startup, seeds the default assignment mode),
  * a session-cookie auth guard for the web dashboard,
  * the Apps Script-compatible /exec endpoint used by the PowerShell collector,
  * the web dashboard routes (Jinja2),
  * the Telegram bot worker thread (Phase 3) — only when a token is configured.
"""
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse

from .auth import hash_password
from .config import get_settings
from .database import Base, SessionLocal, engine
from .models import (
    Antivirus,
    AssignmentMode,
    Department,
    Priority,
    Setting,
    TicketCategory,
    TicketTopic,
    User,
    UserRole,
)
from .routers import legacy, web

# Defaults seeded on first boot. Each list has its own Setting flag
# (`*_seeded`) so a user's later deletions stick -- we never re-seed.
_DEFAULT_ANTIVIRUSES = (
    "ESET NOD32", "Kaspersky", "Windows Defender", "Bitdefender",
    "McAfee", "Trend Micro", "Norton 360", "Avast", "AVG", "Sophos",
)

# Pulled from docs/FIX บัญชีรายชื่ออุปกรณ 2025.xlsx -- the org's existing
# inventory sheet. Admins can add/edit/delete from Settings → ตัวเลือก.
_DEFAULT_DEPARTMENTS = (
    "AC", "ENG", "HR1", "IT", "MK", "MT1", "PD2", "PL1", "PL2", "QC2", "QMS",
)

# Default repair topics offered by the Telegram bot. Admins can add / edit /
# delete from Settings → หัวข้อแจ้งซ่อม. (name, category, priority)
_DEFAULT_TOPICS = (
    ("เน็ตช้า / ใช้งานไม่ได้", TicketCategory.NETWORK, Priority.HIGH),
    ("เปิดเครื่องไม่ติด", TicketCategory.HARDWARE, Priority.HIGH),
    ("คอมค้าง / เครื่องช้า", TicketCategory.HARDWARE, Priority.NORMAL),
    ("จอ / ภาพมีปัญหา", TicketCategory.HARDWARE, Priority.NORMAL),
    ("เมาส์ / คีย์บอร์ดเสีย", TicketCategory.HARDWARE, Priority.NORMAL),
    ("ปริ้นเตอร์ใช้ไม่ได้", TicketCategory.HARDWARE, Priority.NORMAL),
    ("โปรแกรมใช้งานไม่ได้", TicketCategory.SOFTWARE, Priority.NORMAL),
    ("ลงโปรแกรมเพิ่ม", TicketCategory.SOFTWARE, Priority.LOW),
    ("ลืมรหัสผ่าน / Login ไม่เข้า", TicketCategory.SOFTWARE, Priority.HIGH),
    ("อื่น ๆ", TicketCategory.OTHER, Priority.NORMAL),
)

settings = get_settings()

# Resolve paths relative to the backend/ directory (works in both `uvicorn
# app.main:app` from backend/ and inside the Docker image where /app = backend/).
BACKEND_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BACKEND_DIR / "app" / "templates"
STATIC_DIR = BACKEND_DIR / "app" / "static"


def _create_schema_and_seed() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if not db.get(Setting, "assignment_mode"):
            db.add(Setting(key="assignment_mode", value=AssignmentMode.SELF_PULL))
        if not db.get(Setting, "antiviruses_seeded"):
            existing = {a.name.lower() for a in db.query(Antivirus).all()}
            for name in _DEFAULT_ANTIVIRUSES:
                if name.lower() not in existing:
                    db.add(Antivirus(name=name))
            db.add(Setting(key="antiviruses_seeded", value="1"))
        if not db.get(Setting, "departments_seeded"):
            existing = {d.name.lower() for d in db.query(Department).all()}
            for name in _DEFAULT_DEPARTMENTS:
                if name.lower() not in existing:
                    db.add(Department(name=name))
            db.add(Setting(key="departments_seeded", value="1"))
        if not db.get(Setting, "topics_seeded"):
            existing = {t.name.lower() for t in db.query(TicketTopic).all()}
            for i, (name, cat, prio) in enumerate(_DEFAULT_TOPICS):
                if name.lower() not in existing:
                    db.add(TicketTopic(name=name, category=cat,
                                       priority=prio, sort_order=i))
            db.add(Setting(key="topics_seeded", value="1"))
        # Bootstrap the first admin so a fresh database has someone to log in
        # as. Uses ADMIN_USERNAME / ADMIN_PASSWORD from .env (defaults
        # admin/admin) but marks must_change_password=true so the first login
        # is forced to set a real password before doing anything else.
        if db.query(User).count() == 0:
            initial = User(
                username=settings.admin_username,
                password_hash=hash_password(settings.admin_password),
                full_name="ผู้ดูแลระบบ (ตั้งต้น)",
                role=UserRole.ADMIN,
                is_active=True,
                is_locked=False,
                must_change_password=True,
            )
            db.add(initial)
        db.commit()
    finally:
        db.close()


_create_schema_and_seed()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Telegram bot runs in a daemon thread (long-polling, no inbound HTTPS
    # needed — fine for TrueNAS behind NAT). Token comes from the Setting
    # table first (admin-managed via /settings?tab=system), with the .env
    # var as the fallback for fresh installs. The bot can be hot-restarted
    # later from the UI without restarting this process.
    log = logging.getLogger("uvicorn.error")
    try:
        from . import runtime_config, telegram_bot
        with SessionLocal() as db:
            token = runtime_config.telegram_token(db)
        if token:
            telegram_bot.start_in_background(token)
            log.info("Telegram bot worker started.")
        else:
            log.info("Telegram token not set — bot worker disabled "
                     "(set in /settings?tab=system or TELEGRAM_BOT_TOKEN).")
    except Exception:
        log.exception("Failed to start Telegram bot worker.")
    try:
        yield
    finally:
        try:
            from . import telegram_bot
            telegram_bot.stop()
        except Exception:
            pass


app = FastAPI(title=settings.app_name, lifespan=lifespan)


class AuthGuardMiddleware(BaseHTTPMiddleware):
    """Redirects unauthenticated browser requests to /login.

    /exec and /api/* don't need a session — they authenticate via API token
    (handled in the route / dependency itself). When a logged-in user has
    must_change_password set in their session, they're routed to
    /change-password until they set a new password.

    Also enforces:
      * **TOTP challenge gate**: a session that passed password but hasn't
        completed the second factor (`session.totp_pending`) can only hit
        `/totp-challenge` and `/logout` until it does.
      * **Idle timeout**: if `last_activity` is older than
        `settings.session_idle_minutes` we drop the session and bounce to
        /login. `last_activity` is refreshed on every authenticated GET so
        active users don't get logged out mid-task.
    """

    PUBLIC_PREFIXES = ("/static", "/exec", "/api", "/healthz")
    PUBLIC_PATHS = {
        "/login", "/logout", "/forgot-password", "/reset-password",
        "/totp-challenge",
    }

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            path in self.PUBLIC_PATHS
            or any(path.startswith(p) for p in self.PUBLIC_PREFIXES)
        ):
            return await call_next(request)

        # Half-logged-in: passed password, owes TOTP. Anything other than
        # the challenge / logout pages bounces back to the challenge.
        if request.session.get("totp_pending"):
            return RedirectResponse(url="/totp-challenge", status_code=303)

        if not request.session.get("user"):
            return RedirectResponse(url="/login", status_code=303)

        # Idle timeout
        last_iso = request.session.get("last_activity")
        now = datetime.utcnow()
        if last_iso:
            try:
                last = datetime.fromisoformat(last_iso)
            except ValueError:
                last = None
            if last and (now - last) > timedelta(minutes=settings.session_idle_minutes):
                request.session.clear()
                return RedirectResponse(
                    url="/login?msg=หมดเวลาเซสชัน — กรุณาเข้าสู่ระบบใหม่&kind=warning",
                    status_code=303,
                )
        request.session["last_activity"] = now.isoformat()

        if (
            request.session.get("must_change_password")
            and path != "/change-password"
        ):
            return RedirectResponse(url="/change-password", status_code=303)
        return await call_next(request)


# Middleware order: add AuthGuard first so SessionMiddleware ends up *outer*
# and the session is populated before AuthGuard inspects it.
app.add_middleware(AuthGuardMiddleware)
app.add_middleware(SessionMiddleware, secret_key=settings.session_secret)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "app": settings.app_name}


app.include_router(legacy.router)
app.include_router(web.router)
