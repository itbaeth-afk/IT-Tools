"""Break-glass CLI for when nobody can log into the web dashboard.

Run on the TrueNAS shell (or any host with DB access) when:
  * Every admin forgot their password AND the SMTP server is also dead
  * A new admin needs to be created from scratch on a fresh deployment
  * Lockout state needs to be cleared manually

Usage:

    # Reset an existing admin's password (creates the row if missing)
    python -m app.bootstrap_admin reset <username> <new-password>

    # Same as 'reset' but verbose
    python -m app.bootstrap_admin reset alice s3cret123 --role supervisor

    # Just clear lockouts on a user (don't change password)
    python -m app.bootstrap_admin unlock <username>

    # List active admin accounts
    python -m app.bootstrap_admin list

After `reset`, the user is forced to change the password on next login
(must_change_password=True) so the temporary one you set isn't permanent.
TOTP is NOT touched; if the user had TOTP enabled, it stays on (and they
need their authenticator to log in). To disable TOTP from the CLI use
`reset` with `--clear-totp`.

This CLI bypasses the web complexity rules — it's a break-glass, not a
self-service tool. Choose a strong temp password and rotate it on the
first web login.
"""
from __future__ import annotations

import argparse
import sys

from .auth import hash_password
from .database import SessionLocal
from .models import User, UserRole


def cmd_reset(args) -> int:
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == args.username).first()
        created = False
        if not user:
            user = User(
                username=args.username,
                password_hash="",       # set below
                full_name=args.full_name or args.username,
                role=args.role,
                is_active=True,
            )
            db.add(user)
            created = True
        user.password_hash = hash_password(args.password)
        user.must_change_password = True
        user.is_locked = False
        user.locked_until = None
        user.failed_attempts = 0
        user.is_active = True
        if args.clear_totp:
            user.totp_secret = None
            user.totp_enabled = False
        if args.role and args.role in UserRole.ALL:
            user.role = args.role
        db.commit()
        action = "created" if created else "reset"
        print(f"OK: {action} user '{user.username}' (role={user.role}, "
              f"must_change_password=True)")
        if args.clear_totp:
            print("    TOTP disabled.")
        return 0


def cmd_unlock(args) -> int:
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == args.username).first()
        if not user:
            print(f"ERR: user '{args.username}' not found", file=sys.stderr)
            return 1
        user.is_locked = False
        user.locked_until = None
        user.failed_attempts = 0
        db.commit()
        print(f"OK: cleared lockout for '{user.username}'")
        return 0


def cmd_list(_args) -> int:
    with SessionLocal() as db:
        users = (db.query(User)
                 .filter(User.is_active.is_(True))
                 .order_by(User.username).all())
        if not users:
            print("(no users)")
            return 0
        print(f"{'username':<20} {'role':<12} {'totp':<5} {'locked':<8}")
        for u in users:
            locked = "ADMIN" if u.is_locked else ("TIMED" if u.locked_until else "")
            print(f"{u.username:<20} {u.role:<12} "
                  f"{'on' if u.totp_enabled else '-':<5} {locked:<8}")
        return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m app.bootstrap_admin",
        description="Break-glass admin tool for IT-Tools",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("reset", help="Reset / create an admin password")
    r.add_argument("username")
    r.add_argument("password")
    r.add_argument("--full-name", default="")
    r.add_argument("--role", default=UserRole.ADMIN, choices=UserRole.ALL)
    r.add_argument("--clear-totp", action="store_true",
                   help="Also disable TOTP on the account")
    r.set_defaults(func=cmd_reset)

    u = sub.add_parser("unlock", help="Clear lockout state on a user")
    u.add_argument("username")
    u.set_defaults(func=cmd_unlock)

    l = sub.add_parser("list", help="List active users")
    l.set_defaults(func=cmd_list)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
