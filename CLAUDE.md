# CLAUDE.md

Instructions for AI assistants (Claude Code) working on this repo. The
human-facing intro is in `README.md`. This file holds the codebase tour and the
rules that apply everywhere. **Feature-by-feature detail — design decisions,
past production bugs, migrations, test notes — lives in `docs/dev-notes/`.**
Read the matching note before changing a feature (see "Dev notes index").

## Dev notes index

Open the note for the area you're touching before editing it. A quoted section
name elsewhere ("see X") is a `## X` heading in one of these files — find it
with `grep -rn "## X" docs/dev-notes`.

| Area | File |
|---|---|
| Login, sessions, password change, lockout, TOTP + recovery codes, server-authenticity signing | `docs/dev-notes/auth-security.md` |
| Employee QR "Smart Login" and the Staff role | `docs/dev-notes/self-service-login.md` |
| Asset lifecycle, employee linkage + dedupe rules, asset tags, asset types, AV renewal, branches, Excel exports, filter-preserving redirects | `docs/dev-notes/assets-employees.md` |
| Bell + Telegram notifications | `docs/dev-notes/notifications.md` |
| Repair tickets: IATF fields, result options, resolve form, resolution log, verifier/signatures, assignment, permissions | `docs/dev-notes/tickets.md` |
| Telegram bot `/new` flow, due-date picker, priorities | `docs/dev-notes/telegram-bot.md` |
| `/reports/tickets`, dashboard charts | `docs/dev-notes/reports-dashboard.md` |
| IT-equipment stock (items, receive / issue-loan / return documents, Stock คงคลัง, masters, print) + old consumables notes | `docs/dev-notes/stock-consumables.md` |
| Data purge, DB backup/restore, full system reset | `docs/dev-notes/data-admin.md` |
| AI Mode (similar cases, pgvector, Excel import) | `docs/dev-notes/ai-mode.md` |
| Print Template Designer | `docs/dev-notes/print-templates.md` |
| Endpoint Control — backend side (`/api/endpoint/*`, websocket, log pulls) | `docs/dev-notes/endpoint-control.md` |
| Endpoint Smart Guard — Electron dashboard, System Info, Windows Setting, auto-sync, installer | `docs/dev-notes/endpoint-smart-guard.md` |
| PowerShell collector `ITAssetSync.ps1` (quirks, Windows Config dialog, WPF UI) | `docs/dev-notes/collector-powershell.md` |
| Remote Support (RustDesk server, signed config, `/remote-support`, update button, installer) | `docs/dev-notes/remote-support.md` |
| Web UI: theme, text conventions, popovers, modal validation, tables, branding | `docs/dev-notes/web-ui.md` |
| Full "Things to NOT do" list (every rule with its reason) | `docs/dev-notes/things-not-to-do.md` |

**Keeping docs in order:** when a feature changes, update its note in
`docs/dev-notes/`, not this file. Edit outdated text in place (or mark it
"Superseded" with the date) instead of appending a contradicting section. A
decision confirmed in conversation isn't durable until it's written into the
matching note. Add a line to this file only for a rule that applies across the
whole codebase.

## Critical rules (short form — reasons in `docs/dev-notes/things-not-to-do.md`)

**Deploy & data**
- After Python changes on the server run `docker compose up -d --build app`;
  `restart` alone does not pick up new code (the image is baked).
- Keep both Postgres and MySQL code paths working (MySQL is the rollback). No
  `nullslast()` — use `_nulls_last()`. Keep both DB clients/drivers in the image.
- Never commit `.env`, `client/config.json`, `client/output/*.exe`, or
  `.agents/skills`. Never skip git hooks unless asked.
- Before any hard delete, check every FK pointing at the row (Postgres has no
  `ON DELETE`). A new FK to `tickets.id` must be handled in all three
  ticket-deleting sites: `data_purge_execute()`, `settings_full_reset()`, and
  the daily auto-purge in `main.py`.
- Uploaded files (signatures, logos, fonts, images, exports) go in the DB as
  `_BigBinary`, never on the container disk and never bare `LargeBinary`.
- Stock quantities change only through `stock_service.save_document()` /
  `revert_document()`.
  Borrow vs issue comes from `Consumable.requires_return`, never a per-line flag.
- Wrap every xlsx cell value in `_xlsx_safe()`.

