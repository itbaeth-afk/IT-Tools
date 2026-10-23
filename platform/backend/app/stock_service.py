"""Stock document logic shared by routers/stock.py and routers/web.py.

Every change to Consumable.stock_qty goes through a StockDocument and its
ConsumableIssue movement lines:
  in      +qty
  out     -qty   (is_borrow=True marks a loan that can be returned; it is
                  set from the item's requires_return flag)
  return  +qty   (return_of_id points at the borrowed out-line; its
                  returned_qty grows by the same amount)

Editing a document reverts the old lines' effect first, then applies the
new ones, all inside the caller's transaction -- any StockError leaves the
session to be rolled back, so stock never ends up half-applied.
"""
from __future__ import annotations

import re
from datetime import date, datetime

from sqlalchemy.orm import Session

from . import runtime_config
from .models import Consumable, ConsumableIssue, StockDocType, StockDocument

KEY_COMPANY = "stock_company_name"
KEY_CRITICAL_PCT = "stock_critical_percent"


class StockError(ValueError):
    """A user-facing reason a stock document can't be saved/changed."""


def critical_percent(db: Session) -> int:
    try:
        return max(0, min(100, int(runtime_config.get_value(db, KEY_CRITICAL_PCT, "50"))))
    except ValueError:
        return 50


def company_name(db: Session) -> str:
    return runtime_config.get_value(db, KEY_COMPANY, "") or runtime_config.brand_bundle(db)["name"]


def stock_status(stock: int, safety: int, crit_pct: int) -> str:
    """critical: at/below crit_pct% of safety stock (or empty);
    low: at/below safety stock; normal: above it."""
    if stock <= 0 or (safety > 0 and stock * 100 <= safety * crit_pct):
        return "critical"
    if stock <= safety:
        return "low"
    return "normal"


def next_doc_no(db: Session, doc_type: str) -> str:
    prefix = StockDocType.PREFIX[doc_type]
    nums = [
        int(m.group(1))
        for (no,) in db.query(StockDocument.doc_no).filter(StockDocument.doc_no.like(f"{prefix}%")).all()
        if (m := re.fullmatch(rf"{prefix}(\d+)", no or ""))
    ]
    return f"{prefix}{(max(nums) + 1) if nums else 1:04d}"


def _apply_line(db: Session, doc: StockDocument, line: ConsumableIssue, sign: int) -> None:
    """sign=+1 applies a line's effect, sign=-1 reverts it."""
    item = db.get(Consumable, line.consumable_id)
    if item is None:
        raise StockError("ไม่พบอุปกรณ์ในรายการ")
    if doc.doc_type == StockDocType.OUT:
        delta = -line.qty * sign
    else:
        delta = line.qty * sign
    if item.stock_qty + delta < 0:
        if sign > 0:
            raise StockError(f"{item.control_code or ''} {item.name}: สต็อกไม่พอ (เหลือ {item.stock_qty} {item.unit})".strip())
        raise StockError(f"{item.control_code or ''} {item.name}: สต็อกถูกใช้ไปแล้ว ทำให้ยอดติดลบ".strip())
    item.stock_qty += delta
    if doc.doc_type == StockDocType.RETURN and line.return_of_id:
        borrowed = db.get(ConsumableIssue, line.return_of_id)
        if borrowed is None:
            raise StockError("ไม่พบรายการยืมที่อ้างอิง")
        borrowed.returned_qty = (borrowed.returned_qty or 0) + line.qty * sign
        if borrowed.returned_qty > borrowed.qty:
            raise StockError(f"{item.name}: คืนเกินจำนวนที่ยืม (ยืม {borrowed.qty})")
        if borrowed.returned_qty < 0:
            borrowed.returned_qty = 0


