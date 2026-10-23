# Employee QR login & Staff role

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Employee self-service login (QR)

Lets a regular employee (no `User` account, no password) log in from
`/login-qr` ("Smart Login") to reach **only** the ticket-creation page —
no sidebar, no other route reachable. Deliberately does not extend to
admins/supervisors: an admin's Telegram account being borrowed/compromised
must never grant dashboard access on its own, so `User` accounts always
still require password (+2FA if enabled) — this was a explicit tradeoff
decision, not an oversight. See "Things to NOT do" for the exact rule.

**Flow** (reuses the existing bot + `Employee.telegram_chat_id` link,
no new auth mechanism):
1. `GET /login-qr` generates a random single-use token (`LoginQrToken`,
   same "store only the SHA-256 hash" precedent as `PasswordResetToken`),
   renders it as a QR code (segno, same inline-SVG pattern as
   `/totp-setup`) encoding a Telegram deep-link:
   `t.me/<bot username>?start=<raw token>`.
2. Employee scans with their phone → opens Telegram → sends
   `/start <token>` to the bot automatically. Telegram appends the
   deep-link payload as a second space-separated argument on the same
   `/start` message — `_dispatch()` in `telegram_bot.py` branches on
   `len(parts) > 1` to tell this apart from an ordinary `/start` first
   contact.
3. `handle_start_with_token()` resolves the *scanning device's* chat_id
   against the pending token (`auth.confirm_login_qr_token()`) and
   replies success/failure in Telegram — it never knows or cares who the
   token belongs to, only that this specific chat_id confirmed it.
4. Meanwhile the browser tab that generated the QR polls
   `GET /login-qr/status?token=...` every ~2s. Once confirmed, that route:
   - chat_id matches a `User` (admin/supervisor) → `{"status": "admin"}`,
     **not logged in**, left unconsumed (expires naturally) — the
     frontend just tells them to use the normal password form.
   - chat_id matches an `Employee` → consumes the token, sets
     `session["employee_session"] = True` + `employee_id` +
     `employee_name`, returns a redirect to `/tickets/new`.
   - matches neither → `{"status": "unregistered"}`.
5. `AuthGuardMiddleware` (`main.py`) checks `employee_session` **before**
   the normal `session["user"]` check (an employee session never sets
   `user`) and allow-lists exactly `/tickets/new` + `/logout` — anything
   else redirects back to `/tickets/new`. Same idle-timeout policy as a
   real session, just redirecting to `/login-qr` instead of `/login`.
