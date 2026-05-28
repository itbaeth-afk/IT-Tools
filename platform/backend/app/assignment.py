"""Ticket intake + assignment engine.

Two intake modes (configurable in Settings, switchable by a supervisor):

  * round_robin -- a new ticket is auto-assigned to the next eligible admin.
  * self_pull   -- a new ticket sits in the pool; admins claim it themselves.

A supervisor can always reassign any ticket to a specific admin regardless of
mode. All transitions are recorded as TicketEvents for the audit trail.
"""
from datetime import datetime

from sqlalchemy.orm import Session

from .models import (
    AssignmentMode,
    EventType,
    Setting,
    Staff,
    Ticket,
    TicketEvent,
    TicketStatus,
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
def eligible_admins(db: Session) -> list[Staff]:
    """Active + available staff, ordered by id (the round-robin order)."""
    return (
        db.query(Staff)
        .filter(Staff.is_active.is_(True), Staff.is_available.is_(True))
        .order_by(Staff.id)
        .all()
    )


def _next_round_robin(db: Session) -> Staff | None:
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
def assign_new_ticket(db: Session, ticket: Ticket) -> Staff | None:
    """Apply the intake policy to a freshly created ticket.

    Returns the assignee when auto-assigned (round-robin), or None when the
    ticket was left in the self-pull pool (notify all admins in that case).
    """
    if get_assignment_mode(db) == AssignmentMode.ROUND_ROBIN:
        staff = _next_round_robin(db)
        if staff:
            ticket.assigned_staff_id = staff.id
            ticket.status = TicketStatus.ASSIGNED
            ticket.assigned_at = datetime.utcnow()
            add_event(
                db, ticket, EventType.ASSIGNED, actor="system",
                note=f"Auto-assigned (round-robin) to {staff.name}",
            )
            return staff
    return None


def claim_ticket(db: Session, ticket: Ticket, staff: Staff) -> None:
    """An admin picks an unassigned ticket out of the pool."""
    if ticket.assigned_staff_id and ticket.assigned_staff_id != staff.id:
        raise ValueError("งานนี้ถูกรับไปแล้ว")
    ticket.assigned_staff_id = staff.id
    if ticket.status == TicketStatus.NEW:
        ticket.status = TicketStatus.ASSIGNED
        ticket.assigned_at = datetime.utcnow()
    add_event(db, ticket, EventType.CLAIMED, actor=staff.name,
              note=f"{staff.name} รับงาน")


def reassign_ticket(db: Session, ticket: Ticket, staff: Staff, by: str) -> None:
    """Supervisor (re)assigns a ticket to a specific admin."""
    ticket.assigned_staff_id = staff.id
    if ticket.status == TicketStatus.NEW:
        ticket.status = TicketStatus.ASSIGNED
        ticket.assigned_at = datetime.utcnow()
    add_event(db, ticket, EventType.REASSIGNED, actor=by,
              note=f"มอบหมายให้ {staff.name}")


def change_status(
    db: Session, ticket: Ticket, new_status: str, by: str, note: str | None = None
) -> None:
    old = ticket.status
    ticket.status = new_status
    now = datetime.utcnow()
    if new_status == TicketStatus.IN_PROGRESS and not ticket.started_at:
        ticket.started_at = now
    elif new_status == TicketStatus.RESOLVED:
        ticket.resolved_at = now
    elif new_status == TicketStatus.CLOSED:
        ticket.closed_at = now
    add_event(db, ticket, EventType.STATUS_CHANGED, actor=by, note=note,
              from_status=old, to_status=new_status)