**Backend patterns**
- Modal forms re-render with `form_error()` and inline errors; don't redirect
  with a danger `flash()` for validation. Actions inside the per-user edit
  modal pass `open_modal=...` to `flash()`.
- A submit button's value must not live on the button (`name`/`value`) in a
  form the double-submit guard touches — use `data-confirm-flag` or
  `data-action-value` + a hidden input.
- Never nest a `<form>` inside another form; use `formaction`/`formmethod`.
- Don't name a page query param `kind` (`flash()` uses it).
- Register literal routes (`/x/export.xlsx`) before `/x/{id}`.
- Blank `<select>` filters that auto-submit send `""` — type the param as
  `str | None`, not `int | None`.
- Supervisor-only routes call `require_supervisor()` even when middleware
  already gates the prefix.
- Validate server-side; a disabled button or hidden field is never the
  security boundary (e.g. reporter identity in employee sessions is always
  re-derived from the session).
- `downtime_minutes` is always computed at close (`now - created_at`), never a
  form field, never due-date based.
- Ticket result behaviour comes from `TicketResultOption` flags — never
  hardcode a result value. The seeded DONE option must always allow
  "บันทึกและปิดงาน" and can't be disabled. `/tickets/{id}/status` must never
  reach DONE.
- `web_notify()` call sites that already add their own Telegram outbox row
  pass `mirror_telegram=False`.

**UI**
- Thai, formal-but-readable. No raw enum values (use the `*_LABELS` maps from
  `ctx()`), no internal jargon, no specific examples in placeholders, no
  operational detail in user-facing text.
- Explanations use click popovers (`data-bs-toggle="popover"` +
  `data-bs-trigger="focus"`), not hover tooltips.
- Theme: pastel-pink light (2026-10-23), neutrals dimmed to soft grey-pink (2026-11-12). Primary buttons stay indigo
  (`--action`), never pink. Colors come from `app.css` tokens. No side-stripe
  borders. Don't change the theme without asking the user.
- Keep the 14px Thai text floor in `app.css`.
- To hide a row that has a Bootstrap `d-*` class, use
  `style.setProperty('display','none','important')`. Check visual fixes in a
  real browser, not jsdom.

**PowerShell collector**
- Source is UTF-8 without BOM; `build.ps1` handles encoding. Dev-mode
  dot-sourcing must decode explicitly as UTF-8.
- Use `Invoke-HttpUtf8`, never `Invoke-RestMethod`.
- `$PSCommandPath` is empty in the compiled exe — fall back to
  `Process.GetCurrentProcess().MainModule.FileName`.
- Never build a `.GetNewClosure()` continuation directly inside an
  `Add_Click` body — use a factory function with explicit parameters.
- Never run a scriptblock on a raw `System.Threading.Thread`; use a Runspace.
- Verify a cmdlet exists with `Get-Command` before relying on it
  (`Set-DOConfig` never existed).
- Login is mandatory: don't discard `Ensure-LoggedIn`'s result.
- Dates sent to or read from the server use `$script:InvCulture` (InvariantCulture), never
  the Windows regional format (Thai format gives Buddhist years).

**Endpoint Smart Guard (Electron)**
- No periodic network polling from the LocalSystem service; the persistent
  websocket lives in the dashboard.
- The real API token never goes to the renderer.
- Classic Control Panel applets launch through `launchViaShellExecute()`, not
  `spawn`/`execFile`; judge success by spawn events, not exit codes.
- SmartCleanAI: absolute Windows PowerShell path, no `detached: true` on the
  elevation shim, one quoted `-ArgumentList` string.
- `setLoginItemSettings` only when `app.isPackaged`.
- `LockManager.finishSetup()` unlocks only once, right after `setInitialPassword()` /
  `resetPasswordWithRecoveryCode()` (`setupUnlockPending`); never let it unlock on its own.
- Uninstaller probes and quit requests go through `requestSingleInstanceLock(additionalData)`
  (`uninstallProbe` / `quitForUninstall`); the 'second-instance' handler must not show the
  window for them, and a quit request must re-check the admin password.
