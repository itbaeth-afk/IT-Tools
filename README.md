# IT-Tools

Internal IT asset management + repair-ticket platform for ~300-employee orgs.
Self-hosted on TrueNAS SCALE. Replaces a legacy Google Sheets + AppSheet
workflow.

Three surfaces share one database:

```
                 ┌──────────────────┐
  Web dashboard ─┤  FastAPI backend ├─ PowerShell collector (.exe on USB)
                 │  SQLite by default│
  Telegram bot ──┤  PostgreSQL ready │
                 └──────────────────┘
```

## Components

| Component | Path | Purpose |
|---|---|---|
| **Web dashboard** | `platform/backend/app/templates/` | Jinja2 + Bootstrap 5 — IT admin's daily driver. Triage queue, asset inventory, settings |
| **REST + legacy `/exec`** | `platform/backend/app/routers/` | FastAPI + SQLAlchemy 2.0. `/exec` is Apps-Script-compatible for backward compat |
| **PowerShell collector** | `client/ITAssetSync.ps1` | Single `.exe` (built via `ps2exe`). Reads PC hardware via WMI/CIM, posts to backend |
| **Telegram bot** | `platform/backend/app/telegram_bot.py` | Long-polling worker. End-users submit tickets via 3-step flow (category → asset → description). Status notifications via outbox table |

## Quick start (dev)

```bash
cd platform/backend
python -m venv .venv
.venv/Scripts/activate.ps1   # Windows
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --no-access-log
```

Open <http://127.0.0.1:8765>. Default login `admin / admin` (forces password
change on first login).

## Production deploy (TrueNAS SCALE)

The backend ships a `Dockerfile`. Run as a Custom App on TrueNAS or use
`docker-compose`:

```bash
docker compose up -d
```

The `docker-compose.yml` mounts a SQLite volume at `/data/itasset.db` and
binds port 8765. Set these env vars (or use `.env`):

| Variable | Default | Purpose |
|---|---|---|
| `API_TOKEN` | (empty) | Legacy `?token=` for old `.exe` builds. Leave empty to enforce Bearer auth |
| `SESSION_SECRET` | random | Session cookie HMAC key — set to a long random string in production |
| `SMTP_HOST` etc. | (empty) | For password-reset emails. Web-only feature |
| `TELEGRAM_BOT_TOKEN` | (empty) | Bot worker auto-starts when set; can also configure via Settings → ระบบ |

Behind a reverse proxy (Caddy / Nginx) set `X-Forwarded-For` and
`X-Forwarded-Proto`.

## PowerShell collector

```bash
cd client
# 1. Edit config.json → webAppUrl points at https://<server>/exec
# 2. Build:
pwsh -ExecutionPolicy Bypass -File .\build.ps1
# 3. Distribute ITAssetSync.exe (single file, no config needed at runtime)
```

The collector opens a login dialog on first run (Phase B — Bearer auth tied
to a User row). Token cached in `%LOCALAPPDATA%\ITAssetSync\session.json`.
On 401 the cache is cleared and re-login is required.

To enable per-user auth, leave `API_TOKEN` empty in the backend `.env` —
the legacy static-token path then refuses requests.

## Telegram bot

Set the bot token in Settings → ระบบ (or `TELEGRAM_BOT_TOKEN` env). The
worker starts automatically and:

- `/start` registers the chat to an Employee row by email
- `/new` walks through F-IT-01: category → asset → description
- `/status` lists the user's tickets with inline drill-down buttons
- Status changes on the web side enqueue notifications to the reporter

Notifications are decoupled via `NotificationOutbox` — web actions never
block on Telegram reachability; the worker drains at its own pace with
retry (cap 5 attempts).

## Data model

Five core tables drive the system:

- `users` — IT admins + supervisors. Password (bcrypt) + lockout +
  optional TOTP. Web auth.
- `employees` — End users. Owns assets, files tickets. Linked to Telegram
  by `telegram_chat_id`.
- `assets` — Hardware inventory. PowerShell collector writes here. Status
  flows: PENDING (collector new) → ACTIVE/AVAILABLE (admin approves) →
  REPAIR/SPARE/INACTIVE/RETIRED
- `tickets` — Repair work. F-IT-01 form fields. 3-status enum: STALLED /
  WORKING / DONE
- `api_tokens` — Per-user Bearer tokens for the `.exe`. SHA-256 hash
  stored, never raw

## Project conventions

- Thai-first UI; Sarabun font; light theme only
- All admin-facing pages session-protected via cookie middleware
- `/exec` and `/api/*` are stateless (Bearer or legacy `?token=`)
- `.ps1` files with Thai content must be saved UTF-8 with BOM (PS 5.1
  locale quirk)
- Commit messages with Thai: `git commit -F file.txt` (heredoc fails
  outside PowerShell)
- Critique snapshots in `.impeccable/critique/` track UX iteration over
  time — see commit history for context per page

## Test scripts

`platform/backend/tests/` contains standalone Python test scripts
(no pytest dependency — run with `.venv/Scripts/python.exe tests/<name>.py`):

| Test | Coverage |
|---|---|
| `test_bot_status_notifications.py` | Telegram bot enqueue → drain → render → retry |
| `test_employees_import.py` | xlsx bulk import: happy path / dedupe / Thai headers |
| `test_api_auth_bearer.py` | Phase B Bearer auth + dual-path /exec |

## Critique trail

The repo has been iteratively improved via `/impeccable critique` — see
`.impeccable/critique/` for per-page snapshots:

| Surface | Latest score |
|---|---|
| `ticket_new.html` | 40/40 (R4) |
| `tickets_list.html` | 20→30+ expected after page 1/3 backlog |
| `assets_inbox.html` | 23→32+ expected after page 2/3 backlog |
| `dashboard.html` | 24→32+ expected after page 3/3 backlog |

## Recovery / rollback

Git tags mark checkpoints. To roll back:

```bash
git reset --hard checkpoint-2026-06-05-40-40
```

See `MEMORY.md` (Claude session memory) for current-state snapshots and
phase-plan history.
