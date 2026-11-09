"""Small parsing/formatting helpers shared across routers and the importer."""
import re
from datetime import date, datetime

from sqlalchemy.orm import Session

# Thai (Buddhist-era) month names -> month number, for parsing the spreadsheet.
_TH_MONTHS = {
    "มกราคม": 1, "กุมภาพันธ์": 2, "มีนาคม": 3, "เมษายน": 4,
    "พฤษภาคม": 5, "มิถุนายน": 6, "กรกฎาคม": 7, "สิงหาคม": 8,
    "กันยายน": 9, "ตุลาคม": 10, "พฤศจิกายน": 11, "ธันวาคม": 12,
}


def parse_date(value) -> date | None:
    """Parse a date from many shapes: date/datetime objects, ISO, dd/MM/yyyy,
    and Thai 'D MMMM 25xx' (Buddhist era). Returns None if unparseable."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s or s.upper() in ("N/A", "NA", "-"):
        return None
    # Thai "28 เมษายน 2568"
    m = re.match(r"(\d{1,2})\s+([฀-๿]+)\s+(\d{4})", s)
    if m:
        day, mon, year = int(m.group(1)), m.group(2), int(m.group(3))
        if mon in _TH_MONTHS:
            if year > 2400:        # Buddhist era -> Gregorian
                year -= 543
            try:
                return date(year, _TH_MONTHS[mon], day)
            except ValueError:
                return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    s = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    d = parse_date(s)
    return datetime(d.year, d.month, d.day) if d else None


def to_gregorian_year(value):
    """Shift a Buddhist-era year (> 2400) back 543 years, for a 'yyyy-...' string or a
    date/datetime. Collector builds before 5.2 formatted dates with the Windows regional
    format, so a machine set to Thai sent e.g. 2569-10-21 for 2026-10-21. Strings are
    fixed before parsing because a Buddhist 29 Feb (e.g. 2567-02-29) isn't a valid date
    in the Gregorian year 2567. Anything else is returned as is."""
    if isinstance(value, str):
        m = re.match(r"\s*(\d{4})(.*)", value, re.S)
        if m and int(m.group(1)) > 2400:
            return f"{int(m.group(1)) - 543}{m.group(2)}"
        return value
    if value is None or value.year <= 2400:
        return value
    try:
        return value.replace(year=value.year - 543)
    except ValueError:
        return None


def parse_storage(value: str | None) -> tuple[str | None, str | None]:
    """'SSD 512 GB' -> ('SSD', '512 GB'); 'Disk 931 GB' -> ('HDD', '931 GB')."""
    if not value:
        return None, None
    s = str(value).strip()
    m = re.match(r"(?i)(SSD|HDD|NVMe|SATA|Disk)\s*(.*)", s)
    if not m:
        return None, s or None
    kind = m.group(1).upper()
    if kind == "DISK":
        kind = "HDD"
    return kind, (m.group(2).strip() or None)


def to_int(value) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return None


def gen_ticket_code(db: Session, prefix: str = "RT") -> str:
    """RT-2026-0001, increasing per calendar year."""
    from .models import Ticket  # local import to avoid a cycle

    year = datetime.now().year
    like = f"{prefix}-{year}-%"
    last = (
        db.query(Ticket.code)
        .filter(Ticket.code.like(like))
        .order_by(Ticket.code.desc())
        .first()
    )
    seq = 1
    if last and last[0]:
        try:
            seq = int(last[0].rsplit("-", 1)[1]) + 1
        except (ValueError, IndexError):
            seq = 1
    return f"{prefix}-{year}-{seq:04d}"


# --- Asset audit log helpers -----------------------------------------------
# Fields whose changes are worth recording in AssetHistory. Person info
# (name / department / email / phone) is no longer on Asset itself; it lives
# on the linked Employee row. We only need to track when employee_id flips
# (i.e. who currently holds the device).
_AUDITED_FIELDS = ("employee_id", "status", "antivirus_expiry", "antivirus")


def asset_snapshot(asset) -> dict:
    """Capture the audited fields *before* changes are applied so that
    log_asset_changes() can diff them afterwards."""
    return {f: getattr(asset, f) for f in _AUDITED_FIELDS}


def _employee_name(db: Session, employee_id) -> str | None:
    if not employee_id:
        return None
    from .models import Employee   # local import to avoid cycle
    e = db.get(Employee, employee_id)
    return (e.name if e else None)


def log_asset_changes(
    db: Session,
    asset,
    before: dict | None,
    actor: str,
    *,
    extra_note: str | None = None,
) -> None:
    """Append AssetHistory rows for noteworthy changes. Caller commits.

    `before=None` means this is a fresh asset; we log one CREATED row plus
    an initial ASSIGNMENT if employee_id is already set. Otherwise we diff
    each audited field and emit one row per real change.

    AV renewals are special: we only count it as a renewal when expiry
    moves *forward* (or is set for the first time), and we bump
    `asset.antivirus_renewal_count` so the asset detail page can show
    "ต่ออายุไปแล้ว N ครั้ง" without re-counting AssetHistory each request.

    `extra_note` (optional) gets attached to the assignment event when
    set -- used by the "Release" button so IT can record the reason for
    handing the device back.
    """
    from .models import AssetEventType, AssetHistory  # local import

    def add(type_, summary, note=None):
        db.add(AssetHistory(asset_id=asset.id, type=type_,
                            summary=summary, note=note, actor=actor))

    if before is None:
        label = asset.pc_name or asset.serial_number or asset.device_code or f"#{asset.id}"
        add(AssetEventType.CREATED, f"สร้างอุปกรณ์: {label}")
        if asset.employee_id:
            name = _employee_name(db, asset.employee_id) or f"#{asset.employee_id}"
            add(AssetEventType.ASSIGNMENT, f"มอบหมาย: (ว่าง) → {name}",
                note=extra_note)
        if asset.antivirus_expiry:
            asset.antivirus_renewal_count = (asset.antivirus_renewal_count or 0) + 1
            add(AssetEventType.AV_RENEWAL,
                f"ตั้งวันหมดอายุ AV: {asset.antivirus_expiry} "
                f"(ครั้งที่ {asset.antivirus_renewal_count})")
        return

    # employee_id -- assignment / release / transfer
    old_eid = before.get("employee_id")
    new_eid = asset.employee_id
    if old_eid != new_eid:
        old_name = _employee_name(db, old_eid) or "(ว่าง)"
        new_name = _employee_name(db, new_eid) or "(ว่าง)"
        add(AssetEventType.ASSIGNMENT, f"มอบหมาย: {old_name} → {new_name}",
            note=extra_note)

    # status
    old_s = before.get("status") or ""
    new_s = asset.status or ""
    if old_s != new_s:
        add(AssetEventType.STATUS_CHANGE, f"สถานะ: {old_s or '?'} → {new_s or '?'}")

    # antivirus_expiry — count as renewal only when expiry moves forward
    old_av = before.get("antivirus_expiry")
    new_av = asset.antivirus_expiry
    if old_av != new_av:
        is_renewal = bool(new_av) and (not old_av or new_av > old_av)
        if is_renewal:
            asset.antivirus_renewal_count = (asset.antivirus_renewal_count or 0) + 1
            add(AssetEventType.AV_RENEWAL,
                f"ต่ออายุ AV: {old_av or '(ไม่เคยตั้ง)'} → {new_av} "
                f"(ครั้งที่ {asset.antivirus_renewal_count})")
