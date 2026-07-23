"""Ticket intake + assignment engine.

Two intake modes (configurable in Settings, switchable by a supervisor):

  * round_robin -- a new ticket is auto-assigned to the next eligible admin.
  * self_pull   -- a new ticket sits in the pool; admins claim it themselves.

A supervisor can always reassign any ticket to a specific admin regardless of
mode. All transitions are recorded as TicketEvents for the audit trail.
"""
import json
from datetime import datetime

from sqlalchemy.orm import Session

from .models import (
    AssignmentMode,
    EventType,
    Notification,
    NotificationKind,
    NotificationOutbox,
    Setting,
    Ticket,
    TicketEvent,
    TicketStatus,
    User,
    UserRole,
    WebNotificationKind,
)


def web_notify(
    db: Session, user_id: int | None, kind: str, title: str,
    *, body: str | None = None, link: str | None = None,
    mirror_telegram: bool = True,
) -> None:
    """Drop a row into the in-app notifications table. The user sees it
    in the topbar bell dropdown on their next page load. No-op if
    user_id is None (don't notify when no recipient is set).

    When `mirror_telegram` is True (the default) and the recipient is
    active, has a linked telegram_chat_id, and has notify_telegram
    checked, the same title/body is also queued to NotificationOutbox
    as a NotificationKind.BELL_MIRROR row so the bot pushes it too.
    Callers that already arrange their own dedicated Telegram push for
    this exact event (see _enqueue_new_ticket_admin_pings) pass
    mirror_telegram=False to avoid sending it twice.

    Independently, when the recipient is active, has an `email`, and has
    notify_email checked, the same title/body is emailed too (fire-and-
    forget, see email_sender.notify_email_async). The email mirror is NOT
    gated on mirror_telegram -- a caller that suppresses the Telegram echo
    because it sends its own bot push still has no separate email path, so
    the round-robin assignee etc. should still be emailed.
    """
    if not user_id:
        return
    db.add(Notification(
        user_id=user_id, kind=kind,
        title=title, body=body, link=link,
    ))
    user = db.get(User, user_id)
    if not (user and user.is_active):
        return
    if mirror_telegram and user.telegram_chat_id and user.notify_telegram:
        db.add(NotificationOutbox(
            kind=NotificationKind.BELL_MIRROR,
            chat_id=user.telegram_chat_id,
            payload=json.dumps({"title": title, "body": body}, ensure_ascii=False),
        ))
    if user.email and user.notify_email:
        from .email_sender import notify_email_async
        notify_email_async(db, user.email, title, body)


def mark_notifications_read_by_link(db: Session, user_id: int | None, link: str) -> None:
    """Auto-clear a user's unread bell notifications pointing at `link`.

    Handling the underlying case somewhere other than the bell dropdown
    itself (e.g. approving an asset from /assets/inbox instead of clicking
    the notification) used to leave the notification unread forever. Call
    this from the page the notification's `link` points at, so opening
    that page counts as having seen it regardless of how the user got there.
    """
    if not user_id:
        return
    (db.query(Notification)
       .filter(Notification.user_id == user_id,
               Notification.link == link,
               Notification.read_at.is_(None))
       .update({"read_at": datetime.utcnow()}, synchronize_session=False))


# --- settings helpers -------------------------------------------------------
def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    row = db.get(Setting, key)
    return row.value if row else default


def set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))


def get_assignment_mode(db: Session) -> str:
    return get_setting(db, "assignment_mode", AssignmentMode.SELF_PULL)


# --- internal ---------------------------------------------------------------
def eligible_admins(db: Session) -> list[User]:
    """Active + available IT staff (admins + supervisors), ordered by id
    (which is the round-robin order). Locked accounts are also excluded.
    """
    return (
        db.query(User)
        .filter(
            User.is_active.is_(True),
            User.is_locked.is_(False),
            User.is_available.is_(True),
            User.role.in_(UserRole.ALL),
        )
        .order_by(User.id)
        .all()
    )


def _next_round_robin(db: Session) -> User | None:
    admins = eligible_admins(db)
    if not admins:
        return None
    last = get_setting(db, "round_robin_last_id")
    last_id = int(last) if last and last.isdigit() else None
    chosen = None
    if last_id is not None:
        chosen = next((s for s in admins if s.id > last_id), None)
    if chosen is None:
        chosen = admins[0]  # wrap around
    set_setting(db, "round_robin_last_id", str(chosen.id))
    return chosen


def add_event(
    db: Session,
    ticket: Ticket,
    type_: str,
    actor: str | None = None,
    note: str | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
) -> None:
    db.add(
        TicketEvent(
            ticket=ticket,
            type=type_,
            actor=actor,
            note=note,
            from_status=from_status,
            to_status=to_status,
        )
    )


# --- public operations (caller commits) -------------------------------------
def _display_name(u: User) -> str:
    return u.full_name or u.username


