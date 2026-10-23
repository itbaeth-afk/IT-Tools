"""IT-equipment stock: items (รายการอุปกรณ์ไอที), documents (รับเข้า /
เบิก-ยืม / คืน), document history + printable forms, the Stock คงคลัง
report, a stock dashboard, and the editable master lists.

Stock arithmetic lives in ..stock_service so the asset page's "เบิกวัสดุ"
action (routers/web.py) shares exactly the same rules.
"""
from __future__ import annotations

import json
import urllib.parse
from datetime import date, datetime, timedelta
from io import BytesIO

import openpyxl
from openpyxl.utils import get_column_letter
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from .. import runtime_config, stock_service
from ..database import get_db
from ..models import (
    DEFAULT_CONSUMABLE_CATEGORY,
    Consumable,
    ConsumableIssue,
    Department,
    Employee,
    StockDocType,
    StockDocument,
    StockMaster,
    StockMasterKind,
    User,
)
from ..stock_service import StockError
from .web import _resolve_header, _xlsx_safe, ctx, flash, form_error, paginate, templates

router = APIRouter()

_THAI_MONTHS = ("มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
                "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม")
_THAI_MONTHS_SHORT = ("ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
                      "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.")
_THAI_WEEKDAYS = ("จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์")
STATUS_LABELS = {"critical": "วิกฤต", "low": "น้อย", "normal": "ปกติ"}
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_IMAGE_MAX = 1024 * 1024


def _th_date(d, style: str = "short") -> str:
    if not d:
        return "-"
    if isinstance(d, datetime):
        d = d.date()
    if style == "long":
        return f"{d.day} {_THAI_MONTHS[d.month - 1]} {d.year + 543}"
    if style == "full":
        return f"วัน{_THAI_WEEKDAYS[d.weekday()]}ที่ {d.day} {_THAI_MONTHS[d.month - 1]} {d.year + 543}"
    return f"{d.day} {_THAI_MONTHS_SHORT[d.month - 1]} {d.year + 543}"


templates.env.filters["thdate"] = _th_date


# --- shared lookups ---------------------------------------------------------
def _masters(db: Session, kind: str, enabled_only: bool = True) -> list[str]:
    q = db.query(StockMaster.name).filter(StockMaster.kind == kind)
    if enabled_only:
        q = q.filter(StockMaster.enabled.is_(True))
    return [n for (n,) in q.order_by(StockMaster.sort_order, StockMaster.name).all()]


def _people(db: Session) -> list[str]:
    names = {n for (n,) in db.query(Employee.name).filter(Employee.is_active.is_(True)).all() if n}
    names |= {n for (n,) in db.query(User.full_name).filter(User.is_active.is_(True)).all() if n}
    names |= {n for (n,) in db.query(StockDocument.person).distinct().all() if n}
    return sorted(names)


def _departments(db: Session) -> list[str]:
    names = {n for (n,) in db.query(Department.name).all() if n}
    names |= {n for (n,) in db.query(StockDocument.department).distinct().all() if n}
    return sorted(names)


def _status_expr(pct: int):
    """SQL predicates for the three stock statuses (see stock_service.stock_status)."""
    stock, safety = Consumable.stock_qty, Consumable.low_stock_threshold
    critical = or_(stock <= 0, and_(safety > 0, stock * 100 <= safety * pct))
    low = and_(~critical, stock <= safety)
    normal = and_(~critical, stock > safety)
    return {"critical": critical, "low": low, "normal": normal}


def _item_json(db: Session) -> list[dict]:
    pct = stock_service.critical_percent(db)
    rows = (db.query(Consumable).filter(Consumable.is_active.is_(True))
            .order_by(Consumable.control_code, Consumable.name).all())
    return [{
        "id": c.id, "code": c.control_code or "", "name": c.name, "unit": c.unit,
        "category": c.category, "returnable": c.requires_return,
        "stock": c.stock_qty, "safety": c.low_stock_threshold,
        "status": stock_service.stock_status(c.stock_qty, c.low_stock_threshold, pct),
        "image": f"/consumables/{c.id}/image" if c.image_mime else "",
    } for c in rows]


def _actor(request: Request, db: Session) -> str:
    uid = request.session.get("user_id")
    user = db.get(User, uid) if uid else None
    return (user.full_name or user.username) if user else request.session.get("user", "web")


def _parse_date(raw: str) -> date:
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return date.today()