- RustDesk settings change only through the service's `RemoteSupportWorker`, and only from a
  server-signed `remote_config` frame with a newer version — or the same version again when
  rustdesk.exe changed since it was applied (re-verified signed copy in admin-only `applied\`).
  Never trust the inbox file unsigned, never accept an older version.
- A generated file whose bytes must equal a string: `Blob` +
  `URL.createObjectURL()`, never a base64 `data:` URI.

## What this is

Self-hosted IT asset + repair-ticket platform for ~300-employee orgs. Three
surfaces share one SQL database (PostgreSQL in production — see "Database
dialect support"; SQLite by default for local dev; MySQL still supported
too, as the rollback path from the 2026-08 migration back to Postgres):

```
Web dashboard (Jinja+Bootstrap)  ─┐
PowerShell collector (.exe)      ─┼─►  FastAPI backend (SQLAlchemy 2.0)
Telegram bot (long-polling)      ─┘
```

Migrated from a Google Sheets + Apps Script + AppSheet stack. The
`/exec` endpoint preserves the Apps Script contract so the collector
could be retargeted without rewriting it.

## Production deployment

**Moved off the old TrueNAS box** (was `192.168.0.177:47821`, local
Postgres). The new production host address and repo path are **not yet
documented here** — confirm with the team before assuming either (the old
TrueNAS path `/mnt/BAE_Network/it-tools/` and pool `BAE_Network` no longer
apply, that box is retired for this app). Fill this in once confirmed:

| Item | Value |
|---|---|
| Host | *(TBD — confirm with team)* |
| Files | *(TBD — confirm with team)* |
| Compose file | `platform/docker-compose.yml` (path relative to repo root, unchanged) |
| External URL | `https://it-tools.bitsoft.app` (via Cloudflare Tunnel, see below) |

Two things changed together in the move:
- **Database**: went through two phases on this host. First (2026-07),
  no local `db:` container — production pointed at a **shared MySQL
  server** (`192.168.40.109:3306`, also used by another project,
  `demo-lolane/wms`). **Cutover back to PostgreSQL happened 2026-08-18**
  — a local `db:` container (`postgres:16`, named volume
  `it-tools_postgres_data`) is back, and `DATABASE_URL` in `.env` points
  at it (`postgresql+psycopg2://itasset:...@db:5432/itasset`, compose's
  internal network). The MySQL `it_tools` database on the shared server
  is left fully intact as the rollback path — see "Database dialect
  support".
- **External access**: no more direct port-forward to the host — a
  `cloudflared` service (Cloudflare Tunnel, remotely-managed via
  `TUNNEL_TOKEN` in `.env`) exposes the dashboard at
  `https://it-tools.bitsoft.app`. Ingress routing (which hostname maps to
  `http://app:8000`) is configured in the Cloudflare Zero Trust dashboard,
  not in this repo.

Deploy commands are the same shape as the old TrueNAS ones, just a
different host/path once the production host is confirmed:
```bash
# Update to latest code — run from the REPO ROOT (not platform/), since
# git pull needs the repo root but docker compose needs the compose file
# path, hence the -f flag instead of cd-ing into platform/ first.
cd <repo-root-on-new-host>
git pull
docker compose -f platform/docker-compose.yml up -d --build app   # rebuild image + restart (required after code changes)

# Day-to-day checks — these run from platform/ instead, so no -f needed
cd <repo-root-on-new-host>/platform
docker compose ps                         # check status
docker compose logs app --tail=50         # view app logs
```

> **Important**: the `app` service uses `build: ./backend` — code is baked into the Docker
> image, NOT bind-mounted. `docker compose restart app` alone does NOT pick up new Python
> files. Always use `up -d --build app` after a `git pull`.

## Database dialect support (PostgreSQL production, MySQL rollback, SQLite dev)

Production is **PostgreSQL** again as of **2026-08-18** (`db` service,
`postgres:16`, in `platform/docker-compose.yml`) — the 2026-07 MySQL
migration was reversed at the user's explicit request. **Both dialects'
code paths are kept working on purpose** (not just Postgres) so the
MySQL rollback stays cheap: the shared MySQL server
(`192.168.40.109:3306`, DB `it_tools`) is left fully intact and
untouched, and reverting is just flipping `DATABASE_URL` in `.env` back
to the commented-out `mysql+pymysql://...` line and `docker compose up
-d --build app` — see `.env`'s own inline comments. SQLite is still fine
for local dev. The dialect-branching spots:

- **MTTR** (`/reports/tickets`, dashboard) — `_elapsed_seconds_expr()` in
  `web.py` branches on `db.get_bind().dialect.name`: `func.extract("epoch",
  end - start)` on Postgres, `func.timestampdiff(text("SECOND"), start,
  end)` on MySQL, `(julianday(end) - julianday(start)) * 86400` on SQLite
  (dev-only branch, added 2026-09-03 — SQLite has neither function, so
  this route 500'd against the dev DB until then; see "Report page" →
  "Written-report redesign" for the full story).
- **Backup / restore** (`/settings/backup-database`,
  `/settings/restore-database`) — branches on `DATABASE_URL`'s scheme:
  `pg_dump`/`psql` for `postgres://`, `mysqldump`/`mysql` for `mysql://`.
  Restore sniffs the uploaded dump's own header/body and rejects it if it
  doesn't match the *currently active* engine (whichever direction the
  mismatch runs), so an accidental cross-engine restore fails with a
  clear message instead of a cryptic client error.
