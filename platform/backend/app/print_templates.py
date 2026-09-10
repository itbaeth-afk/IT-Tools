"""Custom repair-ticket print templates: field catalog, paper size presets,
and PDF/Excel/image processing for the "design your own F-IT-01" feature
(see CLAUDE.md "Print template designer").

Kept out of routers/web.py (already huge) same as knowledge.py/ai_providers.py.
"""
from __future__ import annotations

import base64
import io
from collections import OrderedDict
from datetime import datetime

import fitz  # PyMuPDF
import openpyxl
from PIL import Image
from sqlalchemy.orm import Session

from . import runtime_config
from .models import (
    PrintTemplateField,
    PrintTemplateSourceType,
    Priority,
    Ticket,
    TicketCategory,
    TicketResult,
    TicketResultOption,
    TicketStatus,
    User,
)

# Mirrors the Thai wording already printed on ticket_print.html's F-IT-01
# category checkboxes -- kept here too since a custom template's
# "ticket.category_text"/"category_mark" fields need the same labels.
_CATEGORY_LABELS = {
    TicketCategory.NETWORK: "Internet หรือ Network down",
    TicketCategory.HARDWARE: "คอมพิวเตอร์และอุปกรณ์ต่อพ่วง (Hardware)",
    TicketCategory.SOFTWARE: "โปรแกรมต่างๆ (Software)",
    TicketCategory.OTHER: "อื่น ๆ",
}
# Mirrors ctx()'s inline STATUS_LABELS dict in routers/web.py.
_STATUS_LABELS = {
    TicketStatus.STALLED: "งานค้าง",
    TicketStatus.WORKING: "กำลังดำเนินการ",
    TicketStatus.DONE: "เสร็จแล้ว",
}

# --- Paper size presets ------------------------------------------------------
# name -> (width_mm, height_mm) in portrait orientation; the UI offers a
# landscape toggle that just swaps the two. F4/Folio is included
# deliberately -- still common on older Thai/SEA office paper forms.
PAPER_SIZE_PRESETS = OrderedDict([
    ("a4", ("A4", 210, 297)),
    ("a3", ("A3", 297, 420)),
    ("a5", ("A5", 148, 210)),
    ("b5", ("B5", 176, 250)),
    ("letter", ("Letter (US)", 216, 279)),
    ("legal", ("Legal (US)", 216, 356)),
    ("f4", ("F4 / Folio", 210, 330)),
])


# --- Field catalog ------------------------------------------------------------
# Grouped so the tagging UI can render a categorized, searchable picker.
# This is the ONLY source of dynamic content a template field can bind to --
# there is deliberately no free-form expression/Jinja input from the admin
# (template-injection boundary). Anything not covered here uses the
# "custom_static" fallback (a fixed string typed once, never per-ticket data).
FIELD_CATALOG = OrderedDict([
    ("ticket", ("ข้อมูลใบแจ้งซ่อม", OrderedDict([
        ("ticket.code", "เลขที่ใบงาน"),
        ("ticket.title", "หัวข้อ"),
        ("ticket.description", "รายละเอียดปัญหา"),
        ("ticket.category_text", "หมวดหมู่ (ข้อความ)"),
        ("ticket.category_mark", "เครื่องหมายหมวดหมู่ (checkbox — ต้องระบุค่าที่ตรง)"),
        ("ticket.priority_text", "ระดับความสำคัญ (ข้อความ)"),
        ("ticket.priority_mark", "เครื่องหมายระดับความสำคัญ (checkbox — ต้องระบุค่าที่ตรง)"),
        ("ticket.status_text", "สถานะ (ข้อความ)"),
        ("ticket.created_date", "วันที่แจ้ง"),
        ("ticket.created_time", "เวลาแจ้ง"),
        ("ticket.due_date", "วันครบกำหนด"),
        ("ticket.resolved_date", "วันที่ปิดงาน"),
    ]))),
    ("reporter", ("ผู้แจ้ง", OrderedDict([
        ("reporter.name", "ชื่อผู้แจ้ง"),
        ("reporter.department", "แผนก"),
        ("reporter.branch", "สาขา"),
        ("reporter.contact", "ช่องทางติดต่อ"),
    ]))),
    ("asset", ("อุปกรณ์", OrderedDict([
        ("asset.type", "ประเภทอุปกรณ์"),
        ("asset.device_code", "รหัสครุภัณฑ์"),
        ("asset.brand", "ยี่ห้อ"),
        ("asset.model", "รุ่น"),
        ("asset.serial_number", "Serial Number"),
    ]))),
    ("iatf", ("ข้อมูล IATF", OrderedDict([
        ("iatf.root_cause", "สาเหตุที่แท้จริง"),
        ("iatf.preventive_action", "การป้องกันไม่ให้เกิดซ้ำ"),
        ("iatf.spare_parts", "อะไหล่ที่ใช้"),
        ("iatf.downtime", "เวลาหยุดทำงาน (ชม./นาที)"),
    ]))),
    ("result", ("ผลการซ่อม", OrderedDict([
        ("result.text", "ผลลัพธ์ (ข้อความ)"),
        ("result.mark", "เครื่องหมายผลลัพธ์ (checkbox — ต้องระบุค่าที่ตรง)"),
        ("result.verified_by", "ผู้ตรวจสอบ (ชื่อ)"),
    ]))),
    ("signature", ("ลายเซ็น / รูปภาพ", OrderedDict([
        ("signature.assignee", "ลายเซ็นผู้ซ่อม"),
        ("signature.verifier", "ลายเซ็นผู้ตรวจสอบ"),
        ("signature.org_logo", "โลโก้องค์กร"),
    ]))),
    ("static", ("ข้อความคงที่", OrderedDict([
        ("static.org_name", "ชื่อองค์กร/แอป"),
        ("static.print_date", "วันที่พิมพ์ ณ ตอนนี้"),
        ("custom_static", "กำหนดเอง (ข้อความคงที่)"),
    ]))),
])

