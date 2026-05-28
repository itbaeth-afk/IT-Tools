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