6. `base.html` renders a third, minimal layout for `employee_session`
   (top strip with the employee's name + logout, no sidebar) instead of
   either the full authenticated layout or the guest block — it reuses
   ticket_new.html's own `content` block verbatim via `{{ self.content() }}`
   rather than duplicating a template.
7. `ticket_new_form()`/`ticket_new_submit()`: reporter identity is
   **always re-derived from the session's `Employee` row**, never trusted
   from the submitted form — the visible "ผู้แจ้ง" input is `disabled`
   (display only) and the actual hidden `reporter_name`/
   `reporter_employee_id` fields get overwritten server-side from
   `session["employee_id"]` regardless of what a tampered request sends.
   This is the actual security boundary, not the `disabled` HTML attribute
   (which a modified request can trivially ignore). The employee's own
   assets are rendered straight into the "อุปกรณ์ที่มีปัญหา" `<select>` at
   render time (no "pick a reporter first" step exists in this flow to
   trigger the normal `/api/employees/{id}/assets` fetch) — same label
   format as that endpoint, kept in sync by hand since there's no shared
   helper. Free-text "อื่น ๆ (ระบุเอง)" device entry still works, same as
   the admin form. **On submit, the session is cleared and the browser is
   sent back to a login page — never to `/tickets/{id}`** (an
   admin-facing page outside the allow-list) and never to a blank,
   still-logged-in `/tickets/new` either — see "Staff role" above for why
   (this is very often a shared/walk-up device, and the next person
   shouldn't inherit the previous one's session). Which login page it
   goes back to is resolved by `_employee_login_path(request)` — `/login`
   for a Staff (password) session, `/login-qr` for a QR session — read
   from the `login_via` session key *before* `request.session.clear()`.
8. AI Mode's similar-cases panel never renders for an employee session —
   it's an admin/supervisor triage aid and would otherwise leak other
   people's ticket history to a random employee.

**A Staff account (`UserRole.STAFF`, see "Staff role" below) is a
password-login alternative to this exact flow** — same
`employee_session` session shape, same allow-list, same logout-after-
submit behavior, just entered via `/login` with real credentials instead
of scanning a QR. `login_qr_status()` sets `session["login_via"] = "qr"`
alongside `employee_session`; `_grant_staff_session()` sets `"staff"`.

**Config**: `runtime_config.KEY_TELEGRAM_BOT_USERNAME` (Settings → ระบบ,
next to the bot token) — the bot's own `@username`, needed to build the
deep-link. Not derivable from the token without an extra live
`getMe` API call, so it's a plain admin-entered field.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
CREATE TABLE IF NOT EXISTS login_qr_tokens (
  id SERIAL PRIMARY KEY,
  token_hash VARCHAR(64) NOT NULL UNIQUE,
  expires_at TIMESTAMP NOT NULL,
  confirmed_at TIMESTAMP,
  confirmed_chat_id VARCHAR(50),
  consumed_at TIMESTAMP,
  created_at TIMESTAMP DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_login_qr_tokens_token_hash ON login_qr_tokens (token_hash);
CREATE INDEX IF NOT EXISTS ix_login_qr_tokens_expires_at ON login_qr_tokens (expires_at);
"
```
(`Base.metadata.create_all()` will actually create this table
automatically on next app boot since it's a plain table with no
Postgres-specific type — this block is only useful if you want it to
exist before that, e.g. to run the app briefly to confirm the route
works. Unlike the AI Mode `ticket_knowledge.embedding` column, there is
no `create_all()` ordering hazard here.)

## Staff role (password-login alternative to QR "Smart Login")

`UserRole.STAFF = "staff"` — a real `User` account (username + password,
managed from `/settings?tab=staff` like any other) that, on login, is
granted the **exact same restricted session** the QR "Smart Login" flow
already grants an employee (`session["employee_session"] = True` +
`employee_id` + `employee_name`) instead of a normal admin/supervisor
session. Confirmed explicitly with the user: this is not a new
permission tier with its own rules — it's the *same* thing as the QR
flow, just for an employee who has real login credentials instead of a
phone to scan a QR with. Because of that, `AuthGuardMiddleware`'s
existing `employee_session` allow-list (`/tickets/new` + `/logout`
only) needed **zero changes** — a Staff login is indistinguishable from
a QR login to every route that already checks `employee_session`.

- **`UserRole.STAFF` is deliberately excluded from `UserRole.ALL`**
  (`= (SUPERVISOR, ADMIN)`, unchanged) — that constant feeds every
  "real IT staff" query (`assignment.py`'s round-robin eligibility, the
  dashboard workload widget, `/tickets`'s assignee filter,
  `ticket_detail`'s "มอบหมาย" picker). A Staff account must never be
  assignable a ticket or counted in anyone's workload. UI role-pickers
  (the add/edit user forms) instead loop over the new
  **`UserRole.SELECTABLE = (SUPERVISOR, ADMIN, STAFF)`** — every
  assignment/eligibility query staying on `ALL` is what keeps Staff out
  of those without touching a single one of them.
- **`User.employee_id`** (nullable FK → `employees.id`) — only
  meaningful when `role == STAFF`; links the login to the Employee
  identity `ticket_new` should file the ticket under. **Required at
  creation/edit time whenever role is set to Staff** — both
  `users_new()` and `users_set_basic()` reject the save with "กรุณาเลือก
  พนักงานที่ผูกกับบัญชีนี้" if `employee_id` is missing or doesn't
  resolve to a real `Employee` row. The "ตำแหน่ง" `<select>` in both the
  add-user modal and each row's edit modal carries
  `data-role-select data-staff-emp-target="<id of the employee-picker
  wrapper>"`; a small script in `settings.html` shows/hides that wrapper
  on `change` (and once on load) — see `staffEmpWrap-{{ u.id }}` /
  `newUserStaffEmpWrap`. The picker itself is a plain `<select>` over
  `staff_employee_options` (= `_employees_for_picker(db)`, the same
  active-employees list `asset_detail.html`'s transfer modal already
  uses), not a search/typeahead — consistent with every other admin
  `<select>` picker in this app.
- **Never a full session, never TOTP, never `must_change_password`** —
  `login_submit()` branches on `result.user.role == UserRole.STAFF`
  *before* the `result.totp_required` check and calls
  `_grant_staff_session()` instead of `_grant_full_session()`. A Staff
  account with no (or a deleted) linked employee is refused at login
  with an actionable Thai message rather than being granted a session
  that immediately dead-ends behind the `employee_session` allow-list.
  `users_new()` also **forces `must_change_password = False`** for this
  role regardless of the "บังคับให้เปลี่ยนรหัสผ่าน..." checkbox — that
  flow redirects to `/change-password`, which isn't in the
  `employee_session` allow-list, so honoring the checkbox would strand
  the account on its very first login.
- **`login_via` session key** (`"staff"` or `"qr"`, set at the moment
  each flow grants its session) is what lets the shared logout-after-
  submit code in `ticket_new_submit()` — and the "employee row was
  deleted/deactivated mid-session" guards in both `ticket_new_form()`
  and `ticket_new_submit()` — send a Staff session back to `/login` and
  a QR session back to `/login-qr`, via one shared helper,
  `_employee_login_path(request)`. **Must be read before
  `request.session.clear()`** — the helper's own doc comment says so;
  clearing first would always fall back to the QR-flow default.
- **Role badge**: `settings.html`'s staff table renders Staff as
  `bg-secondary` (grey) — a third, neutral color distinct from Manager's
  `bg-primary` (blue) and Admin's `bg-warning` (yellow). The "ใช้ลายเซ็น"
  column already only renders for `u.role == 'supervisor'`, so a Staff
  row correctly falls into its existing "—" branch with no extra code.

DB migration (run once on each environment upgrading from before this
role existed):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE users ADD COLUMN IF NOT EXISTS employee_id INTEGER REFERENCES employees(id);
"
```

### "เพิ่มเจ้าหน้าที่ดูแลระบบ" (add-user modal) — browser autofill fix

Real reported bug: opening the "เพิ่มเจ้าหน้าที่ดูแลระบบ" modal showed the
**User ID** field pre-filled with `admin` and the password field
pre-filled with dots — both highlighted the way Chrome highlights its
own autofill, not a placeholder baked into the template. Root cause:
Chrome's password-manager heuristic treats *any* `<form>` containing a
plain text input followed by a `type="password"` input as a login form
and offers to autofill a saved credential into it, regardless of what
the form is actually for — this form has exactly that shape (`username`
+ `password` + `confirm_password`), so it was being silently
autocompleted with whatever credential the browser had saved for this
site. `employees.html`'s "เพิ่มพนักงาน" modal never had this problem
because it has no password field at all — nothing about it looks like a
login form to the browser.

Fixed by adding `autocomplete="off"` to every plain text field in this
modal (`username`, `full_name`, `email`, `telegram_chat_id`) and
`autocomplete="new-password"` to both password fields — the
well-supported convention for "this is a new credential, not a login,
don't offer a saved one." **This is a different form than `login.html`**
and doesn't conflict with that page's own documented rule (see "จดจำ ID"
under "Branding") — `login.html` is a genuine login form and must keep
relying on the browser's native autocomplete; this is an admin form that
happens to collect a new password, where suppressing autofill is
exactly correct.