# === Items (รายการอุปกรณ์ไอที) ===============================================
def _items_ctx(db: Session, q: str = "", status: str = "", active: str = "active",
               category: str = "", page: int = 1, per_page: int = 25) -> dict:
    pct = stock_service.critical_percent(db)
    st = _status_expr(pct)
    base = db.query(Consumable)
    if active == "active":
        base = base.filter(Consumable.is_active.is_(True))
    elif active == "inactive":
        base = base.filter(Consumable.is_active.is_(False))
    if category:
        base = base.filter(Consumable.category == category)
    if q:
        like = f"%{q.strip()}%"
        base = base.filter(or_(Consumable.control_code.ilike(like), Consumable.name.ilike(like),
                               Consumable.brand.ilike(like), Consumable.model.ilike(like)))
    counts = {k: base.filter(v).count() for k, v in st.items()}
    counts["all"] = sum(counts.values())
    query = base.filter(st[status]) if status in st else base
    per_page = per_page if per_page in (10, 25, 50, 100) else 25
    items, pagination = paginate(query.order_by(Consumable.control_code, Consumable.name), page, per_page)
    for it in items:
        it.status = stock_service.stock_status(it.stock_qty, it.low_stock_threshold, pct)
    filters = {"q": q, "status": status, "active": active, "category": category, "per_page": per_page}
    return dict(
        items=items, pagination=pagination, counts=counts, filters=filters,
        filter_qs=urllib.parse.urlencode({k: v for k, v in filters.items() if v}),
        STATUS_LABELS=STATUS_LABELS,
        m_category=_masters(db, StockMasterKind.CATEGORY),
        m_unit=_masters(db, StockMasterKind.UNIT),
    )


@router.get("/consumables", response_class=HTMLResponse)
def items_list(request: Request, db: Session = Depends(get_db), q: str = "", status: str = "",
               active: str = "active", category: str = "", page: int = 1, per_page: int = 25):
    return templates.TemplateResponse("consumables.html", ctx(
        request, db, **_items_ctx(db, q, status, active, category, page, per_page)))


_ITEM_HEADERS = {
    "control_code":        ("control_code", "control code", "รหัส", "รหัสอุปกรณ์"),
    "name":                ("name", "ชื่อ", "ชื่อรายการ", "ชื่ออุปกรณ์"),
    "category":            ("category", "หมวด", "หมวดหมู่", "ประเภท"),
    "brand":               ("brand", "ยี่ห้อ"),
    "model":               ("model", "รุ่น"),
    "unit":                ("unit", "หน่วย", "หน่วยนับ"),
    "requires_return":     ("requires_return", "ต้องคืน", "ยืม-คืน"),
    "stock_qty":           ("stock_qty", "stock", "สต็อก", "คงเหลือ", "จำนวน"),
    "low_stock_threshold": ("low_stock_threshold", "safety stock", "จำนวนขั้นต่ำ", "เกณฑ์เตือน"),
}
_ITEM_EXPORT_HEADERS = list(_ITEM_HEADERS)
_ITEM_WIDTHS = (14, 28, 16, 14, 18, 10, 14, 10, 14)
_YES = {"1", "y", "yes", "true", "ใช่", "ต้องคืน"}


def _xlsx_response(wb, filename: str) -> StreamingResponse:
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/consumables/export.xlsx")
def items_export(db: Session = Depends(get_db)):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Items"
    ws.append(_ITEM_EXPORT_HEADERS)
    for it in db.query(Consumable).order_by(Consumable.control_code, Consumable.name).all():
        ws.append([_xlsx_safe(v) for v in [
            it.control_code or "", it.name, it.category, it.brand or "", it.model or "",
            it.unit, "ใช่" if it.requires_return else "", it.stock_qty, it.low_stock_threshold,
        ]])
    for i, width in enumerate(_ITEM_WIDTHS):
        ws.column_dimensions[get_column_letter(i + 1)].width = width
    ws.freeze_panes = "A2"
    return _xlsx_response(wb, "stock_items.xlsx")


@router.get("/consumables/import/template.xlsx")
def items_import_template():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Items"
    ws.append(_ITEM_EXPORT_HEADERS)
    ws.append(["IT-001", "เมาส์ USB", "เมาส์", "", "", "ตัว", "", 10, 3])
    ws.append(["IT-002", "จอมอนิเตอร์ 24 นิ้ว", "จอมอนิเตอร์", "", "", "เครื่อง", "ใช่", 2, 1])
    for i, width in enumerate(_ITEM_WIDTHS):
        ws.column_dimensions[get_column_letter(i + 1)].width = width
    return _xlsx_response(wb, "stock_items_template.xlsx")


