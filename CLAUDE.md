# CLAUDE.md

Instructions for AI assistants (Claude Code) working on this repo. The
human-facing intro is in `README.md`; this file is the codebase tour + the
"don't trip over the rake" notes.

## What this is

Self-hosted IT asset + repair-ticket platform for ~300-employee orgs. Three
surfaces share one SQLite/PostgreSQL DB:

```
Web dashboard (Jinja+Bootstrap)  ─┐
PowerShell collector (.exe)      ─┼─►  FastAPI backend (SQLAlchemy 2.0)
Telegram bot (long-polling)      ─┘
```

Migrated from a Google Sheets + Apps Script + AppSheet stack. The
`/exec` endpoint preserves the Apps Script contract so the collector
could be retargeted without rewriting it.

## Code map

| Path | What's in it |
|---|---|
| `platform/backend/app/main.py` | FastAPI app, startup hooks (bot worker, admin bootstrap) |
| `platform/backend/app/models.py` | SQLAlchemy models + string-constant "enums" (`AssetStatus`, `TicketStatus`, `NotificationKind`, `WebNotificationKind`, …) |
| `platform/backend/app/routers/web.py` | All the HTML routes the dashboard uses. Big file, organised by feature group |
| `platform/backend/app/routers/legacy.py` | The `/exec` endpoint the collector talks to (Apps Script-compatible) |
| `platform/backend/app/routers/auth_api.py` | `/api/auth/login` Bearer-token issuance (Phase B) |
| `platform/backend/app/assignment.py` | Round-robin / self-pull picker, `web_notify()` helper |
| `platform/backend/app/telegram_bot.py` | Long-polling worker, `/start /new /status …`, outbox dispatcher |
| `platform/backend/app/runtime_config.py` | DB-backed runtime settings (bot token, SMTP, app URL) |
| `platform/backend/app/templates/` | Jinja templates — one `base.html` + per-feature pages |
| `client/ITAssetSync.ps1` | Collector — Windows Forms WMI/CIM, posts to `/exec` |
| `client/build.ps1` | ps2exe wrapper. Bakes `config.json` into the binary |
| `server/AppsScript.gs` | Legacy Apps Script source, embedded into the .exe for reference |

## Authentication model

Two paths, both supported:

1. **Phase A (legacy):** `?token=<API_TOKEN>` in the query string. Static
   shared secret in `.env`. The collector falls back to this when no
   Bearer cache exists. Plan to retire once every `.exe` in the field
   has been rebuilt with login support.
2. **Phase B (current):** `Authorization: Bearer <jwt>`. User logs in
   via `/api/auth/login` (username + password → token + expiry).
   Token cached at `%LOCALAPPDATA%\ITAssetSync\session.json`.

The `/exec` endpoint checks Bearer first, then falls back to `?token=`.

## Asset lifecycle

```
collector submits ──► PENDING ──► admin approves in /assets/inbox ──► ACTIVE
                                            │
                                            ├─► stock_only checked ─► AVAILABLE
                                            │
                                            └─► reject ────────────► (deleted)
```

- **PENDING** rows show only in `/assets/inbox`, not `/assets`.
- Approving routes to ACTIVE (has employee) or AVAILABLE (no employee).
- Re-submitting the same serial with **different** employee data triggers
  the `ownership_conflict` error in `legacy._submit()` — admin must move
  or delete the row first.

## Employee linkage

`Employee.telegram_chat_id` is the **single source of truth** for
linking a Telegram user to an employee row. Workflow:

1. User runs the bot, types `/myid` → gets numeric chat ID
2. User enters that ID in the collector form → submits
3. Backend's `_resolve_employee()` matches by telegram_chat_id (priority
   1), then email, then name+department

Email-based bot registration was removed (some employees have no
corporate email). Bot's `/start` now just shows the Telegram ID + tells
the user to put it in the Collector or hand it to admin.

The `backfill()` function in `_resolve_employee()` **overwrites** Employee
fields when the collector supplies a non-empty value (collector is the
source of truth for self-service user data). Empty values never blank
out existing data.

## Notification model

Two parallel channels, mirrored:

- **`NotificationOutbox`** table → Telegram (bot worker drains every
  ~25s in `_drain_outbox()`).
- **`Notification`** table → web bell (rendered in `_topbar.html`).

When admin notifications fire (new ticket, asset pending), both
channels get the same text. See `_enqueue_new_ticket_admin_pings()`.

Web `Notification.link` is followed automatically when the bell row
is clicked → user lands on the relevant page.

## UI text conventions

Set by the user in P0-P3 reviews (commit `27ea7ca`):

- **Formal-but-readable Thai** — not bureaucratic. "บันทึก" not "save",
  "อนุมัติ" not "ตกลง".