def _build_lines(db: Session, doc: StockDocument, lines: list[dict], actor: str) -> list[ConsumableIssue]:
    built = []
    for raw in lines:
        try:
            cid = int(raw.get("consumable_id"))
            qty = int(raw.get("qty"))
        except (TypeError, ValueError):
            raise StockError("ข้อมูลรายการไม่ถูกต้อง")
        if qty <= 0:
            raise StockError("จำนวนต้องมากกว่า 0")
        item = db.get(Consumable, cid)
        if item is None:
            raise StockError("ไม่พบอุปกรณ์ในรายการ")
        return_of_id = raw.get("return_of_id")
        if doc.doc_type == StockDocType.RETURN:
            if not return_of_id:
                raise StockError("รายการคืนต้องอ้างอิงรายการยืม")
            borrowed = db.get(ConsumableIssue, int(return_of_id))
            if borrowed is None or not borrowed.is_borrow or borrowed.consumable_id != cid:
                raise StockError("รายการยืมที่อ้างอิงไม่ถูกต้อง")
        built.append(ConsumableIssue(
            consumable_id=cid,
            asset_id=raw.get("asset_id"),
            movement=doc.doc_type,
            issued_to=doc.person or "-",
            department=doc.department,
            qty=qty,
            unit=(raw.get("unit") or item.unit or "").strip() or item.unit,
            is_borrow=item.requires_return and doc.doc_type == StockDocType.OUT,
            return_of_id=int(return_of_id) if return_of_id else None,
            note=(raw.get("note") or "").strip() or None,
            issued_by=actor,
        ))
    if not built:
        raise StockError("กรุณาเพิ่มอย่างน้อย 1 รายการ")
    return built


def save_document(db: Session, *, doc: StockDocument | None, doc_type: str,
                  doc_date: date, department: str, person: str, note: str,
                  lines: list[dict], actor: str) -> StockDocument:
    """Create (doc=None) or replace an existing document's header + lines."""
    if doc_type not in StockDocType.ALL:
        raise StockError("ประเภทเอกสารไม่ถูกต้อง")
    if not person.strip():
        raise StockError("กรุณาระบุชื่อผู้ทำรายการ")
    if doc is None:
        doc = StockDocument(doc_no=next_doc_no(db, doc_type), doc_type=doc_type,
                            created_by=actor)
        db.add(doc)
    else:
        revert_document(db, doc)
        for old in list(doc.lines):
            db.delete(old)
        db.flush()
    doc.doc_date = doc_date
    doc.department = department.strip() or None
    doc.person = person.strip()
    doc.note = note.strip() or None
    db.flush()
    for line in _build_lines(db, doc, lines, actor):
        line.document_id = doc.id
        line.issued_at = datetime.combine(doc_date, datetime.now().time())
        db.add(line)
        db.flush()
        _apply_line(db, doc, line, +1)
    return doc


def revert_document(db: Session, doc: StockDocument) -> None:
    if doc.doc_type == StockDocType.OUT:
        line_ids = [l.id for l in doc.lines]
        if line_ids and db.query(ConsumableIssue.id).filter(
                ConsumableIssue.return_of_id.in_(line_ids)).first():
            raise StockError(f"เอกสาร {doc.doc_no} มีการคืนแล้ว — ลบ/แก้เอกสารคืนที่อ้างถึงก่อน")
    for line in doc.lines:
        _apply_line(db, doc, line, -1)


def delete_document(db: Session, doc: StockDocument) -> None:
    revert_document(db, doc)
    for line in list(doc.lines):
        db.delete(line)
    db.delete(doc)


def outstanding_borrows(db: Session, person: str | None = None, exclude_doc_id: int | None = None):
    """Borrowed out-lines that still have qty to return, oldest first."""
    q = (db.query(ConsumableIssue)
         .join(StockDocument, ConsumableIssue.document_id == StockDocument.id)
         .filter(ConsumableIssue.movement == StockDocType.OUT,
                 ConsumableIssue.is_borrow.is_(True),
                 ConsumableIssue.qty > ConsumableIssue.returned_qty))
    if person:
        q = q.filter(StockDocument.person.ilike(f"%{person}%"))
    return q.order_by(StockDocument.doc_date, ConsumableIssue.id).all()