@router.post("/consumables/import")
async def items_import(request: Request, db: Session = Depends(get_db)):
    """Bulk-create items from xlsx. A row whose control code (or, without a
    code, name+model) already exists is skipped, never merged -- an import
    must not silently change stock already tracked by documents."""
    form = await request.form()
    upload = form.get("file")

    def err(msg: str):
        return form_error(request, db, "consumables.html", _items_ctx(db),
                          open_modal="importItemModal", errors={"file": msg})

    if not upload or not hasattr(upload, "file"):
        return err("ไม่ได้แนบไฟล์")
    try:
        wb = openpyxl.load_workbook(upload.file, read_only=True, data_only=True)
    except Exception as e:  # openpyxl raises many unrelated types for a bad file
        return err(f"อ่านไฟล์ไม่ได้: {e}")
    rows = wb.active.iter_rows(values_only=True)
    try:
        header = next(rows)
    except StopIteration:
        return err("ไฟล์ว่างเปล่า")
    col = {}
    for idx, h in enumerate(header):
        canon = _resolve_header(h, _ITEM_HEADERS)
        if canon:
            col[canon] = idx
    if "name" not in col:
        return err("ไม่พบคอลัมน์ชื่ออุปกรณ์ (name) — ดาวน์โหลด template ก่อน")

    def cell(row, key):
        i = col.get(key)
        if i is None or i >= len(row) or row[i] is None:
            return ""
        v = row[i]
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return str(v).strip()

    def cell_int(row, key, default):
        try:
            return max(0, int(float(cell(row, key))))
        except ValueError:
            return default

    codes = {(c or "").lower() for (c,) in db.query(Consumable.control_code).all() if c}
    keys = {(n.lower(), (m or "").lower()) for (n, m) in db.query(Consumable.name, Consumable.model).all()}
    created, skipped = 0, []
    for line_no, row in enumerate(rows, start=2):
        if row is None or all(v in (None, "") for v in row):
            continue
        name, code, model = cell(row, "name"), cell(row, "control_code"), cell(row, "model")
        if not name:
            skipped.append(f"แถว {line_no}: ไม่มีชื่ออุปกรณ์")
            continue
        if (code and code.lower() in codes) or (not code and (name.lower(), model.lower()) in keys):
            skipped.append(f"แถว {line_no}: '{code or name}' มีอยู่แล้ว")
            continue
        db.add(Consumable(
            control_code=code or None, name=name,
            category=cell(row, "category") or DEFAULT_CONSUMABLE_CATEGORY,
            brand=cell(row, "brand") or None, model=model or None,
            unit=cell(row, "unit") or "ชิ้น",
            requires_return=cell(row, "requires_return").lower() in _YES,
            stock_qty=cell_int(row, "stock_qty", 0),
            low_stock_threshold=cell_int(row, "low_stock_threshold", 5),
        ))
        if code:
            codes.add(code.lower())
        keys.add((name.lower(), model.lower()))
        created += 1
    db.commit()
    parts = [f"นำเข้าเสร็จ: เพิ่ม {created} รายการ"]
    if skipped:
        parts.append(f"ข้าม {len(skipped)}")
        parts += ["· " + s for s in skipped[:5]]
    return flash("/consumables", " — ".join(parts), "success" if created else "warning")


@router.get("/consumables/{cid}/image")
def item_image(cid: int, db: Session = Depends(get_db)):
    item = db.get(Consumable, cid)
    if not item or not item.image:
        return Response(status_code=404)
    return Response(item.image, media_type=item.image_mime or "image/png",
                    headers={"Cache-Control": "private, max-age=300"})


@router.get("/consumables/{cid}", response_class=HTMLResponse)
def item_detail(cid: int, request: Request, db: Session = Depends(get_db)):
    item = db.get(Consumable, cid)
    if not item:
        return flash("/consumables", "ไม่พบรายการ", "danger")
    moves = (db.query(ConsumableIssue).filter(ConsumableIssue.consumable_id == cid)
             .order_by(ConsumableIssue.issued_at.desc(), ConsumableIssue.id.desc()).limit(300).all())
    status = stock_service.stock_status(item.stock_qty, item.low_stock_threshold,
                                        stock_service.critical_percent(db))
    return templates.TemplateResponse("consumable_detail.html", ctx(
        request, db, item=item, moves=moves, status=status, STATUS_LABELS=STATUS_LABELS,
        DOC_LABELS=StockDocType.LABELS))