- **AI Mode** (similar-case search) is **Postgres-only as of the
  2026-09-04 pgvector migration** — `TicketKnowledge.embedding` is a real
  pgvector column, and `runtime_config.ai_config()` force-disables
  `enabled` on any dialect other than `postgresql`, regardless of the
  stored `Setting` value (a stale `ai_mode_enabled=true` left over from
  before a MySQL rollback degrades to "quietly unavailable," never a
  500). See "AI Mode knowledge base" for the full design and why this is
  the one deliberate exception to "every other MySQL-support code path
  stays dialect-branched." `knowledge.py`'s raw-SQL `is_active` comparison
  still uses `= true` (a leftover from when this module ran on both
  dialects; harmless on Postgres, just no longer load-bearing for MySQL).
- `pool_recycle=3600` on `create_engine()` in `database.py` — added for
  MySQL (`wait_timeout` closes idle connections server-side) but harmless
  and left in place for Postgres too.
- `models.py`'s `_BigBinary = LargeBinary().with_variant(LONGBLOB(),
  "mysql")` — MySQL gets `LONGBLOB` (plain `BLOB` truncates at 64KB);
  Postgres falls through to plain `LargeBinary` → `BYTEA` (no size
  ceiling) automatically, no code needed on that side.
- `Base.metadata.create_all()` runs unconditionally at every app boot and
  creates missing *tables* (never missing columns) — dialect-correct DDL
  either way (native `BOOLEAN`/`BYTEA` on Postgres, `TINYINT(1)`/`LONGBLOB`
  on MySQL). `TicketKnowledge.embedding` is a real `vector(768)` column
  on Postgres (`Vector(EMBED_DIM).with_variant(Text(), "mysql")
  .with_variant(Text(), "sqlite")` — see "AI Mode knowledge base"'s
  2026-09-04 pgvector migration) — Postgres also needs `CREATE EXTENSION
  IF NOT EXISTS vector` before `create_all()` can create this column at
  all, which `main.py`'s `_create_schema_and_seed()` now runs itself,
  gated on dialect.
- **Known gap, MySQL side only**: every `ALTER TABLE ... ADD COLUMN` /
  `DROP INDEX` / `CREATE INDEX` one-liner elsewhere in this file (under
  each feature's "DB migration" heading) is written in **Postgres**
  syntax (they predate the 2026-07 MySQL migration and were never
  reconciled back then) — correct again now that Postgres is the target,
  but would need adjusting (e.g. `DROP INDEX name` needs `DROP INDEX name
  ON table` on MySQL) if the MySQL rollback path is ever exercised
  against a schema that needs one of these re-run fresh.

## Code map

| Path | What's in it |
|---|---|
| `platform/backend/app/main.py` | FastAPI app, startup hooks (bot worker, warranty checker, admin bootstrap) |
| `platform/backend/app/models.py` | SQLAlchemy models + string-constant "enums" (`AssetStatus`, `TicketStatus`, `TicketResult`, `NotificationKind`, `WebNotificationKind`, …) |
| `platform/backend/app/routers/web.py` | All the HTML routes the dashboard uses. Big file, organised by feature group |
| `platform/backend/app/routers/legacy.py` | The `/exec` endpoint the collector talks to (Apps Script-compatible) |
| `platform/backend/app/routers/auth_api.py` | `/api/auth/login` Bearer-token issuance (Phase B) |
| `platform/backend/app/routers/endpoint.py` | Device-facing `/api/endpoint/*` — install-blocking rules poll, block alerts, log-export upload (see "Endpoint Control") |
| `platform/backend/app/endpoint_control.py` | Shared logic for Endpoint Control (block rules, alerts, log-export create/complete/cleanup) — imported by both `routers/endpoint.py` and `routers/web.py` |
| `platform/backend/app/assignment.py` | Round-robin / self-pull picker, `web_notify()` helper |
| `platform/backend/app/telegram_bot.py` | Long-polling worker, `/start /new /status …`, outbox dispatcher |
| `platform/backend/app/runtime_config.py` | DB-backed runtime settings (bot token, SMTP, app URL) |
| `platform/backend/app/print_templates.py` | Print Template Designer: field catalog, paper size presets, PDF/Excel/image processing, field-value resolvers |
| `platform/backend/app/routers/stock.py` | Stock system pages: `/consumables` items, `/stock/*` receive/issue/return documents, reports, masters, dashboard (registered before `web.router`) |
| `platform/backend/app/stock_service.py` | Stock ledger logic — the only place stock quantities change (`save_document`, `revert_document`, status rules) |
| `platform/backend/app/templates/` | Jinja templates — one `base.html` + per-feature pages (`stock_*.html` + `_stock_ui.html` macros for the stock system) |
| `platform/backend/app/static/app.css` | Every UI color/size token and component style; `stock_print.css` is the A4 sheet for stock document prints |
| `client/ITAssetSync.ps1` | Collector — WPF UI (see "UI redesign" below; WMI/CIM data collection itself is UI-framework-agnostic and unchanged), posts to `/exec`. Employee dropdown (`DropDown` style + `AutoCompleteMode=SuggestAppend`/`AutoCompleteSource=ListItems`, so typing filters the list) backed by `getOptions.employees`; selecting/typing a name auto-fills and locks dept/branch/email/phone/Telegram for non-empty fields; empty fields remain editable. Submit button disabled until employee is selected (or stock mode) — gated on `$script:SelectedEmp`, not `$cbUser.SelectedItem` (the latter only reflects an explicit dropdown pick, not "typed the exact name and tabbed away"). If `getAsset` returns an asset that already has an owner, the **entire form is locked** and submit is disabled — user must ask admin to free the machine via web dashboard. No add/remove buttons for dept/branch — managed via web dashboard only. |
| `client/build.ps1` | ps2exe wrapper. Bakes `config.json` + `settings.ico` into the binary as base64 |
| `client/output/ITAssetSync.exe` | Built collector binary (gitignored) |
| `client/installer.iss` | Inno Setup script — the primary, admin-required bundled installer: Endpoint Smart Guard dashboard + process-control-service (the collector is no longer bundled; see "Common tasks") |
| `client/test-syssettings.ps1` | Read-only headless smoke test for the "Windows Config" dialog's `Get-*` helpers (see "Windows Config dialog") — never calls a `Set-*` |
| `client/launch-admin.cmd` | Double-click launcher that relaunches `ITAssetSync.ps1` elevated (UAC prompt) for testing admin-only Windows Config items without building the `.exe` |
| `server/AppsScript.gs` | Legacy Apps Script source (reference only, NOT embedded in .exe) |
| `client/process-control-service/` | .NET 9 Windows Service, ported from an earlier local-only BrokenHart prototype — WMI `Win32_ProcessStartTrace` install blocking, USB policy, system monitor. No network code — purely local enforcement (see `docs/dev-notes/endpoint-control.md`) |
| `client/dashboard/` | Electron + React "Endpoint Smart Guard" — password-locked local admin UI (block rules, USB control, logs), System Info asset registration, Windows Setting tab, daily auto-sync. Talks to the service via local files under `%ProgramData%\ITAssetSync\...` and to the backend via a websocket + `/exec` (see `docs/dev-notes/endpoint-smart-guard.md`) |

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
- **Agent Skills / Git**: When pushing code, do not commit or push the `.agents/skills` directory or agent skills.

## Common tasks

**Add a route**: drop a function in `routers/web.py` (or `legacy.py` /
`auth_api.py` if appropriate). Decorate with `@router.get(...)`. Most
routes return `templates.TemplateResponse(...)` with a `ctx(...)`
context dict.

**Add a flash message**: `return flash(redirect_url, "ข้อความ",
"success"|"warning"|"danger")`. Reads as `?msg=…&kind=…` in the URL,
rendered globally by `base.html`.

**Add a field to `getOptions`** (the collector's dropdown data): edit
`_get_options()` in `legacy.py`. The collector reads
`departments`, `branches` (enabled only), `antiviruses`, `emails`, and
`employees` (name/department/branch/email/phone/telegram_chat_id for all active
employees). After changing the backend, run `docker compose up -d --build app`
on TrueNAS — `restart` alone won't pick up the new code.

**Add a model field**: edit `models.py`, then add to
`legacy.FIELD_MAP` if the collector should round-trip it, and to
`_asset_to_legacy_dict` for the GET path. Production runs PostgreSQL on
TrueNAS — add new columns with `ALTER TABLE` via:
```bash
docker compose exec db psql -U itasset -d itasset -c "ALTER TABLE assets ADD COLUMN <col> <type>;"
docker compose restart app
```

**Add a bot command**: hook in `telegram_bot._dispatch()` (the
`if cmd.startswith("/...")` chain). Reply via `send(token,
chat_id, text)`. State across messages goes in `_chat_state[chat_id]`.

**Add a web notification**: `web_notify(db, user_id, kind, title=…,
body=…, link=…)`. Kinds live in `WebNotificationKind.ALL`.

**Build collector .exe**: copy `client/config.json.example` to
`client/config.json` (gitignored — holds the real token, never commit it)
and fill in the real `webAppUrl` and `token`, then run from the repo root:
```powershell
powershell -ExecutionPolicy Bypass -File client\build.ps1
# output: client\output\ITAssetSync.exe
```
`settings.ico` in the repo root is picked up automatically as the exe
icon. The `API_TOKEN` in `.env` must match `config.json → token` or
`getOptions` will return `{"ok": false, "error": "Unauthorized"}` and
all dropdowns will be empty.

**`ITAssetSync.exe` itself is the only distributed artifact — explicit
user decision (2026-07-30).** `build.ps1` briefly also produced a
`ITAssetSync-Portable-v<version>.zip` (the same exe alone in a zip) and
this repo has an optional Inno Setup installer
(`client/installer.iss` → `ITAssetSync-Setup-v<version>.exe`), but the
org's actual workflow is copying the raw `.exe` straight onto a USB
stick and running it from there — the exe is already fully
self-contained (no separate config file, no DLLs; everything `ps2exe`
needs is baked in) and portable on its own, so neither the zip nor the
installer added anything for that workflow. The zip-generation step was
removed from `build.ps1` accordingly. `installer.iss` is left in the
repo as an optional, manually-invoked path (see below) for anyone who
specifically wants a wizard-driven install with a Start Menu
shortcut/uninstaller instead — it is not part of the normal build.

**Also fill in `serverPublicKeyModulus`/`serverPublicKeyExponent`** (see
"Server-authenticity signing") **before building for real use** — left
empty (as in the `.example` template), `Test-ServerSignature` always
returns false, so the built `.exe` will refuse to connect to any
non-local server, including your own legitimate one.
`Test-ServerAuthentic` skips the signature check entirely for
`127.0.0.1`/`localhost` URLs (same dev-build exception `build.ps1` already
uses for the placeholder-token check), so day-to-day local backend
work unaffected.

**Build the bundled installer** with Inno Setup 6 (`client/installer.iss`)
— see CLAUDE.md "Endpoint Control" Phase 5 and "Collector dropped from
the bundle". This is the **primary** distribution method (reverses the
"portable-only" decision below), and bundles the process-control-service
Windows Service and the Endpoint Smart Guard dashboard into one
`admin`-required package. **The standalone collector is no longer part
of this bundle** (dropped 2026-08-29, once the dashboard's Phase 2
Windows Setting tab gave it full feature parity) — build it separately
via `client\build.ps1` only if you specifically want the raw, portable
collector `.exe` on its own. Both bundled components must be built
first:
```powershell
# 1. Dashboard (from client\dashboard)
npm run dist:win

# 2. process-control-service (from client\process-control-service)
# --self-contained true (2026-09-07) -- the target machine must never need a separate .NET
# Runtime install for this service to start. Set as csproj defaults too, so a bare
# `dotnet publish -c Release` (no -r/--self-contained flags) still produces the same thing.
dotnet publish -c Release -r win-x64 --self-contained true

# 3. Compile the installer (from repo root or client\)
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" client\installer.iss
# output: client\output\ITAssetSync-Setup-v<version>.exe (gitignored, same as the raw exe)
```
Installs to `{autopf}\ITAssetSync` (Program Files) and requires admin —
registering a Windows Service needs elevation regardless of anything
else, so this can no longer be the per-user/no-admin installer it used
to be (see the reversed decisions below). `AppVersion` in `installer.iss`
is this bundle's own version, with no automatic link to any other
component's version number (not the collector's `$script:APP_VERSION`,
not the dashboard's `package.json`, not the service's `.csproj`) — bump
it by hand on every real change to what this installer does. Verified
end-to-end **as a real compile** (not just reviewed) and, as of the
collector-drop change, **as a real install on a real machine** — see
"Collector dropped from the bundle" for what that install run actually
caught (the two-icon finish page bug) and fixed.

**This reverses two previously-documented, explicit decisions — both
superseded on purpose, not by oversight, once Endpoint Control's Windows
Service made portable/no-admin no longer viable for the bundle:**
- **"ITAssetSync.exe itself is the only distributed artifact" (2026-07-30)**
  is no longer true for the *bundled* installer's build process — the raw
  `.exe` is still completely fine to build separately and copy onto a USB
  stick for an org that only wants the collector and has no interest in
  Endpoint Control; it just isn't installed by `installer.iss` anymore
  either way (not even as a second bundled program, per "Collector
  dropped from the bundle").
- **"Install path is always user-editable, including onto a USB drive"**
  and **"No desktop-shortcut task"** (both below) described the
  collector-only installer's portable/USB-first design. Neither survives
  the bundle: `DefaultDirName` is now a fixed `{autopf}\ITAssetSync`
  (`DisableDirPage`/`AllowRootDirectory` special-casing removed — a
  machine-wide Windows Service has no sensible "install onto a USB stick"
  story, unlike the old per-user portable collector), and a desktop
  shortcut task is back (`[Tasks] desktopicon`, covering the dashboard)
  since this is now a normal fixed-location, always-installed machine
  setup, not a run-from-anywhere USB tool.

**Running-app / upgrade-cleanup checks, ported from the standalone
dashboard installer** (`client/dashboard/installer/installer.iss`, still
present separately for anyone who wants to install just the
dashboard+service without going through this bundled script at all):
`PrepareToInstall()`/`InitializeUninstall()` both refuse to proceed while
the dashboard is still running (via its existing hidden
`--is-another-instance-running` flag) or while a **leftover collector
instance from an older bundle** is still running (`CheckForMutexes`
against its named Mutex — see "Collector dropped from the bundle" for
why this check still exists even though the collector is no longer
installed by this script). Uninstall is also still gated behind the
dashboard's own admin password (unchanged logic from the standalone
installer, just repointed at `{app}\Dashboard\...`).

## Useful one-liners

```powershell
# Build collector .exe (Windows build machine)
powershell -ExecutionPolicy Bypass -File client\build.ps1

# Optional: package that exe into an installer (Inno Setup 6)
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" client\installer.iss

# Run backend locally for development
cd platform\backend
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --no-access-log

# Reset admin password (local dev)
.venv\Scripts\python.exe -c "from app.database import SessionLocal; \
from app.models import User; from app.auth import hash_password; \
db=SessionLocal(); u=db.query(User).filter(User.username=='admin').one(); \
u.password_hash=hash_password('admin'); u.locked_until=None; \
u.failed_attempts=0; db.commit(); print('reset')"
```

```bash
# TrueNAS — check / restart / update
cd /mnt/BAE_Network/it-tools/platform
docker compose ps
docker compose logs app --tail=50

# TrueNAS — pull latest code and rebuild image (required when Python files change)
cd /mnt/BAE_Network/it-tools
git pull
docker compose -f platform/docker-compose.yml up -d --build app

# TrueNAS — run DB migrations after schema changes (example)
docker compose -f platform/docker-compose.yml exec db psql -U itasset -d itasset -c "
ALTER TABLE branches ADD COLUMN IF NOT EXISTS enabled BOOLEAN DEFAULT TRUE NOT NULL;
"

# TrueNAS — reset admin password in production
docker compose exec app python -c "
from app.database import SessionLocal
from app.models import User
from app.auth import hash_password
db=SessionLocal()
u=db.query(User).filter(User.username=='admin').one()
u.password_hash=hash_password('admin'); u.locked_until=None; u.failed_attempts=0
db.commit(); print('reset')
"
```