def assign_new_ticket(db: Session, ticket: Ticket) -> User | None:
    """Apply the intake policy to a freshly created ticket.

    Returns the assignee when auto-assigned (round-robin), or None when the
    ticket was left in the self-pull pool (notify all admins in that case).
    """
    if get_assignment_mode(db) == AssignmentMode.ROUND_ROBIN:
        user = _next_round_robin(db)
        if user:
            ticket.assigned_user_id = user.id
            # Round-robin auto-assign flips straight to WORKING -- someone is
            # responsible immediately, so it's no longer in the "stalled" pile.
            ticket.status = TicketStatus.WORKING
            ticket.assigned_at = datetime.utcnow()
            add_event(
                db, ticket, EventType.ASSIGNED, actor="system",
                note=f"Auto-assigned (round-robin) to {_display_name(user)}",
            )
            web_notify(
                db, user.id, WebNotificationKind.TICKET_ASSIGNED,
                title=f"งานใหม่ {ticket.code}",
                body=ticket.title,
                link=f"/tickets/{ticket.id}",
                # _enqueue_new_ticket_admin_pings sends this assignee its own
                # dedicated (nicely-formatted, action-button) Telegram push
                # for the same event -- don't also fire the generic mirror.
                mirror_telegram=False,
            )
            return user
    return None


def claim_ticket(db: Session, ticket: Ticket, user: User) -> None:
    """An admin picks a stalled ticket out of the pool."""
    if ticket.assigned_user_id and ticket.assigned_user_id != user.id:
        raise ValueError("งานนี้ถูกรับไปแล้ว")
    ticket.assigned_user_id = user.id
    if ticket.status == TicketStatus.STALLED:
        ticket.status = TicketStatus.WORKING
        ticket.assigned_at = datetime.utcnow()
    add_event(db, ticket, EventType.CLAIMED, actor=_display_name(user),
              note=f"{_display_name(user)} รับงาน")


def reassign_ticket(db: Session, ticket: Ticket, user: User, by: str) -> None:
    """Supervisor (re)assigns a ticket to a specific admin."""
    ticket.assigned_user_id = user.id
    if ticket.status == TicketStatus.STALLED:
        ticket.status = TicketStatus.WORKING
        ticket.assigned_at = datetime.utcnow()
    add_event(db, ticket, EventType.REASSIGNED, actor=by,
              note=f"มอบหมายให้ {_display_name(user)}")
    web_notify(
        db, user.id, WebNotificationKind.TICKET_ASSIGNED,
        title=f"คุณได้รับมอบหมายงาน {ticket.code}",
        body=ticket.title,
        link=f"/tickets/{ticket.id}",
    )


def change_status(
    db: Session, ticket: Ticket, new_status: str, by: str, note: str | None = None
) -> None:
    old = ticket.status
    if old == new_status:
        return
    ticket.status = new_status
    now = datetime.utcnow()
    if new_status == TicketStatus.WORKING and not ticket.started_at:
        ticket.started_at = now
    elif new_status == TicketStatus.DONE:
        # First time landing in DONE -- stamp both resolved_at and closed_at
        # so the Dashboard counts (resolved_today / resolved_this_week) and
        # the "closed" KPI tile keep working.
        if not ticket.resolved_at:
            ticket.resolved_at = now
        if not ticket.closed_at:
            ticket.closed_at = now
    add_event(db, ticket, EventType.STATUS_CHANGED, actor=by, note=note,
              from_status=old, to_status=new_status)
    enqueue_status_notification(db, ticket, old, new_status, note)
    # In-app web notification to the assignee (if they didn't make the
    # change themselves — no point notifying someone of their own action).
    if ticket.assigned_user_id:
        assignee = db.get(User, ticket.assigned_user_id)
        if assignee and (assignee.full_name or assignee.username) != by:
            status_label = {"stalled": "งานค้าง", "working": "กำลังดำเนินการ",
                            "done": "เสร็จแล้ว"}.get(new_status, new_status)
            web_notify(
                db, assignee.id, WebNotificationKind.TICKET_STATUS,
                title=f"{ticket.code} เปลี่ยนสถานะเป็น {status_label}",
                body=(note or ticket.title)[:200],
                link=f"/tickets/{ticket.id}",
            )


def enqueue_status_notification(
    db: Session, ticket: Ticket, from_status: str, to_status: str,
    note: str | None,
) -> None:
    """Queue a Telegram notification to the reporter when their ticket's
    status changes. No-op if the reporter has no telegram_chat_id (they
    haven't /start'd the bot yet).
    """
    employee = getattr(ticket, "employee", None)
    if not employee or not employee.telegram_chat_id:
        return
    payload = json.dumps({
        "code": ticket.code,
        "from_status": from_status,
        "to_status": to_status,
        "note": note,
    }, ensure_ascii=False)
    db.add(NotificationOutbox(
        kind=NotificationKind.TICKET_STATUS,
        chat_id=employee.telegram_chat_id,
        ticket_id=ticket.id,
        payload=payload,
    ))
