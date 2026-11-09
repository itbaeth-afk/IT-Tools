"""One-time fix for asset dates saved with a Buddhist-era year (e.g. 2569-10-21 stored as
the Gregorian year 2569). Collector builds before 5.2 formatted antivirus_expiry and
last_sync with the Windows regional format, so machines set to Thai sent Buddhist years.

    docker compose exec app python -m app.fix_buddhist_dates           # list only
    docker compose exec app python -m app.fix_buddhist_dates --apply   # list, then fix

Only these two columns are touched, and only values whose year is above 2400.
"""
import sys
from datetime import date, datetime

from .database import SessionLocal
from .models import Asset
from .util import to_gregorian_year

_FIELDS = (("antivirus_expiry", date(2400, 12, 31)), ("last_sync", datetime(2400, 12, 31, 23, 59, 59)))


def main(apply: bool) -> int:
    db = SessionLocal()
    changes = []
    for field, limit in _FIELDS:
        col = getattr(Asset, field)
        for a in db.query(Asset).filter(col > limit).order_by(Asset.id).all():
            old = getattr(a, field)
            changes.append((a, field, old, to_gregorian_year(old)))
    if not changes:
        print("No Buddhist-era dates found. Nothing to fix.")
        return 0
    print(f"{'id':>5}  {'device':<22} {'field':<17} {'stored':<20} -> new")
    for a, field, old, new in changes:
        name = a.device_code or a.pc_name or a.serial_number or "-"
        print(f"{a.id:>5}  {name[:22]:<22} {field:<17} {str(old):<20} -> {new}")
    print(f"\n{len(changes)} value(s) on {len({a.id for a, *_ in changes})} asset(s).")
    if not apply:
        print("List only. Run again with --apply to save these changes.")
        return 0
    for a, field, _old, new in changes:
        setattr(a, field, new)
    db.commit()
    print("Saved.")
    return 0


if __name__ == "__main__":
    sys.exit(main("--apply" in sys.argv[1:]))
