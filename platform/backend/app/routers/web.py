"""Web dashboard (Jinja2 + Bootstrap). Session-protected by AuthGuard."""
from __future__ import annotations

import io
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable

import openpyxl
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .. import assignment
from ..auth import authenticate, hash_password, verify_password
from ..config import get_settings
from ..database import get_db
from ..models import (
    MIN_PASSWORD_LENGTH,
    Antivirus,
    AssignmentMode,
    Asset,
    AssetHistory,
    AssetStatus,
    AssetType,
    Branch,
    Consumable,
    ConsumableCategory,
    ConsumableIssue,
    Department,
    Employee,
    EventType,
    Priority,
    Role,
    Setting,
    Ticket,
    TicketCategory,
    TicketEvent,
    TicketResult,
    TicketStatus,
    TicketTopic,
    User,
    UserRole,
)
from ..util import asset_snapshot, gen_ticket_code, log_asset_changes, parse_date

router = APIRouter()
settings = get_settings()

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# --- helpers ---------------------------------------------------------------
def ctx(request: Request, **extra) -> dict:
    """Common template context."""
    base = {
        "request": request,
        "app_name": settings.app_name,
        "user": request.session.get("user"),
        "now": datetime.now(),
        "ASSET_TYPES": AssetType.ALL,
        "ASSET_STATUSES": AssetStatus.ALL,
        "TICKET_STATUSES": TicketStatus.ALL,
        "TICKET_OPEN_STATES": TicketStatus.OPEN_STATES,
        "TICKET_CATEGORIES": TicketCategory.ALL,
        "PRIORITIES": Priority.ALL,
        "ROLES": Role.ALL,
        # Thai labels for the 3 ticket statuses
        "STATUS_LABELS": {
            "stalled": "งานค้าง",
            "working": "กำลังทำ",
            "done":    "เสร็จแล้ว",
        },
    }
    base.update(extra)
    return base


def flash(url: str, msg: str, kind: str = "success") -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    return RedirectResponse(f"{url}{sep}msg={msg}&kind={kind}", status_code=303)


# --- login -----------------------------------------------------------------
@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if request.session.get("user"):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse("login.html", ctx(request))


@router.post("/login")
def login_submit(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(...),
    password: str = Form(...),
):
    result = authenticate(db, username, password)
    if not result.user:
        return templates.TemplateResponse(
            "login.html", ctx(request, error=result.error),
            status_code=401,
        )
    request.session["user"] = result.user.username
    request.session["user_id"] = result.user.id
    request.session["role"] = result.user.role
    request.session["must_change_password"] = bool(result.must_change_password)
    if result.must_change_password:
        return RedirectResponse("/change-password", status_code=303)
    return RedirectResponse("/", status_code=303)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --- change password (self-service + post-reset forced flow) ---------------
@router.get("/change-password", response_class=HTMLResponse)
def change_password_form(request: Request):
    forced = bool(request.session.get("must_change_password"))
    return templates.TemplateResponse(
        "change_password.html",
        ctx(request, forced=forced, MIN_PASSWORD_LENGTH=MIN_PASSWORD_LENGTH),
    )


@router.post("/change-password")
def change_password_submit(
    request: Request,
    db: Session = Depends(get_db),
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
):
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    forced = bool(request.session.get("must_change_password"))

    def render_error(msg: str):
        return templates.TemplateResponse(
            "change_password.html",
            ctx(request, forced=forced, error=msg,
                MIN_PASSWORD_LENGTH=MIN_PASSWORD_LENGTH),
            status_code=400,
        )

    if not user:
        return RedirectResponse("/login", status_code=303)
    if not verify_password(current_password, user.password_hash):
        return render_error("รหัสผ่านปัจจุบันไม่ถูกต้อง")
    if new_password != confirm_password:
        return render_error("รหัสผ่านใหม่กับยืนยันไม่ตรงกัน")
    if len(new_password) < MIN_PASSWORD_LENGTH:
        return render_error(f"รหัสผ่านใหม่ต้องยาวอย่างน้อย {MIN_PASSWORD_LENGTH} ตัว")
    if new_password == current_password:
        return render_error("รหัสผ่านใหม่ต้องไม่เหมือนของเดิม")

    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    db.commit()
    request.session["must_change_password"] = False
    return RedirectResponse("/?msg=เปลี่ยนรหัสผ่านเรียบร้อย&kind=success", status_code=303)


# --- เจ้าหน้าที่ดูแลระบบ (Users) — operates inside the Settings page tab ---
# The standalone /users page is gone; the table now lives inside /settings.
# Old /users URL just redirects to the Settings tab for backwards compat.
@router.get("/users")
def users_redirect():
    return RedirectResponse("/settings?tab=staff", status_code=303)


_USERS_FLASH_URL = "/settings?tab=staff"


def _other_active_admin_exists(db: Session, exclude_user_id: int) -> bool:
    """True if at least one OTHER active admin remains. Used to keep the last
    admin from being deleted / locked out / demoted into oblivion."""
    return (
        db.query(User)
        .filter(
            User.id != exclude_user_id,
            User.is_active.is_(True),
            User.role == UserRole.ADMIN,
        )
        .first()
        is not None
    )


@router.post("/users/new")
def users_new(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(...),
    full_name: str = Form(""),
    password: str = Form(...),
    role: str = Form(UserRole.ADMIN),
    telegram_chat_id: str = Form(""),
):
    u = username.strip()
    if not u or " " in u:
        return flash(_USERS_FLASH_URL, "ชื่อผู้ใช้ต้องไม่ว่างและไม่มีช่องว่าง", "danger")
    if len(password) < MIN_PASSWORD_LENGTH:
        return flash(_USERS_FLASH_URL, f"รหัสผ่านต้องยาวอย่างน้อย {MIN_PASSWORD_LENGTH} ตัว", "danger")
    if db.query(User).filter(User.username == u).first():
        return flash(_USERS_FLASH_URL, f"มีผู้ใช้ '{u}' อยู่แล้ว", "danger")
    if role not in UserRole.ALL:
        role = UserRole.ADMIN
    tg = telegram_chat_id.strip() or None
    if tg and db.query(User).filter(User.telegram_chat_id == tg).first():
        return flash(_USERS_FLASH_URL, f"Telegram chat ID '{tg}' ถูกใช้แล้ว", "danger")
    db.add(User(
        username=u,
        password_hash=hash_password(password),
        full_name=full_name.strip() or None,
        role=role,
        telegram_chat_id=tg,
        is_active=True,
        is_locked=False,
        is_available=True,
        must_change_password=True,   # force a real password on first login
    ))
    db.commit()
    return flash(_USERS_FLASH_URL,
                 f"เพิ่ม '{u}' แล้ว (จะถูกบังคับเปลี่ยนรหัสผ่านครั้งแรก)")