# field_keys that need `expected_value` -- one physical checkbox mark per
# possible enum value, not one field bound to the whole enum. Used to
# populate the "which value does this checkbox represent" picker in the UI.
# Every source takes `db` (even the two that don't need it) for a uniform
# calling convention at the one call site (web.py) -- "result.mark" is the
# only one that genuinely needs a query, since TicketResultOption rows are
# admin-managed (Settings), not a fixed Python constant like the other two.
MARK_FIELD_VALUE_SOURCES = {
    "ticket.category_mark": lambda db: [(c, _CATEGORY_LABELS.get(c, c)) for c in TicketCategory.ALL],
    "ticket.priority_mark": lambda db: [(p, Priority.LABELS.get(p, p)) for p in Priority.ALL],
    "result.mark": lambda db: [
        (o.value, o.name) for o in db.query(TicketResultOption)
        .filter(TicketResultOption.enabled.is_(True))
        .order_by(TicketResultOption.sort_order, TicketResultOption.id).all()
    ],
}


_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")


def detect_source_type(filename: str, content_type: str) -> str | None:
    """Best-effort file-type detection from extension + browser-supplied
    mime, since browsers are inconsistent about the exact mime string for
    .xlsx uploads. Returns None if it doesn't look like any supported type."""
    name = (filename or "").lower()
    ct = (content_type or "").lower()
    if name.endswith(".pdf") or ct == "application/pdf":
        return PrintTemplateSourceType.PDF
    if name.endswith(".xlsx") or "spreadsheet" in ct:
        return PrintTemplateSourceType.EXCEL
    if name.endswith(_IMAGE_EXT) or ct.startswith("image/"):
        return PrintTemplateSourceType.IMAGE
    return None


def field_label(field_key: str) -> str:
    for _cat_key, (_cat_label, fields) in FIELD_CATALOG.items():
        if field_key in fields:
            return fields[field_key]
    return field_key


