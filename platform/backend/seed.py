"""Seed the database with a couple of demo staff so the dashboard isn't empty.

Run after the schema exists (the app creates it on startup). Idempotent —
re-running won't create duplicates.
"""
from app.database import Base, SessionLocal, engine
from app.models import AssignmentMode, Role, Setting, Staff

DEFAULT_STAFF = [
    ("ผู้จัดการ IT (ตัวอย่าง)", Role.SUPERVISOR),
    ("ช่าง A", Role.ADMIN),
    ("ช่าง B", Role.ADMIN),
]


def main() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        for name, role in DEFAULT_STAFF:
            if not db.query(Staff).filter(Staff.name == name).first():
                db.add(Staff(name=name, role=role))
        if not db.get(Setting, "assignment_mode"):
            db.add(Setting(key="assignment_mode", value=AssignmentMode.SELF_PULL))
        db.commit()
        print("seeded staff:", [s.name for s in db.query(Staff).all()])
    finally:
        db.close()


if __name__ == "__main__":
    main()