- **No raw enum values** in UI ("Pending", "high", "Available"). Use the
  STATUS_LABELS / PRIORITY_LABELS / etc. translation maps.
- **No internal terminology** ("Round-robin", "Self-pull", "F-IT-01",
  "/assets/inbox", "chat ID"). Translate to user-friendly Thai.
- **No specific examples** in placeholders ("smtp.gmail.com",
  "me@example.com", "เมาส์ Logitech M-185") — use neutral wording.
- **No operational details** (rate-limit thresholds, race-condition
  language). Tell the user *what to do*, not *why it failed internally*.

Exception: paper-form designations on the printable F-IT-01 ticket
must match the original (Doc No., Effective Date, Rev., "Break Down",
the 4 category labels).

## Code conventions

- **Comments**: only WHY, not WHAT. No "used by X" / "fixed in #123" /
  "Phase B logic" trail comments. If removing the comment wouldn't
  confuse a reader, don't write it.
- **No backwards-compat shims**. When a feature is replaced, delete
  the old code. Don't leave `# deprecated, kept for migration` paths.
- **No defensive try/except** around impossible cases. Trust the
  framework. Validate at boundaries only.
- **Templates**: extend `base.html`, drop into `{% block content %}`.
  Modals use Bootstrap 5 `data-bs-toggle` + listen for `show.bs.modal`
  (the inline `<script>` parses before bootstrap.bundle loads, so
  `new bootstrap.Modal()` ReferenceErrors).

## PowerShell quirks (collector)

- Source file is **UTF-8 with BOM** — required for PS 5.1 to read the
  Thai strings correctly (cp874 mojibake otherwise).
- `pwsh` is not always present. Use `powershell.exe` for build scripts.
- `Get-PackageProvider -Name NuGet` needs `Install-PackageProvider
  -Scope CurrentUser` first on fresh machines (admin not required).
- `ps2exe` v1.0.18, installed via `Install-Module ps2exe -Scope
  CurrentUser`. `build.ps1` handles this.
- The collector's `config.json` is baked into the `.exe` at build time.
  Users can override `webAppUrl` at runtime via the Server Setup
  dialog (persisted to `%LOCALAPPDATA%\ITAssetSync\server.json`); the
  token stays from the baked config.

## Common tasks

**Add a route**: drop a function in `routers/web.py` (or `legacy.py` /
`auth_api.py` if appropriate). Decorate with `@router.get(...)`. Most
routes return `templates.TemplateResponse(...)` with a `ctx(...)`
context dict.

**Add a flash message**: `return flash(redirect_url, "ข้อความ",
"success"|"warning"|"danger")`. Reads as `?msg=…&kind=…` in the URL,
rendered globally by `base.html`.

**Add a model field**: edit `models.py`, then add to
`legacy.FIELD_MAP` if the collector should round-trip it, and to
`_asset_to_legacy_dict` for the GET path. No migrations system —
SQLite auto-recreates on startup if you delete `itasset.db`, but
prod runs against persistent volume so add the column carefully.

**Add a bot command**: hook in `telegram_bot._dispatch()` (the
`if cmd.startswith("/...")` chain). Reply via `send(token,
chat_id, text)`. State across messages goes in `_chat_state[chat_id]`.

**Add a web notification**: `web_notify(db, user_id, kind, title=…,
body=…, link=…)`. Kinds live in `WebNotificationKind.ALL`.

## Things to NOT do

- Don't add backwards-compat shims when refactoring.
- Don't add `try/except` blocks "just in case" — let exceptions
  propagate to the error handler in `main.py`.
- Don't write code comments that describe what the next line does.
- Don't introduce ORM relationships unless the access pattern needs
  them. Most code uses explicit queries.
- Don't expose internal field names / enums / status codes in
  user-facing text — see "UI text conventions" above.
- Don't commit `client/ITAssetSync.exe` — it's gitignored.
- Don't commit `.env` — never. Use `.env.example` for templates.
- Don't skip git hooks (`--no-verify`) without explicit user request.

## Useful one-liners

```powershell
# Reset admin password
.venv\Scripts\python.exe -c "from app.database import SessionLocal; \
from app.models import User; from app.auth import hash_password; \
db=SessionLocal(); u=db.query(User).filter(User.username=='admin').one(); \
u.password_hash=hash_password('admin'); u.locked_until=None; \
u.failed_attempts=0; db.commit(); print('reset')"

# Verify Telegram bot token
.venv\Scripts\python.exe check_bot.py

# Re-run failed update via /dispatch
.venv\Scripts\python.exe debug_dispatch.py

# Build collector .exe
powershell -ExecutionPolicy Bypass -File client\build.ps1

# Run backend (no access log keeps the terminal clean for tail-debugging)
cd platform\backend
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --no-access-log
```