@router.post("/consumables/save")
async def item_save(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    f = {k: (form.get(k) or "").strip() for k in (
        "id", "control_code", "name", "category", "brand", "model", "unit", "stock_qty",
        "low_stock_threshold", "note", "back", "remove_image")}
    f["is_active"] = "1" if form.get("is_active") else ""
    f["requires_return"] = "1" if form.get("requires_return") else ""
    back = f["back"] if f["back"].startswith("/consumables") else "/consumables"
    item = db.get(Consumable, int(f["id"])) if f["id"].isdigit() else None
    errors = {}
    if not f["name"]:
        errors["name"] = "ต้องระบุชื่ออุปกรณ์"
    if f["control_code"]:
        dup = db.query(Consumable.id).filter(func.lower(Consumable.control_code) == f["control_code"].lower())
        if item:
            dup = dup.filter(Consumable.id != item.id)
        if dup.first():
            errors["control_code"] = "รหัสอุปกรณ์นี้มีอยู่แล้ว"

    def to_int(key, label):
        try:
            v = int(f[key] or 0)
            if v < 0:
                raise ValueError
            return v
        except ValueError:
            errors[key] = f"{label}ต้องเป็นจำนวนเต็มไม่ติดลบ"
            return 0

    safety = to_int("low_stock_threshold", "จำนวนขั้นต่ำ")
    opening = to_int("stock_qty", "จำนวนตั้งต้น ") if item is None else 0
    upload = form.get("image")
    image_bytes = None
    if upload is not None and getattr(upload, "filename", ""):
        image_bytes = await upload.read()
        if upload.content_type not in _IMAGE_TYPES:
            errors["image"] = "รองรับเฉพาะไฟล์ PNG / JPG / WEBP / GIF"
        elif len(image_bytes) > _IMAGE_MAX:
            errors["image"] = "ไฟล์รูปต้องไม่เกิน 1 MB"
    if errors:
        return form_error(request, db, "consumables.html", _items_ctx(db),
                          open_modal="itemModal", errors=errors, values=f)
    if item is None:
        item = Consumable(stock_qty=opening)
        db.add(item)
    item.control_code = f["control_code"] or None
    item.name = f["name"]
    item.category = f["category"] or DEFAULT_CONSUMABLE_CATEGORY
    item.requires_return = bool(f["requires_return"])
    item.brand = f["brand"] or None
    item.model = f["model"] or None
    item.unit = f["unit"] or "ชิ้น"
    item.low_stock_threshold = safety
    item.note = f["note"] or None
    item.is_active = bool(f["is_active"]) or not f["id"]
    if image_bytes:
        item.image, item.image_mime = image_bytes, upload.content_type
    elif f["remove_image"]:
        item.image, item.image_mime = None, None
    db.commit()
    return flash(back, f"บันทึก '{item.name}' แล้ว")


def _delete_items(db: Session, ids: list[int]) -> tuple[int, list[str]]:
    deleted, blocked = 0, []
    for cid in ids:
        item = db.get(Consumable, cid)
        if not item:
            continue
        if db.query(ConsumableIssue.id).filter(ConsumableIssue.consumable_id == cid).first():
            blocked.append(item.control_code or item.name)
            continue
        db.delete(item)
        deleted += 1
    db.commit()
    return deleted, blocked


def _delete_msg(deleted: int, blocked: list[str]) -> tuple[str, str]:
    parts = []
    if deleted:
        parts.append(f"ลบ {deleted} รายการแล้ว")
    if blocked:
        parts.append(f"ลบไม่ได้ {len(blocked)} รายการเพราะมีประวัติเอกสาร ({', '.join(blocked[:5])}) "
                     f"— ให้ปิดใช้งานแทน")
    return " — ".join(parts) or "ไม่ได้เลือกรายการ", "success" if deleted and not blocked else "warning"


@router.post("/consumables/{cid}/delete")
def item_delete(cid: int, db: Session = Depends(get_db), back: str = Form("/consumables")):
    msg, kind = _delete_msg(*_delete_items(db, [cid]))
    return flash(back if back.startswith("/consumables") else "/consumables", msg, kind)


@router.post("/consumables/bulk-delete")
async def item_bulk_delete(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()]
    back = form.get("back") or "/consumables"
    msg, kind = _delete_msg(*_delete_items(db, ids))
    return flash(back if back.startswith("/consumables") else "/consumables", msg, kind)


# === Documents: รับเข้า / เบิก-ยืม =============================================
_FORM_META = {
    StockDocType.IN: dict(title="รับเข้าอุปกรณ์", hero="รับเข้าอุปกรณ์ไอที",
                          sub="บันทึกอุปกรณ์ที่รับเข้าคลัง", tone="hero-plum",
                          icon="bi-box-arrow-in-down", person_label="ผู้รับเข้า"),
    StockDocType.OUT: dict(title="เบิก/ยืมอุปกรณ์", hero="เบิก / ยืมอุปกรณ์ไอที",
                           sub="อุปกรณ์ที่ตั้งเป็น \"ต้องคืน\" จะบันทึกเป็นการยืมให้อัตโนมัติ และออกใบเบิกให้พิมพ์",
                           tone="hero-sky",
                           icon="bi-cart-check", person_label="ผู้ขอเบิก / ผู้ขอยืม"),
}


def _doc_form_ctx(db: Session, doc_type: str, *, doc: StockDocument | None = None,
                  values: dict | None = None, lines: list | None = None, error: str = "") -> dict:
    meta = _FORM_META[doc_type]
    if lines is None and doc is not None:
        lines = [{"consumable_id": l.consumable_id, "qty": l.qty, "unit": l.unit or l.consumable.unit,
                  "note": l.note or ""} for l in doc.lines]
    if values is None:
        values = ({"doc_date": doc.doc_date.isoformat(), "department": doc.department or "",
                   "person": doc.person or "", "note": doc.note or ""} if doc else
                  {"doc_date": date.today().isoformat(), "department": "", "person": "", "note": ""})
    return dict(
        doc_type=doc_type, meta=meta, doc=doc, values=values, error=error,
        doc_no=doc.doc_no if doc else stock_service.next_doc_no(db, doc_type),
        lines_json=json.dumps(lines or [], ensure_ascii=False),
        items_json=json.dumps(_item_json(db), ensure_ascii=False),
        units=_masters(db, StockMasterKind.UNIT),
        people=_people(db), departments=_departments(db),
    )


@router.get("/stock/receive", response_class=HTMLResponse)
def receive_form(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse("stock_doc_form.html", ctx(request, db, **_doc_form_ctx(db, StockDocType.IN)))


@router.get("/stock/issue", response_class=HTMLResponse)
def issue_form(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse("stock_doc_form.html", ctx(request, db, **_doc_form_ctx(db, StockDocType.OUT)))


@router.post("/stock/documents/save")
def document_save(request: Request, db: Session = Depends(get_db),
                  doc_id: str = Form(""), doc_type: str = Form(...), doc_date: str = Form(""),
                  department: str = Form(""), person: str = Form(""), note: str = Form(""),
                  lines_json: str = Form("[]")):
    if doc_type not in _FORM_META:
        return flash("/stock/documents", "ประเภทเอกสารไม่ถูกต้อง", "danger")
    doc = db.get(StockDocument, int(doc_id)) if doc_id.isdigit() else None
    try:
        lines = json.loads(lines_json or "[]")
        if not isinstance(lines, list):
            raise ValueError
    except ValueError:
        lines = []
    values = {"doc_date": doc_date, "department": department, "person": person, "note": note}
    try:
        saved = stock_service.save_document(
            db, doc=doc, doc_type=doc_type, doc_date=_parse_date(doc_date), department=department,
            person=person, note=note, lines=lines, actor=_actor(request, db))
        db.commit()
    except StockError as e:
        db.rollback()
        doc = db.get(StockDocument, int(doc_id)) if doc_id.isdigit() else None
        return templates.TemplateResponse("stock_doc_form.html", ctx(request, db, **_doc_form_ctx(
            db, doc_type, doc=doc, values=values, lines=lines, error=str(e))), status_code=400)
    if doc_type == StockDocType.OUT:
        return RedirectResponse(f"/stock/documents/{saved.id}/print?saved=1", status_code=303)
    return flash("/stock/receive" if doc is None else "/stock/documents",
                 f"บันทึกเอกสาร {saved.doc_no} แล้ว ({len(saved.lines)} รายการ)")


# === Returns (คืนอุปกรณ์) ======================================================
@router.get("/stock/return", response_class=HTMLResponse)
def return_form(request: Request, db: Session = Depends(get_db), person: str = "", show: str = ""):
    rows = stock_service.outstanding_borrows(db, person or None) if (person or show) else []
    return templates.TemplateResponse("stock_return.html", ctx(
        request, db, rows=rows, person=person, show=show, doc=None,
        doc_no=stock_service.next_doc_no(db, StockDocType.RETURN),
        values={"doc_date": date.today().isoformat(), "note": "", "person": person},
        people=_people(db), outstanding_count=len(stock_service.outstanding_borrows(db)),
        error=""))


def _return_edit_response(request, db, doc, error="", values=None):
    rows = [l.return_of for l in doc.lines if l.return_of]
    current = {l.return_of_id: l.qty for l in doc.lines}
    return templates.TemplateResponse("stock_return.html", ctx(
        request, db, rows=rows, person=doc.person, show="1", doc=doc, doc_no=doc.doc_no,
        current=current, people=_people(db), outstanding_count=None, error=error,
        values=values or {"doc_date": doc.doc_date.isoformat(), "note": doc.note or "", "person": doc.person}),
        status_code=400 if error else 200)


@router.post("/stock/return/save")
async def return_save(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    doc_id = (form.get("doc_id") or "").strip()
    doc = db.get(StockDocument, int(doc_id)) if doc_id.isdigit() else None
    person = (form.get("person") or "").strip()
    note = (form.get("note") or "").strip()
    department = (form.get("department") or "").strip()
    lines = []
    for key, val in form.multi_items():
        if not key.startswith("ret_qty_"):
            continue
        try:
            qty = int(val or 0)
        except ValueError:
            qty = 0
        if qty <= 0:
            continue
        borrowed = db.get(ConsumableIssue, int(key[len("ret_qty_"):]))
        if borrowed is None:
            continue
        if not person:
            person = borrowed.document.person if borrowed.document else borrowed.issued_to
        if not department:
            department = (borrowed.document.department if borrowed.document else borrowed.department) or ""
        lines.append({"consumable_id": borrowed.consumable_id, "qty": qty,
                      "unit": borrowed.unit, "return_of_id": borrowed.id})
    try:
        saved = stock_service.save_document(
            db, doc=doc, doc_type=StockDocType.RETURN, doc_date=_parse_date(form.get("doc_date")),
            department=department, person=person, note=note,
            lines=lines, actor=_actor(request, db))
        db.commit()
    except StockError as e:
        db.rollback()
        if doc:
            return _return_edit_response(request, db, db.get(StockDocument, doc.id), str(e))
        return flash(f"/stock/return?person={urllib.parse.quote(person)}&show=1", str(e), "danger")
    return flash("/stock/documents" if doc else "/stock/return",
                 f"บันทึกเอกสารคืน {saved.doc_no} แล้ว ({sum(l.qty for l in saved.lines)} หน่วย)")


# === Document history =======================================================
@router.get("/stock/documents", response_class=HTMLResponse)
def documents_list(request: Request, db: Session = Depends(get_db), doc_type: str = "",
                   date_from: str = "", date_to: str = "", q: str = "", page: int = 1, per_page: int = 25):
    query = db.query(StockDocument)
    if doc_type in StockDocType.ALL:
        query = query.filter(StockDocument.doc_type == doc_type)
    if date_from:
        query = query.filter(StockDocument.doc_date >= _parse_date(date_from))
    if date_to:
        query = query.filter(StockDocument.doc_date <= _parse_date(date_to))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(or_(StockDocument.doc_no.ilike(like), StockDocument.person.ilike(like),
                                 StockDocument.department.ilike(like), StockDocument.note.ilike(like)))
    per_page = per_page if per_page in (10, 25, 50, 100) else 25
    docs, pagination = paginate(query.order_by(StockDocument.doc_date.desc(), StockDocument.id.desc()),
                                page, per_page)
    filters = {"doc_type": doc_type, "date_from": date_from, "date_to": date_to, "q": q, "per_page": per_page}
    return templates.TemplateResponse("stock_documents.html", ctx(
        request, db, docs=docs, pagination=pagination, filters=filters, DOC_LABELS=StockDocType.LABELS,
        filter_qs=urllib.parse.urlencode({k: v for k, v in filters.items() if v})))


@router.get("/stock/documents/{doc_id}/edit", response_class=HTMLResponse)
def document_edit(doc_id: int, request: Request, db: Session = Depends(get_db)):
    doc = db.get(StockDocument, doc_id)
    if not doc:
        return flash("/stock/documents", "ไม่พบเอกสาร", "danger")
    if doc.doc_type == StockDocType.RETURN:
        return _return_edit_response(request, db, doc)
    return templates.TemplateResponse("stock_doc_form.html", ctx(
        request, db, **_doc_form_ctx(db, doc.doc_type, doc=doc)))


def _delete_docs(db: Session, ids: list[int]) -> tuple[int, list[str]]:
    deleted, errors = 0, []
    # Returns first, so a borrow and its return deleted together both succeed.
    docs = [d for d in (db.get(StockDocument, i) for i in ids) if d]
    docs.sort(key=lambda d: d.doc_type != StockDocType.RETURN)
    for doc in docs:
        try:
            stock_service.delete_document(db, doc)
            db.flush()
            deleted += 1
        except StockError as e:
            errors.append(str(e))
            db.rollback()
            return deleted, errors
    db.commit()
    return deleted, errors


@router.post("/stock/documents/{doc_id}/delete")
def document_delete(doc_id: int, db: Session = Depends(get_db), back: str = Form("/stock/documents")):
    deleted, errors = _delete_docs(db, [doc_id])
    back = back if back.startswith("/stock/documents") else "/stock/documents"
    if errors:
        return flash(back, errors[0], "danger")
    return flash(back, "ลบเอกสารและปรับยอดสต็อกกลับแล้ว")


@router.post("/stock/documents/bulk-delete")
async def documents_bulk_delete(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()]
    back = form.get("back") or "/stock/documents"
    back = back if back.startswith("/stock/documents") else "/stock/documents"
    deleted, errors = _delete_docs(db, ids)
    if errors:
        return flash(back, f"ยกเลิกการลบทั้งหมด: {errors[0]}", "danger")
    return flash(back, f"ลบเอกสาร {deleted} ฉบับและปรับยอดสต็อกกลับแล้ว" if deleted else "ไม่ได้เลือกเอกสาร",
                 "success" if deleted else "warning")


@router.get("/stock/documents/{doc_id}/print", response_class=HTMLResponse)
def document_print(doc_id: int, request: Request, db: Session = Depends(get_db), saved: str = ""):
    doc = db.get(StockDocument, doc_id)
    if not doc:
        return flash("/stock/documents", "ไม่พบเอกสาร", "danger")
    return templates.TemplateResponse("stock_doc_print.html", ctx(
        request, db, doc=doc, saved=saved, company=stock_service.company_name(db),
        printed_by=_actor(request, db), today=date.today(), min_rows=12))


# === Reports ================================================================
@router.get("/stock/reports/stock", response_class=HTMLResponse)
def report_stock(request: Request, db: Session = Depends(get_db), q: str = "", category: str = "",
                 status: str = ""):
    """Stock คงคลัง: on-hand quantity per active item, plus how many are out on loan."""
    pct = stock_service.critical_percent(db)
    st = _status_expr(pct)
    base = db.query(Consumable).filter(Consumable.is_active.is_(True))
    if category:
        base = base.filter(Consumable.category == category)
    if q:
        like = f"%{q.strip()}%"
        base = base.filter(or_(Consumable.control_code.ilike(like), Consumable.name.ilike(like),
                               Consumable.brand.ilike(like), Consumable.model.ilike(like)))
    counts = {k: base.filter(v).count() for k, v in st.items()}
    counts["all"] = sum(counts.values())
    query = base.filter(st[status]) if status in st else base
    items = query.order_by(Consumable.category, Consumable.control_code, Consumable.name).all()
    on_loan = dict(db.query(ConsumableIssue.consumable_id,
                            func.sum(ConsumableIssue.qty - ConsumableIssue.returned_qty))
                   .filter(ConsumableIssue.movement == StockDocType.OUT, ConsumableIssue.is_borrow.is_(True),
                           ConsumableIssue.qty > ConsumableIssue.returned_qty)
                   .group_by(ConsumableIssue.consumable_id).all())
    for it in items:
        it.status = stock_service.stock_status(it.stock_qty, it.low_stock_threshold, pct)
        it.on_loan = int(on_loan.get(it.id) or 0)
    return templates.TemplateResponse("stock_report.html", ctx(
        request, db, items=items, counts=counts, STATUS_LABELS=STATUS_LABELS,
        filters={"q": q, "category": category, "status": status},
        categories=_masters(db, StockMasterKind.CATEGORY, enabled_only=False),
        company=stock_service.company_name(db), today=date.today(), printed_by=_actor(request, db)))


# === Stock dashboard ========================================================
@router.get("/stock", response_class=HTMLResponse)
def stock_dashboard(request: Request, db: Session = Depends(get_db)):
    pct = stock_service.critical_percent(db)
    st = _status_expr(pct)
    active = db.query(Consumable).filter(Consumable.is_active.is_(True))
    total_items = active.count()
    total_qty = db.query(func.coalesce(func.sum(Consumable.stock_qty), 0)).filter(
        Consumable.is_active.is_(True)).scalar() or 0
    counts = {k: active.filter(v).count() for k, v in st.items()}
    outstanding_qty, outstanding_lines = db.query(
        func.coalesce(func.sum(ConsumableIssue.qty - ConsumableIssue.returned_qty), 0),
        func.count(ConsumableIssue.id),
    ).filter(ConsumableIssue.movement == StockDocType.OUT, ConsumableIssue.is_borrow.is_(True),
             ConsumableIssue.qty > ConsumableIssue.returned_qty).one()

    today = date.today()
    doc_counts = dict(db.query(StockDocument.doc_type, func.count(StockDocument.id))
                      .group_by(StockDocument.doc_type).all())
    today_docs = db.query(func.count(StockDocument.id)).filter(StockDocument.doc_date == today).scalar() or 0

    recent_dates = [d for (d,) in db.query(StockDocument.doc_date).distinct()
                    .order_by(StockDocument.doc_date.desc()).limit(7).all()][::-1]
    per_day = {(d, t): n for d, t, n in db.query(
        StockDocument.doc_date, StockDocument.doc_type, func.count(StockDocument.id))
        .filter(StockDocument.doc_date.in_(recent_dates or [today]))
        .group_by(StockDocument.doc_date, StockDocument.doc_type).all()}
    trend = {
        "labels": [f"{d.day} {_THAI_MONTHS_SHORT[d.month - 1]}" for d in recent_dates],
        "series": {t: [per_day.get((d, t), 0) for d in recent_dates] for t in StockDocType.ALL},
    }

    ratio_items = (active.filter(Consumable.low_stock_threshold > 0)
                   .order_by((Consumable.stock_qty * 1.0 / Consumable.low_stock_threshold), Consumable.id)
                   .limit(10).all())
    vs_safety = {"labels": [c.control_code or c.name for c in ratio_items],
                 "stock": [c.stock_qty for c in ratio_items],
                 "safety": [c.low_stock_threshold for c in ratio_items]}
    by_category = (db.query(Consumable.category, func.sum(Consumable.stock_qty))
                   .filter(Consumable.is_active.is_(True))
                   .group_by(Consumable.category)
                   .order_by(func.sum(Consumable.stock_qty).desc()).limit(12).all())

    reorder = active.filter(or_(st["critical"], st["low"])).order_by(Consumable.stock_qty).limit(10).all()
    for it in reorder:
        it.status = stock_service.stock_status(it.stock_qty, it.low_stock_threshold, pct)
    latest = db.query(StockDocument).order_by(StockDocument.created_at.desc(), StockDocument.id.desc()).limit(6).all()

    chart = {
        "status": [counts["critical"], counts["low"], counts["normal"]],
        "trend": trend, "vs_safety": vs_safety,
        "category": {"labels": [n for n, _ in by_category], "values": [int(v or 0) for _, v in by_category]},
    }
    return templates.TemplateResponse("stock_dashboard.html", ctx(
        request, db, total_items=total_items, total_qty=int(total_qty), counts=counts,
        outstanding_qty=int(outstanding_qty or 0), outstanding_lines=outstanding_lines,
        doc_counts=doc_counts, today_docs=today_docs, today=today, reorder=reorder, latest=latest,
        chart_json=json.dumps(chart, ensure_ascii=False), STATUS_LABELS=STATUS_LABELS,
        DOC_LABELS=StockDocType.LABELS, company=stock_service.company_name(db),
        printed_by=_actor(request, db)))


# === Master lists + stock settings ==========================================
_MASTER_FIELD = {StockMasterKind.CATEGORY: "category", StockMasterKind.UNIT: "unit"}


@router.get("/stock/master", response_class=HTMLResponse)
def master_page(request: Request, db: Session = Depends(get_db), tab: str = StockMasterKind.CATEGORY):
    kind = tab if tab in StockMasterKind.ALL else StockMasterKind.CATEGORY
    rows = (db.query(StockMaster).filter(StockMaster.kind == kind)
            .order_by(StockMaster.sort_order, StockMaster.name).all())
    field = getattr(Consumable, _MASTER_FIELD[kind])
    usage = dict(db.query(field, func.count(Consumable.id)).group_by(field).all())
    totals = dict(db.query(StockMaster.kind, func.count(StockMaster.id))
                  .filter(StockMaster.kind.in_(StockMasterKind.ALL)).group_by(StockMaster.kind).all())
    return templates.TemplateResponse("stock_master.html", ctx(
        request, db, kind=kind, rows=rows, usage=usage, totals=totals, KINDS=StockMasterKind.LABELS,
        company=runtime_config.get_value(db, stock_service.KEY_COMPANY, ""),
        brand_default=runtime_config.brand_bundle(db)["name"],
        critical_pct=stock_service.critical_percent(db)))


@router.post("/stock/master/add")
def master_add(db: Session = Depends(get_db), kind: str = Form(...), name: str = Form("")):
    url = f"/stock/master?tab={kind}"
    name = name.strip()
    if kind not in StockMasterKind.ALL or not name:
        return flash(url, "กรุณาระบุชื่อรายการ", "danger")
    if db.query(StockMaster.id).filter(StockMaster.kind == kind, func.lower(StockMaster.name) == name.lower()).first():
        return flash(url, f"'{name}' มีอยู่แล้ว", "warning")
    order = (db.query(func.max(StockMaster.sort_order)).filter(StockMaster.kind == kind).scalar() or 0) + 1
    db.add(StockMaster(kind=kind, name=name, sort_order=order))
    db.commit()
    return flash(url, f"เพิ่ม '{name}' แล้ว")


@router.post("/stock/master/{mid}/edit")
def master_edit(mid: int, db: Session = Depends(get_db), name: str = Form(""),
                apply_items: str = Form("")):
    m = db.get(StockMaster, mid)
    if not m or m.kind not in StockMasterKind.ALL:
        return flash("/stock/master", "ไม่พบรายการ", "danger")
    url = f"/stock/master?tab={m.kind}"
    name = name.strip()
    if not name:
        return flash(url, "กรุณาระบุชื่อรายการ", "danger")
    if db.query(StockMaster.id).filter(StockMaster.kind == m.kind, StockMaster.id != mid,
                                       func.lower(StockMaster.name) == name.lower()).first():
        return flash(url, f"'{name}' มีอยู่แล้ว", "warning")
    old = m.name
    m.name = name
    moved = 0
    if apply_items and old != name:
        col = getattr(Consumable, _MASTER_FIELD[m.kind])
        moved = db.query(Consumable).filter(col == old).update({col: name}, synchronize_session=False)
    db.commit()
    return flash(url, f"เปลี่ยน '{old}' เป็น '{name}' แล้ว" + (f" (ปรับอุปกรณ์ {moved} รายการ)" if moved else ""))


@router.post("/stock/master/{mid}/toggle")
def master_toggle(mid: int, db: Session = Depends(get_db)):
    m = db.get(StockMaster, mid)
    if not m:
        return flash("/stock/master", "ไม่พบรายการ", "danger")
    m.enabled = not m.enabled
    db.commit()
    return flash(f"/stock/master?tab={m.kind}", f"'{m.name}' {'เปิด' if m.enabled else 'ปิด'}ใช้งานแล้ว")


@router.post("/stock/master/{mid}/delete")
def master_delete(mid: int, db: Session = Depends(get_db)):
    m = db.get(StockMaster, mid)
    if not m or m.kind not in StockMasterKind.ALL:
        return flash("/stock/master", "ไม่พบรายการ", "danger")
    url = f"/stock/master?tab={m.kind}"
    col = getattr(Consumable, _MASTER_FIELD[m.kind])
    used = db.query(func.count(Consumable.id)).filter(col == m.name).scalar() or 0
    if used:
        m.enabled = False
        db.commit()
        return flash(url, f"'{m.name}' ถูกใช้กับอุปกรณ์ {used} รายการ — ปิดใช้งานแทนการลบ", "warning")
    db.delete(m)
    db.commit()
    return flash(url, f"ลบ '{m.name}' แล้ว")


@router.post("/stock/master/reorder")
async def master_reorder(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    ids = [int(x) for x in (form.get("order") or "").split(",") if x.strip().isdigit()]
    for i, mid in enumerate(ids):
        m = db.get(StockMaster, mid)
        if m:
            m.sort_order = i
    db.commit()
    return {"ok": True}


@router.post("/stock/settings")
def stock_settings_save(db: Session = Depends(get_db), company: str = Form(""),
                        critical_pct: str = Form("50"), kind: str = Form("")):
    try:
        pct = max(0, min(100, int(critical_pct)))
    except ValueError:
        pct = 50
    runtime_config.set_value(db, stock_service.KEY_COMPANY, company.strip())
    runtime_config.set_value(db, stock_service.KEY_CRITICAL_PCT, str(pct))
    db.commit()
    return flash(f"/stock/master?tab={kind}" if kind else "/stock/master", "บันทึกการตั้งค่าสต็อกแล้ว")