# --- File introspection -------------------------------------------------------
def image_size_px(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        return im.width, im.height


def pdf_page_count(data: bytes) -> int:
    with fitz.open(stream=data, filetype="pdf") as doc:
        return doc.page_count


def pdf_page_size_mm(data: bytes, page_number: int = 1) -> tuple[int, int]:
    """PDF pages carry their own physical size (MediaBox, in points at
    1/72 inch) -- the most reliable "match original" source of the three
    file types, unlike a photo which carries no trustworthy physical size."""
    with fitz.open(stream=data, filetype="pdf") as doc:
        page = doc[max(0, page_number - 1)]
        width_mm = round(page.rect.width / 72 * 25.4)
        height_mm = round(page.rect.height / 72 * 25.4)
        return width_mm, height_mm


def render_pdf_page_png(data: bytes, page_number: int = 1, dpi: int = 150) -> bytes:
    """Rasterize one PDF page to PNG for the tagging UI's background image
    and for the print-time coordinate-mode renderer."""
    with fitz.open(stream=data, filetype="pdf") as doc:
        page = doc[max(0, page_number - 1)]
        pix = page.get_pixmap(dpi=dpi)
        return pix.tobytes("png")


def excel_sheet_names(data: bytes) -> list[str]:
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return wb.sheetnames
    finally:
        wb.close()


def excel_page_size_mm(data: bytes, sheet_name: str | None = None) -> tuple[int, int]:
    """Reads the sheet's own Page Setup (if the org's original file has one
    configured) -- reasonably accurate when set, falls back to A4."""
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        paper_map = {
            1: (216, 279), 5: (216, 356), 9: (210, 297), 8: (297, 420), 11: (148, 210),
        }
        w, h = paper_map.get(ws.page_setup.paperSize, (210, 297))
        if ws.page_setup.orientation == "landscape":
            w, h = h, w
        return w, h
    finally:
        wb.close()


def excel_sheet_grid(data: bytes, sheet_name: str | None = None, max_rows: int = 60, max_cols: int = 30) -> dict:
    """Renders a bounded window of a sheet as plain values + merged-cell
    spans, for the cell-mode tagging UI to draw as an HTML table. Values
    only (data_only=True) -- formulas resolve to their last-computed
    result, same as what a normal "open in Excel" would show at a glance.

    NOT read_only -- `merged_cells` isn't available on openpyxl's
    ReadOnlyWorksheet, and templates are small enough (capped at
    max_rows/max_cols) that loading the sheet fully is not a real cost."""
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=False, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        n_rows = min(ws.max_row or 1, max_rows)
        n_cols = min(ws.max_column or 1, max_cols)
        rows = []
        for r in range(1, n_rows + 1):
            row_vals = []
            for c in range(1, n_cols + 1):
                cell = ws.cell(row=r, column=c)
                row_vals.append("" if cell.value is None else str(cell.value))
            rows.append(row_vals)
        merges = [str(m) for m in ws.merged_cells.ranges]
        return {"sheet_name": ws.title, "rows": rows, "merges": merges,
                "n_rows": n_rows, "n_cols": n_cols}
    finally:
        wb.close()


# --- Field value resolution ---------------------------------------------------
def _fmt_date(d) -> str:
    return d.strftime("%d/%m/%Y") if d else ""


def _fmt_time(dt) -> str:
    return dt.strftime("%H:%M") if dt else ""


def resolve_text_value(db: Session, field: PrintTemplateField, ticket: Ticket,
                        verifier: "User | None" = None) -> str:
    """Resolves every non-image, non-mark field_key to its printable string.
    Image fields (signature.*, custom logo) and mark fields (*_mark) are
    handled separately by the caller -- this only covers plain text."""
    key = field.field_key
    if key == "custom_static":
        return field.custom_text or ""
    if key == "ticket.code":
        return ticket.code or ""
    if key == "ticket.title":
        return ticket.title or ""
    if key == "ticket.description":
        return ticket.description or ""
    if key == "ticket.category_text":
        return _CATEGORY_LABELS.get(ticket.category, ticket.category or "")
    if key == "ticket.priority_text":
        return Priority.LABELS.get(ticket.priority, ticket.priority or "")
    if key == "ticket.status_text":
        return _STATUS_LABELS.get(ticket.status, ticket.status or "")
    if key == "ticket.created_date":
        return _fmt_date(ticket.created_at)
    if key == "ticket.created_time":
        return _fmt_time(ticket.created_at)
    if key == "ticket.due_date":
        return _fmt_date(ticket.due_date)
    if key == "ticket.resolved_date":
        return _fmt_date(ticket.resolved_at)
    if key == "reporter.name":
        return ticket.reporter_name or ""
    if key == "reporter.department":
        return ticket.department or ""
    if key == "reporter.branch":
        return ticket.branch or ""
    if key == "reporter.contact":
        return ticket.reporter_contact or ""
    if key == "asset.type":
        return ticket.asset.asset_type if ticket.asset else ""
    if key == "asset.device_code":
        return ticket.asset.device_code if ticket.asset else ""
    if key == "asset.brand":
        return ticket.asset.brand if ticket.asset else ""
    if key == "asset.model":
        return ticket.asset.model if ticket.asset else ""
    if key == "asset.serial_number":
        return ticket.asset.serial_number if ticket.asset else ""
    if key == "iatf.root_cause":
        return ticket.root_cause or ""
    if key == "iatf.preventive_action":
        return ticket.preventive_action or ""
    if key == "iatf.spare_parts":
        return ticket.spare_parts or ""
    if key == "iatf.downtime":
        if ticket.downtime_minutes is None:
            return ""
        h, m = divmod(ticket.downtime_minutes, 60)
        return f"{h} ชั่วโมง {m} นาที"
    if key == "result.text":
        if not ticket.result:
            return ""
        option = db.query(TicketResultOption).filter(TicketResultOption.value == ticket.result).first()
        return option.name if option else TicketResult.LEGACY_LABELS.get(ticket.result, ticket.result)
    if key == "result.verified_by":
        # Always the live-resolved verifier's name (same account the
        # signature.verifier image field reads from) -- never the stale
        # Ticket.verified_by text column, so the printed name and the
        # printed signature can never disagree (see CLAUDE.md
        # "'ผู้ตรวจสอบ' — org-wide default + per-ticket override").
        return (verifier.full_name or verifier.username) if verifier else ""
    if key == "static.org_name":
        return runtime_config.app_name(db)
    if key == "static.print_date":
        return datetime.now().strftime("%d/%m/%Y")
    return ""


def resolve_mark_checked(field: PrintTemplateField, ticket: Ticket) -> bool:
    """For *_mark fields: only the box whose expected_value matches the
    ticket's live value gets drawn -- one physical checkbox = one value."""
    if field.field_key == "ticket.category_mark":
        return ticket.category == field.expected_value
    if field.field_key == "ticket.priority_mark":
        return ticket.priority == field.expected_value
    if field.field_key == "result.mark":
        return ticket.result == field.expected_value
    return False


def resolve_image_bytes(db: Session, field: PrintTemplateField, ticket: Ticket, verifier: "User | None") -> tuple[bytes, str] | None:
    """Returns (bytes, mime) for an image-type field, or None if there's
    nothing to show (e.g. assignee has no signature uploaded)."""
    if field.field_key == "signature.assignee":
        user = ticket.assignee
        if user and user.signature:
            return user.signature, user.signature_mime or "image/png"
        return None
    if field.field_key == "signature.verifier":
        if verifier and verifier.signature:
            return verifier.signature, verifier.signature_mime or "image/png"
        return None
    if field.field_key == "signature.org_logo":
        row = runtime_config.logo_row(db)
        if row and row.logo:
            return row.logo, row.logo_mime or "image/png"
        return None
    return None


IMAGE_FIELD_KEYS = {"signature.assignee", "signature.verifier", "signature.org_logo"}
MARK_FIELD_KEYS = {"ticket.category_mark", "ticket.priority_mark", "result.mark"}


def field_kind(field_key: str) -> str:
    if field_key in IMAGE_FIELD_KEYS:
        return "image"
    if field_key in MARK_FIELD_KEYS:
        return "mark"
    return "text"


def resolve_fields(db: Session, fields: list[PrintTemplateField], ticket: Ticket,
                    verifier: "User | None") -> list[dict]:
    """Resolves every field's live value against `ticket` -- shared by the
    print-time renderer and the editor's inline live-data preview, so the
    two can never show different content for the same field/ticket pair."""
    resolved = []
    for f in fields:
        kind = field_kind(f.field_key)
        item = {
            "id": f.id,
            "x_pct": f.x_pct / 10, "y_pct": f.y_pct / 10,
            "width_pct": f.width_pct / 10, "height_pct": f.height_pct / 10,
            "page_number": f.page_number, "kind": kind,
            "align": f.align, "font_size_pt": f.font_size_pt,
            "erase_background": f.erase_background,
        }
        if kind == "text":
            item["text"] = resolve_text_value(db, f, ticket, verifier)
        elif kind == "mark":
            item["checked"] = resolve_mark_checked(f, ticket)
        elif kind == "image":
            img = resolve_image_bytes(db, f, ticket, verifier)
            if img:
                item["image_data_uri"] = f"data:{img[1]};base64,{base64.b64encode(img[0]).decode()}"
        resolved.append(item)
    return resolved


# --- Excel fill (cell mode) ----------------------------------------------------
def fill_excel_template(db: Session, source_bytes: bytes, fields: list[PrintTemplateField],
                         ticket: Ticket, verifier) -> bytes:
    """Writes resolved values directly into the original workbook's cells
    and returns the filled file bytes -- keeps the org's own formatting,
    borders, and merged cells exactly as uploaded (no rasterization)."""
    wb = openpyxl.load_workbook(io.BytesIO(source_bytes))
    try:
        for f in fields:
            if not f.sheet_name or not f.cell_ref:
                continue
            ws = wb[f.sheet_name] if f.sheet_name in wb.sheetnames else wb.active
            kind = field_kind(f.field_key)
            if kind == "text":
                ws[f.cell_ref] = resolve_text_value(db, f, ticket, verifier)
            elif kind == "mark":
                ws[f.cell_ref] = "X" if resolve_mark_checked(f, ticket) else ""
            # Image fields inside an Excel cell (logo/signature) are
            # intentionally not embedded here -- openpyxl can anchor an
            # image to a cell, but exact-fit sizing against the org's
            # existing cell dimensions is unreliable across the sheet's own
            # column-width/row-height units. Left as a known gap.
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
    finally:
        wb.close()