@router.post("/users/{user_id}/reset-password")
def users_reset_password(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    new_password: str = Form(...),
):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    if len(new_password) < MIN_PASSWORD_LENGTH:
        return flash(_USERS_FLASH_URL, f"รหัสผ่านต้องยาวอย่างน้อย {MIN_PASSWORD_LENGTH} ตัว", "danger")
    user.password_hash = hash_password(new_password)
    user.must_change_password = True
    user.is_locked = False
    user.failed_attempts = 0
    db.commit()
    return flash(_USERS_FLASH_URL,
                 f"รีเซ็ตรหัสผ่านของ '{user.username}' แล้ว — บังคับเปลี่ยนตอน login ครั้งต่อไป")


@router.post("/users/{user_id}/unlock")
def users_unlock(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        user.is_locked = False
        user.failed_attempts = 0
        db.commit()
    return flash(_USERS_FLASH_URL, "ปลดล็อกบัญชีแล้ว")


@router.post("/users/{user_id}/toggle-active")
def users_toggle_active(user_id: int, request: Request, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    if user.id == request.session.get("user_id"):
        return flash(_USERS_FLASH_URL, "ปิดบัญชีของตัวเองไม่ได้", "danger")
    if user.is_active and not _other_active_admin_exists(db, user.id):
        return flash(_USERS_FLASH_URL, "ปิดบัญชีไม่ได้ — นี่คือแอดมินคนสุดท้าย", "danger")
    user.is_active = not user.is_active
    db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตสถานะแล้ว")


@router.post("/users/{user_id}/toggle-available")
def users_toggle_available(user_id: int, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if user:
        user.is_available = not user.is_available
        db.commit()
    return flash(_USERS_FLASH_URL, "อัปเดตสถานะ ว่าง/ไม่ว่าง แล้ว")


@router.post("/users/{user_id}/role")
def users_set_role(user_id: int, request: Request, db: Session = Depends(get_db),
                   role: str = Form(...)):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    if role not in UserRole.ALL:
        return flash(_USERS_FLASH_URL, "บทบาทไม่ถูกต้อง", "danger")
    # demoting yourself away from admin while you're the last admin
    if (user.id == request.session.get("user_id") and user.role == UserRole.ADMIN
            and role != UserRole.ADMIN and not _other_active_admin_exists(db, user.id)):
        return flash(_USERS_FLASH_URL, "เปลี่ยนบทบาทไม่ได้ — นี่คือแอดมินคนสุดท้าย", "danger")
    user.role = role
    db.commit()
    return flash(_USERS_FLASH_URL, "เปลี่ยนบทบาทแล้ว")


@router.post("/users/{user_id}/telegram")
def users_set_telegram(user_id: int, db: Session = Depends(get_db),
                       telegram_chat_id: str = Form("")):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    tg = telegram_chat_id.strip() or None
    if tg:
        clash = db.query(User).filter(User.telegram_chat_id == tg, User.id != user.id).first()
        if clash:
            return flash(_USERS_FLASH_URL, f"Telegram chat ID '{tg}' ถูกใช้แล้ว", "danger")
    user.telegram_chat_id = tg
    db.commit()
    return flash(_USERS_FLASH_URL, "บันทึก Telegram chat ID แล้ว")


@router.post("/users/{user_id}/delete")
def users_delete(user_id: int, request: Request, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        return flash(_USERS_FLASH_URL, "ไม่พบผู้ใช้", "danger")
    if user.id == request.session.get("user_id"):
        return flash(_USERS_FLASH_URL, "ลบบัญชีของตัวเองไม่ได้", "danger")
    if user.role == UserRole.ADMIN and not _other_active_admin_exists(db, user.id):
        return flash(_USERS_FLASH_URL, "ลบไม่ได้ — นี่คือแอดมินคนสุดท้าย", "danger")
    # Soft delete: keep history if they own tickets.
    if user.tickets:
        user.is_active = False
        msg = f"ปิดบัญชี '{user.username}' (มีประวัติใบงาน — ไม่ลบจริง)"
    else:
        db.delete(user)
        msg = f"ลบ '{user.username}' แล้ว"
    db.commit()
    return flash(_USERS_FLASH_URL, msg)


# --- chart data helpers (used by the Dashboard) ----------------------------
def _trend_daily(db, days: int) -> dict:
    """Per-day buckets for tickets created vs resolved over the last N days."""
    today = date.today()
    start = today - timedelta(days=days - 1)
    labels = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    created = OrderedDict((l, 0) for l in labels)
    resolved = OrderedDict((l, 0) for l in labels)
    start_dt = datetime(start.year, start.month, start.day)
    for (dt,) in db.query(Ticket.created_at).filter(
        Ticket.created_at.isnot(None), Ticket.created_at >= start_dt
    ).all():
        k = dt.date().isoformat()
        if k in created:
            created[k] += 1
    for (dt,) in db.query(Ticket.resolved_at).filter(
        Ticket.resolved_at.isnot(None), Ticket.resolved_at >= start_dt
    ).all():
        k = dt.date().isoformat()
        if k in resolved:
            resolved[k] += 1
    return {"labels": labels,
            "created": list(created.values()),
            "resolved": list(resolved.values())}


def _trend_monthly(db, months: int) -> dict:
    """Per-month buckets (YYYY-MM) for the last N months."""
    today = date.today()
    y, m = today.year, today.month
    labels = []
    for _ in range(months):
        labels.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m <= 0:
            m += 12
            y -= 1
    labels.reverse()
    created = OrderedDict((l, 0) for l in labels)
    resolved = OrderedDict((l, 0) for l in labels)
    sy, sm = labels[0].split("-")
    start_dt = datetime(int(sy), int(sm), 1)
    for (dt,) in db.query(Ticket.created_at).filter(
        Ticket.created_at.isnot(None), Ticket.created_at >= start_dt
    ).all():
        k = f"{dt.year:04d}-{dt.month:02d}"
        if k in created:
            created[k] += 1
    for (dt,) in db.query(Ticket.resolved_at).filter(
        Ticket.resolved_at.isnot(None), Ticket.resolved_at >= start_dt
    ).all():
        k = f"{dt.year:04d}-{dt.month:02d}"
        if k in resolved:
            resolved[k] += 1
    return {"labels": labels,
            "created": list(created.values()),
            "resolved": list(resolved.values())}


# --- home / dashboard ------------------------------------------------------
@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    today = date.today()
    today_start = datetime(today.year, today.month, today.day)
    week_start = today_start - timedelta(days=today.weekday())
    stale_cutoff = datetime.utcnow() - timedelta(days=60)
    av_warn_cutoff = today + timedelta(days=30)

    # --- Ticket stats ---
    rows = db.query(Ticket.status, func.count(Ticket.id)).group_by(Ticket.status).all()
    by_status = {s: 0 for s in TicketStatus.ALL}
    by_status.update({s: n for s, n in rows})
    open_count = sum(by_status[s] for s in TicketStatus.OPEN_STATES)

    urgent_count = db.query(func.count(Ticket.id)).filter(
        Ticket.priority.in_([Priority.URGENT, Priority.HIGH]),
        Ticket.status.in_(TicketStatus.OPEN_STATES),
    ).scalar() or 0

    overdue_count = db.query(func.count(Ticket.id)).filter(
        Ticket.due_date.isnot(None),
        Ticket.due_date < today,
        Ticket.status.in_(TicketStatus.OPEN_STATES),
    ).scalar() or 0

    resolved_today = db.query(func.count(Ticket.id)).filter(
        Ticket.resolved_at.isnot(None),
        Ticket.resolved_at >= today_start,
    ).scalar() or 0

    resolved_this_week = db.query(func.count(Ticket.id)).filter(
        Ticket.resolved_at.isnot(None),
        Ticket.resolved_at >= week_start,
    ).scalar() or 0

    # --- Asset alerts ---
    av_warn_count = db.query(func.count(Asset.id)).filter(
        Asset.antivirus_expiry.isnot(None),
        Asset.antivirus_expiry <= av_warn_cutoff,
        Asset.antivirus_expiry >= today,
    ).scalar() or 0

    av_expired_count = db.query(func.count(Asset.id)).filter(
        Asset.antivirus_expiry.isnot(None),
        Asset.antivirus_expiry < today,
    ).scalar() or 0

    stale_sync_count = db.query(func.count(Asset.id)).filter(
        Asset.last_sync.isnot(None),
        Asset.last_sync < stale_cutoff,
    ).scalar() or 0

    # --- Workload per admin (open tickets only) ---
    workload = (
        db.query(User, func.count(Ticket.id))
        .outerjoin(
            Ticket,
            (Ticket.assigned_user_id == User.id)
            & (Ticket.status.in_(TicketStatus.OPEN_STATES)),
        )
        .filter(
            User.is_active.is_(True),
            User.role.in_(UserRole.ALL),
        )
        .group_by(User.id)
        .order_by(User.username)
        .all()
    )
    workload_max = max((n for _, n in workload), default=0) or 1

    recent_tickets = (
        db.query(Ticket).order_by(Ticket.created_at.desc()).limit(8).all()
    )
    recent_events = (
        db.query(TicketEvent).order_by(TicketEvent.created_at.desc()).limit(8).all()
    )
    total_assets = db.query(Asset).count()

    # --- Expiring-asset lists for the warranty / Antivirus slide ---
    # The user renews antivirus per-department, so they want a sortable list
    # of "what's about to die" with employee + department visible, not a
    # bucketed chart. Limit to 12 nearest per side; expired-first via asc().
    cutoff = today + timedelta(days=90)
    warranty_expiring = (
        db.query(Asset)
        .filter(Asset.warranty_expiry.isnot(None),
                Asset.warranty_expiry <= cutoff)
        .order_by(Asset.warranty_expiry.asc())
        .limit(12).all()
    )
    antivirus_expiring = (
        db.query(Asset)
        .filter(Asset.antivirus_expiry.isnot(None),
                Asset.antivirus_expiry <= cutoff)
        .order_by(Asset.antivirus_expiry.asc())
        .limit(12).all()
    )

    # Backwards-compat helper map used by some KPI templates.
    pending = {s: by_status.get(s, 0) for s in TicketStatus.OPEN_STATES}
    by_status_with_aliases = dict(by_status)

    chart_data = {
        "trend": {
            "30d": _trend_daily(db, 30),
            "90d": _trend_daily(db, 90),
            "12m": _trend_monthly(db, 12),
        },
        "pending": pending,
        "asset_status": [
            {"name": s or "Unknown", "value": int(n)}
            for s, n in db.query(Asset.status, func.count(Asset.id))
                         .group_by(Asset.status).all()
        ],
        "asset_type": [
            {"name": t or "Unknown", "value": int(n)}
            for t, n in db.query(Asset.asset_type, func.count(Asset.id))
                         .group_by(Asset.asset_type).all()
        ],
    }

    return templates.TemplateResponse(
        "dashboard.html",
        ctx(
            request,
            by_status=by_status,
            open_count=open_count,
            urgent_count=urgent_count,
            overdue_count=overdue_count,
            resolved_today=resolved_today,
            resolved_this_week=resolved_this_week,
            av_warn_count=av_warn_count,
            av_expired_count=av_expired_count,
            stale_sync_count=stale_sync_count,
            workload=workload,
            workload_max=workload_max,
            recent_tickets=recent_tickets,
            recent_events=recent_events,
            total_assets=total_assets,
            pending=pending,
            warranty_expiring=warranty_expiring,
            antivirus_expiring=antivirus_expiring,
            today=today,
            chart_data=chart_data,
        ),
    )


# --- tickets ---------------------------------------------------------------
@router.get("/tickets", response_class=HTMLResponse)
def tickets_list(
    request: Request,
    db: Session = Depends(get_db),
    status: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    branch: str | None = None,
    assignee: int | None = None,
    q: str | None = None,
    overdue: str | None = None,    # '1' = due_date < today + status open
    asset_id: int | None = None,
):
    today = date.today()
    query = db.query(Ticket)
    if status:
        if status == "open":
            query = query.filter(Ticket.status.in_(TicketStatus.OPEN_STATES))
        else:
            query = query.filter(Ticket.status == status)
    if category:
        query = query.filter(Ticket.category == category)
    if priority:
        if priority == "urgent":
            # treat the chip click as "high or urgent" for usefulness
            query = query.filter(Ticket.priority.in_([Priority.URGENT, Priority.HIGH]))
        else:
            query = query.filter(Ticket.priority == priority)
    if branch:
        query = query.filter(Ticket.branch == branch)
    if assignee:
        query = query.filter(Ticket.assigned_user_id == assignee)
    if overdue == "1":
        query = query.filter(
            Ticket.due_date.isnot(None),
            Ticket.due_date < today,
            Ticket.status.in_(TicketStatus.OPEN_STATES),
        )
    if asset_id:
        query = query.filter(Ticket.asset_id == asset_id)
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(
                Ticket.code.ilike(like),
                Ticket.title.ilike(like),
                Ticket.description.ilike(like),
                Ticket.reporter_name.ilike(like),
            )
        )
    tickets = query.order_by(Ticket.created_at.desc()).limit(500).all()
    staff = (
        db.query(User)
        .filter(User.is_active.is_(True), User.role.in_(UserRole.ALL))
        .order_by(User.username)
        .all()
    )
    return templates.TemplateResponse(
        "tickets_list.html",
        ctx(
            request,
            tickets=tickets,
            staff=staff,
            filters={
                "status": status, "category": category, "priority": priority,
                "branch": branch, "assignee": assignee, "q": q,
            },
        ),
    )


@router.get("/tickets/new", response_class=HTMLResponse)
def ticket_new_form(request: Request, db: Session = Depends(get_db)):
    assets = db.query(Asset).order_by(Asset.device_code, Asset.pc_name).all()
    return templates.TemplateResponse("ticket_new.html", ctx(request, assets=assets))


@router.post("/tickets/new")
def ticket_new_submit(
    request: Request,
    db: Session = Depends(get_db),
    asset_id: int | None = Form(None),
    title: str = Form(...),
    description: str = Form(""),
    category: str = Form(TicketCategory.OTHER),
    priority: str = Form(Priority.NORMAL),
    branch: str = Form(""),
    due_date: str = Form(""),
    reporter_name: str = Form(""),
    reporter_contact: str = Form(""),
    department: str = Form(""),
):
    ticket = Ticket(
        code=gen_ticket_code(db, settings.ticket_prefix),
        asset_id=asset_id or None,
        title=title.strip(),
        description=description.strip() or None,
        category=category,
        priority=priority,
        branch=branch.strip() or None,
        due_date=parse_date(due_date),
        reporter_name=reporter_name.strip() or None,
        reporter_contact=reporter_contact.strip() or None,
        department=department.strip() or None,
        status=TicketStatus.STALLED,
    )
    db.add(ticket)
    db.flush()
    assignment.add_event(db, ticket, EventType.CREATED,
                         actor=request.session.get("user", "web"),
                         note=f"Ticket created via dashboard ({ticket.code})")
    assignment.assign_new_ticket(db, ticket)   # apply intake policy
    db.commit()
    return RedirectResponse(f"/tickets/{ticket.id}?msg=สร้างใบงานเรียบร้อย&kind=success",
                            status_code=303)


@router.get("/tickets/{ticket_id}", response_class=HTMLResponse)
def ticket_detail(ticket_id: int, request: Request, db: Session = Depends(get_db)):
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return RedirectResponse("/tickets?msg=ไม่พบใบงาน&kind=danger", status_code=303)
    staff = (
        db.query(User)
        .filter(User.is_active.is_(True), User.role.in_(UserRole.ALL))
        .order_by(User.username)
        .all()
    )
    return templates.TemplateResponse(
        "ticket_detail.html",
        ctx(request, ticket=ticket, staff=staff,
            TICKET_RESULTS=TicketResult.ALL),
    )


@router.get("/tickets/{ticket_id}/print", response_class=HTMLResponse)
def ticket_print(ticket_id: int, request: Request, db: Session = Depends(get_db)):
    """Render the ticket as a paper-equivalent of form F-IT-01.

    Uses the browser's native Print to PDF -- no server-side PDF library
    needed, no extra dependency. Layout lives in ticket_print.html.
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return RedirectResponse("/tickets?msg=ไม่พบใบงาน&kind=danger", status_code=303)
    return templates.TemplateResponse(
        "ticket_print.html",
        ctx(request, ticket=ticket, form_effective_date="6 มกราคม 2564"),
    )


@router.post("/tickets/{ticket_id}/assign")
def ticket_assign(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    staff_id: int = Form(...),
):
    ticket = db.get(Ticket, ticket_id)
    target = db.get(User, staff_id)
    if not ticket or not target:
        return flash(f"/tickets/{ticket_id}", "ไม่พบใบงานหรือผู้รับผิดชอบ", "danger")
    assignment.reassign_ticket(db, ticket, target,
                               by=request.session.get("user", "web"))
    db.commit()
    return flash(f"/tickets/{ticket_id}", f"มอบหมายให้ {target.full_name or target.username} แล้ว")


@router.post("/tickets/{ticket_id}/status")
def ticket_status(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    status: str = Form(...), note: str = Form(""),
):
    ticket = db.get(Ticket, ticket_id)
    if not ticket or status not in TicketStatus.ALL:
        return flash(f"/tickets/{ticket_id}", "สถานะไม่ถูกต้อง", "danger")
    assignment.change_status(db, ticket, status,
                             by=request.session.get("user", "web"),
                             note=note.strip() or None)
    db.commit()
    return flash(f"/tickets/{ticket_id}", "อัปเดตสถานะแล้ว")


@router.post("/tickets/{ticket_id}/note")
def ticket_note(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    note: str = Form(...),
):
    ticket = db.get(Ticket, ticket_id)
    if not ticket or not note.strip():
        return flash(f"/tickets/{ticket_id}", "ไม่มีข้อความ", "danger")
    assignment.add_event(db, ticket, EventType.COMMENT,
                         actor=request.session.get("user", "web"),
                         note=note.strip())
    db.commit()
    return flash(f"/tickets/{ticket_id}", "บันทึกความเห็นแล้ว")


@router.post("/tickets/{ticket_id}/resolve")
def ticket_resolve(
    ticket_id: int, request: Request, db: Session = Depends(get_db),
    resolution: str = Form(""), result: str = Form(""),
    verified_by: str = Form(""),
):
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        return flash(f"/tickets/{ticket_id}", "ไม่พบใบงาน", "danger")
    ticket.resolution = resolution.strip() or None
    ticket.result = result if result in TicketResult.ALL else None
    ticket.verified_by = verified_by.strip() or None
    # Both successful resolution and break-down now collapse into DONE; the
    # distinction is preserved in ticket.result so reports still see it.
    new_status = TicketStatus.DONE
    assignment.change_status(db, ticket, new_status,
                             by=request.session.get("user", "web"),
                             note=resolution.strip() or None)
    db.commit()
    return flash(f"/tickets/{ticket_id}", "บันทึกผลการแก้ไขแล้ว")


# --- assets ----------------------------------------------------------------
@router.get("/assets", response_class=HTMLResponse)
def assets_list(
    request: Request, db: Session = Depends(get_db),
    type: str | None = None, status: str | None = None,
    department: str | None = None, branch: str | None = None,
    q: str | None = None,
    av: str | None = None,         # 'warn' = expires <=30 days, 'expired' = past
    stale: str | None = None,      # '1' = last_sync > 60 days ago
):
    today = date.today()
    stale_cutoff = datetime.utcnow() - timedelta(days=60)
    av_warn_cutoff = today + timedelta(days=30)

    # Pull each asset with its open-ticket count in one query so the row
    # can show a "ซ่อมอยู่" badge without N+1 lookups.
    open_states = list(TicketStatus.OPEN_STATES)
    open_ticket_count = (
        func.coalesce(func.count(Ticket.id), 0).label("open_count")
    )
    query = (
        db.query(Asset, open_ticket_count)
        .outerjoin(
            Ticket,
            (Ticket.asset_id == Asset.id) & (Ticket.status.in_(open_states)),
        )
        .group_by(Asset.id)
    )
    if type:
        query = query.filter(Asset.asset_type == type)
    if status:
        query = query.filter(Asset.status == status)
    if department or branch:
        # Department / branch live on Employee now, so we need a join.
        query = query.join(Employee, Asset.employee_id == Employee.id)
        if department:
            query = query.filter(Employee.department == department)
        if branch:
            query = query.filter(Employee.branch == branch)
    if av == "warn":
        query = query.filter(
            Asset.antivirus_expiry.isnot(None),
            Asset.antivirus_expiry >= today,
            Asset.antivirus_expiry <= av_warn_cutoff,
        )
    elif av == "expired":
        query = query.filter(
            Asset.antivirus_expiry.isnot(None),
            Asset.antivirus_expiry < today,
        )
    if stale == "1":
        query = query.filter(
            Asset.last_sync.isnot(None),
            Asset.last_sync < stale_cutoff,
        )
    if q:
        like = f"%{q}%"
        # outer-join Employee for the name search
        query = query.outerjoin(Employee, Asset.employee_id == Employee.id).filter(
            or_(
                Asset.device_code.ilike(like),
                Asset.serial_number.ilike(like),
                Employee.name.ilike(like),
                Asset.pc_name.ilike(like),
                Asset.brand.ilike(like),
                Asset.model.ilike(like),
            )
        )

    rows = query.order_by(Asset.asset_type, Asset.device_code, Asset.id).all()
    departments = [d.name for d in db.query(Department).order_by(Department.name).all()]
    branches = [b.name for b in db.query(Branch).order_by(Branch.name).all()]
    return templates.TemplateResponse(
        "assets_list.html",
        ctx(request, rows=rows, departments=departments, branches=branches,
            filters={"type": type, "status": status, "department": department,
                     "branch": branch, "q": q, "av": av, "stale": stale}),
    )


def _employees_for_picker(db: Session):
    return (db.query(Employee)
            .filter(Employee.is_active.is_(True))
            .order_by(Employee.name).all())


@router.get("/assets/new", response_class=HTMLResponse)
def asset_new_form(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "asset_form.html",
        ctx(request, asset=None, mode="new",
            employees=_employees_for_picker(db)),
    )


@router.get("/assets/{asset_id}", response_class=HTMLResponse)
def asset_detail(asset_id: int, request: Request, db: Session = Depends(get_db)):
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    history = (
        db.query(AssetHistory)
        .filter(AssetHistory.asset_id == asset.id)
        .order_by(AssetHistory.created_at.desc())
        .all()
    )
    return templates.TemplateResponse(
        "asset_detail.html",
        ctx(request, asset=asset, history=history,
            employees=_employees_for_picker(db)),
    )


@router.get("/assets/{asset_id}/edit", response_class=HTMLResponse)
def asset_edit_form(asset_id: int, request: Request, db: Session = Depends(get_db)):
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    return templates.TemplateResponse(
        "asset_form.html",
        ctx(request, asset=asset, mode="edit",
            employees=_employees_for_picker(db)),
    )


# Field names accepted from the asset form. Person-level fields are now on
# Employee and handled via /assets/{id}/release|/transfer instead of edited
# inline on the asset row.
_ASSET_TEXT_FIELDS = (
    "status", "asset_type", "device_code", "brand", "model", "serial_number",
    "cpu", "cpu_gen", "ram", "storage_type", "storage_capacity", "os",
    "antivirus", "remote_id", "supplier", "pc_name",
)
_ASSET_DATE_FIELDS = ("antivirus_expiry", "purchase_date", "warranty_expiry")


def _apply_asset_form(asset: Asset, form: dict) -> None:
    for k in _ASSET_TEXT_FIELDS:
        v = form.get(k)
        setattr(asset, k, v.strip() or None if isinstance(v, str) else v)
    for k in _ASSET_DATE_FIELDS:
        setattr(asset, k, parse_date(form.get(k)))
    # Employee picker is an optional separate field
    eid = form.get("employee_id")
    asset.employee_id = int(eid) if eid and str(eid).isdigit() else None


def _override_renewal_count(asset: Asset, form: dict) -> None:
    """Apply manual antivirus_renewal_count from the form. Called *after*
    log_asset_changes so any auto-bump from a forward expiry change happens
    first; the explicit number from the form then wins."""
    raw = form.get("antivirus_renewal_count")
    if raw is not None and str(raw).strip() != "":
        try:
            n = int(raw)
            if n >= 0:
                asset.antivirus_renewal_count = n
        except (TypeError, ValueError):
            pass


@router.post("/assets/new")
async def asset_new_submit(request: Request, db: Session = Depends(get_db)):
    form = dict(await request.form())
    asset = Asset()
    _apply_asset_form(asset, form)
    if not asset.status:
        asset.status = AssetStatus.ACTIVE if asset.employee_id else AssetStatus.AVAILABLE
    if not asset.asset_type:
        asset.asset_type = AssetType.OTHER
    db.add(asset)
    db.flush()  # so AssetHistory rows can reference asset.id
    log_asset_changes(db, asset, before=None,
                      actor=request.session.get("user", "web"))
    _override_renewal_count(asset, form)
    db.commit()
    return RedirectResponse(f"/assets/{asset.id}?msg=บันทึกแล้ว&kind=success",
                            status_code=303)


@router.post("/assets/{asset_id}/edit")
async def asset_edit_submit(asset_id: int, request: Request,
                            db: Session = Depends(get_db)):
    asset = db.get(Asset, asset_id)
    if not asset:
        return RedirectResponse("/assets?msg=ไม่พบอุปกรณ์&kind=danger", status_code=303)
    before = asset_snapshot(asset)
    form = dict(await request.form())
    _apply_asset_form(asset, form)
    log_asset_changes(db, asset, before,
                      actor=request.session.get("user", "web"))
    _override_renewal_count(asset, form)
    db.commit()
    return RedirectResponse(f"/assets/{asset_id}?msg=บันทึกแล้ว&kind=success",
                            status_code=303)


@router.post("/assets/{asset_id}/release")
def asset_release(asset_id: int, request: Request, db: Session = Depends(get_db),
                  note: str = Form("")):
    """Hand the device back to stock. Clears the employee link, flips status
    to Available, logs the reason into AssetHistory."""
    asset = db.get(Asset, asset_id)
    if not asset:
        return flash("/assets", "ไม่พบอุปกรณ์", "danger")
    if not asset.employee_id:
        return flash(f"/assets/{asset_id}", "อุปกรณ์นี้ยังไม่ได้ผูกกับใครอยู่แล้ว", "warning")
    before = asset_snapshot(asset)
    asset.employee_id = None
    asset.status = AssetStatus.AVAILABLE
    log_asset_changes(db, asset, before,
                      actor=request.session.get("user", "web"),
                      extra_note=note.strip() or None)
    db.commit()
    return flash(f"/assets/{asset_id}", "ปลดอุปกรณ์ออกจากผู้ใช้แล้ว — สถานะเป็น Available")


@router.post("/assets/{asset_id}/transfer")
def asset_transfer(asset_id: int, request: Request, db: Session = Depends(get_db),
                   employee_id: int = Form(...), note: str = Form("")):
    """Hand the device to a different (existing) employee."""
    asset = db.get(Asset, asset_id)
    target = db.get(Employee, employee_id)
    if not asset or not target:
        return flash("/assets", "ไม่พบอุปกรณ์หรือพนักงาน", "danger")
    if asset.employee_id == target.id:
        return flash(f"/assets/{asset_id}", "อุปกรณ์ผูกกับคนนี้อยู่แล้ว", "warning")
    before = asset_snapshot(asset)
    asset.employee_id = target.id
    if asset.status == AssetStatus.AVAILABLE:
        asset.status = AssetStatus.ACTIVE
    log_asset_changes(db, asset, before,
                      actor=request.session.get("user", "web"),
                      extra_note=note.strip() or None)
    db.commit()
    return flash(f"/assets/{asset_id}", f"ย้ายอุปกรณ์ให้ {target.name} แล้ว")


@router.post("/assets/{asset_id}/delete")
def asset_delete(asset_id: int, db: Session = Depends(get_db)):
    asset = db.get(Asset, asset_id)
    if asset:
        db.delete(asset)
        db.commit()
    return RedirectResponse("/assets?msg=ลบเรียบร้อย&kind=success", status_code=303)


# --- Excel export ----------------------------------------------------------
EXPORT_HEADERS = [
    "Status", "Asset Type", "Device Code", "Assigned User", "Department",
    "Email", "Phone Number", "Brand", "Model", "Serial Number", "CPU", "Gen",
    "RAM", "Storage Type", "Storage Capacity", "OS", "Antivirus Expiry",
    "Antivirus Count", "Purchase Date", "Warranty Expiry", "Remote ID",
    "Supplier",
]


def _fmt_date(d) -> str:
    if isinstance(d, datetime):
        return d.strftime("%Y-%m-%d")
    if isinstance(d, date):
        return d.strftime("%Y-%m-%d")
    return ""


@router.get("/assets/export.xlsx")
def assets_export(db: Session = Depends(get_db)):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "IT Assets"
    ws.append(EXPORT_HEADERS)
    for a in db.query(Asset).order_by(Asset.asset_type, Asset.device_code, Asset.id).all():
        emp = a.employee
        ws.append([
            a.status or "", a.asset_type or "", a.device_code or "",
            (emp.name if emp else ""), (emp.department if emp else ""),
            (emp.email if emp else ""), (emp.phone if emp else ""),
            a.brand or "", a.model or "", a.serial_number or "",
            a.cpu or "", a.cpu_gen or "", a.ram or "",
            a.storage_type or "", a.storage_capacity or "", a.os or "",
            _fmt_date(a.antivirus_expiry), a.antivirus_renewal_count or "",
            _fmt_date(a.purchase_date), _fmt_date(a.warranty_expiry),
            a.remote_id or "", a.supplier or "",
        ])
    # widen + freeze header
    widths = [10, 12, 18, 22, 14, 26, 16, 14, 22, 22, 24, 8, 8, 12, 14,
              22, 16, 8, 14, 16, 14, 36]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="it-assets.xlsx"'},
    )


# Old /reporters URL folded into /settings?tab=employees
@router.get("/reporters")
def reporters_redirect():
    return RedirectResponse("/settings?tab=employees", status_code=303)


# --- settings (hub page with tabs) ----------------------------------------
@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    db: Session = Depends(get_db),
    tab: str = "mode",
):
    mode = assignment.get_assignment_mode(db)
    users = db.query(User).order_by(User.is_active.desc(), User.username).all()
    employees = (
        db.query(Employee)
        .order_by(Employee.is_active.desc(), Employee.name)
        .all()
    )
    departments = db.query(Department).order_by(Department.name).all()
    branches = db.query(Branch).order_by(Branch.name).all()
    antiviruses = db.query(Antivirus).order_by(Antivirus.name).all()
    topics = (db.query(TicketTopic)
              .order_by(TicketTopic.is_active.desc(),
                        TicketTopic.sort_order, TicketTopic.id).all())
    active_tab = tab if tab in (
        "mode", "staff", "employees", "options", "topics",
    ) else "mode"
    return templates.TemplateResponse(
        "settings.html",
        ctx(
            request,
            assignment_mode=mode,
            ASSIGNMENT_MODES=AssignmentMode.ALL,
            users=users,
            employees=employees,
            departments=departments,
            branches=branches,
            antiviruses=antiviruses,
            topics=topics,
            ROLES=UserRole.ALL,
            MIN_PASSWORD_LENGTH=MIN_PASSWORD_LENGTH,
            active_tab=active_tab,
            current_user_id=request.session.get("user_id"),
        ),
    )


@router.post("/settings")
def settings_save(
    db: Session = Depends(get_db),
    assignment_mode: str = Form(...),
):
    if assignment_mode in AssignmentMode.ALL:
        assignment.set_setting(db, "assignment_mode", assignment_mode)
        db.commit()
    return flash("/settings?tab=mode", "บันทึกการตั้งค่าแล้ว")


# === Employees (single source of truth for person-level data) ==============
# A row here is one human in the company. They own zero or more Assets and,
# once /start through the Telegram bot, get a telegram_chat_id so the bot
# can route ticket notifications. The PowerShell collector also resolves to
# rows in this table -- see legacy._resolve_employee().
_EMP_FLASH_URL = "/settings?tab=employees"


@router.post("/employees/new")
def employees_new(
    request: Request, db: Session = Depends(get_db),
    name: str = Form(...),
    department: str = Form(""),
    branch: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    telegram_chat_id: str = Form(""),
):
    n = name.strip()
    if not n:
        return flash(_EMP_FLASH_URL, "ต้องใส่ชื่อ", "danger")
    e = email.strip() or None
    tg = telegram_chat_id.strip() or None
    if e and db.query(Employee).filter(func.lower(Employee.email) == e.lower()).first():
        return flash(_EMP_FLASH_URL, f"อีเมล '{e}' ถูกใช้แล้ว", "danger")
    if tg and db.query(Employee).filter(Employee.telegram_chat_id == tg).first():
        return flash(_EMP_FLASH_URL, f"Telegram chat ID '{tg}' ถูกใช้แล้ว", "danger")
    db.add(Employee(
        name=n,
        department=department.strip() or None,
        branch=branch.strip() or None,
        email=e, phone=phone.strip() or None,
        telegram_chat_id=tg, is_active=True,
    ))
    db.commit()
    return flash(_EMP_FLASH_URL, f"เพิ่มพนักงาน '{n}' แล้ว")


@router.post("/employees/{eid}/edit")
def employees_edit(
    eid: int, db: Session = Depends(get_db),
    name: str = Form(...),
    department: str = Form(""),
    branch: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    telegram_chat_id: str = Form(""),
):
    emp = db.get(Employee, eid)
    if not emp:
        return flash(_EMP_FLASH_URL, "ไม่พบพนักงาน", "danger")
    new_email = email.strip() or None
    new_tg = telegram_chat_id.strip() or None
    if new_email:
        clash = (db.query(Employee)
                 .filter(func.lower(Employee.email) == new_email.lower(),
                         Employee.id != emp.id).first())
        if clash:
            return flash(_EMP_FLASH_URL, f"อีเมล '{new_email}' ถูกใช้แล้ว", "danger")
    if new_tg:
        clash = (db.query(Employee)
                 .filter(Employee.telegram_chat_id == new_tg,
                         Employee.id != emp.id).first())
        if clash:
            return flash(_EMP_FLASH_URL, f"Telegram chat ID '{new_tg}' ถูกใช้แล้ว", "danger")
    emp.name = name.strip() or emp.name
    emp.department = department.strip() or None
    emp.branch = branch.strip() or None
    emp.email = new_email
    emp.phone = phone.strip() or None
    emp.telegram_chat_id = new_tg
    db.commit()
    return flash(_EMP_FLASH_URL, f"บันทึกข้อมูล '{emp.name}' แล้ว")


@router.post("/employees/{eid}/toggle-active")
def employees_toggle_active(eid: int, db: Session = Depends(get_db)):
    emp = db.get(Employee, eid)
    if emp:
        emp.is_active = not emp.is_active
        db.commit()
    return flash(_EMP_FLASH_URL, "อัปเดตสถานะแล้ว")


@router.post("/employees/{eid}/delete")
def employees_delete(eid: int, db: Session = Depends(get_db)):
    emp = db.get(Employee, eid)
    if not emp:
        return flash(_EMP_FLASH_URL, "ไม่พบพนักงาน", "danger")
    # Soft delete when the employee still owns devices -- keep history intact.
    if emp.assets:
        emp.is_active = False
        msg = f"ปิดบัญชี '{emp.name}' (ยังครอบครอง {len(emp.assets)} เครื่อง — ปลดออกก่อนถึงจะลบจริง)"
    else:
        db.delete(emp)
        msg = f"ลบ '{emp.name}' แล้ว"
    db.commit()
    return flash(_EMP_FLASH_URL, msg)


# === Department + Branch admin (Settings → ตัวเลือก) =======================
_OPTIONS_FLASH_URL = "/settings?tab=options"


@router.post("/options/department/new")
def options_dept_new(db: Session = Depends(get_db), name: str = Form(...)):
    n = name.strip()
    if not n:
        return flash(_OPTIONS_FLASH_URL, "ใส่ชื่อแผนกก่อน", "danger")
    if db.query(Department).filter(func.lower(Department.name) == n.lower()).first():
        return flash(_OPTIONS_FLASH_URL, f"มี '{n}' อยู่แล้ว", "danger")
    db.add(Department(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่มแผนก '{n}' แล้ว")


@router.post("/options/department/{did}/delete")
def options_dept_delete(did: int, db: Session = Depends(get_db)):
    d = db.get(Department, did)
    if d:
        db.delete(d); db.commit()
    return flash(_OPTIONS_FLASH_URL, "ลบแผนกแล้ว")


@router.post("/options/branch/new")
def options_branch_new(db: Session = Depends(get_db), name: str = Form(...)):
    n = name.strip()
    if not n:
        return flash(_OPTIONS_FLASH_URL, "ใส่ชื่อสาขาก่อน", "danger")
    if db.query(Branch).filter(func.lower(Branch.name) == n.lower()).first():
        return flash(_OPTIONS_FLASH_URL, f"มี '{n}' อยู่แล้ว", "danger")
    db.add(Branch(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่มสาขา '{n}' แล้ว")


@router.post("/options/branch/{bid}/delete")
def options_branch_delete(bid: int, db: Session = Depends(get_db)):
    b = db.get(Branch, bid)
    if b:
        db.delete(b); db.commit()
    return flash(_OPTIONS_FLASH_URL, "ลบสาขาแล้ว")


@router.post("/options/antivirus/new")
def options_av_new(db: Session = Depends(get_db), name: str = Form(...)):
    n = name.strip()
    if not n:
        return flash(_OPTIONS_FLASH_URL, "ใส่ชื่อ Antivirus ก่อน", "danger")
    if db.query(Antivirus).filter(func.lower(Antivirus.name) == n.lower()).first():
        return flash(_OPTIONS_FLASH_URL, f"มี '{n}' อยู่แล้ว", "danger")
    db.add(Antivirus(name=n))
    db.commit()
    return flash(_OPTIONS_FLASH_URL, f"เพิ่ม Antivirus '{n}' แล้ว")


@router.post("/options/antivirus/{aid}/delete")
def options_av_delete(aid: int, db: Session = Depends(get_db)):
    a = db.get(Antivirus, aid)
    if a:
        db.delete(a); db.commit()
    return flash(_OPTIONS_FLASH_URL, "ลบ Antivirus แล้ว")


# === Ticket topics (Settings → หัวข้อแจ้งซ่อม) =============================
# Each topic carries default category + priority so the bot can create a
# fully-routed ticket from a single tap.
_TOPICS_FLASH_URL = "/settings?tab=topics"


@router.post("/topics/new")
def topics_new(
    db: Session = Depends(get_db),
    name: str = Form(...),
    category: str = Form(TicketCategory.OTHER),
    priority: str = Form(Priority.NORMAL),
    description: str = Form(""),
):
    n = name.strip()
    if not n:
        return flash(_TOPICS_FLASH_URL, "ต้องใส่ชื่อหัวข้อ", "danger")
    if db.query(TicketTopic).filter(func.lower(TicketTopic.name) == n.lower()).first():
        return flash(_TOPICS_FLASH_URL, f"มี '{n}' อยู่แล้ว", "danger")
    cat = category if category in TicketCategory.ALL else TicketCategory.OTHER
    prio = priority if priority in Priority.ALL else Priority.NORMAL
    # Append to the bottom of the picker by default
    max_order = db.query(func.max(TicketTopic.sort_order)).scalar() or 0
    db.add(TicketTopic(
        name=n, category=cat, priority=prio,
        description=description.strip() or None,
        sort_order=max_order + 1, is_active=True,
    ))
    db.commit()
    return flash(_TOPICS_FLASH_URL, f"เพิ่มหัวข้อ '{n}' แล้ว")


@router.post("/topics/{tid}/edit")
def topics_edit(
    tid: int, db: Session = Depends(get_db),
    name: str = Form(...),
    category: str = Form(TicketCategory.OTHER),
    priority: str = Form(Priority.NORMAL),
    description: str = Form(""),
):
    t = db.get(TicketTopic, tid)
    if not t:
        return flash(_TOPICS_FLASH_URL, "ไม่พบหัวข้อ", "danger")
    n = name.strip()
    if not n:
        return flash(_TOPICS_FLASH_URL, "ต้องใส่ชื่อหัวข้อ", "danger")
    clash = (db.query(TicketTopic)
             .filter(func.lower(TicketTopic.name) == n.lower(),
                     TicketTopic.id != tid).first())
    if clash:
        return flash(_TOPICS_FLASH_URL, f"มี '{n}' อยู่แล้ว", "danger")
    t.name = n
    if category in TicketCategory.ALL:
        t.category = category
    if priority in Priority.ALL:
        t.priority = priority
    t.description = description.strip() or None
    db.commit()
    return flash(_TOPICS_FLASH_URL, "บันทึกแล้ว")


@router.post("/topics/{tid}/toggle")
def topics_toggle(tid: int, db: Session = Depends(get_db)):
    t = db.get(TicketTopic, tid)
    if t:
        t.is_active = not t.is_active
        db.commit()
    return flash(_TOPICS_FLASH_URL, "อัปเดตแล้ว")


@router.post("/topics/{tid}/delete")
def topics_delete(tid: int, db: Session = Depends(get_db)):
    t = db.get(TicketTopic, tid)
    if not t:
        return flash(_TOPICS_FLASH_URL, "ไม่พบหัวข้อ", "danger")
    # If the topic has been used we soft-delete (deactivate) to keep
    # historical tickets readable.
    used = (db.query(Ticket).filter(Ticket.topic_id == tid).limit(1).first())
    if used:
        t.is_active = False
        msg = f"ปิดใช้งาน '{t.name}' (เคยถูกใช้แล้ว — เก็บไว้เพื่อประวัติ)"
    else:
        db.delete(t)
        msg = f"ลบ '{t.name}' แล้ว"
    db.commit()
    return flash(_TOPICS_FLASH_URL, msg)


# === Consumables (mice, keyboards, ...) ====================================
@router.get("/consumables", response_class=HTMLResponse)
def consumables_list(request: Request, db: Session = Depends(get_db),
                     category: str | None = None, q: str | None = None,
                     low: str | None = None):
    query = db.query(Consumable)
    if category:
        query = query.filter(Consumable.category == category)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(
            Consumable.name.ilike(like),
            Consumable.brand.ilike(like),
            Consumable.model.ilike(like),
        ))
    if low == "1":
        query = query.filter(Consumable.stock_qty <= Consumable.low_stock_threshold)
    items = query.order_by(Consumable.category, Consumable.name).all()

    # Per-user totals across the whole inventory (for the right-side panel)
    by_user = (
        db.query(ConsumableIssue.issued_to, func.sum(ConsumableIssue.qty))
        .group_by(ConsumableIssue.issued_to)
        .order_by(func.sum(ConsumableIssue.qty).desc())
        .limit(20)
        .all()
    )

    return templates.TemplateResponse(
        "consumables.html",
        ctx(request, items=items, by_user=by_user,
            CATEGORIES=ConsumableCategory.ALL,
            filters={"category": category, "q": q, "low": low}),
    )


@router.get("/consumables/{cid}", response_class=HTMLResponse)
def consumable_detail(cid: int, request: Request, db: Session = Depends(get_db)):
    item = db.get(Consumable, cid)
    if not item:
        return RedirectResponse("/consumables?msg=ไม่พบรายการ&kind=danger", status_code=303)
    issues = (
        db.query(ConsumableIssue)
        .filter(ConsumableIssue.consumable_id == cid)
        .order_by(ConsumableIssue.issued_at.desc())
        .all()
    )
    return templates.TemplateResponse(
        "consumable_detail.html",
        ctx(request, item=item, issues=issues),
    )


@router.post("/consumables/new")
def consumables_new(
    request: Request, db: Session = Depends(get_db),
    name: str = Form(...),
    category: str = Form(ConsumableCategory.OTHER),
    brand: str = Form(""), model: str = Form(""),
    unit: str = Form("ชิ้น"),
    stock_qty: int = Form(0),
    low_stock_threshold: int = Form(5),
):
    if not name.strip():
        return flash("/consumables", "ต้องมีชื่อรายการ", "danger")
    if category not in ConsumableCategory.ALL:
        category = ConsumableCategory.OTHER
    db.add(Consumable(
        name=name.strip(),
        category=category,
        brand=brand.strip() or None,
        model=model.strip() or None,
        unit=unit.strip() or "ชิ้น",
        stock_qty=max(0, stock_qty),
        low_stock_threshold=max(0, low_stock_threshold),
    ))
    db.commit()
    return flash("/consumables", f"เพิ่ม '{name}' แล้ว")


@router.post("/consumables/{cid}/issue")
def consumables_issue(
    cid: int, request: Request, db: Session = Depends(get_db),
    issued_to: str = Form(...),
    department: str = Form(""),
    qty: int = Form(1),
    note: str = Form(""),
):
    item = db.get(Consumable, cid)
    if not item:
        return flash("/consumables", "ไม่พบรายการ", "danger")
    to = issued_to.strip()
    if not to:
        return flash("/consumables", "ต้องระบุผู้รับ", "danger")
    q = max(1, qty)
    if item.stock_qty < q:
        return flash("/consumables",
                     f"สต็อกไม่พอ ('{item.name}' เหลือ {item.stock_qty} {item.unit})",
                     "danger")
    item.stock_qty -= q
    db.add(ConsumableIssue(
        consumable_id=item.id,
        issued_to=to,
        department=department.strip() or None,
        qty=q,
        note=note.strip() or None,
        issued_by=request.session.get("user", "web"),
    ))
    db.commit()
    return flash("/consumables", f"เบิก '{item.name}' × {q} ให้ {to} แล้ว")


@router.post("/consumables/{cid}/restock")
def consumables_restock(
    cid: int, db: Session = Depends(get_db),
    qty: int = Form(...),
):
    item = db.get(Consumable, cid)
    if not item:
        return flash("/consumables", "ไม่พบรายการ", "danger")
    q = max(1, qty)
    item.stock_qty += q
    db.commit()
    return flash("/consumables", f"เพิ่มสต็อก '{item.name}' อีก {q} {item.unit}")


@router.post("/consumables/{cid}/delete")
def consumables_delete(cid: int, db: Session = Depends(get_db)):
    item = db.get(Consumable, cid)
    if item:
        db.delete(item)
        db.commit()
    return flash("/consumables", "ลบรายการแล้ว")
