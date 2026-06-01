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
    NotificationKind,
    NotificationOutbox,
    Setting,
    Ticket,
    TicketEvent,
    TicketStatus,
    User,
    UserRole,
)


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
