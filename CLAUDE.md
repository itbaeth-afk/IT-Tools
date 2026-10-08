# CLAUDE.md

Instructions for AI assistants (Claude Code) working on this repo. The
human-facing intro is in `README.md`; this file is the codebase tour + the
"don't trip over the rake" notes.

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
| `platform/backend/app/templates/` | Jinja templates — one `base.html` + per-feature pages |
| `client/ITAssetSync.ps1` | Collector — WPF UI (see "UI redesign" below; WMI/CIM data collection itself is UI-framework-agnostic and unchanged), posts to `/exec`. Employee dropdown (`DropDown` style + `AutoCompleteMode=SuggestAppend`/`AutoCompleteSource=ListItems`, so typing filters the list) backed by `getOptions.employees`; selecting/typing a name auto-fills and locks dept/branch/email/phone/Telegram for non-empty fields; empty fields remain editable. Submit button disabled until employee is selected (or stock mode) — gated on `$script:SelectedEmp`, not `$cbUser.SelectedItem` (the latter only reflects an explicit dropdown pick, not "typed the exact name and tabbed away"). If `getAsset` returns an asset that already has an owner, the **entire form is locked** and submit is disabled — user must ask admin to free the machine via web dashboard. No add/remove buttons for dept/branch — managed via web dashboard only. |
| `client/build.ps1` | ps2exe wrapper. Bakes `config.json` + `settings.ico` into the binary as base64 |
| `client/output/ITAssetSync.exe` | Built collector binary (gitignored) |
| `client/installer.iss` | Inno Setup script — optional installer wrapper around the built exe (see "Build collector .exe") |
| `client/test-syssettings.ps1` | Read-only headless smoke test for the "Windows Config" dialog's `Get-*` helpers (see "Windows Config dialog") — never calls a `Set-*` |
| `client/launch-admin.cmd` | Double-click launcher that relaunches `ITAssetSync.ps1` elevated (UAC prompt) for testing admin-only Windows Config items without building the `.exe` |
| `server/AppsScript.gs` | Legacy Apps Script source (reference only, NOT embedded in .exe) |
| `client/process-control-service/` | .NET 9 Windows Service, ported from an earlier local-only BrokenHart prototype — WMI `Win32_ProcessStartTrace` install blocking, USB policy, system monitor, plus `EndpointNetworkWorker` reporting block alerts/log-pulls to the FastAPI backend. Not yet wired into the installer (see "Endpoint Control") |
| `client/dashboard/` | Electron + React local admin dashboard ("Endpoint Smart Guard"), also ported from BrokenHart — password-locked UI for process-control-service's block rules, USB control, activity logs. Talks to the Windows Service only via local files under `%ProgramData%\ITAssetSync\...`, no HTTP yet (see "Endpoint Control") |

## Authentication model

Two paths, both supported:

1. **Phase A (legacy):** `?token=<API_TOKEN>` in the query string. Static
   shared secret in `.env`. The collector falls back to this when no
   Bearer cache exists. Plan to retire once every `.exe` in the field
   has been rebuilt with login support.
2. **Phase B (current):** `Authorization: Bearer <jwt>`. User logs in
   via `/api/auth/login` (username + password → token + expiry, 90-day
   `TOKEN_LIFETIME` in `auth_api.py`). Token cached in a folder next to
   the running exe/script (`Get-SessionPath` in `ITAssetSync.ps1` —
   `ITAssetSync-data\session.json`), **not** `%LOCALAPPDATA%`, so a
   logged-in session follows the USB stick the collector ships on from
   machine to machine instead of asking to log in again on every new PC.
   Falls back to `%LOCALAPPDATA%\ITAssetSync\session.json` only if the
   exe's own folder isn't writable (e.g. a write-protected USB). Accepted
   tradeoff, confirmed with the client: a lost/borrowed USB carries a live
   session for up to 90 days until someone explicitly logs out or the
   token is revoked — this was a deliberate choice, not an oversight.

**User-facing summary (re-confirmed on request, not a new feature):** log
in once, on any machine, and both the login *and* the server URL are
already effectively "remembered" the moment the same `.exe` is plugged
into a different machine — no second login needed until 90 days pass or
someone explicitly logs out. Two independent things make this true
together:
- The **session** (`session.json`) lives next to the exe itself (see
  above), so it travels with the USB stick, not with any one PC.
- The **server URL** is normally never machine-specific at all — it's
  baked into `config.json` at build time (see "Build collector .exe"),
  so every machine already has the right URL from the moment the `.exe`
  is copied there, with nothing to "remember" per machine in the first
  place. (The one exception: if someone manually uses "เปลี่ยน URL ของ
  เซิร์ฟเวอร์" to point at a different backend, that override is saved to
  *that specific machine's* `%LOCALAPPDATA%\ITAssetSync\server.json` and
  does **not** follow the USB stick — by design, since overriding the URL
  is a per-machine escape hatch, not something that should silently
  propagate everywhere else the same exe gets plugged in.)
Re-verified for real this session: launching the real compiled `.exe`
with a still-valid cached `session.json` skipped the Login dialog
entirely and went straight to `Show-MainWindow` with real data from the
real production backend (see "Real end-to-end launch test" under "UI
redesign" → Status checkpoint).

The `/exec` endpoint checks Bearer first, then falls back to `?token=`.

## Web session cookie security (`https_only`, `APP_URL`)

`SessionMiddleware` in `main.py` sets `https_only=settings.app_url.startswith("https://")`
and `same_site="strict"` — **`https_only` is derived from `APP_URL`, not a
separate flag.** `APP_URL` was already the documented dev/prod signal
(`http://127.0.0.1:8765` default for local/LAN use with no TLS in front,
`https://your-real-host` once real TLS terminates in front of the app —
Cloudflare, a reverse proxy, an ALB, whatever), so reusing it here means
there's nothing new to keep in sync, and the default is safe: leave
`APP_URL` as `http://...` and nothing changes from before this existed.

- This only reads the **env-configured** `Settings.app_url` (checked once
  at process startup), not the **DB-backed** `runtime_config.app_url()` an
  admin can edit live from Settings → ระบบ. Middleware is wired up once at
  import time, before there's a request (or a natural moment to open a DB
  session) to read a runtime setting from — flipping `https_only` needs a
  container restart regardless of which source it reads, so there's no
  real benefit to a live-editable source here, only the cost of adding a
  startup-time DB dependency to what's really just deployment config.
- `APP_URL` must be listed under `docker-compose.yml`'s `app:` service
  `environment:` block to actually reach the container — compose does
  **not** auto-forward every host `.env` var, same gotcha already hit once
  with `SERVER_SIGNING_PRIVATE_KEY_B64` (see "Server-authenticity
  signing"). It's already there; don't remove it.
- **Rollout order matters, same shape as the signing-key rollout**: only
  set `APP_URL=https://...` in the real `.env` *after* confirming HTTPS
  actually works end-to-end (browser loads the real domain over `https://`
  with a valid cert, no warnings) — flipping it before that makes the
  browser refuse to store the now-`Secure` session cookie at all over a
  plain `http://` connection, which silently breaks login for every user
  until `APP_URL` is reverted.

## Web admin password change (`/change-password`)

Two distinct paths through the same route, both gated on
`request.session["must_change_password"]` (set at login from
`User.must_change_password`):

- **Forced first-login change** (new account, or an admin reset one):
  `change_password.html` hides the "รหัสผ่านปัจจุบัน" field entirely, and
  `change_password_submit()` skips requiring/verifying it —
  `current_password` is `Form("")` (optional), not `Form(...)`. The user
  already proved they know *some* valid password by logging in with it;
  re-asking for it here is friction with no real security benefit, since
  this step only exists to replace a temporary/admin-set password with
  one the user actually knows.
- **Voluntary change** (`must_change_password` not set): current password
  is still required and verified exactly as before — this is the only
  path where it's genuinely acting as re-authentication.
- **"New password must not equal the old one" is checked via
  `verify_password(new_password, user.password_hash)`**, not by comparing
  the new password string against a typed `current_password` string —
  the latter doesn't work when `current_password` is blank (the forced
  path), and comparing against the actual hash is correct in both paths
  anyway.
- Both the new-password and confirm-password fields get a "แสดง/ซ่อน"
  (show/hide) toggle button (`data-toggle-password="<input id>"`, generic
  inline JS at the bottom of `change_password.html`) — present in both
  the forced and voluntary views. `current_password` doesn't get one.

## Login lockout: per-account, not per-IP/per-machine (2026-09-02)

**Confirmed decision, discussed explicitly with the user**: `authenticate()`'s
lockout in `auth.py` locks a `username` account-wide (any IP/machine),
not per-source. The user asked whether it should instead lock only the
specific machine an attacker is guessing from, so a legitimate admin on a
different machine could keep working — **this was evaluated and rejected**:
a per-IP/per-machine-only lockout is trivially defeated by an attacker with
access to more than one IP (VPN, proxy, botnet — exactly the "what if
machines 2, 3, 4, 5, 6... also try" follow-up the user raised themselves) —
each new source gets a fresh allowance of `settings.lockout_attempts` (5)
tries before it locks, so a distributed attacker could brute-force
indefinitely. Account-wide lockout is the correct backstop against that;
weakening it to fix the "attacker can lock out the real admin" annoyance
would trade a real, working defense for one that no longer defends
anything against a moderately-resourced attacker.

**What was built instead** (mitigates the actual annoyance without
weakening the lockout):
- The lock is **already temporary** (`locked_until = now + lockout_minutes`,
  default 15 min — not permanent; only `is_locked` is admin-set-permanent)
  and any other still-logged-in supervisor/admin can clear it early via
  the pre-existing `/users/{id}/unlock` — neither of these needed building,
  just re-confirming they already cover this.
- **New: the affected account is notified directly the instant the lock
  trips** — `auth.py`'s `_notify_account_locked()`, called from both
  `authenticate()`'s wrong-password lockout branch and
  `authenticate_totp()`'s wrong-TOTP-code lockout branch. Reaches them via
  **Telegram** (if `telegram_chat_id` is linked) precisely because that's
  the one channel that still works while they're locked out of the web
  dashboard and can't see the bell — a plain `Notification` bell row
  (`WebNotificationKind.SYSTEM`, a kind reserved for exactly this since
  before this feature existed but never used until now) is added too, so
  there's a record once they're back in. **Deliberately bypasses
  `user.notify_telegram`** (unlike `assignment.web_notify()`'s generic
  mirror) — that toggle is a preference for routine notifications, not
  something a possible-brute-force alert should be silenceable by.
  Message recommends changing the password once back in, and — if TOTP
  isn't already on — enabling it, since that's the strongest actual
  mitigation available (see below).
- **New: self-service TOTP recovery codes**, since 2FA already existed
  (scan QR → enter 6-digit code → done, unchanged) but had no backup path
  if the phone/app was ever lost — an admin's only recourse before this
  was asking another admin to disable 2FA for them via
  `/users/{id}/disable-totp`.

## TOTP recovery codes

`TotpRecoveryCode` (new table) — one single-use backup code per row, a
set of 10 issued the moment `totp_setup_submit()` successfully turns TOTP
on, or via the new self-service `POST /totp-setup/recovery-codes/regenerate`
(password re-auth required, same reasoning as `/totp-disable` — a
hijacked session shouldn't be able to quietly mint a fresh set for itself
to read). **Numeric-only, not hex/alphanumeric** — deliberately, so the
existing 6-digit-code input on `/totp-challenge` (`inputmode="numeric"`)
keeps working for these too with only a wider `maxlength`/`pattern`
(6→14), no separate field or input-mode switch needed. Displayed grouped
as `12345-67890` for readability (`format_recovery_code()`); the hyphen
is stripped again before hashing/comparing.

- **Same "never store the raw value, only its hash" precedent as
  `PasswordResetToken`** (`auth.py`'s `_hash_token()`, reused directly).
  Shown to the user **exactly once** — `totp_setup_submit()` and the
  regenerate route both render `totp_setup.html` directly (not a
  redirect — a redirect can't carry the raw codes safely, and the DB
  already only holds their hash by the time the response is built) with
  a "คัดลอกทั้งหมด" (clipboard) button and a "ดาวน์โหลดเป็นไฟล์ .txt" button.
  The download button builds a plain `Blob`/`URL.createObjectURL()`, not
  a base64 `data:` URI — see the Endpoint Smart Guard `.itkey` bug
  write-up elsewhere in this file for why a base64 `data:` URI is the
  wrong tool whenever the goal is a file whose saved bytes must literally
  match a string.
- **Regenerating deletes every prior row for that user first** — old
  codes stop working the instant new ones are issued, same
  "regenerating invalidates everything old" precedent as the Endpoint
  Smart Guard Api Key.
- **`auth.authenticate_recovery_code(db, user, code, ip, user_agent)`**
  is tried first in `totp_challenge_submit()`, before the normal
  `authenticate_totp()` call — returns `None` (not an `AuthResult`) on a
  non-match, so the caller falls through to `authenticate_totp()` for the
  usual wrong-code/lockout handling. This means **a wrong or reused
  recovery-code guess is NOT a separate, unlimited attack surface** — it
  just falls through and gets counted by the exact same
  `failed_attempts`/lockout logic a wrong 6-digit code already uses, with
  no extra rate-limiting code needed.
- On a successful redemption, `AuthResult.recovery_codes_remaining` is
  set (a new field on the dataclass, `None` on every other path) so
  `totp_challenge_submit()` can flash "เข้าสู่ระบบด้วยรหัสสำรอง เหลืออีก N
  ชุด" — nudging the admin to regenerate once running low, rather than
  silently letting them run out with no warning.

**DB migration** (run once on each environment; a fresh install's
`create_all()` makes this table automatically):
```bash
docker compose exec db psql -U itasset -d itasset -c "
CREATE TABLE IF NOT EXISTS totp_recovery_codes (
  id SERIAL PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  code_hash VARCHAR(64) NOT NULL UNIQUE,
  used_at TIMESTAMP,
  created_at TIMESTAMP DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_totp_recovery_codes_user_id ON totp_recovery_codes (user_id);
CREATE INDEX IF NOT EXISTS ix_totp_recovery_codes_code_hash ON totp_recovery_codes (code_hash);
"
```

**Tested**: full `TestClient` run against a temp SQLite DB — enable 2FA →
10 recovery codes shown once; log in via a recovery code (bypassing the
live 6-digit code entirely) grants a session and flashes the correct
remaining-count warning; that same code is rejected on reuse; a normal
6-digit TOTP login still works unaffected; regenerating invalidates every
previously-shown code immediately; 5 wrong passwords lock the account,
fire a bell notification (`WebNotificationKind.SYSTEM`) and a Telegram
outbox row (only when `telegram_chat_id` is set — confirmed a user with
none gets just the bell, no crash, no phantom outbox row) and correctly
keep rejecting the *correct* password while still locked; 5 wrong TOTP
codes trigger the same lockout+notification path; a supervisor's existing
`/users/{id}/unlock` still clears the lock early exactly as before.

## Server-authenticity signing (anti-piracy)

Lets the collector `.exe` refuse to talk to any backend that isn't yours —
e.g. a look-alike server someone stands up to dodge paying for a real
deployment. A shared static secret (like `API_TOKEN`) can't do this: it's
just a string embedded in the `.exe`, and a fake server the attacker
controls has no obligation to check it. This uses a real RSA
challenge/response instead — `POST /api/auth/verify-server` signs a
client-chosen nonce with a private key that only the real server holds;
the collector verifies the signature against a public key baked into
`client/config.json` at build time. A fake server can't produce a
signature the embedded public key will accept, no matter how much of the
`.exe` was reverse-engineered, because the private key never leaves the
real server and can't be derived from valid signatures or from the `.exe`
itself.

- **Algorithm**: RSA-2048, PKCS1v15 padding, SHA256 — chosen because both
  Python's `cryptography` (server) and .NET's `RSA.VerifyData` (client)
  implement it identically with zero configuration knobs to get wrong,
  unlike PSS (which has salt-length parameters that must match exactly).
- **Client verifies via raw `RSAParameters` (Modulus + Exponent), not
  PEM.** `RSA.ImportFromPem()` is .NET 5+/Core-only — PowerShell 5.1
  (Windows PowerShell, what ps2exe compiles for) runs on .NET Framework,
  which never got that method. `RSA.Create()` +
  `.ImportParameters(RSAParameters)` is the classic API and works on both,
  so `client/config.json` stores `serverPublicKeyModulus` /
  `serverPublicKeyExponent` as raw base64 byte arrays instead of a PEM
  blob. See `Test-ServerSignature` in `ITAssetSync.ps1`.
- **Private key stored as base64, not raw PEM, in `.env`.** A PEM block's
  literal newlines don't survive being pasted as a single `.env` /
  docker-compose environment value reliably — `SERVER_SIGNING_PRIVATE_KEY_B64`
  is the base64 of the whole PEM file, decoded once in
  `auth_api.verify_server()`. `docker-compose.yml`'s `app` service must
  pass this through explicitly (`SERVER_SIGNING_PRIVATE_KEY_B64:
  ${SERVER_SIGNING_PRIVATE_KEY_B64:-}`) — compose does NOT auto-forward
  every host `.env` var into the container, only ones explicitly listed
  under `environment:`.
- **Never reveal *why* a connection was refused.** `Test-ServerAuthentic`
  in `ITAssetSync.ps1` reports a signature failure with the exact same
  generic reason (`ไม่สามารถเชื่อมต่อได้ กรุณาตรวจสอบ URL`) as a plain
  network failure — someone probing a fake server against a real `.exe`
  gets no signal telling them which check actually failed. Don't add a
  distinct "signature invalid" message anywhere in this path.
- **Skipped entirely for `127.0.0.1`/`localhost` URLs.**
  `Test-ServerAuthentic` checks the URL before calling
  `Test-ServerSignature` — same dev-build exception `build.ps1` already
  uses for the placeholder-token check. Without this, ordinary local
  backend development (a bare `uvicorn` run with no signing key
  configured) would refuse to let the collector past the connection check
  at all, since a local dev server has no `SERVER_SIGNING_PRIVATE_KEY_B64`
  by default.
- **Deliberately unauthenticated endpoint.** Signing an attacker-chosen
  nonce with a private key leaks nothing about that key — that's the
  security property RSA signatures are built on — so `/api/auth/verify-server`
  needs no auth gate before the handshake.
- **500s if the key isn't configured.** This is intentional (not a bug to
  wrap in try/except) — it's a deployment misconfiguration, not a
  request-time failure, and should be loud in the server logs rather than
  silently returning a fake signature.

**Generating a key pair** (run inside the app container so the
`cryptography` version matches `requirements.txt` exactly):
```bash
docker compose exec app python -c "
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
import base64
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
print('SERVER_SIGNING_PRIVATE_KEY_B64=' + base64.b64encode(pem).decode())
n = key.public_key().public_numbers()
n_bytes = n.n.to_bytes((n.n.bit_length()+7)//8, 'big')
e_bytes = n.e.to_bytes((n.e.bit_length()+7)//8, 'big')
print('serverPublicKeyModulus:', base64.b64encode(n_bytes).decode())
print('serverPublicKeyExponent:', base64.b64encode(e_bytes).decode())
"
```
Copy the `SERVER_SIGNING_PRIVATE_KEY_B64=...` line straight into `.env` —
**never paste the private key value into a chat/AI session**; only the
`serverPublicKeyModulus`/`serverPublicKeyExponent` lines are safe to share
(they're public by design).

**Rollout order matters** — a collector build with the public key baked in
will refuse to connect to ANY server until that exact key pair is live on
the real backend. Getting this backwards breaks every deployed `.exe`
simultaneously:
1. Generate the key pair (above).
2. Add `SERVER_SIGNING_PRIVATE_KEY_B64` to the real `.env` on TrueNAS.
3. `docker compose up -d --build app` and confirm `/api/auth/verify-server`
   responds (any reachable client, or `curl`, with a nonce).
4. Only now add `serverPublicKeyModulus`/`serverPublicKeyExponent` to
   `client/config.json` and rebuild the `.exe`.
5. Redistribute the new `.exe`. Old already-deployed `.exe` builds are
   unaffected either way — they don't have this check compiled in at all.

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
- **`/assets/inbox`'s bulk action buttons ("อนุมัติที่เลือก" / "เก็บเข้าสต็อกที่เลือก" /
  "ลบที่เลือก") require at least 1 row ticked and are `disabled` otherwise** —
  there is no more implicit "0 ticked = act on every row" fallback. That
  fallback (an on-submit JS handler that force-checked every box right
  before serializing) used to make the buttons double as both "act on
  selection" and "act on everything" depending on what was ticked, which
  read as "ทั้งหมด" worked unpredictably to admins — the safer, unambiguous
  fix is requiring an explicit selection (individual rows, or "เลือกทั้งหมด"
  for all of them) before the buttons even become clickable. The backend
  (`assets_inbox_action()` in `web.py`) is unchanged — it already required
  non-empty `ids[]` and already skips any row whose status isn't PENDING
  anymore (stale-page protection, not something to remove).
- **`assets_inbox.html`'s row-level approve/reject fire via
  `rowForm.requestSubmit()`, not `.submit()`** — `HTMLFormElement.submit()`
  does not dispatch a real `submit` event, so `base.html`'s double-submit
  guard (which listens for that event to disable buttons mid-request)
  never saw these row actions at all. In practice the `confirm()` dialog
  each row action already goes through makes a genuine double-fire rare,
  but `.requestSubmit()` is the spec-correct call and costs nothing —
  found during an audit for a different, unrelated reported bug (see
  "Modal validation UX" for the `data-confirm-flag`/`data-action-value`
  bugs this same guard has caused before).
- **`/assets/new`'s "ประเภทอุปกรณ์" `<select>` defaults to whichever type
  was added most recently system-wide** (`db.query(Asset.asset_type)
  .order_by(Asset.id.desc()).first()`, computed in `asset_new_form()`),
  not a hardcoded "PC" — bulk-entering a batch of the same equipment
  (e.g. 20 new monitors) is the common case this saves a redundant
  dropdown click on every single row. Falls back to `AssetType.PC` only
  when the `assets` table is empty. This is a **global**, not per-admin,
  default — deliberately a DB query, not a `localStorage` "remember what
  I picked" preference, since the point is reflecting what's actually
  being entered into the system right now, not one admin's habit.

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

One employee can own **multiple assets** (one-to-many). Two machines
submitting the same employee name/email are linked to the same Employee
row — both appear under that employee in the dashboard.

`Employee.email` is **not DB-unique** (deliberately — see `models.py`).
The `/employees` add/edit forms warn on a duplicate **email** and require
an explicit "ยืนยันเพิ่ม" click to save anyway (two people can legitimately
share a work inbox). `Employee.telegram_chat_id` **stays DB-unique** — the
form always blocks a clash, no confirm-anyway.

**Full name (first + last together) is also a hard block, no
confirm-anyway** — `employees_new()` / `employees_edit()` reject an exact
`lower(name)` match outright. First name alone or last name alone can
still repeat freely (unrelated people sharing a given name, relatives
sharing a surname — this org has real cases of both), but the same full
name is always treated as the same physical person. This was tightened
after two real incidents on the same day, confirmed via
`SELECT ... GROUP BY name HAVING COUNT(*) > 1` on production:
"มนตรี ..." was reported duplicated first (suspected, never confirmed via
DB query, to be the pre-fix collector stale-Telegram-ID bug — see
"PowerShell quirks" — silently renaming an unrelated employee's row; the
admin then deleted what looked like the redundant "มนตรี" row before it
could be inspected, possibly losing that other person's history for
good). "วิรศรุต ..." turned up duplicated right after and *was* confirmed
via `created_at`/`updated_at`: two rows one day apart, identical
email/phone/department/branch, no Telegram ID on either — i.e. two
near-simultaneous collector submissions where the first missed the
name+department match (empty email/department on that particular
submission is the leading theory) and created a second row, and a
follow-up submission minutes later matched-and-backfilled the original
row instead of the new one. `_resolve_employee()` in `legacy.py` was
updated to match the same policy: its third-tier match (after
telegram_chat_id and email) is **full name alone**, not name + department
like before — matching on department too would let the collector
re-create a second row for someone who just changed departments (or
whose department was blank on one particular submission), which is
exactly the kind of duplicate this hard-block exists to prevent.
`backfill()` still updates department/branch/etc.
from whatever the collector reports once matched.

DB migration (run once on each environment upgrading from before this
change):
```bash
docker compose exec db psql -U itasset -d itasset -c "
DROP INDEX IF EXISTS ix_employees_email;
CREATE INDEX IF NOT EXISTS ix_employees_email ON employees (email);
"
```

### Telegram ID clash — show who's holding it, with a link (2026-09-16)

**Real user report**: adding/editing an employee with a Telegram ID
rejected with "Telegram ID นี้มีผู้ใช้งานแล้ว" even though the admin was
confident no one else was using that ID — a dead-end error with no way
to find out who was actually holding it. **Not a bug** — `Employee
.telegram_chat_id` really is DB-unique and the hard-block check really
did find a row — but the message gave no way to identify or fix the
clash, which is exactly the kind of stale/soft-closed row this file's
own "Employee linkage" incident write-up above already describes (e.g.
a departed employee who still holds an asset, soft-closed via
`is_active = False` — see "Employee deletion (PDPA erasure vs.
soft-close)" — keeps their `telegram_chat_id` indefinitely and silently
blocks reuse).

**Fixed**: `employees_new()` and `employees_edit()` (`web.py`) both now
put the clashing `Employee`'s `id`/`name`/`is_active` into `values`
alongside the existing `errors["telegram_chat_id"]` message —
`employees.html` (both the add-new modal and each row's edit modal),
`assets_inbox.html`'s row-edit modal, and `asset_detail.html`'s owner
edit modal (all three post through `employees_new()`/`employees_edit()`)
render this as "— \<name\>" linking to
`/employees?open_modal=editEmp-<id>` (`target="_blank"`, so the admin
doesn't lose whatever they were mid-typing in the form they're currently
in), plus "(ปิดใช้งาน)" when the holder is a soft-closed row. `GET
/employees` gained an `open_modal` query param (same pattern as
`settings_page`'s existing `open_modal` passthrough) so that link
actually reopens the clashing row's own edit modal directly, instead of
just landing on the unfiltered list. This is diagnosis, not a new rule —
the DB-unique/hard-block behavior itself is unchanged; an admin who
confirms the row is genuinely stale can now find and fix it (clear the
old ID, or delete the employee once they hold no assets — see PDPA
erasure below) in one click instead of hunting the whole list by eye.

**Tested**: `TestClient` against a temp SQLite DB — a soft-closed
(`is_active=False`) employee holding a Telegram ID blocks both a new
employee and an edit from reusing it, both responses include the
holder's name, the `/employees?open_modal=editEmp-<id>` link, and the
"(ปิดใช้งาน)" flag; following that link renders the employee list with
that exact row's modal `data-reopen="true"`.

**Resolving a real clash, once identified via the link**: there is no
dedicated "release this ID" action — an admin just does one of the two
things `employees_edit()`/`employees_delete()` already support: (1) open
the holding row's edit modal and blank the Telegram ID field, save (the
column is nullable, so this alone frees the ID for reuse immediately),
or (2) if that row holds no assets and is genuinely stale, delete it
outright (hard-deletes per PDPA erasure, freeing the ID as a side
effect). Only after one of these does the new/edited employee's save
with that same ID succeed.

### Employee deletion (PDPA erasure vs. soft-close)

`employees_delete()` in `web.py` branches on `emp.assets`, not on ticket
history:

- **Still holding an asset** → soft-close only (`is_active = False`).
  Not a real offboarding yet — the admin must transfer/release the
  asset first. Personal data is left alone.
- **No assets left** → **hard-delete the row outright**, including
  name/email/phone/`telegram_chat_id`. PDPA gives no legitimate reason
  to keep a former employee's contact info once there's no active
  asset link, so this is deliberate erasure, not a bug to "fix" back
  into a permanent soft-delete. `Ticket.employee_id` is nulled first
  (it's a nullable FK) so the delete doesn't hit a constraint — the
  IATF audit trail survives intact because `Ticket.reporter_name` /
  `reporter_contact` / `department` / `branch` are snapshotted onto the
  ticket at creation time, fully independent of the `Employee` row.
  Don't reintroduce a `has_tickets → soft-delete` branch here.

`asset_delete()` follows the same "check every FK before hard-deleting"
principle but can't erase-and-keep-history the way employees do (no
`Ticket.reporter_name`-style snapshot exists on `Asset`) — it just
**blocks** the delete with a flash message when `Ticket.asset_id` or
`ConsumableIssue.asset_id` rows reference it, telling the admin the
history is why. Same reasoning applies to any future hard-delete route:
check every FK pointing at the row being deleted before calling
`db.delete()` — Postgres has no `ON DELETE` clause on these FKs, so an
unguarded delete on a referenced row 500s instead of failing cleanly.

### Delete confirmation modals

Employee delete, asset delete, and consumable delete (all irreversible,
real-data-loss actions — consumable delete cascades its issue history
too) use a modal that requires typing `DELETE` before the submit button
enables, instead of a bare `onsubmit="return confirm(...)"`. Pattern:
a `<button type="button" data-bs-toggle="modal" data-bs-target="#id">`
carrying `data-*-action`/`data-*-name` (for shared modals reused across
table rows, e.g. `employees.html`/`consumables.html`) or a fixed
`action=` (for a single-instance modal, e.g. `asset_detail.html`'s own
delete button) + a modal with a text input wired to disable/enable the
danger button on `input`/`show.bs.modal`. Mirrors the pre-existing
typed-`DELETE` reject flow in `assets_inbox.html`. Lower-risk deletes
(department/branch/antivirus/topic) already refuse server-side when the
row is in use, so they're left on the simpler `confirm()` — don't
convert those unless the risk profile changes (e.g. the in-use guard
gets removed).

## Notification model

Two parallel channels, mirrored:

- **`NotificationOutbox`** table → Telegram (bot worker drains every
  ~25s in `_drain_outbox()`).
- **`Notification`** table → web bell (rendered in `_topbar.html`).

When admin notifications fire (new ticket, asset pending), both
channels get the same text. See `_enqueue_new_ticket_admin_pings()`.

Web `Notification.link` is followed automatically when the bell row
is clicked → user lands on the relevant page.

**Quick-claim ("รับงาน") button on a bell row**: `ctx()` in `web.py`
computes `topbar["claimable"]` — a `{Notification.id: Ticket.id}` dict —
by taking the `Ticket.id` out of each recent notification's `/tickets/{id}`
`link` and checking that ticket's **live** current state (`STALLED` +
`assigned_user_id IS NULL`), not the notification's frozen-at-send-time
meaning. This matters because a pool-broadcast "new ticket" notification
(`_enqueue_new_ticket_admin_pings()`'s self-pull branch) goes out to
*every* eligible admin identically — by the time any one of them opens
the bell, another admin may have already claimed it, so the button must
only appear when the ticket is still actually up for grabs.
`_topbar.html` renders the button (`POST /tickets/{id}/claim`) only for
notification rows present in `topbar.claimable`. The route
(`ticket_claim()` in `web.py`) always claims **for the logged-in user**
(no target picker, unlike `/assign`) via `assignment.claim_ticket()` —
previously-dead code with no caller anywhere in the app before this.
`claim_ticket()` already guards the race (raises `ValueError` if another
admin's `assigned_user_id` beat this one there); the route catches that
and flashes "งานนี้มีคนรับไปแล้ว" instead of a stack trace. Scoped to the
web bell only, not the Telegram side — admins monitoring Telegram get
their own dedicated `TICKET_CREATED_ADMIN` push per
`_enqueue_new_ticket_admin_pings()`, which is a separate flow with no
"claim" button of its own (not part of this feature).

**Auto-cleanup**: read notifications older than 30 days are deleted
automatically by the warranty checker thread (runs every 24h). Unread
notifications are never auto-deleted.

**Warranty/AV notifications**: `_warranty_checker_loop()` in `main.py`
fires one notification at T-3 days and one at T-0 (expired) per asset.
Deduplication checks `(Notification.kind, .link, .title)` against what's
already been sent for that asset before inserting — `title` alone
already differs deterministically between the T-3 and T-0 wording, so
no extra marker is needed. **Do not go back to embedding a `[dedup:...]`
tag inside `body`** — that used to leak the literal tag text into what
the admin actually reads on both the bell and (now) its Telegram mirror,
e.g. "...จะหมดอายุในอีก 3 วัน [dedup:antivirus_expiring_34_3d]". The person
identifier shown (`who`) is the asset's **employee name + department**
(e.g. "ปนัดดา QC") when the asset has an owner, falling back to
`pc_name`/`device_code`/`serial_number` only for unowned stock assets —
not the machine's `pc_name`, which used to be shown even for
owned assets and read as meaningless internal jargon to an admin
skimming the bell.

**Generic bell → Telegram mirror (`User.notify_telegram`)**:
`web_notify()` (`assignment.py`) mirrors *every* web bell notification
it creates to Telegram as a `NotificationKind.BELL_MIRROR` /
`NotificationOutbox` row — title + body verbatim, no per-kind template —
gated on three conditions all being true for that specific recipient:
`User.is_active`, a linked `User.telegram_chat_id`, and
`User.notify_telegram` checked. `notify_telegram` defaults `True` in the
DB column, so a freshly created account (or any account before this
column existed) keeps behaving exactly as before. Toggled per-account
via the "รับแจ้งเตือน Telegram" column on `/settings?tab=staff`
(`/users/{id}/toggle-notify-telegram`) — disabled in the UI whenever
that user has no `telegram_chat_id` linked, since there's nowhere to
send it.
- Pass `mirror_telegram=False` to `web_notify()` at any call site that
  already arranges its own dedicated, differently-formatted Telegram
  push for the same event — currently `assign_new_ticket()`'s
  round-robin-assignee call and `_enqueue_new_ticket_admin_pings()`'s
  pool-broadcast call, both of which already add a nicely-templated
  `NotificationKind.TICKET_ASSIGNED`/`TICKET_CREATED_ADMIN` outbox row
  (with `kb_ticket_actions` buttons) for that same recipient a few lines
  earlier in the same request. Passing the default `True` there too
  would double-send: one nicely formatted message, one generic
  bell-mirror echo of the same event.
- **This flag never affects the employee-facing channels** —
  `enqueue_status_notification()` (ticket status → reporter) and
  `_enqueue_new_ticket_admin_pings()`'s own unconditional
  `NotificationOutbox` add (new ticket → assignee/pool, regardless of
  `notify_telegram`) are untouched by design. An admin unchecking
  "รับแจ้งเตือน Telegram" opts out of the generic mirror (asset-pending,
  warranty/AV, ticket reassigned-to-them, ticket status change on a
  ticket they're the assignee of) but still gets pinged normally the
  moment a new ticket actually lands on them — that path was a deliberate
  prior design decision ("notifications must arrive on both channels")
  and stays ungated.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE users ADD COLUMN IF NOT EXISTS notify_telegram BOOLEAN DEFAULT TRUE NOT NULL;
"
```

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

## Explanation popovers (click, not hover) (2026-09-17)

**Real user ask**: every explanatory ⓘ hint in the app used to be a
Bootstrap **tooltip** (`data-bs-toggle="tooltip"` + `title="..."`,
hover-triggered) — the user pointed out that on a small modal the mouse
cursor itself sits right on top of the text it's supposed to be
explaining, making a real sentence hard to read. Asked for a click-to-
reveal button instead, and for this to apply to **every** existing
hover-tooltip in the app, not just new ones.

**Mechanism**: `data-bs-toggle="popover"` + `data-bs-trigger="focus"` +
`data-bs-content="..."` (content goes in `data-bs-content`, not `title`)
on a focusable element (a real `<button>`, or a `tabindex="0"` `<i>`/
`<span>`). `base.html` initializes every matching element
(`document.querySelectorAll('[data-bs-toggle="popover"]').forEach(el =>
new bootstrap.Popover(el))`), same shape as the pre-existing tooltip
init loop right above it. `trigger: "focus"` is Bootstrap's own
documented recipe for "click to show, click elsewhere to dismiss" — a
click focuses the element (shows the popover), and losing focus (click
elsewhere, or tab away) hides it again, with no separate close button or
JS click-outside handler needed.
- An element inside a clickable `<a>` (the dashboard's MTTR ⓘ icon,
  inside a KPI card that links to `/reports/tickets`) keeps its
  `onclick="event.preventDefault(); event.stopPropagation();"` — without
  it, clicking the icon to open the popover would also navigate away.
- The old tooltip init loop in `base.html` is kept (not deleted) for any
  future short, one-word hover label — it's just that every existing
  *explanatory* (multi-word) hint has been moved off it. Plain `title="..."`
  attributes on ordinary icon buttons (ดูรายละเอียด, พิมพ์ใบงาน, etc.)
  are unaffected — those are short labels, not explanations, and stay as
  native browser tooltips.
- **Converted, all 7 of the app's previous hover-tooltips**: the ผู้ตรวจสอบ/
  Telegram-notify/Email-notify disabled-toggle explanations and the
  bot-username field hint on `/settings?tab=staff`/`?tab=system`, the IATF
  cutoff-date hint on `/settings?tab=purge`, and the stale-sync/MTTR
  KPI hints on the Dashboard.

### `ผลการดำเนินการ` explanations + a "ปุ่มบันทึกและปิดงาน" indicator column

Real user ask, same session: Settings → ตัวเลือก → ผลการดำเนินการ (the
`TicketResultOption` table/modals — see "Ticket result options" below)
had 4 flag columns with no explanation of what any of them actually do,
plus no visible indicator at all for "ปุ่มบันทึกและปิดงาน" even though
that button's behavior (always enabled, no per-option flag — see "Real
production bug (2026-09-02)") is exactly the kind of thing worth
explaining. Asked for formal, concise, non-cluttering explanation text
for all 5 concepts (บังคับกรอก Root Cause, นับใน MTTR, เก็บเข้า AI,
ปุ่ม "บันทึก", ปุ่ม "บันทึกและปิดงาน"), via the click popover above.

- **`result_flag_help(key)`** — a Jinja macro defined at the top of
  `settings.html` (right after `{% block content %}`), returning one ⓘ
  popover button for a given flag key, its Thai copy stored in one
  `texts` dict inside the macro. Used on: the options table's 5 column
  headers, and each of the New/Edit modal's 4 checkbox rows (`allow_save`'s
  row) — the same explanation shown wherever that flag is either
  *displayed* (the table) or *toggled* (the modals).
- **New 5th table column, "ปุ่ม \"บันทึกและปิดงาน\""** — originally shipped
  the same session as a plain fixed checkmark with no backing DB column
  (matching the 2026-09-02 "every option must always support closing, not
  admin-configurable" rule at the time). **Reversed a few hours later, same
  session** — see "Ticket result options" → "'บันทึกและปิดงาน' checkbox
  reintroduced (2026-09-17)" below for the real reasoning: the user wanted
  a genuine per-option checkbox back, worried an admin could accidentally
  close a ticket via a non-final result like "รออะไหล่". It's a real
  checkbox in both modals again now, backed by `TicketResultOption
  .allow_save_and_close`, with the seeded "เสร็จสิ้น ปิดงาน" option's
  checkbox force-checked + disabled so there's always at least one option
  that can genuinely close a ticket.

**Tested**: `TestClient` against a temp SQLite DB — `/settings?tab=options`
and `/` (dashboard) both render with zero remaining
`data-bs-toggle="tooltip"` HTML attributes (only the one literal
occurrence left is inside `base.html`'s own inline `<script>`, which
initializes the old mechanism, not a live tooltip), and both render at
least the expected number of `data-bs-toggle="popover"` elements. **Not
tested**: the actual click → popover-appears → click-elsewhere → dismiss
interaction in a live browser (no GUI display this session) — confirm on
a real machine that the popovers render, position correctly near modal
edges, and dismiss on outside click before considering this fully done.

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

## PowerShell quirks (collector)

- Source file is **UTF-8 with BOM** — required for PS 5.1 to read the
  Thai strings correctly (cp874 mojibake otherwise).
- **`$PSCommandPath` is empty for a ps2exe-compiled `.exe`** — it's only
  set when running the raw `.ps1`. Anything that needs "where am I running
  from" (`Restart-Elevated`'s UAC re-launch, `Get-ExeDirectory`'s
  session-cache folder) must check `$PSCommandPath` first for the dev/.ps1
  case, then fall back to
  `[System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName`
  for the compiled-exe case. Don't rely on `$PSCommandPath` alone or it'll
  work in dev testing and silently break in the shipped `.exe`.
- `pwsh` is not always present. Use `powershell.exe` for build scripts.
- `Get-PackageProvider -Name NuGet` needs `Install-PackageProvider
  -Scope CurrentUser` first on fresh machines (admin not required).
- `ps2exe` v1.0.18, installed via `Install-Module ps2exe -Scope
  CurrentUser`. `build.ps1` handles this. The build machine may have an
  older version (v0.5.0.34) already installed — if token still shows
  empty at runtime, run `Install-Module ps2exe -Scope CurrentUser -Force
  -AllowClobber` to upgrade.
- Config is baked into the `.exe` as **base64** (not a here-string) to
  avoid ps2exe parse failures. The marker is `##CONFIG_B64##`; build.ps1
  base64-encodes `config.json` before injecting.
- The decoded config is stored as **`$script:embeddedConfig`** (not bare
  `$embeddedConfig`) so that `Read-Config` can see it across the
  ps2exe-compiled scope boundary. Do not remove the `$script:` qualifier.
- The guard that checks whether the marker was replaced uses **`try/catch`
  on `[Convert]::FromBase64String`** — not a string comparison. The old
  `-ne '##CONFIG_B64##'` guard caused build.ps1's `Replace()` to replace
  both occurrences (marker AND the guard string), making the guard always
  false and the token always empty. Do not revert to the string comparison.
- **`Invoke-RestMethod` is NOT used** for HTTP calls — it misreads UTF-8
  Thai text on PS 5.1. All requests go through `Invoke-HttpUtf8`, which
  uses `System.Net.HttpWebRequest` with an explicit `StreamReader(…, UTF8)`
  to guarantee correct decoding. Do not replace it with `Invoke-RestMethod`.
- **`[string]$param = $null` becomes `""` in PS 5.1** — `$null -ne $param`
  is always `$true`. Use `if ($param)` (falsy-check) to test for a missing
  optional string. This matters in `Invoke-HttpUtf8`: the `$BodyJson`
  parameter uses `if ($BodyJson)` so GET requests don't write a body.
  Reverting to `$null -ne $BodyJson` will make every GET attempt to open a
  request stream and crash with "Cannot send a content-body with this verb."
- **`HttpWebRequest.GetResponse()` throws for any non-2xx** — wrap it in
  `try/catch [System.Net.WebException]` and read `$_.Exception.Response`
  stream to extract the actual error body before re-throwing. Without this,
  callers only see "500 Internal Server Error" with no context.
- **`Set-DOConfig` has NEVER been a real cmdlet.** Confirmed by direct
  testing (`Get-Command Set-DOConfig` resolves to nothing, elevated or
  not, on every machine checked): the `DeliveryOptimization` module only
  ever exported `Get-DOConfig`, `Get-DODownloadMode`, and
  `Set-DODownloadMode` — `Set-DOConfig` was a typo/confusion with the
  (real) `Get-DOConfig`. This was the cause of a real production bug
  (admin sets item 2 to "ปิด", applies, restarts, and finds it back to the
  old value) — every use of item 2 was silently falling straight to a
  registry-only fallback whose restart-reliability was never conclusively
  confirmed one way or the other. Fixed by calling the real
  `Set-DODownloadMode -downloadMode <CdnOnly|Internet>` — but that surfaced
  two further, real, confirmed problems in turn:
  1. **It runs `Invoke-CimMethod` under the hood, which hung indefinitely
     — no error, no UI update, whole dialog frozen — when called directly
     on this dialog's STA UI thread**, confirmed with items 1+2 ticked (a
     background job running the identical CIM call from a plain console
     process completed in well under a second, ruling out "the WMI
     provider itself is slow" — same class of apartment conflict as item
     4's DISM/RPC_E_CHANGED_MODE below, just manifesting as a silent hang
     instead of a thrown error). Fixed the same way as item 4: item 2 is
     `Start-DOModeJob`, an async job on a background MTA Runspace via
     `BeginInvoke`, with a `System.Windows.Forms.Timer` polling for
     completion (simulated progress on the shared `$progressBar`/
     `$lblApplyStatus`) and a hard 10s cutoff so a hang there can never
     freeze the dialog again — it surfaces as a normal, reported timeout
     instead. Because item 2 is no longer synchronous, item 4's own
     dispatch and everything after it (items 5/6/7/9/8, the final close)
     had to move into a `$continueAfterItem2` continuation — same "resume
     the rest of the sequence from an async completion callback instead of
     falling through linearly" shape `$continueAfterItem4` already uses
     one level in for item 4.
  2. **`Set-DODownloadMode` writes to the same registry tree Group
     Policy/Intune uses for this setting.** The instant anything writes
     there, Windows Settings' "Allow downloads from other devices" page
     shows "Some of these settings are managed by your organization" and
     **permanently greys out the real toggle** — confirmed in the field,
     and confirmed via `Get-DOConfig`'s `DownloadModeProvider` reporting
     `AdminProvider` after the fact. This has nothing to do with this
     dialog's own control-locking (`$dialogLock`/`$batchState` only ever
     disable buttons *inside* the IT-Tools window itself) — it's a genuine
     side effect of that specific cmdlet on the live OS setting, and it
     doesn't matter who calls it or how. **There is no supported way to
     clear an `AdminProvider`-set value back to "editable via the Settings
     UI"** — the `DeliveryOptimization` module exposes no
     clear/unset/reset method for this (confirmed via
     `Get-CimClass MSFT_DeliveryOptimizationConfig`: only `SetDownloadMode`
     and three rate-limit setters exist, nothing that removes a value),
     and the state isn't a plain registry key either — it lives in
     `dosvc`'s own state store
     (`...\ServiceProfiles\NetworkService\...\DeliveryOptimization\State\*.dat`),
     and even wiping those files (service stopped, all three `.dat` files
     deleted, service restarted) did **not** clear `AdminProvider` in the
     field, so the real backing store for that tag is still unknown.
     **This was an explicit, informed user decision, not an oversight**:
     a read-only-status-plus-"open the real Settings page" version was
     shipped first specifically to avoid this lock, then explicitly
     reverted back to writing via `Set-DODownloadMode` once the tradeoff
     was understood — controlling item 2 the same way every other item in
     this dialog works was judged worth more than keeping that one
     Settings page's toggle clickable. Only two options are offered
     (ปิด/เปิด → `CdnOnly`/`Internet`) rather than the original three —
     "LAN เท่านั้น" was dropped at the user's request to keep this a simple
     on/off choice.
  Every other `Set-*`/`Get-*` in this dialog was individually re-verified
  to be a real, existing cmdlet (`Rename-Computer`, `Set-WinSystemLocale`,
  `Set-TimeZone`, `Set-LocalUser`, `Get-WinUserLanguageList`/
  `Set-WinUserLanguageList`, `Install-Language`/`Get-InstalledLanguage`,
  `Set-Service`, `Get-ScheduledTask`/`Disable-ScheduledTask`/
  `Enable-ScheduledTask`) — item 2 was the one spot silently calling a
  name that never existed. Separately, item 6's `Sync-NtpTime`
  (`sc.exe`/`w32tm.exe`, external processes) and item 9's
  `Get-ScheduledTask`/`Enable-ScheduledTask`/`Disable-ScheduledTask` (CIM-
  based, same general technology as `Set-DODownloadMode`) were both
  audited for the same STA-thread-hang risk: external process calls don't
  need the calling thread to pump messages at all (categorically
  different from in-process `Invoke-CimMethod`), and the `ScheduledTask`
  cmdlets were directly reproduction-tested — a WinForms form calling them
  from its own `Shown` event (i.e. from inside an active `ShowDialog()`
  message pump, the same condition item 9 actually runs under) completed
  in ~2-3s for both the read and the write path, no hang. Neither item
  needed a fix.
- **`Test-ValidComputerName` (item 1) mirrors Windows' own real computer-
  naming rules**, not just "A-Z 0-9 - and ≤15 chars": also rejects a name
  that's all-digits (Windows disallows this for NetBIOS compatibility)
  and one that starts or ends with a hyphen. A name this function accepts
  won't turn around and get rejected by Windows itself a step later.
- **`cbNoExpiry` ("ไม่มีวันหมดอายุ") checkbox next to `$dtExpire`** — for AV
  that ships free/unlimited with Windows (Defender), which has no real
  expiry date. Checking it disables `$dtExpire` and sends `AVExpireDate=''`
  instead of a formatted date; `legacy._submit()` already treated an empty
  string as "clear the field" (`if val == "": val = None`) before this was
  added, so no backend change was needed. Pre-checks itself on load when
  `$script:Existing.AVExpireDate` is present but empty (server's `_fmt()`
  renders a NULL `antivirus_expiry` as `""`, not a missing key) — without
  this, re-running the collector on a machine whose web-edited record was
  deliberately set to "no expiry" would silently reintroduce a fake
  +1-year default and overwrite that. Mirrors `$dtExpire.Enabled` in every
  lock/unlock branch (existing-owner lock, stock-mode toggle) so the
  checkbox can't be toggled somewhere the date picker itself is locked.
  The web `/assets/{id}/edit` form (`asset_form.html`) has the same
  `#cbNoExpiry` checkbox for the same reason — checking it `disabled`s
  `#antivirusExpiryInput` so it's simply absent from the submitted form,
  which `_apply_asset_form()` already treats as "clear the field" via
  `parse_date(None) -> None` (no backend change needed there either).
  Pre-checks itself whenever `a.antivirus_expiry` is already `None` on
  an existing asset — unambiguous in this direction since it's reading
  the live DB column, not a re-serialized JSON field.
- **Submit button enable/disable rules** (managed by `Apply-EmployeeLock` +
  the existing-owner check in `Update-FormState`):
  - No employee selected → disabled
  - Employee selected → enabled (if config valid)
  - Stock mode (cbStock checked) → enabled regardless of employee
  - Machine already has owner in backend (`$script:Existing.User` non-empty) → disabled + all fields locked, message shown
- **Employee dropdown selection must always overwrite Email/Phone/Telegram
  ID/Dept/Branch — clearing them when the newly-picked employee has no value
  on file, not just skipping the assignment.** The `cbUser.Add_SelectedIndexChanged`
  handler used to do `if ($emp.telegram_chat_id) { $tbTelegram.Text = ... }`
  with no `else`, so switching from an employee/machine-owner that *had* a
  Telegram ID to one that doesn't left the stale ID sitting in the textbox
  (it can arrive from `$script:Existing` pre-filling the field with this
  machine's *previous* owner's Telegram ID before the technician reselects).
  On submit, that stray ID reaches `_resolve_employee()` in `legacy.py`,
  which matches on `telegram_chat_id` **before** name — it finds the
  unrelated old employee row and `backfill()` renames it to the newly typed
  name, producing what looks like a duplicate employee (two rows, same
  name, one with the phantom Telegram ID and asset count, one untouched).
  Fixed by always setting `$tbEmail.Text` / `$tbPhone.Text` /
  `$tbTelegram.Text` to the matched employee's value **or `''`** — never
  leave the previous selection's text in place. Duplicate rows already
  created by this bug must be cleaned up manually (transfer assets off the
  bad row via the asset detail page's Transfer, then delete the row from
  `/employees`) — the fix only prevents new ones.
- **The employee combo (`cbUser`) is `DropDownStyle = 'DropDown'`, not
  `'DropDownList'`** — lets the tech type to filter a long employee list
  (`AutoCompleteMode = SuggestAppend` / `AutoCompleteSource = ListItems`).
  Because of that, the match-and-autofill logic (`Sync-SelectedEmployee`)
  is wired to **both** `Add_SelectedIndexChanged` *and* `Add_Leave`, not
  just the former — a `DropDown`-style combo only fires
  `SelectedIndexChanged` when an item is picked via the open dropdown
  (click or keyboard); typing the exact name from the AutoComplete
  suggestion and tabbing away never sets `SelectedIndex`, so relying on
  `SelectedIndexChanged` alone would leave `$script:SelectedEmp` (and the
  submit-button gate) stale for that flow. For the same reason, the
  submit-button validation checks `$script:SelectedEmp`, **not**
  `$cbUser.SelectedItem` — the latter is `$null` after a typed-then-tabbed
  selection even though a valid employee is in fact selected.
- `build.ps1` embeds `settings.ico` (repo root) as the exe icon if the
  file exists; uses hashtable splatting for `Invoke-PS2EXE` parameters.
- `AppsScript.gs` is **not** embedded in the `.exe` — the here-string
  embedding caused ps2exe runtime parse errors and the variable was
  unused. The file exists as reference only.
- Built binary goes to `client/output/ITAssetSync.exe`.
- If the `.exe` cannot reach the backend on startup, it automatically
  shows the Server Setup dialog so the user can correct the URL.
- Users can override `webAppUrl` at runtime via the Server Setup dialog
  (persisted to `%LOCALAPPDATA%\ITAssetSync\server.json`); the token
  stays from the baked config.
- **Logout button** ("ออกระบบ") in the main window calls `Clear-Session`
  (wipes `session.json` and nulls `$script:Session`) then sets
  `$script:LogoutRequested = $true` before closing the form. The
  entry-point `while ($true)` loop re-runs `Ensure-LoggedIn` (shows
  login dialog — including the "เปลี่ยน URL" link for URL changes); if
  that login succeeds the loop reopens the main window, if the user
  cancels/closes it instead the loop `break`s and the app exits — see
  "Login is mandatory" below. Closing via "ปิด" leaves `LogoutRequested =
  $false` and exits the loop normally.
- **Login is mandatory — canceling or closing the login dialog exits the
  app, it never falls through to the main window.** The entry point does
  `if (-not (Ensure-LoggedIn)) { exit 0 }`, and the post-logout re-login
  in the `while ($true)` loop does the same (`break` instead of
  continuing). This was previously `Ensure-LoggedIn | Out-Null` — the
  boolean result was discarded, so canceling login (Cancel button, the
  window's own X, or abandoning "เปลี่ยน URL" partway) still silently
  opened the fully-working main window. Confirmed as a real-world bug: a
  tech closing the login dialog (thinking that closes the whole app) saw
  the main window open anyway with no login performed. The main window
  was reachable without logging in because `Invoke-WebApp` *always* sends
  the static `Config.token` (Phase A, baked into the `.exe`, independent
  of login) on every request regardless of whether a Bearer session
  exists — the server accepts that token on its own (see "Authentication
  model"), so an unauthenticated collector could still fully operate.
  Gating entry to the main window on a successful `Ensure-LoggedIn` is
  what actually closes this off; `Invoke-WebApp` still sends both the
  static token and the Bearer header together when logged in, unchanged
  — that dual-send is fine (harmless, server-documented) once nothing can
  reach it without logging in first.
- **Single-instance guard**: a `Global\ITAssetSync_SingleInstance` named
  `System.Threading.Mutex`, acquired right at the top of the entry point
  (before even `Read-Config`), refuses a second launch with a MessageBox
  and `exit 0` instead of opening a second copy. `Global\` (not a plain
  session-local name) so it blocks across different Windows logins on the
  same machine too (e.g. one local session, one over RDP) — two copies
  racing the same `session.json` cache file, or two winget jobs (item 8)
  firing at once, produced confusing errors rather than corruption, but
  there was no reason to allow it. Mutex creation is wrapped in its own
  `try {} catch {}` that **fails open** (lets the app launch normally) if
  acquiring a `Global` mutex itself errors (can happen on a locked-down
  machine) — missing this check occasionally is far cheaper than the app
  refusing to start at all over an unrelated permission quirk. Held via
  `$script:AppMutex` for the process's lifetime; released automatically
  by Windows when the process exits, no explicit `ReleaseMutex()` needed.
  Verified with two real processes: second launch while the first holds
  the mutex correctly fails to acquire it; a third launch after the first
  exits correctly acquires it again. **Re-verified against the real
  compiled `.exe` after the WinForms→WPF migration** (user asked to
  explicitly confirm this still holds post-redesign): launched
  `client/output/ITAssetSync.exe` twice — the first opened normally
  (Login dialog), the second immediately showed the "กำลังทำงานอยู่แล้ว"
  MessageBox and never opened a second window. Mechanism is untouched by
  the WPF rewrite (it's plain `System.Threading.Mutex`, unrelated to
  WinForms/WPF either way) — this was a confirmation, not a fix.

## Windows Config dialog (`Show-SystemSettingsDialog`, collector)

The "ตั้งค่า Windows" button on the main collector window opens a secondary
admin-tools form — unrelated to asset submission, just a curated set of
Windows settings IT commonly wants to push from one tool while already on
site at a machine. Lives entirely in `ITAssetSync.ps1` alongside the
asset-sync form; `client/test-syssettings.ps1` is a **read-only** headless
harness (never calls any `Set-*`) for sanity-checking the `Get-*` side
without opening the GUI — reuse that pattern for any new item's `Get-*`
helper rather than adding a new ad-hoc test script.

- Every item follows the same shape: a `Get-*` (no admin needed) that reads
  the current value into a master `CheckBox`'s label, paired child controls
  (radio/combo/textbox) that stay `Enabled = $false` until the checkbox is
  ticked, and a `Set-*` applied only from the single shared "ตกลง (Apply)"
  button — **not** one Apply button per item. Ticking several items and
  clicking Apply once already applies all of them in one pass and shows one
  combined "ทำสำเร็จ:" / "ผิดพลาด:" summary — don't add a "do this one now"
  per-section button, the whole point of this design is one batch.
- Items needing `HKLM`/system policy access (1 Rename, 2 Delivery
  Optimization, 3 System Locale, 6 Time Zone, 7 account password) get
  `if (-not $elevated) { $cbN.Enabled = $false; $cbN.Text += '  [ต้อง Admin]' }`.
  Item 5 (input hotkey) writes `HKCU` only and is deliberately **not**
  gated — no admin needed for a per-user setting. Item 4 (display language)
  is not elevation-gated either — since the "Add a language" rework (see
  below), all it ever does itself is `Set-WinUILanguageOverride`, a
  per-user call that needs no admin rights.
- **The top warning banner's item list must be kept in sync with every
  `if (-not $elevated)` gate below it** — found via audit that item 6 (Time
  Zone) was already being disabled when not elevated but the banner text
  never mentioned it, silently telling non-admin users only 1/2/3/4 were
  locked. Fixed alongside adding item 7 (both are elevation-gated, both are
  now listed). Any new admin-only item needs the same banner update, or a
  non-admin user will tick a checkbox that's actually still disabled and
  get no explanation why. Item 9 (Windows Update, below) was added to this
  same list when it was introduced — don't repeat the item-6 omission.
- **Item 4 (`เพิ่ม Thai เข้ารายการ` / `ตั้ง Thai เป็น Display`) runs
  asynchronously via `Start-LanguagePackJob`, verifies the language pack
  is actually confirmed installed, and reports real failures — it does
  not silently "succeed" on a failed download anymore.** This replaced an
  earlier synchronous `Add-LanguageAndDisplay` (now deleted entirely) in
  two stages:
  1. First, `Install-Language`'s swallowing `try { ... } catch {}` was
     removed so a real failure (no internet, Windows Update servicing
     busy, etc.) reached the caller instead of silently reporting
     "success" with nothing actually installed, and a `Test-LanguagePackInstalled`
     helper (checks `Get-InstalledLanguage` first, falls back to
     `Get-WindowsCapability -Online -Name "Language.Basic~~~$Tag~*"` for
     builds missing that module) was polled for up to 90s after
     `Install-Language` returns, since some builds finish committing the
     capability a few seconds after the cmdlet returns.
  2. That synchronous version then hit a second, real, separate bug:
     **`Install-Language`/`Get-WindowsCapability` (DISM under the hood)
     throw `Cannot change thread mode after it is set` (`RPC_E_CHANGED_MODE`)
     if called on the same thread as the "international settings" cmdlets
     (`Get/Set-WinUserLanguageList`, `Get/Set-WinUILanguageOverride`)** —
     a real, documented conflict, not a timing/flakiness issue. DISM wants
     an MTA apartment; the main thread is STA (required by ps2exe's
     `-STA` build flag, the WinForms message loop, and the
     international-settings cmdlets themselves, which are STA-only). A
     .NET thread can only commit to one COM apartment model for its life.
     Confirmed by testing: calling the DISM-touching calls non-elevated
     reproduced the exact error; moving them to a fresh thread with
     `ApartmentState = MTA` made the same non-elevated call fail with a
     plain "Access is denied" instead (the real barrier elevation exists
     to solve), confirming the thread-mode conflict itself was gone.
  3. **Then a third, real, production report: with the crash fixed, item
     4 could for the first time actually reach a real multi-minute
     language-pack download — and the whole dialog froze solid for that
     entire duration with zero visible feedback**, since the synchronous
     version blocked the UI thread's own message pump (no repaint, no
     Timer ticks, nothing) for as long as `Install-Language` took. This
     is what `Start-LanguagePackJob` actually fixes: `Install-Language` +
     the verification poll now run on a background MTA Runspace via
     `BeginInvoke` (not a blocking `Invoke`), with a `System.Windows.Forms.Timer`
     on the main thread polling for completion — same architecture as
     `Start-WingetJob` for item 8, and it's what makes a live status
     label, a progress bar, mouse-wheel scrolling, and moving/minimizing
     the window all keep working *while the pack downloads*, instead of
     the dialog appearing hung. Confirmed by testing: a watch `Timer` on
     the same form kept ticking throughout the job's run, proving the UI
     thread's message loop never blocks. `Test-LanguagePackInstalled` is
     re-declared inside the Runspace via
     `$ps.AddScript("function Test-LanguagePackInstalled { ${function:Test-LanguagePackInstalled} }")`
     as an earlier statement on the same `[powershell]` instance (a fresh
     Runspace has no visibility into the caller's functions;
     `${function:Name}` yields a function's body as text).
  Adding the language to the preference list (`Get/Set-WinUserLanguageList`)
  stays inline in the `btnOK` handler before starting the job — that part
  is fast and STA-only, no reason to move it off the main thread. On
  success, `$needsRestart` is set — a newly-installed language pack needs
  a restart to fully apply system-wide (spell check, handwriting, etc.),
  same reasoning as Rename/System Locale. `Start-LanguagePackJob`'s
  progress bar fill is **deliberately simulated (not real %)** — there is
  no percentage available from `Install-Language` itself, so it creeps
  toward 90% over ~30-40s and holds until the job actually completes,
  then jumps to 100.
- **Ticking items 4 and 8 together now genuinely requires the sequencing
  it looks like it needs, unlike before this rewrite.** Because item 4 is
  now async too, `$btnOK`'s handler can't just fall through linearly from
  item 4 to items 5-9 to item 8 the way it did when item 4 was
  synchronous — the items after 4 (5/6/7/9, then item 8 if ticked) are
  factored into a shared `$continueAfterItem4` scriptblock, called either
  immediately (item 4 not ticked, or its instant `rbDispSetEn` branch) or
  from `Start-LanguagePackJob`'s own `-OnComplete` (the two branches that
  actually install something). `$applied`/`$errors`/`$needsRestart` are
  threaded through as explicit parameters to `$continueAfterItem4` rather
  than relying on closure capture timing, to avoid exactly the kind of
  stale-snapshot bug that closures over mutable state are prone to.
- **`$form` and `$dialogLock` are threaded into `$continueAfterItem4` (and
  its nested `$onWingetComplete`) as explicit parameters (`$formRef`/
  `$lockRef`), same as `$applied`/`$errors`/`$needsRestart` above — not
  read via `$script:` from inside the closure.** Hit in the field with
  items 1+2 ticked (no item 4/8 involved, so no async job at all): "The
  property 'Tag' cannot be found on this object" — PowerShell's error for
  setting a property on `$null` — right at `$form.Tag = ...` inside
  `$continueAfterItem4`. A first attempt aliased `$form` to a `$script:`
  variable (`$script:WCDialogForm`) on the theory that `$script:` scope is
  a direct, closure-proof lookup — **this did not fix it**: a real
  follow-up field report hit the exact same error afterward (now caught by
  the added `try/catch` safety net rather than crashing outright, but
  still firing), and additionally left the dialog completely unresponsive
  afterward, because `foreach ($c in $dialogLock)` in the catch block was
  *also* a closure-captured reference and silently iterated over nothing.
  The actual mechanism: `$continueAfterItem4` and `$onWingetComplete` are
  built via `.GetNewClosure()`, and a `$script:`-qualified variable
  reference from *inside* a `.GetNewClosure()`'d block resolves against
  that closure's own private session state, not the real script-file-level
  scope the variable was originally set in — so `$script:WCDialogForm`,
  set once in the outer function body before any closure exists, is never
  visible from inside a closure built later, regardless of nesting depth.
  Plain (non-`$script:`) local variables referenced inside a scriptblock
  *do* get captured correctly by `.GetNewClosure()` — that's exactly why
  `$applied`/`$errors`/`$needsRestart`/`$deferredApplied` already worked —
  so the fix generalizes that same pattern to `$form`/`$dialogLock`
  instead of reaching for `$script:` a second time. The finalization block
  keeps its `try/catch` safety net around the `.Tag`/`.Close()` calls —
  if this (or anything like it) still somehow fails, it shows a normal
  error `MessageBox` and re-enables `$lockRef` instead of freezing into a
  native unhandled-exception dialog with no way out.
- If any *applied* item needs a restart (currently: Rename, System Locale —
  tracked via the shared `$needsRestart` flag inside the Apply handler),
  `Show-RestartPrompt` pops up afterward with an explicit choice: "ตกลง
  (รีสตาร์ทใน 10 วิ)" (`shutdown.exe /r /t 10`) or "ยกเลิก" (close, restart
  manually later) — auto-closes with **no** restart after a 10-second
  countdown if the user doesn't pick either. Don't restart unprompted just
  because a change needs one.
- **Item 7 (`ตั้งรหัสผ่านบัญชี Windows`)** sets a **local** Windows account's
  password via `Set-LocalUser` (the built-in `LocalAccounts` module — same
  "native cmdlet over shelling out" style as every other `Set-*` here).
  Deliberately targets a **picker of every local account on the machine**
  (`Get-LocalAccountsList`, disabled ones shown with a "(ปิดใช้งาน)" suffix
  in the combo, not filtered out) rather than being hardcoded to only ever
  touch `$env:USERNAME` — an IT tech visiting a machine with multiple
  local accounts (or the one they need is currently disabled) must still
  be able to target a different account, not just whoever happens to be
  logged in. **The combo's initial *selection*, however, defaults to
  whichever account matches `$env:USERNAME`** (falls back to index 0 if
  the current user isn't in the local-account list at all, e.g. a domain
  account) — this only saves the common "reset my own password" case an
  extra dropdown click and does not remove any other account from the
  list; picking a different row still works exactly as before. The
  optional "บังคับให้เปลี่ยนรหัสผ่านตอน login ครั้งถัดไป" checkbox is a separate
  ADSI `PasswordExpired` flag set in `Set-LocalAccountPassword` — there is
  no such parameter on `Set-LocalUser` itself, so don't try to fold it into
  that one call. Both the new-password and confirm-password textboxes
  (`$tbPw1`/`$tbPw2`) have their own independent "แสดง/ซ่อน" toggle button
  (`$btnShowPw1`/`$btnShowPw2`) flipping `UseSystemPasswordChar` — enabled
  and disabled together with the rest of item 7's controls via `$cb7`'s
  `CheckedChanged` handler, same as every other child control in this
  section.
- **The shared Apply flow (`$btnOK`'s handler) always confirms before
  doing anything, locks the whole dialog for its entire run (not just
  while item 8's job is active), and shows live per-item status +
  progress.** All three were added after real usage feedback:
  - **A Yes/No `MessageBox` fires before any item runs**, regardless of
    which items are ticked — a stray click must never start applying
    changes (some hard to reverse) with no chance to back out. Answering
    anything but Yes is a no-op; nothing is locked or touched.
  - **`$script:ApplyBatchRunning` is set `true` right after that
    confirmation, before item 1 even runs — not only when item 8 ends up
    ticked.** Every item's group box (`$gb1`-`$gb7`, `$gb9`, `$gb10`),
    `$cb8` itself, and `$btnElev`/`$btnCancel`/`$btnOK` are disabled at
    that point and stay disabled until the whole run finishes, because
    item 4 (like item 8) can now run for minutes in the background (see
    item 4 above) — the dialog must stay fully locked for that whole
    window, not just during item 8's own job. `Add_FormClosing`'s
    `$script:ApplyBatchRunning` check (see item 8 below) is what actually
    enforces "can't close at all" for this whole span.
  - **A shared `$lblApplyStatus` label and `$progressBar`** (added above
    the bottom button row) show which item is currently running,
    refreshed via `[System.Windows.Forms.Application]::DoEvents()` right
    after each status-text update so it's visible even between fast,
    synchronous items. For item 4 specifically, `$progressBar` shows the
    simulated 0-100 fill described above; for item 8, it switches to
    `Marquee` style (real per-package progress isn't worth parsing out of
    winget's text output) while `$gb8`'s own status label + output box
    keep showing the real detail as before.
  - **`$form.MinimizeBox = $true`** (every other dialog in this file
    leaves it `$false`) — added specifically so the window can be gotten
    out of the way during a multi-minute item 4/8 run instead of sitting
    there locked and unusable on screen.
  - **A `$form.Add_MouseWheel` handler manually adjusts `AutoScrollPosition`**
    so scrolling the dialog's content keeps working even when the mouse
    is over a disabled `GroupBox` — a disabled child control can swallow
    the wheel event before the Form's own `AutoScroll` ever sees it.
    Moving the window via its title bar and (per the point above)
    minimizing it are unaffected by any of this either way, since both
    are handled by the Form's own non-client chrome, entirely separate
    from child-control `Enabled` state.
- **Item 8 (`อัปเดตโปรแกรม` — winget) went through two designs before landing
  on the current one: standalone-only, then a hybrid opt-in checkbox
  alongside standalone buttons, and finally fully folded into the
  checkbox+shared-Apply pattern with no standalone buttons at all** — the
  hybrid version was explicitly rejected by the user as soon as it shipped
  ("having both a checkbox AND separate buttons that do overlapping work
  is redundant"). The current design: `$cb8` — "อัปเดตโปรแกรมทั้งหมด (winget)
  — รอจนเสร็จก่อนค่อยรีสตาร์ท" — is the *only* control for this item.
  Unticked, Apply skips it entirely (same as any other unticked item, and
  restarts immediately if items 1-7/9 need one). Ticked, `$btnOK`'s
  handler applies items 1-7/9 exactly as before, then runs `winget upgrade
  --all --include-unknown --silent --accept-package-agreements
  --accept-source-agreements` via `Start-WingetJob`'s `-OnComplete` hook
  and defers closing the dialog (and showing the summary/restart prompt)
  until that hook fires. `--include-unknown` is included on purpose —
  without it winget skips any package whose installed version it can't
  determine (shown as "Unknown" in `winget list`), which silently
  under-covers "update everything supported." Not gated on `$elevated` —
  user-scope package upgrades work fine unelevated; winget itself just
  skips whatever system-scope package it can't touch without admin, same
  "best effort" shape as every other item.
  - **The window refuses to close at all while the ticked job runs —
    confirmed as wanted, not just "disable while busy."** The whole dialog
    is already locked for the entire Apply run by this point (see "the
    shared Apply flow" above, not something item 8 sets up itself); item
    8 passes that same `$dialogLock` array (`$gb1`-`$gb7`, `$gb9`, `$gb10`,
    `$cb8`, `$btnElev`/`$btnCancel`/`$btnOK`) to `Start-WingetJob`'s
    `-ButtonsToDisable` so it gets re-enabled at the right moment.
    `$gb8` itself (item 8's own box, holding the status label + output
    box) is deliberately **not** in that list — the user explicitly wants
    to see live status/output while it runs, not have it grey out too.
    `Add_FormClosing` checks `$script:ApplyBatchRunning` first and, if
    true, sets `$_.Cancel = $true` and returns immediately — **no
    cleanup, no graceful close of any kind** while it's true; Cancel, the
    window's X, and Alt+F4 all funnel through the same `FormClosing`
    event, so all three are blocked identically. The only way to abort
    during this window is ending the process itself (Task Manager), which
    is the explicit intent, not an oversight. `$onWingetComplete` (the
    `-OnComplete` callback) sets `$script:ApplyBatchRunning` back to
    `$false` *before* calling `$form.Close()`, which is what lets that
    specific close succeed — `FormClosing` re-checks the flag on every
    close attempt, including this one.
  - `Test-WingetAvailable` (`Get-Command winget`) gates `$cb8` itself now
    (disabled, with an explanatory message in the output box, if winget
    isn't present — older/stripped-down images may lack "App Installer")
    rather than gating two now-removed buttons.
  - `Start-WingetJob` reads winget's stdout/stderr via **two independent
    background PowerShell `Runspace`s** (one per stream, each running
    `$script:WingetStreamReaderScript` via `[powershell]::Create()` +
    `.BeginInvoke()`) that enqueue lines into a shared `ConcurrentQueue`,
    plus a `System.Windows.Forms.Timer` that drains the queue into the
    output box and polls for completion. Two other approaches were tried
    first and both failed in ways only caught by actually running the
    compiled `.exe`, not by reading the code:
    - **A raw `[System.Threading.Thread]::new([System.Threading.ThreadStart]{...})`
      running a bare scriptblock crashes the entire host process.**
      Confirmed by isolated test: even a trivial scriptblock (just
      `Start-Sleep` + a queue enqueue) silently took down the whole
      process some moments after being invoked on a hand-created thread
      with no PowerShell `Runspace` of its own — no error dialog, no
      message, matching a real production report of "clicked ตรวจสอบอัปเดต,
      nothing showed, then after a while the whole program just closed."
      A `Runspace` is a fully separate, properly-initialized engine
      instance; a raw thread is not, and PowerShell scriptblocks need one
      to execute at all. **Never invoke a PowerShell scriptblock on a raw
      `System.Threading.Thread`** — use `[runspacefactory]::CreateRunspace()`
      + `[powershell]::Create()` + `.BeginInvoke()` for any real background
      execution.
    - **`Register-ObjectEvent` on `OutputDataReceived`/`ErrorDataReceived`
      does *not* crash, but its queued action only runs in one big burst
      around when the child process exits, not incrementally while
      `$form.ShowDialog()` is blocking the message pump** — confirmed by
      tick-by-tick logging showing `dequeued=0` for several ticks in a
      row, then all lines at once right as the process finished. That
      defeats "live output for a long-running command," so it was
      replaced with the Runspace approach above, which isn't subject to
      that engine-idle dispatch delay.
  - The two readers are independent Runspaces (one per stream) rather
    than one reader handling both streams in turn — if winget fills the
    stderr pipe buffer while the reader is still blocked reading stdout
    (or vice versa), the child process stalls waiting for someone to
    drain the full pipe, and never reaches the EOF the reader is waiting
    on either. Two readers can't deadlock each other this way.
  - **`Start-WingetJob` returns a job handle (`IsDone` + a `Cleanup`
    scriptblock)** that `Show-SystemSettingsDialog` stores in
    `$script:CurrentWingetJob`. `Cleanup` kills the process (if not
    already exited) and stops/disposes both `[powershell]` instances and
    their Runspaces — this exists for the historical/defensive case where
    a job is somehow still running and `FormClosing`'s
    `$script:ApplyBatchRunning` hard-block above didn't fire (e.g. a
    future code path that sets `$script:CurrentWingetJob` without also
    setting that flag). Under the current design `$script:ApplyBatchRunning`
    is always `true` for the entire time item 8's job can be running (it's
    only ever started from the one `$cb8.Checked` branch, which sets both
    together), so in practice `FormClosing` cancels the close outright
    before ever reaching this `Cleanup` call — closing mid-run isn't
    possible anymore; the window simply refuses.
  - `client/test-syssettings.ps1` only checks `Test-WingetAvailable` (the
    read-only `Get-*`-equivalent for this item) — never calls
    `Start-WingetJob`, consistent with that script being read-only.
- **Item 9 (`ตั้งค่า Windows Update` — เปิด/ปิด)** turns Windows' own automatic
  update checking/installing on or off, back on the normal checkbox +
  radio + shared "ตกลง (Apply)" pattern every item except 8 follows
  (unlike item 8, this is instant, no streaming output needed). Elevation-
  gated like items 1/2/3/6/7 (registry under `HKLM:` + service control both
  need admin) — listed in the top warning banner alongside them.
  - **Four independent layers are applied together, not just one** —
    `Set-WindowsUpdateEnabled` in `ITAssetSync.ps1`: (1) the AU Group
    Policy registry keys (`HKLM:\SOFTWARE\Policies\Microsoft\Windows\
    WindowsUpdate\AU` → `NoAutoUpdate`/`AUOptions`), (2) the `wuauserv`
    service itself (`Stop-Service` + `Set-Service -StartupType Disabled`),
    (3) every scheduled task under `\Microsoft\Windows\WindowsUpdate\`
    (`Disable-ScheduledTask`), and (4) `SetDisableUXWUAccess` under the
    **parent** `...\WindowsUpdate` policy key (not the `\AU` subkey) — the
    actual "Remove access to use all Windows Update features" policy. None
    of the four is reliable — or sufficient — alone on modern Windows
    10/11: a bare service-disable is well known to get silently reset by
    the Windows Update Medic Service, while the AU policy keys are honored
    directly by the Windows Update client on every edition (including
    Home) and aren't something Medic resets. **Layer 1 (AU policy) only
    stops automatic background scan/download/install — it does NOT grey
    out the manual "Check for updates" button in Settings.** Confirmed by
    testing in production use: with only layer 1 set, Settings → Windows
    Update still showed "You're up to date" with a live "Check for
    updates" button, and clicking it successfully found and offered a
    pending update. Layer 4 (`SetDisableUXWUAccess`) is what actually
    disables/greys out that button and the rest of the page — it was
    missing from the first version of this feature and added once this
    gap was found.
  - **Verifies the result, doesn't trust each individual step** —
    `Get-WindowsUpdateStatus` reads the AU policy key, the
    `SetDisableUXWUAccess` key, and the service's `StartType`, and reports
    "ปิดใช้งาน" if *any* of the three says disabled (a partially-applied
    state must never read as "เปิดใช้งาน"). After applying,
    `Set-WindowsUpdateEnabled` re-checks `Get-WindowsUpdateStatus` against
    what was requested and `throw`s if it doesn't match — same "confirm,
    don't assume" principle as `Start-LanguagePackJob` above (see item
    4). A scheduled task that individually failed to toggle doesn't fail
    the whole operation on its own, since the policy keys alone already
    stop real update checks/installs and the UI access to trigger them.
  - **No restart needed** — unlike items 1/3/4, none of the four layers
    here requires a reboot to take effect; `$needsRestart` is never set
    for item 9.
  - `client/test-syssettings.ps1` only calls `Get-WindowsUpdateStatus` (the
    read-only side) — never `Set-WindowsUpdateEnabled`, same read-only
    convention as every other item in that script.
- **Item 10 (`SmartCleanAI`) launches an external interactive tool
  (Win11Debloat's own console menu), same "own immediate button, not part
  of the checkbox+Apply pattern" shape as item 8.** Gated on `$elevated`
  like items 1/2/3/6/7/9 — most of what the tool does needs admin rights
  — and added to the top warning banner's list.
  - Runs `& ([scriptblock]::Create((irm "https://debloat.raphi.re/")))`
    in a **new, separate `powershell` process** (`Start-Process powershell
    -ArgumentList @('-NoExit', '-Command', ...)`), not inline in this
    process — Win11Debloat presents its own interactive console menu and
    the user needs a real window to interact with it in, same reasoning
    as item 8 shelling out to `winget` as a child process rather than
    trying to embed it.
  - **No `-Verb RunAs` on that `Start-Process` call** — the button itself
    is only enabled when `$elevated` is already true, and a child process
    launched from an already-elevated parent inherits that elevation.
    Adding `-Verb RunAs` here would trigger a second, redundant UAC
    prompt for no reason.
  - **This is the one item that downloads and runs unpinned third-party
    code from the internet with full admin rights, and its changes are
    generally not easily reversible** — unlike everything else in this
    dialog (which either goes through winget's signed package store, or
    a value this dialog sets/reads directly). `raphi.re` is the real
    Win11Debloat project's own shortlink (a known, reputable open-source
    debloat tool, not a random domain), which mitigates the "is this
    legitimate" concern but not the "no hash/signature pinning at fetch
    time" one. For that reason it does NOT get to skip confirmation
    entirely the way item 8's two buttons do: a single Yes/No
    `MessageBox` fires before launch. This was a deliberate call — the
    user initially wanted zero friction here (matching item 8's
    "immediate, no confirmation" shape) but agreed a lightweight confirm
    was worth keeping given the blast radius, rather than genuinely no
    prompt at all.

### 2-Tab Windows Config Dialog (Restart vs No Restart)

Items 1 (Rename), 3 (System Locale), and 4 (Display Language) can leave
`$needsRestart = $true`; items 2, 5, 6, 7, 8, 9, 10 never do. To prevent
admins from mixing restart-needing actions with non-restart-needing ones
and losing track of pending state, the dialog is split into two tabs:
"ต้องรีสตาร์ทเครื่อง" (Tab 1) and "ไม่ต้องรีสตาร์ทเครื่อง" (Tab 2). Each tab has its
own independent Apply button. Ticking checkboxes in one tab and applying
only runs the items in that tab. The action buttons are placed in a 
`Dock=Bottom` panel to prevent them from falling off-screen on low
resolutions.

### Item 7 (password) never restarts — optional logout prompt instead

A local account password change is live the instant `Set-LocalUser`
returns; Windows does not require a restart *or* a forced logout for it
to take effect (confirmed — this is standard IT practice for resetting a
local account's password remotely without disrupting an active session).
So item 7 never sets `$needsRestart` and belongs in Tab 2. Instead, when the
account item 7 just changed is the **same account this tool is currently running as**
(`$uName -eq $env:USERNAME`, checked right where the password is applied
in the Tab 2 Apply continuation handler), a separate `$needsLogout` flag is set and
threaded through the same continuation chain as `$applied`/`$errors`/
`$needsRestart` (including the item 8 deferred-completion path) into
`$form.Tag`. After `ShowDialog()` returns, `if ($r.NeedsRestart) {
Show-RestartPrompt } elseif ($r.NeedsLogout) { Show-LogoutPrompt }` —
restart takes priority on the (currently impossible, given they are separated
into different tabs now) chance both were somehow true at once.

`Show-LogoutPrompt` mirrors `Show-RestartPrompt`'s shape (10s
auto-cancel-to-safe-default countdown, Yes/No) but calls `shutdown.exe
/l` on confirm — **not** a restart, and **not** forced. This is purely a
"let the tech verify the new password actually works before leaving the
site" convenience, never a requirement, which is also why it's skipped
entirely when the changed account isn't the one currently logged in
(resetting some *other* local account on a shared machine has no active
session of its own to verify by logging out of). `shutdown /l` has no
`/t` grace-period switch the way `/r /t 10` does — only this popup's own
decision window counts down; clicking ตกลง logs off immediately with no
further delay to save work.

### Item 7's account combo defaults its selection to the current user

The picker still lists every local account (see above) — this only
changes which row is *pre-selected* when the dialog opens.
`$curUserIdx7` scans `$localUsers7` for a `Name` matching `$env:USERNAME`
while building `$cbUser7`'s items and, if found, selects that row instead
of always index 0. Falls back to index 0 if the current user isn't in
the local-account list at all (e.g. a domain account with no matching
local one). Saves the common "reset my own password" case a dropdown
click; picking a different account still works exactly as before.

### App version display (`$script:APP_VERSION`)

A plain string constant near the top of `ITAssetSync.ps1`, shown in the
title bar and a small `StatusStrip` at the bottom of both the main
window and the Windows Config dialog. Added after repeated back-and-forth
during a bug report where it was unclear whether the tester was actually
running a freshly-built `.exe` or a stale one left over on a USB stick —
bump this on every change that ships in a new build so a rebuilt `.exe`
can be told apart from a stale one at a glance, instead of comparing
build timestamps against commit timestamps by hand. `StatusStrip` (not
an `Anchor`'d Label) specifically because `Dock = Bottom` shrinks the
form's own client area automatically, so it stays pinned to the visible
bottom edge correctly even with `$form.AutoScroll` on and content taller
than the window — an anchored label fights with AutoScroll in ways that
aren't worth the trouble here.

### Apply flow hardening: no exception can leave the dialog unclosable

Real field report: the Windows Config dialog would render fine, then
freeze solid with no visible error — Cancel, the window's X, and Alt+F4
all did nothing — forcing a Task Manager kill. Root cause: `$onDOComplete`
(item 2) and `$onLangComplete` (item 4) call `& $continueAfterItem2` /
`& $continueAfterItem4` synchronously, but they fire from a
`System.Windows.Forms.Timer`'s `Tick` event (inside `Start-DOModeJob` /
`Start-LanguagePackJob`), **not** from `$btnOK`'s own Click call stack.
Every individual item (1/3/5/6/7/9) already has its own try/catch, but
nothing wrapped the *continuation dispatch itself* — an exception
anywhere else in that chain (a bug in bookkeeping, a null reference, etc.)
would escape unguarded from a Timer tick, which WinForms surfaces as a
native "Unhandled exception has occurred" dialog. Critically, escaping
there means `$batchState.Running` never gets reset back to `$false`, and
`Add_FormClosing` refuses to close the dialog *unconditionally* while
that flag is true (see "the shared Apply flow" above) — so once this
happens, there is no way out except killing the process.

Fix: both `$onDOComplete` and `$onLangComplete` now wrap their entire
body (not just the final `$formRef.Tag`/`.Close()` step, which already
had its own inner try/catch) in try/catch that resets `$batchState.Running`,
re-enables `$dialogLock`/`$lockRef`, and shows a normal error `MessageBox`
on any exception. `$btnOK`'s own Click handler got the same top-level
try/catch around its synchronous body (everything after the initial
confirm prompt), as a safety net for exceptions that occur in the
synchronous dispatch path but aren't already caught by a more specific
per-item try/catch. `$onWingetComplete` (item 8) didn't need this — it
already resets `$batchState.Running = $false` *before* its own
`Tag`/`.Close()` try/catch, so that path was already safe.

### 2-tab redesign reintroduced this bug in a worse form — fixed via factory functions

The single-`$btnOK` design above was later replaced by the 2-tab layout
(`$t1.BtnApply`/`$t2.BtnApply`, see "2-Tab Windows Config Dialog" below),
and that refactor silently reintroduced the exact same crash class the
section above fixed — confirmed by a real field report (item 7 password
change, unhandled `System.Management.Automation.RuntimeException: The
property 'Text' cannot be found on this object`) and reproduced in
isolation with a minimal WinForms + `.GetNewClosure()` harness outside
this codebase. The root cause is actually **broader** than the original
finding: it's not only `$script:`-qualified variables that fail inside a
`.GetNewClosure()`'d scriptblock — **`.GetNewClosure()` called *directly*
inside the exact scriptblock wired to `Add_Click` (i.e. the literal .NET
event delegate) does not capture *any* of the enclosing function's local
variables, plain or `$script:`-qualified.** Every one of them reads back
as `$null` inside that closure — only actual scriptblock **parameters**
survive. Confirmed empirically: a plain local variable read directly in
the Add_Click body (not inside any nested closure) resolves correctly;
the *same* variable read from inside a `.GetNewClosure()`'d block built
directly inside that same Add_Click body reads as `$null`. This is why
`$continueAfterDO`/`$continueAfterItem4` (and `$onDODone`/`$onLangDone`,
both built directly in the Add_Click body too) crashed on `$t1`/`$t2` and
every other outer control (`$cb5`-`$cb9`, `$tbPw1`/`$tbPw2`/`$cbUser7`/
`$localUsers7`/`$cbForceChange7`, `$cbTZ`/`$cbSyncNtp`, `$rbHk1`-`3`,
`$rbWuOn`, `$wingetOk`/`$tbOutput8`/`$lblStatus8`) the instant any one of
them was checked — item 7 just happened to be the one a real user hit.

**Also confirmed empirically, and this is the actual fix**: a
`.GetNewClosure()` call made from inside a **normal PowerShell function
call** (not the raw Add_Click delegate itself) captures correctly, every
time — including a *second*-level `.GetNewClosure()` built inside a
scriptblock that itself only has explicit parameters (no broken ambient
capture) and was invoked via `&` from inside the delegate. So the general
fix is a **factory-function pattern**: every continuation/completion
scriptblock that used to be built inline in `$t1.BtnApply.Add_Click`/
`$t2.BtnApply.Add_Click` (`$continueAfterDO`, `$continueAfterItem4`,
`$onDODone`, `$onLangDone`) is now built by a dedicated factory function
(`New-Tab2Continuation`, `New-Tab1Continuation`, `New-DOCompleteHandler`,
`New-LangCompleteHandler`) that takes every needed control as an explicit
parameter (bundled into one `$tab2Ctx`/`$tab1Ctx` context object per tab,
built once as a plain assignment — not inside any closure — right after
all the tab's controls exist) and returns the `.GetNewClosure()`'d
scriptblock from its own ordinary function-call frame. `$onWingetDone`
(nested *inside* `New-Tab2Continuation`'s returned scriptblock, itself
invoked via `&` rather than as a raw delegate) needed no extra treatment
beyond referencing `$Ctx`/the outer scriptblock's own parameters — that
nesting case is exactly the validated "works fine" case above. Both
`$t1.BtnApply.Add_Click`/`$t2.BtnApply.Add_Click` also got the same
top-level try/catch safety net the old `$btnOK` had (reset
`$batchState.Running`, re-enable `$dialogLock`, show a normal error
`MessageBox`) — lost in the same refactor, restored here.

**Do not go back to building any of these continuation/completion
scriptblocks inline, directly inside `$t1.BtnApply.Add_Click`/
`$t2.BtnApply.Add_Click`, reading outer controls as ambient closure
variables** — even a plain (non-`$script:`) local variable will read as
`$null` there, regardless of what this section's *previous* finding
implied was safe. Route every new control the Tab 1/Tab 2 Apply flow
needs to touch through `$tab1Ctx`/`$tab2Ctx` and a factory function
instead.

**Also fixed alongside this** (found while tracing the crash, a real,
separate, confirmed bug): item 7's password change **never actually
worked** — `Set-LocalAccountPassword`'s `-Password` parameter is
`[securestring]`, but the call site passed `$tbPw1.Text` (a plain
`[string]`) directly, which always throws a parameter-binding conversion
error (`Cannot convert ... to type "System.Security.SecureString"`),
silently caught and reported as a generic "รหัสผ่าน: Cannot convert..."
line in the Apply summary. Fixed by converting explicitly first:
`ConvertTo-SecureString -String $Ctx.TbPw1.Text -AsPlainText -Force`
before calling `Set-LocalAccountPassword`. Don't pass a plain string to
that parameter again.

**A follow-up audit of the whole file (prompted by the crash above) found
three more call sites invoking a function name that doesn't exist**,
each silently caught by that item's own try/catch and reported as a
generic error line — meaning these items never actually applied anything
on a real machine, only reported failure, easy to miss in a busy Apply
summary:
- Item 5 (Hotkey): called `Set-InputHotkey`, but the real function is
  `Set-InputHotkeyCode` (defined near `Get-InputHotkeyCode`). Fixed to
  call the real name.
- Item 6 (Time Zone): called `Set-TimeZoneById`, which was never
  defined — the real function is `Set-CurrentTimeZoneId`. Fixed to call
  the real name.
- Item 4 (Display Language, "add Thai to the list" step only — the
  install-a-new-pack path via `Start-LanguagePackJob`/`Install-Language`
  was unaffected): called `Add-UiLanguage`, which was never a real
  cmdlet or a function defined anywhere in this file. Fixed to do what
  the comment already claimed was happening — `Get-WinUserLanguageList`,
  `.Add('th-TH')`, `Set-WinUserLanguageList -LanguageList ... -Force`.
  This one only broke on a machine that didn't already have Thai in its
  language list, which is why it likely went unnoticed in testing.

When adding or renaming a helper function in this file, grep the whole
file for the old AND new name before considering the rename done —
`Set-InputHotkeyCode`/`Set-CurrentTimeZoneId` prove a call site can go
stale silently for a long time since the failure is caught and merely
shown as a vague error message, not a crash.

## UI redesign (collector .exe): WinForms → WPF, phase by phase

### Status checkpoint (2026-07-30) — read this first when resuming

**Not committed yet.** Everything below is uncommitted working-tree
changes on top of `48e7e93` — `CLAUDE.md` and `client/ITAssetSync.ps1`
only. Review the diff before committing; nothing has been split into
separate commits per logical change yet.

**Done this session, in order:**

1. **Fixed a real production crash** in `Show-SystemSettingsDialog`
   (Windows Config dialog): ticking item 7 (password change) and clicking
   Apply threw an unhandled `System.Management.Automation.RuntimeException`
   ("The property 'Text' cannot be found on this object") that froze the
   whole dialog. Root cause and fix are fully written up under "Apply flow
   hardening" → "2-tab redesign reintroduced this bug in a worse form" —
   short version: `.GetNewClosure()` called *directly* inside an
   `Add_Click` body captures nothing from the enclosing scope; fixed via a
   factory-function pattern (`New-Tab2Continuation` etc.).
2. **Full-file audit** turned up three more items that silently never
   worked (function-name typos, each caught by its own try/catch and
   reported as a vague error, easy to miss): item 5 (`Set-InputHotkey` →
   `Set-InputHotkeyCode`), item 6 (`Set-TimeZoneById` →
   `Set-CurrentTimeZoneId`), item 4's "add a new language" path
   (`Add-UiLanguage`, never a real function → real
   `Get/Set-WinUserLanguageList` calls). All three fixed. No other
   `.GetNewClosure()`-in-delegate instances found elsewhere in the file.
3. **UI redesign kicked off** (user-requested, explicit decision to move
   off WinForms onto WPF — see the rationale in the paragraph below).
   Style direction: flat blue/white, business-appropriate (user's choice
   over a "modern card + shadow + rounded" option and a dark-mode-first
   option).
   - **Phase 1 — done**: shared design system
     (`$script:WpfDesignSystemXaml` + `New-DesignedWindow`) plus
     `Show-ServerSetupDialog`, `Show-LoginDialog`, and
     `Show-RestartPrompt`/`Show-LogoutPrompt` (factored into one shared
     `Show-CountdownConfirmDialog`). Smoke-tested headless (auto-Escape /
     auto-Enter with mocked network calls) — all pass.
   - **Phase 2 — done**: `Show-MainWindow` rebuilt in WPF. Two real bugs
     found and fixed during this phase — see "Don't write `--` ... inside
     an XML comment" and "Don't read a WPF `DatePicker.SelectedDate` ...
     via `.Value`" under "Things to NOT do". Smoke-tested (window builds
     and shows with mocked employee/department/AV data, no exceptions);
     a live interactive preview was launched for the user with fake data
     to visually check (not yet confirmed liked/disliked in this
     session).
   - **Phase 3 — done**: `Show-SystemSettingsDialog` rebuilt in WPF —
     `TabControl` with two `TabItem`s ("ต้องรีสตาร์ทเครื่อง" / "ไม่ต้อง
     รีสตาร์ทเครื่อง"), each a card-per-item `StackPanel` inside a `ScrollViewer`
     over its own shared bottom Apply bar (status `TextBlock` +
     `ProgressBar` + "เปิดใหม่แบบ Administrator"/Cancel/Apply buttons),
     plus an overall version/admin-status footer. `Start-DOModeJob`/
     `Start-LanguagePackJob`/`Start-WingetJob` now take WPF
     `ProgressBar`/`TextBlock`/`TextBox` parameters and poll via
     `System.Windows.Threading.DispatcherTimer` instead of
     `System.Windows.Forms.Timer` (the Runspace/`BeginInvoke` half of each
     job was already UI-framework-agnostic and is unchanged) —
     `DispatcherTimer` has no `Dispose()` method, unlike `Forms.Timer`, so
     every former `$timer.Dispose()` call was dropped, not translated.
     `Start-WingetJob`'s `-ButtonsToDisable` now toggles `.IsEnabled`
     instead of `.Enabled` (still typed loosely as `[object[]]` since it's
     WPF-only content now). The factory-function pattern
     (`New-Tab2Continuation`/`New-Tab1Continuation`/
     `New-DOCompleteHandler`/`New-LangCompleteHandler`) carried over
     unchanged in shape, just with WPF property names
     (`.IsChecked`/`.IsEnabled`/`.IsIndeterminate` instead of
     `.Checked`/`.Enabled`/`.Style='Marquee'`) — confirmed still
     necessary: a `.GetNewClosure()` built directly inside a WPF
     `Add_Click` body is exactly as broken as the WinForms case (see "The
     `.GetNewClosure()`-inside-a-delegate bug applies here too").
     RadioButtons use an explicit `GroupName` per group (`grpLocale`/
     `grpDispLang`/`grpDO`/`grpHotkey`/`grpWU`) rather than relying on
     WPF's implicit same-parent grouping, since nesting depth varies
     across the item cards. Item 7's "แสดง/ซ่อน" password toggle has no
     direct WPF equivalent (`PasswordBox` has no plain-text display mode)
     — implemented as a `PasswordBox`/`TextBox` pair per field with only
     one `Visible` at a time, toggled by the show/hide button (copying
     `.Password`/`.Text` across on each toggle) and read at Apply time via
     a new script-scoped `Get-PasswordFieldText` helper (kept at script
     scope rather than nested in the dialog, for the same closure-safety
     reason as every other nested-function risk documented above).
     **Three pre-existing bugs found and fixed while porting** (none
     introduced by this rewrite): (1) item 2's Apply call site passed a
     nonexistent `-TargetMode` parameter to `Start-DOModeJob` (whose real
     parameter is `-ModeName`, an `Internet`/`CdnOnly` string) and never
     passed `-ProgressBar`/`-StatusLabel` at all — ticking item 2 and
     clicking Apply would have thrown a parameter-binding error; (2) item
     3's Apply handler called `Set-SystemLocale`, which was never a real
     cmdlet (only `Set-WinSystemLocale` exists, already wrapped by the
     existing `Set-SystemLocaleName` helper this same dialog's Get-side
     already used) — same class of typo'd-cmdlet bug as the
     `Set-InputHotkey`/`Set-TimeZoneById`/`Add-UiLanguage` ones fixed
     earlier this session, confirmed via `Get-Command`; (3) item 1's
     Apply handler validated the new computer name with its own inline
     regex instead of calling the already-defined `Test-ValidComputerName`
     — missing that function's all-digit and leading/trailing-hyphen
     rejections. All three fixed in the WPF version.
     **Tested headless**: the whole file loads (`ParseFile`/dot-source
     with explicit UTF-8 decode) with no syntax errors; the dialog builds
     and shows with no exceptions in both `elevated=$true` and
     `elevated=$false` (mocked `Test-IsElevated`) states; every one of the
     9 checkboxes (`cb1`-`cb9`) was toggled checked → unchecked from
     outside via `Dispatcher.Invoke` + `FindName` with no exceptions
     (exercises every item's enable/disable wiring); the password
     show/hide toggle was exercised both directions. Deliberately **not**
     tested: actually clicking an Apply button (would run real `Set-*`
     system-modifying commands — `Rename-Computer`, `Set-TimeZone`,
     `Set-LocalUser`, etc. — against this real dev machine) or the three
     async jobs actually running — same real-machine-safety reasoning as
     `test-syssettings.ps1` staying read-only.

**Real `.exe` build + launch, done same session as Phase 3:**

- App icon swapped: the old `settings.ico`/`settings.png` at the repo
  root had already been deleted (by the user, in parallel, replacing the
  branding — not something this session touched) and a new
  `setting.ico` (singular) added. Renamed `setting.ico` → `settings.ico`
  (matching the filename `client/build.ps1`/CLAUDE.md already document —
  no code change needed) rather than updating `build.ps1` to look for a
  different filename.
- **Found and fixed a real `build.ps1` bug while rebuilding**: the
  `finally` block's `Remove-Item $tempPs1` raced a file lock ps2exe
  (confirmed genuinely v1.0.18 despite printing the stale "PS2EXE-GUI
  v0.5.0.34" banner text baked into that module version's own source —
  not actually the old broken build) still held on the temp file for a
  moment after `Invoke-PS2EXE` returned, throwing "Cannot remove item...
  being used by another process" and leaving `_ITAssetSync.build.ps1`
  (gitignored, but holds the **real API token in cleartext**) sitting on
  disk. Fixed with a short retry loop (5× / 500ms) around the delete,
  with a loud warning if it still can't be removed after that — confirmed
  fixed by rebuilding again immediately after, clean run, no leftover file.
- **Rebuilt `client/output/ITAssetSync.exe`** with the real production
  `client/config.json` (already filled in: real `webAppUrl`
  `https://it-tools.bitsoft.app/exec`, real token, real server-signing
  public key) — confirmed the embedded config actually round-tripped
  (searched the compiled binary's bytes: the `##CONFIG_B64##` marker is
  gone, a distinctive fragment of the real base64 config is present) and
  confirmed the new icon is actually embedded (extracted the compiled
  exe's icon via `System.Drawing.Icon`, matches the new artwork, not a
  default/missing icon).
- **Real end-to-end launch test against the live production backend** —
  launched the actual compiled `.exe` (not dev-mode dot-sourcing): it
  passed `Test-ServerAuthentic`'s real RSA signature check against the
  real deployed backend (proving this build's embedded public key
  matches the real private key currently live on production), found a
  still-valid cached `session.json` next to the exe from a prior test
  session and skipped straight to `Show-MainWindow` (Bearer session
  restore working correctly), pulled real `getOptions`/`getAsset` data
  from production, and rendered correctly — screenshot-verified: new
  icon showing in the title bar/taskbar, correct v4.8 version string,
  fields correctly locked (this test machine's asset already has a real
  owner on file, so the whole form was correctly disabled per that
  existing rule), DatePicker/ComboBox/Button styling all rendering as
  designed. Closed via a real `WM_CLOSE` to the window (not a hard kill)
  to exercise the normal close path — exited cleanly. **Did not** click
  "ส่งข้อมูล" (Submit) — it was correctly disabled anyway (existing
  owner), and regardless this session never intentionally exercises a
  real mutating call against production.

**Further real-machine verification, same session:**

- **Fresh-login flow, for real**: copied the compiled `.exe` to an
  isolated temp folder (no adjacent `session.json`, so no cached-session
  shortcut) and launched it. Confirmed `Show-LoginDialog` renders
  correctly against the *real* production backend — title bar shows the
  new icon, "เชื่อมต่อ: https://it-tools.bitsoft.app" status line,
  username/password fields, "เปลี่ยน URL ของเซิร์ฟเวอร์" link, all
  styled per the design system. Closed via the dialog's own Cancel path
  (not a hard kill) and confirmed the whole app exits instead of falling
  through to the main window — matches the documented "login is
  mandatory" behavior for real. Didn't attempt an actual login (no real
  credentials to test with safely from here).
- **Window resize / responsive layout, for real**: relaunched the real
  `.exe` (cached session → straight to `Show-MainWindow`) and resized its
  real window via `MoveWindow` across three sizes — 540×560 (the declared
  `MinWidth`/`MinHeight` floor), 900×900, and 1300×1000 — capturing each
  with `PrintWindow` (works even when the window isn't the foreground/on
  a secondary monitor, which is where it happened to render this time).
  All three held up: at the floor size the `ScrollViewer` scrolls with no
  clipped controls and the bottom button row still fits un-wrapped; at
  medium/wide sizes the `StackPanel MaxWidth="760"` correctly caps the
  form's width and centers it instead of stretching fields absurdly wide,
  and the disabled "ส่งข้อมูล" button visibly renders at the `Btn.Base`
  style's 0.45-opacity disabled trigger. This is the core thing the whole
  WinForms→WPF migration set out to fix (the old UI had zero
  `Anchor`/layout-manager usage at all) — confirmed working across a
  window-size range on this real display. Not yet tested: an actual
  different-DPI-scaled monitor (this machine's available displays are
  all the same scaling), which would need separate hardware to check.
- **Item 5 (hotkey) — real Apply click, attempted and only partially
  completed.** Tried hard to fully automate a real mouse click on the
  compiled dialog's Apply button (SendInput at the button's actual screen
  coordinates, after switching to Tab 2 and forcing layout) but hit a
  genuine, reproducible PowerShell/WPF cross-thread automation deadlock
  along the way, isolated and confirmed via a minimal repro: **a
  scriptblock invoked via `Dispatcher.Invoke()` from a different
  Runspace's thread deadlocks if it uses a PowerShell *pipeline* cmdlet
  (`Where-Object`, `Select-Object`, etc.)** — those need the runspace's
  pipeline-execution engine, which isn't available from the thread the
  action actually runs on (the calling background thread is itself
  blocked inside that same `Invoke` call). Plain language constructs
  (`foreach`/`if`, property access, method calls, non-piped single
  cmdlets like `New-Object`) don't hit this and run fine — useful to know
  for any future WPF UI-automation test in this repo, not just this one.
  Fixing that unblocked the harness, but a further, still-unresolved race
  (the dialog's own construction — real `Get-AllTimeZones`/
  `Get-LocalAccountsList`/`Test-WingetAvailable`/etc. calls — apparently
  taking longer than expected before `ShowDialog()`'s message pump starts
  actually draining queued `Dispatcher.Invoke` calls) meant the automated
  click still didn't reliably land in the time available this session.
  Given the effort already sunk was disproportionate to what's actually a
  test-harness limitation (not evidence of an app bug — a real user click
  runs natively on the UI thread and never hits any of this), settled for
  verifying the **exact function `Show-SystemSettingsDialog`'s Apply
  handler calls for item 5** directly instead:
  `Set-InputHotkeyCode -Code '2'` then back to `'4'`, both confirmed via
  `Get-InputHotkeyCode` round-tripping correctly on this real machine.
  Combined with the dialog's own headless build/toggle verification from
  the Phase 3 write-up above (checkbox wiring, closures, no exceptions),
  this is strong but not 100%-identical evidence to an actual button
  click — flagging the gap honestly rather than claiming more than was
  verified.
- Items 2 (Delivery Optimization) and 6 (Time Zone) need `$elevated =
  $true` to even enable their checkboxes, and this session has no way to
  click through a real UAC consent prompt (it runs on the secure desktop,
  isolated from any input this session can send) — confirmed the current
  shell is not elevated. Not attempted for this reason, not because
  they're considered unsafe like items 1/7/8/9/10.

**Next steps — still open (deliberately not attempted this session, needs
a human at a real/disposable machine):**

- Actually click through each of the 10 Windows Config items' Apply flow
  in the compiled `.exe` while elevated (ideally on a disposable/VM
  machine, given several are genuinely hard to reverse — rename, locale,
  time zone, Windows Update, local account password) and confirm the two
  async jobs (item 4 language pack, item 8 winget) still stream live
  progress correctly under real `DispatcherTimer` polling. Everything
  validated so far for this dialog is headless (build/toggle/close, no
  Apply click, no elevation) — see the Phase 3 write-up above for why.
  Deliberately not attempted from this session even on request to "do
  what's doable next" — several of these items (local account password,
  Windows Update, computer rename, SmartCleanAI's third-party script) are
  hard/impossible to cleanly reverse and this session has no
  disposable/VM machine to run them on instead of the real one.
- Real different-DPI-scaled monitor check (see above) — needs hardware
  this session doesn't have access to.
- Optional polish, only if the user asks for it later: a full custom
  `ControlTemplate` re-skin for `ComboBox`/`DatePicker` (currently "light
  touch" property-only styling, see "UI redesign" → `Show-MainWindow`
  specifics); dark mode (explicitly not requested — user picked the flat
  blue/white option only).

### v4.8 field bug report — Tab 2 ("ไม่ต้องรีสตาร์ทเครื่อง") completely broken

**Reported 2026-08-01** from a real user running the deployed v4.8
`ITAssetSync.exe` (WinForms build, commit `48e7e93`). Clicking Apply on
Tab 2 ("ไม่ต้องรีสตาร์ทเครื่อง") threw an unhandled
`System.Management.Automation.RuntimeException: The property 'Text'
cannot be found on this object` — confirmed by the full stack trace
(terminates at `System.Windows.Forms.Button.OnMouseUp` →
`ScriptBlock.InvokeAsDelegateHelper`, i.e. the WinForms Apply button's
Click handler). Investigation found **two separate bugs**, both present
in the WinForms v4.8 code and both already fixed in the current v5.0
WPF code — no new code changes needed, just a rebuild + redeploy.

**Bug 1: `Start-DOModeJob` called with wrong/missing parameters
(causes the crash)**

v4.8 line 2844 of `Show-SystemSettingsDialog`'s Tab 2 Apply handler:
```powershell
# v4.8 — WRONG: -TargetMode doesn't exist, -ProgressBar/-StatusLabel missing
$batchState.DOJob = Start-DOModeJob -TargetMode $targetDO -OnComplete $onDODone
```

`Start-DOModeJob`'s real signature is:
```powershell
param(
    [string]$ModeName,                            # expects 'CdnOnly'/'Internet'
    [System.Windows.Forms.ProgressBar]$ProgressBar, # NOT passed → $null
    [System.Windows.Forms.Label]$StatusLabel,       # NOT passed → $null
    [scriptblock]$OnComplete
)
```

Three problems:
1. `-TargetMode` is not a recognized parameter name — the real name is
   `-ModeName`. PowerShell silently treats `-TargetMode $targetDO` as
   positional binding: `$targetDO` (an int `0` or `3`) goes into
   `$ModeName` as a string. The DO module's `Set-DODownloadMode` then
   receives `"0"` or `"3"` instead of `"CdnOnly"` or `"Internet"` — it
   might still work by luck on some builds, but it's semantically wrong.
2. `-ProgressBar` is never passed → `$ProgressBar` = `$null` inside the
   function → line 1738 `$ProgressBar.Style = 'Blocks'` fails.
3. `-StatusLabel` is never passed → `$StatusLabel` = `$null` → **line
   1737 `$StatusLabel.Text = '...'` throws "The property 'Text' cannot
   be found on this object"** — this is the exact error the user saw.

This crash is triggered **only when cb2 (Delivery Optimization) is
ticked**. If cb2 is unticked, `Start-DOModeJob` is never called and
this specific crash doesn't happen — but Bug 2 below means the other
items still don't work.

Fixed in v5.0 (line 3202):
```powershell
# v5.0 — CORRECT: right parameter names, all parameters passed
Start-DOModeJob -ModeName $targetDOName -ProgressBar $t2Progress `
    -StatusLabel $t2Status -OnComplete $onDODone
```

**Bug 2: `.GetNewClosure()` inside `Add_Click` delegate captures nothing
(silently skips all items 5–9)**

The continuation scriptblock `$continueAfterDO` — which handles items
5 (hotkey), 6 (timezone), 7 (password), 8 (winget), and 9 (Windows
Update) — is built with `.GetNewClosure()` directly inside the
`$t2.BtnApply.Add_Click({...})` body (v4.8 line 2757–2825). This is
exactly the documented `.GetNewClosure()`-inside-a-delegate bug (see
"2-tab redesign reintroduced this bug" above): the closure captures
**no** outer variables at all.

Result: inside `$continueAfterDO`, all checkbox variables are `$null`:
- `$cb5.Checked` → `$null.Checked` → `$null` → falsy → **item 5 skipped**
- `$cb6.Checked` → same → **item 6 skipped**
- `$cb7.Checked` → same → **item 7 skipped**
- `$cb8.Checked` → same → **item 8 skipped**
- `$cb9.Checked` → same → **item 9 skipped**

Every `if ($cbN.Checked)` evaluates to false, so the function falls
straight through to the "Done, no async job" block (line 2820–2824),
sets `$formRef.Tag` with empty `Applied`/`Errors` lists, and closes the
dialog. The user sees a brief Apply flash and then the dialog closes
with no success/error summary — **nothing was actually applied**, but
no error is shown either.

This affects both paths:
- cb2 ticked → Bug 1 crashes before reaching `$continueAfterDO`
- cb2 NOT ticked → `$continueAfterDO` is called directly (line 2848)
  but silently skips everything

Fixed in v5.0 via the factory-function pattern (`New-Tab2Continuation`):
every control is passed explicitly through `$tab2Ctx` (a context
object), and `.GetNewClosure()` is called from inside the factory
function's own call frame, not inside the `Add_Click` delegate.

**Per-item status summary (v4.8 deployed → v5.0 current code):**

| Item | Feature                        | v4.8 status      | v5.0 status |
|------|--------------------------------|-------------------|-------------|
| 2    | Delivery Optimization          | ❌ CRASH           | ✅ Fixed     |
| 5    | Switch Input Language Hotkey   | ❌ Silently skips  | ✅ Fixed     |
| 6    | Time Zone                      | ❌ Silently skips  | ✅ Fixed     |
| 7    | Local account password         | ❌ Silently skips  | ✅ Fixed     |
| 8    | Winget update                  | ❌ Silently skips  | ✅ Fixed     |
| 9    | Windows Update on/off          | ❌ Silently skips  | ✅ Fixed     |
| 10   | SmartCleanAI                   | ✅ Works (own btn) | ✅ Works     |

Item 10 (SmartCleanAI) is unaffected because it has its own standalone
`$btnSmartClean.Add_Click` handler that runs immediately on click — it
never goes through `$continueAfterDO` or the shared Apply flow.

**Pre-build verification checklist (v5.0):**

Before building the new `.exe`, manually verify these in the current
`ITAssetSync.ps1`:
1. `Start-DOModeJob` call (around line 3202): confirm parameters are
   `-ModeName` / `-ProgressBar` / `-StatusLabel` / `-OnComplete` (not
   `-TargetMode`, and all four are present)
2. `$continueAfterDO` is built via `New-Tab2Continuation -Ctx $tab2Ctx`
   (factory function), not inline `.GetNewClosure()` inside `Add_Click`
3. `$tab2Ctx` (around line 3011) includes: `Cb5`, `Cb6`, `Cb7`, `Cb8`,
   `Cb9`, `RbHk1`–`RbHk3`, `CbTZ`, `TZMap`, `CbSyncNtp`, `PwBox1`,
   `TxtBox1`, `PwBox2`, `TxtBox2`, `CbUser7`, `LocalUsers7`,
   `CbForceChange7`, `RbWuOn`, `WingetOk`, `TbOutput8`, `LblStatus8`
4. Inside `New-Tab2Continuation`, items 5–9 reference `$Ctx.CbN.IsChecked`
   (not bare `$cbN.Checked`)
5. `Set-InputHotkeyCode` (not `Set-InputHotkey`) — item 5
6. `Set-CurrentTimeZoneId` (not `Set-TimeZoneById`) — item 6
7. Item 7 password: uses `Get-PasswordFieldText` + `ConvertTo-SecureString`,
   not bare `$tbPw1.Text`

The collector's UI is being redesigned for a modern, flat blue/white look
that's actually responsive across resolutions/DPI — audited and found the
old WinForms UI used **zero** `Anchor`/`TableLayoutPanel`/`FlowLayoutPanel`/
DPI-scaling anywhere, 100% hardcoded pixel `Point`/`Size` positions, which
is why it looked fine at one resolution and broken at another. Decision
(explicit, discussed with the user): migrate to WPF rather than
"modernize WinForms in place" — WPF's device-independent units give real
DPI correctness for free, `Grid`/`Star`-sizing gives real adaptive reflow,
and `Style`/`ControlTemplate` give an actual shared design system, none of
which WinForms does natively without a lot of fragile owner-draw code that
still wouldn't look as polished. Business logic (Get-SystemInfo,
Invoke-WebApp, every `Set-*`/`Test-*`/`Start-*Job` function) is UI-agnostic
and untouched by this migration — only the presentation layer changes,
window by window. WinForms and WPF coexist fine on the same STA thread as
long as windows are only ever shown modally and sequentially (never
nested/embedded in each other) — confirmed still works after this file
started mixing both.

**Migrated so far (all of it — the redesign is code-complete)**:
`Show-ServerSetupDialog`, `Show-LoginDialog`,
`Show-RestartPrompt`/`Show-LogoutPrompt` (the last two now share one
factored-out `Show-CountdownConfirmDialog` helper instead of two
near-duplicate control trees — see below), `Show-MainWindow`, and
`Show-SystemSettingsDialog` (the largest one — 10 settings items across 2
tabs, plus the async Runspace/`DispatcherTimer` job pattern — see the
Phase 3 write-up in "Status checkpoint" above). No more WinForms `Form`s
remain anywhere in this file — `System.Windows.Forms` is still loaded and
used for `MessageBox`/`InputBox` (no WPF equivalent adopted for those, by
design — see every WPF dialog's `[System.Windows.Forms.MessageBox]::Show`
calls) and for `Screen`/`Cursor` if referenced elsewhere, but every actual
window/dialog shown to the user is WPF now. Every migrated function keeps
its exact original signature and return value, so no caller (entry point,
`Ensure-LoggedIn`, `Show-SystemSettingsDialog`'s restart/logout calls)
needed to change.

### `Show-MainWindow` specifics

The old `$script:y` manual pixel-position bookkeeping and the
"toggle-button + shift every control below it by a hardcoded pixel
amount" hack for the collapsible PC-info section are both gone entirely —
replaced by a `StackPanel`-in-`ScrollViewer` layout and a native WPF
`Expander` (`Section.Expander` style), which handle both concerns for
free. A few WinForms features have no exact WPF equivalent and were
reimplemented manually rather than skipped:

- **Employee-name and email autocomplete** (`AutoCompleteMode.SuggestAppend`
  in WinForms) has no built-in WPF equivalent for an editable `ComboBox`
  or a `TextBox`. Reimplemented manually: a `TextChanged` handler finds
  the first matching entry by prefix and sets `.Text` to the full match
  with the added suffix selected (so typing continues to overwrite it,
  tabbing away keeps it) — same UX as before. For `$cbUser` (an editable
  `ComboBox`), the handler is attached via
  `AddHandler([TextBoxBase]::TextChangedEvent, ...)` rather than a normal
  `Add_TextChanged`, since an editable `ComboBox` has no such event of its
  own — the event bubbles up from its internal `PART_EditableTextBox`
  (confirmed by testing) and a plain `AddHandler` on the `ComboBox` itself
  catches it. Both handlers use the same "guard flag + skip on the
  synthetic re-entrant TextChanged" pattern `$script:emailUpdating`
  already used for the pre-existing '@'-domain-append behavior, now
  renamed `$script:userAutoUpdating` / kept as `$script:emailUpdating` for
  the two respective fields — don't remove either guard, or setting
  `.Text` to complete the suggestion re-triggers the same handler
  recursively.
- **`DateTimePicker` → `DatePicker`, `CheckBox.Checked`/`CheckedChanged` →
  `IsChecked`/`Checked`+`Unchecked`.** WPF's `CheckBox` has no single
  `CheckedChanged`-equivalent event — `Checked` and `Unchecked` fire
  separately, both in response to `IsChecked` changing for *any* reason
  (user click or programmatic set), unlike `Click` (interaction only) —
  confirmed by testing that `Click` does **not** fire when `IsChecked` is
  set from code, so `Checked`/`Unchecked` (wired to the same handler
  scriptblock in both cases) is the correct equivalent, not `Click`.
- **`DatePicker`'s default display format follows the OS locale** rather
  than the WinForms version's explicit `dd/MM/yyyy` `CustomFormat` — WPF's
  `DatePicker` has no direct custom-format-string property. Not a
  functional regression (the submitted payload format is unaffected,
  still built explicitly via `.ToString('yyyy-MM-dd')`), just a cosmetic
  difference worth knowing about; a custom format would need a
  `TextBox`-in-`Popup` reimplementation of `DatePicker` if ever wanted.
- **`ComboBox`/`DatePicker`/`CheckBox` got "light touch" styling only**
  (colors, spacing, typography via plain `Setter`s), not a full
  `ControlTemplate` re-skin — see the `Input.ComboBox`/`Input.DatePicker`/
  `Input.CheckBox` style comments. Their native WPF chrome is already
  reasonably flat; a fully custom popup/glyph re-skin is a nice-to-have
  for a later polish pass, not required to read as "modern" next to the
  fully re-templated `TextBox`/`Button`/`Card`.

### Design system (`$script:WpfDesignSystemXaml` + `New-DesignedWindow`)

One shared XAML fragment — colors (`Brush.*`), typography (`Text.*`
TextBlock styles), `Input.TextBox`/`Input.PasswordBox` (rounded,
focus-highlighted via a custom `ControlTemplate`), `Btn.Primary`/
`Btn.Secondary`/`Btn.Danger`/`Btn.Link` (rounded, hover/pressed/disabled
via opacity triggers on one shared `Btn.Base` template), and `Card` (a
`Border` style with `CornerRadius`, subtle `DropShadowEffect` — the one
visual container every dialog's content sits inside). Palette: flat
blue-on-white business look, requested by the user over "modern
glassmorphism" or a dark-mode-first design.

- **Every WPF window in this file must be built through
  `New-DesignedWindow -WindowXaml $xaml`, never a raw
  `[Windows.Markup.XamlReader]::Parse(...)` call** — the function textually
  splices `$script:WpfDesignSystemXaml` into a literal
  `<!--DESIGN_SYSTEM-->` placeholder comment that must sit inside the
  window's own `<Window.Resources>` block, then parses the result. This
  has to happen **before** parsing, not after — `StaticResource` lookups
  resolve during `XamlReader.Parse()` itself, so attaching a shared
  `ResourceDictionary` via `Window.Resources.MergedDictionaries.Add(...)`
  *after* parsing would be too late for any `StaticResource` reference in
  that window's own markup (would need `DynamicResource` everywhere
  instead, deferring resolution to first render — the splice approach
  avoids that tradeoff entirely and keeps every style reference a plain,
  fast `StaticResource`).
- A style/palette change in one place (`$script:WpfDesignSystemXaml`)
  reaches every window built after it without touching each window's own
  XAML — that's the actual point of factoring it out at all.
- **`TextBox` and `PasswordBox` get separate, near-identical `Style`
  entries** (`Input.TextBox` / `Input.PasswordBox`) rather than one shared
  style via `BasedOn` + `TargetType="Control"` — kept deliberately
  explicit/duplicated for clarity over cleverness on the first pass; both
  templates need a `PART_ContentHost`-named element (the real template
  part name both controls expect for their text-editing surface).
- **Every input-producing style (`Input.TextBox`, `Input.PasswordBox`,
  `Input.ComboBox`, `Input.DatePicker`, `Input.CheckBox`,
  `Input.RadioButton`) must set `Foreground` explicitly** — this was a
  real production bug, reported by the user with real screenshots:
  typed text in the Login and Server Setup dialogs' fields was
  completely invisible on a machine with Windows set to Dark mode.
  `Foreground` is an inherited WPF property; none of these styles
  originally set it, so it fell through to the ambient/system default —
  which resolves to a light/white color when Windows is in Dark mode,
  rendering invisible against these controls' hardcoded `White`
  `Background`. Fixed by adding an explicit
  `Foreground="{StaticResource Brush.TextPrimary}"` `Setter` to every one
  of them (added `Input.RadioButton` as a new style for this, since
  `Input.CheckBox`'s `TargetType="CheckBox"` can't apply to a
  `RadioButton` — every `RadioButton` in `Show-SystemSettingsDialog` now
  uses it instead of inline `FontFamily`/`FontSize`). Also fixed the same
  gap in `Add-WpfReadOnlyRow` (`Show-MainWindow`'s PC-info panel values,
  built in code-behind, not XAML) — its label `TextBlock` already set an
  explicit `Foreground`, but the value `TextBlock` next to it didn't.
  **Verified empirically, not just by code review**: temporarily flipped
  this dev machine's own `AppsUseLightTheme` registry value to simulate
  Dark mode (restored immediately after in a `finally` block), built the
  real `Show-LoginDialog`, and read `tbUser`/`tbPass`'s actual resolved
  `.Foreground` value via `Dispatcher.Invoke` from another thread — both
  now report `#FF1F2430` (`Brush.TextPrimary`) instead of a
  theme-dependent value. **Don't add a new `TextBox`/`ComboBox`/etc.
  style to the design system without an explicit `Foreground` Setter** —
  relying on inheritance here is exactly what caused this bug.
- **`Input.TextBox`/`Input.PasswordBox` also need `MinHeight`, not
  `Height`, on the Style** — a second, separate, genuinely reproducible
  WPF layout bug found *after* the Foreground fix above, when the user
  reported the fields were still unreadable on the actual rebuilt `.exe`.
  The `.Foreground` property check that "verified" the fix above never
  caught it, because it's a real-text-rendering bug, not a color bug: a
  plain `Setter Property="Height"` combined with a `Setter
  Property="Padding"`, on a `Style` that *also* supplies a custom
  `Template` referencing `{TemplateBinding Padding}`, makes the internal
  `TextBoxView` render real typed/keystroke input (confirmed with both
  `SendKeys` and UI Automation's `ValuePattern.SetValue`, not just a
  `.Text =` assignment in code — that path renders fine and doesn't
  reproduce this at all) at a tiny, near-illegible scale clipped in the
  corner of the box instead of properly filling the padded area.
  Isolated via a minimal standalone repro (outside this file, both
  interpreted and `ps2exe`-compiled — same result either way, so it's not
  a ps2exe-specific artifact): removing *either* the `Height` Setter or
  the `Padding` Setter alone made it go away; changing `Height="36"` to
  `MinHeight="36"` fixes it while the box still renders a consistent
  ~36px tall in practice. Confirmed with a real screenshot of the actual
  rebuilt `.exe`, real simulated keystrokes, under simulated Dark mode:
  typed text is now fully legible. **Don't change `Input.TextBox`'s or
  `Input.PasswordBox`'s `MinHeight` Setter back to `Height`** without
  re-testing with *real keystroke input* into the compiled `.exe` (not
  just a property-value check, and not just a `.Text =` assignment in a
  test script) — both of those pass fine even when this bug is present.
  `Input.ComboBox`/`Input.DatePicker` are not affected (no custom
  `Template` Setter on either, so `{TemplateBinding Padding}` never comes
  into play) and were deliberately left on `Height`.
- **Login dialog also got a "แสดง/ซ่อน" (show/hide) password toggle**,
  requested alongside the Dark-mode bug report — `PasswordBox` has no
  plain-text display mode (same WPF limitation documented for
  `Show-SystemSettingsDialog` item 7), so `tbPass`/`tbPassVisible` follow
  the exact same `PasswordBox`+`TextBox`-pair-with-one-`Visible`-at-a-time
  pattern already established there, reusing the same shared
  `Get-PasswordFieldText` helper to read whichever one is currently
  showing at submit time instead of `$tbPass.Password` directly.

### The `.GetNewClosure()`-inside-a-delegate bug applies here too

See "2-tab redesign reintroduced this bug" above — this is a PowerShell
scoping bug, not a WinForms one, so it applies identically to a WPF
`Button.Add_Click({...})`. None of the WPF dialogs built so far use
`.GetNewClosure()` at all — every handler is a plain scriptblock reading
outer variables (`$window`, `$tbUrl`, `$lblStatus`, etc.) directly, which
is the safe pattern (confirmed working throughout this whole file already,
for hundreds of other handlers). **The moment any future WPF dialog needs
a completion callback invoked from outside its own `ShowDialog()` call
stack** (e.g. a background job's `-OnComplete`, matching the
`Start-DOModeJob`/`Start-LanguagePackJob`/`Start-WingetJob` pattern used by
`Show-SystemSettingsDialog`) — that callback **must** be built via the
same factory-function pattern (explicit parameters, `.GetNewClosure()`
called from inside a normal function call, never directly inside the
`Add_Click` body) or it will silently read every captured variable as
`$null`, exactly like the item 7 crash did. `Show-CountdownConfirmDialog`
sidesteps this entirely for its own `$OnConfirm` — that's a plain
scriptblock **parameter** of the function (not built via `GetNewClosure()`
inside a delegate at all), so the Yes button's handler reading it directly
is already safe, same as every other direct-read handler in this file.

### `DispatcherTimer`, not `System.Windows.Forms.Timer`, for WPF countdowns

`Show-CountdownConfirmDialog` (backing both `Show-RestartPrompt` and
`Show-LogoutPrompt`) uses `System.Windows.Threading.DispatcherTimer` —
the WPF equivalent, ticking on the same UI-thread `Dispatcher` a WPF
window's message pump already runs on. **When `Show-SystemSettingsDialog`
eventually migrates to WPF, its `Start-DOModeJob`/`Start-LanguagePackJob`/
`Start-WingetJob` background-Runspace-plus-Timer-polling pattern (see
"Windows Config dialog" above) needs the same
`System.Windows.Forms.Timer` → `DispatcherTimer` swap** — the
Runspace/`BeginInvoke` half of that architecture is UI-framework-agnostic
and doesn't need to change, only the polling timer that drains it on the
UI thread does.

### `PasswordBox.Password`, not `.Text`

WPF's `PasswordBox` has no `Text` property (by design, so a stray binding
or debugger watch can't leak the value) — read it via `.Password`.
`Show-LoginDialog`'s login handler reads `$tbPass.Password`, not
`$tbPass.Text`; don't "fix" this back to `.Text`, it doesn't exist and
would throw a property-not-found error identical in shape to the item 7
crash, for an unrelated reason.

### Repo source stays BOM-less UTF-8 — dev-mode testing must decode explicitly

`client/ITAssetSync.ps1` has never had a UTF-8 BOM in the repo (confirmed
via `git show HEAD` — this is not a regression). `build.ps1` already
handles this correctly: it reads the source via
`[System.IO.File]::ReadAllText($srcPath, [Text.Encoding]::UTF8)` (explicit
UTF-8, bypassing the system's default codepage), injects the config, then
writes the **temp** file ps2exe actually compiles with an explicit UTF-8
BOM (`[System.Text.UTF8Encoding]::new($true)`) — so the shipped `.exe`
always has correctly-decoded Thai text regardless of the machine's locale.
Plain `. .\ITAssetSync.ps1` dot-sourcing (or any ad-hoc dev-mode test) does
**not** get this treatment and will mojibake every Thai string into
garbage that fails to parse — confirmed while building the WPF headless
smoke tests for this migration. Any future test harness that dot-sources
this file directly must read it the same explicit-UTF8 way first:
```powershell
$srcText = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
. ([scriptblock]::Create($srcText))
```
Don't add a BOM to the committed source file to "fix" this — that would
change what every other tool (git, editors) sees as the file's encoding
for no benefit, since `build.ps1` already handles the real compiled-output
path correctly on its own.

### Item 4 (Display Language): auto-install replaced by an "Add a language" button (2026-08-13)

**Real production report**: a tech ticked item 4 (`เพิ่ม Thai เข้ารายการ +
ติดตั้ง language pack`) and clicked Apply — the whole dialog hung with the
progress bar stuck partway and no way to recover short of killing the
process, even on this WPF build with `Start-LanguagePackJob`'s async
Runspace/DispatcherTimer job already in place (see "Windows Config
dialog" → item 4, and "Status checkpoint" → Phase 3, above — both
describe that async rewrite in detail; it evidently didn't fully close
the gap in the field). Two compounding problems made the automated path
a poor bet regardless of further debugging: a Feature-on-Demand language
pack downloads via Windows Update in the background, and if interrupted
(e.g. the machine is shut down mid-download) there is **no guarantee it
resumes and finishes on its own** the next time the machine boots — it
depends entirely on Windows Update's own retry schedule and network
state, so `Test-LanguagePackInstalled`'s 90-second post-install poll was
already implicitly admitting this by giving up rather than trusting it
to "just finish eventually." There's no reliable state to poll back to
and report 100% against.

**Fix**: item 4's automated install path is gone entirely. In its place,
a standalone **"Add a language"** button (`Btn.Primary`, blue — matches
what the user asked for) opens the real Windows Settings page directly
(`Start-Process 'ms-settings:regionlanguage'`), and an IT tech installs
the language pack themselves through Microsoft's own Settings UI — which
shows real download progress (unlike this dialog's old simulated
0→90%→100% fill) and is what Windows itself actually maintains. This
removes an entire class of fragile automation (MTA Runspace +
RPC_E_CHANGED_MODE avoidance + DISM polling) for one relatively rare
admin action. The two "set as display language" radios
(`rbDispSetTh`/`rbDispSetEn`, a fast synchronous
`Set-WinUILanguageOverride` call — assumes the language is *already*
installed, e.g. via the button above) are unchanged in behavior, just no
longer sharing a card with the removed "add + install" radio.

**Item 4 also moved from Tab 1 to Tab 2, and both tabs were relabeled**
(explicit user request): the tabs now read **"Need Restart"** /
**"Non Restart"** (English, same "why translate an internal/dev-facing
label" reasoning as "Auto Queue"/"Manual Queue" elsewhere in this file —
`ต้องรีสตาร์ทเครื่อง`/`ไม่ต้องรีสตาร์ทเครื่อง` are gone). Item 4 belongs in
"Non Restart" because it never actually needed a restart in the first
place — `Set-WinUILanguageOverride` only ever set `$needsLogout`, never
`$needsRestart` (the WPF port already had this right; only the *tab
placement* was wrong, inherited from the WinForms version where the
old — now-removed — auto-install path may have justified Tab 1). One
concrete side benefit of the move: item 4 is no longer coupled to
`$batchState.Running` the same way its old async job was — with the
install path gone, item 4 is now a plain synchronous branch inside
`New-Tab2Continuation`, so it can never block (or be blocked by) any
other ticked item's Apply run.

**Dead code removed as a result** (nothing left calling them):
`Start-LanguagePackJob`, `Test-LanguagePackInstalled`,
`New-LangCompleteHandler`, `New-Tab1Continuation` (Tab 1 is now just
items 1/3, both synchronous — no async-completion continuation is needed
there anymore), the `rbDispAdd` radio, `$tab1Ctx`/`$t1`, and
`$batchState.LangJob`. Tab 1's Apply handler (`$t1BtnApply.Add_Click`)
is now a plain synchronous try/catch that sets `$window.Tag` and closes
directly — no factory-function continuation pattern needed at all for
that tab anymore. **This also fixed a latent bug while touching the
shared code**: `New-Tab2Continuation`'s final `$formRef.Tag` assignment
(both the winget-async branch and the synchronous fallthrough) hardcoded
`NeedsLogout = $false` even though the comment on `Show-LogoutPrompt`
already claimed item 7 could set it — in the actual pre-existing code, no
Tab 2 item ever threaded a real logout flag through. Adding item 4 (which
genuinely does need to signal logout) required adding real
`$needsLogoutArg` threading through that function, which now also means
`NeedsLogout` in Tab 2's result is no longer unconditionally false.

**Don't** reintroduce `Install-Language`/`Get-WindowsCapability` automation
for item 4, and don't move it back to a "Need Restart" tab — both were
deliberate, discussed decisions (see above), not oversights to "restore."

## Asset edit form: `pc_name` is the one collector-reported field that's
web-editable

Every other hardware field on `/assets/{id}/edit` (`asset_form.html`,
`{% set collector_touched = true %}` at the top) is rendered as a plain
read-only display + a hidden input that preserves the value on submit —
the collector is meant to be the single source of truth for hardware
data, and letting an admin free-type over it would let the on-screen
inventory silently drift from the physical machine. `pc_name` (ชื่อเครื่อง)
is a deliberate, narrow exception: it gets its own pencil-icon toggle
(`#pcNameEditBtn`) that removes the input's `readonly` attribute and
reveals a `#pcNameSaveBtn` (a normal `type="submit"` button, so it just
submits the same form — no separate endpoint) — added because the
collector's own auto-detected `pc_name` can be wrong or stale (e.g. an
old value from before a machine was renamed via the collector's own
Windows Config → item 1) and there was previously no way to correct it
without waiting for the next real collector sync. No backend change was
needed: `pc_name` was already in `_ASSET_TEXT_FIELDS` and applied
generically by `_apply_asset_form()`, since the field's `name="pc_name"`
attribute is present on the input at all times (readonly or not) — the
old markup used a separate nameless read-only display + a hidden input
instead, which is why editing needed a template change, not a route
change. Don't extend this same "editable" treatment to the *other*
collector-reported hardware fields (brand/model/cpu/ram/etc.) without a
deliberate decision to do so — they stay read-only by design.

## IATF 16949 repair-ticket fields

Added to `Ticket` model (and DB) for audit compliance:

| Column | Type | Purpose |
|---|---|---|
| `root_cause` | Text | สาเหตุที่แท้จริง (clause 10.2) |
| `preventive_action` | Text | การป้องกันไม่ให้เกิดซ้ำ (clause 10.2) |
| `spare_parts` | VARCHAR(500) | อะไหล่ / วัสดุที่ใช้ |
| `downtime_minutes` | Integer | เวลาหยุดทำงาน นาที (clause 8.5.1.5) — auto-calculated, never a form input |

`downtime_minutes` is **never entered by hand** — `ticket_resolve()` computes it:

- `result == DUPLICATE` → `NULL` (no real incident)
- all other cases → `now() − created_at` (**always the real close time**, regardless
  of priority or `due_date`)

An earlier version used `datetime.combine(due_date, time(23,59)) − created_at`
for high-priority tickets with a due date set — this was removed after it
produced misleading numbers in production: a "ด่วน" ticket opened and
closed within minutes, but with a `due_date` two days out, reported ~63
hours of downtime (the SLA deadline, not the actual close time). A
`due_date` is a target to hit, not a stand-in for when the equipment was
actually back up — don't reintroduce a due-date-based branch here.

**`ticket_print.html` shows it as hours + minutes** (`downtime_minutes // 60`
ชั่วโมง `downtime_minutes % 60` นาที), not a raw minute count — a plain
minute count on a long-open ticket reads as an unreadable wall of digits
on the printed F-IT-01. Note this only reformats the number; it can't
fix a `downtime_minutes` value that's already wrong in the DB (e.g. from
a ticket created before the due-date picker rewrite — see "Due-date
picker (bot, ด่วน priority)" — whose `due_date` got stored with a literal
mistyped year).

**`ticket_print.html`'s problem-description field is `ticket.description`,
falling back to `ticket.title` only when there's no description at all**
— not both concatenated. `ticket.title` is **always** derived as the
first line of `description` at creation time (both `ticket_new_submit()`
in `web.py` and `_create_ticket()` in `telegram_bot.py` — there is no
separate title input anywhere reporters use), so printing title-then-
description duplicated that first line on every ticket whose description
was a single line (the common case). Don't go back to printing both.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE tickets
  ADD COLUMN IF NOT EXISTS root_cause TEXT,
  ADD COLUMN IF NOT EXISTS preventive_action TEXT,
  ADD COLUMN IF NOT EXISTS spare_parts VARCHAR(500),
  ADD COLUMN IF NOT EXISTS downtime_minutes INTEGER;
"
```

## Ticket creation form (web `/tickets/new`) — one save button

The admin/dispatcher view of `ticket_new.html` (the `{% else %}` branch,
i.e. not an `employee_session`) used to offer two submit buttons —
"บันทึกข้อมูล" (`action=save`, → `/tickets/{id}`) and "บันทึก + เปิดใบใหม่"
(`action=save_and_new`, → a fresh blank `/tickets/new`), both posting the
same `name="action"` field. **Removed the second button and the
`action`/`save_and_new` handling in `ticket_new_submit()` entirely** —
now always one blue "บันทึกข้อมูล" button, always redirecting to
`/tickets/{id}`. This was also flagged independently during an audit for
a "clicked save, something felt like it double-fired" report: two
same-form submit buttons carrying a server-meaningful `name`/`value`
pair is exactly the shape that has bitten this app before (see "Modal
validation UX" → `data-confirm-flag`/`data-action-value`) — the
double-submit guard in `base.html` disabling a button mid-click can
silently drop that button's value, so a "บันทึก + เปิดใบใหม่" click could
in principle have submitted as plain `action=save` instead and landed on
the wrong page. Removing the second button removes the bug class here
entirely, rather than reworking it into the `data-action-value` pattern.
The `employee_session` branch (QR/Staff self-service, "ส่งเรื่องแจ้งซ่อม")
was never affected — it always only had the one button.

## Ticket result options (`TicketResultOption`) — admin-managed, replaces the old hardcoded `TicketResult` (2026-09-01)

**Real production feedback drove this redesign**: "รออะไหล่" (waiting for
parts) used to behave almost identically to "เสร็จสิ้น" (done) — it
required Root Cause/Preventive Action immediately and closed the ticket
outright, even though a technician sending a machine out for repair
genuinely doesn't know the cause yet and hasn't actually finished the
job. The admin also wanted to add org-specific result types (e.g.
"ส่งเคลมประกัน" — sent for warranty claim) without needing a code change
every time, and asked what impact that would have on reporting.

**`TicketResultOption` (`models.py`) is now a real DB table**, managed
from Settings → ตัวเลือก → "ผลการดำเนินการ" (same section as Department/
Branch/Antivirus), replacing what used to be `TicketResult.ALL`/`LABELS`.
Each row:

```python
class TicketResultOption(Base):
    name: str                      # display label, e.g. "เสร็จสิ้น ปิดงาน"
    value: str                     # stable internal key stored on Ticket.result
    requires_root_cause: bool      # must Root Cause/Preventive Action be filled to CLOSE?
    count_in_mttr: bool            # counted in dashboard/report MTTR + downtime aggregates?
    include_in_ai: bool            # indexed into the AI Mode similar-case knowledge base?
    allow_save: bool               # can this option be used with the "บันทึก" (non-closing) button?
    allow_save_and_close: bool     # can this option be used with the "บันทึกและปิดงาน" button? (see below)
    is_system: bool                # one of the 3 built-ins — can't be disabled (see below)
    enabled: bool
    sort_order: int
```

**`allow_save_and_close` was removed on 2026-09-02, then reintroduced on
2026-09-17** — see "Real production bug (2026-09-02): 'บันทึกและปิดงาน'
checkbox reversal never landed" and, right after it, "'บันทึกและปิดงาน'
checkbox reintroduced (2026-09-17)" for the full back-and-forth and why
the second reversal is safe against the first one's failure mode.

Every flag is **independently admin-configurable, not derived from
another** — deliberate, explicit user decision, since a custom option
like "ส่งเคลมประกัน" might skip Root Cause but still count toward MTTR,
unlike "งานซ้ำ" which skips both. No hard-delete route exists — only
Add/Edit/Toggle-enabled (same reasoning as `TicketTopic`'s own
soft-delete-when-in-use: a `Ticket.result` value must never vanish out
from under tickets that already reference it).

**`TicketResult` (`models.py`) still exists but is now just 3 literal
string constants** (`DONE`/`DUPLICATE`/`WAITING_PARTS`) — used only for
seeding and the one remaining hardcoded special case (`DUPLICATE`'s
`downtime_minutes = None`, unchanged). `TicketResult.LEGACY_LABELS`
(renamed from `LABELS`) is a fallback dict for the two truly pre-table
values (`"resolved"`/`"breakdown"`) that never got a `TicketResultOption`
row — looked up only when no live row matches, so ancient tickets still
render a Thai label instead of a raw DB string.

**The 3 built-ins are auto-seeded on boot** (`main.py`'s
`_create_schema_and_seed()`, keyed by `Setting` flag
`ticket_result_options_seeded`, same pattern as `topics_seeded` etc. —
no manual migration needed, `Base.metadata.create_all()` creates the
table and the seeding step inserts the rows on first boot after
upgrading):

| name | value | requires_root_cause | count_in_mttr | include_in_ai | allow_save | allow_save_and_close |
|---|---|:---:|:---:|:---:|:---:|:---:|
| เสร็จสิ้น ปิดงาน | `done` | ✅ | ✅ | ✅ | ✅ | ✅ (locked on, see below) |
| งานซ้ำ | `duplicate` | ❌ | ❌ | ❌ | ❌ | ✅ |
| รออะไหล่ | `waiting_parts` | ❌ | ✅ | ✅ | ✅ | ✅ |

All 3 are `is_system=True` — **the toggle route
(`/options/ticket-result/{id}/toggle`) refuses to disable a system row**
(`options_ticket_result_toggle()` in `web.py`), since hiding "เสร็จสิ้น
ปิดงาน" from the dropdown would leave no normal way to close a ticket at
all. A custom option added later has no such protection.

### Two actions on one resolve form: "บันทึก" vs "บันทึกและปิดงาน"

`ticket_detail.html`'s resolve form (`POST /tickets/{id}/resolve`) now
has **two submit buttons sharing one hidden `action` field**
(`save`/`save_and_close`), following the same `data-action-value` +
shared-hidden-input pattern as `assets_inbox.html`'s bulk buttons (see
"Modal validation UX" — a submit button's own `name`/`value` can get
silently dropped by the double-submit guard). Buttons sit on one row,
"บันทึก" (`btn-warning`, ~32% width) narrower than "บันทึกและปิดงาน"
(`btn-success`, fills the rest) — explicit user request.

- **`บันทึก` (save, `action=save`) never requires Root Cause/Preventive
  Action, regardless of which option is selected** — explicit design
  decision: this button exists specifically to jot progress ("ส่งซ่อมเพื่อ
  ประเมินราคาอะไหล่ก่อน") before the real cause is even known yet, so
  gating it on `requires_root_cause` would defeat the point. It writes
  whatever fields were typed, does **not** set `downtime_minutes`, does
  **not** run AI Mode indexing, and moves the ticket to **`TicketStatus
  .WORKING`** (กำลังดำเนินการ) — unconditionally, regardless of which
  option was picked. **This was `TicketStatus.STALLED` from 2026-09-01
  through 2026-09-09** (the original framing: "ถ้าไม่ใช่ตัวเลือกปิดงานมันจะ
  เป็นงานค้างทันที") — **reversed 2026-09-10**, see "'เปลี่ยนสถานะ' merged
  into the resolve form" below for the full redesign and why.
- **`บันทึกและปิดงาน` (`action=save_and_close`) is the original resolve
  behavior**, gated by the *selected option's own* `requires_root_cause`
  flag instead of a hardcoded `== DUPLICATE` check. Sets `TicketStatus
  .DONE`, computes `downtime_minutes` (same "always real elapsed time
  from creation, never the due_date" rule as before), and runs AI Mode
  indexing if `include_in_ai` is true.
- **Both buttons are gated by their own per-option flag** — `allow_save`
  for "บันทึก", `allow_save_and_close` for "บันทึกและปิดงาน". The latter
  was briefly removed (2026-09-02, see the real-bug write-up below) then
  reintroduced (2026-09-17, see "'บันทึกและปิดงาน' checkbox reintroduced"
  further below) — the seeded `TicketResult.DONE` option is the one row
  this can never be turned off for, which is what keeps "every ticket has
  at least one way to close it" true even though it's admin-configurable
  again. `ticket_resolve()` rejects the request server-side if the chosen
  option doesn't permit the action attempted (never trust the client-side
  disabled button alone, same principle as every other client/server
  dual-gated action in this app). The client-side mirror lives in
  `ticket_detail.html`'s inline script: `#resultSelect`'s `<option>`s
  carry `data-requires-rc`/`data-allow-save`/`data-allow-close` attributes
  (populated from `ticket_result_options`, the enabled-only list passed
  into this route's context), and a `change`/`click` handler disables
  each button whenever the selected option doesn't allow it, and toggles
  `#rootCauseField`/`#preventiveActionField`'s `required` attribute based
  on both the selected option's flag *and* which button was actually
  clicked.
- **Whoever submits either action becomes the ticket's assignee if
  nobody is yet** (`ticket_resolve()` calls `assignment.claim_ticket()`
  when `ticket.assigned_user_id` is `None`, before the status
  transition) — otherwise a Manual-Queue ticket opened straight from its
  detail page and resolved without ever pressing "รับงาน" first would
  stay showing as unclaimed in the pool despite someone clearly, actively
  working it. Confirmed with the user explicitly for this exact scenario.

### Real production bug (2026-09-02): "บันทึกและปิดงาน" checkbox reversal never landed

The original 2026-09-01 build gave every `TicketResultOption` an
`allow_save_and_close` checkbox alongside `allow_save`, so an admin could
in principle disable *either* button per option. The very next session,
the user reviewed the live Settings page and explicitly reversed this:
"ปุ่ม 'บันทึกและปิดงาน' มันจำเป็นต้องมีทุกตัวเลือก ผลการดำเนินการ เพราะฉะนั้น
เอาออกจากตัวเลือกไปก็ได้" — every option must always be closable, full
stop, so the checkbox should come out entirely rather than stay as a
footgun an admin could misconfigure. **That confirmed decision was
written into a later chat message but never made it into this file's
"not yet built" checkpoint** (a separate 6-item batch was in flight at
the time) — so when a fresh session picked up that checkpoint, it had no
record of the reversal and shipped the other 6 items without it. The
user then reported, correctly, that the Settings UI still showed the
"เปิดใช้งานปุ่ม 'บันทึกและปิดงาน'" checkbox and unchecking it did nothing
useful. **Lesson**: a decision confirmed in conversation is not durable
until it is actually written into this file — don't let a decision
"count as recorded" just because the user said it out loud earlier in
the same thread.

**Fixed**: `allow_save_and_close` removed entirely — the column
(`models.py`), both settings routes' form params (`options_ticket_result
_new`/`_edit`), the seeding tuple (`main.py`), the Settings table column
+ both Add/Edit modal checkboxes (`settings.html`), and the
`data-allow-close` attribute + the `btnClose.disabled` gating in
`ticket_detail.html`'s inline script. `ticket_resolve()` no longer checks
anything before allowing `action=save_and_close` — only `allow_save`
still gates `action=save`. Existing deployments keep the now-unused
`allow_save_and_close` column in the DB (SQLAlchemy simply ignores a
column not declared on the model) — no `DROP COLUMN` migration needed,
though `ALTER TABLE ticket_result_options DROP COLUMN allow_save_and_close;`
is safe to run if you want it gone.

**Superseded 2026-09-17** — see "'บันทึกและปิดงาน' checkbox reintroduced"
right below. The column is back on the model; a deployment that ran the
optional `DROP COLUMN` above needs the migration in that section re-run.

**Also fixed while tracing this**: removing the `btnClose` variable in
`ticket_detail.html`'s JS left a stale reference
(`[btnSave, btnClose].forEach(...)`) that would have thrown
`ReferenceError: btnClose is not defined` the instant the script ran,
breaking the *entire* resolve-form script block (including the
root-cause-required toggling) — caught before it shipped by re-running
the same jsdom check below, not by the user. Fixed by attaching the
click handler via `document.querySelectorAll('#resolveForm
[data-action-value]')` instead of naming each button — this also means
any future third button added to this form needs no JS change to get
the same `action`-setting behavior.

**Verified for real, not just read** — a real jsdom `runScripts:
'dangerously'` execution of the actual rendered `ticket_detail.html` (via
`node_modules/jsdom`, not a mock) confirmed: no JS errors on load,
selecting "รออะไหล่" leaves both buttons enabled and `rootCauseField
.required === false` after clicking either button (matching its seeded
`requires_root_cause = False`), and clicking either button correctly sets
the hidden `#resolveActionInput`'s value. A parallel jsdom run of the
real rendered Settings "ผลการดำเนินการ" search box also confirmed the
existing `data-list-filter` JS (added in the same earlier session) does
correctly hide/show `<tr>` rows on typing — that specific search box was
never actually broken. `TestClient` end-to-end tests also confirmed:
Settings no longer renders any `allow_save_and_close` string anywhere;
closing a ticket succeeds regardless of `allow_save`; "บันทึก" is still
correctly rejected when `allow_save=False`; editing an option without
sending the removed field still works. Endpoint Control's `q=`/
`department=` filters were independently re-verified via `TestClient`
too (device-code search, employee-name search, department filter each
correctly narrow the result set) — if search still doesn't work for the
user in their real browser after this, the next thing to check is
whether the production container has actually been rebuilt
(`docker compose up -d --build app`) since the commit that added it,
since code-level testing found no bug in either search feature.

### "บันทึกและปิดงาน" checkbox reintroduced (2026-09-17)

**Real user request, explicitly reversing the 2026-09-02 decision above**:
after seeing the finished "ปุ่มบันทึกและปิดงาน" indicator column (added
the same session as a fixed, read-only checkmark, matching the
2026-09-02 "always allowed, never configurable" rule), the user asked
for it to become a real checkbox again — worried an admin could
accidentally close a ticket via a non-final result (their own example:
"รออะไหล่") when the work genuinely isn't done yet.

**This is not simply undoing 2026-09-02 — the actual failure mode that
reversal was protecting against still can't happen**, because this time
the flag is admin-configurable *per option* except for one row that's
hard-locked on:

- `TicketResultOption.allow_save_and_close` (`Boolean`, default `True`)
  is back, gating `action=save_and_close` in `ticket_resolve()` exactly
  the way `allow_save` already gates `action=save` (reject server-side
  if the selected option doesn't permit it — same "never trust the
  client-side disabled button alone" boundary as everywhere else in this
  app).
- **The seeded `TicketResult.DONE` option ("เสร็จสิ้น ปิดงาน") can never
  have this turned off** — `options_ticket_result_edit()` force-sets
  `allow_save_and_close = True` for that one row regardless of what the
  form submitted, and its checkbox in the edit modal renders `disabled`
  + checked with an explanatory tooltip. This is what actually prevents
  2026-09-02's failure mode (every option configured to refuse closing,
  leaving no way to ever close a ticket) — as long as this one row can't
  be touched, there's always at least one real closing path. The other
  two built-ins (`งานซ้ำ`/`รออะไหล่`) are *not* protected this way — an
  admin can restrict either one's "บันทึกและปิดงาน" (or a custom option's)
  same as any other flag.
- **UI**: the Settings table's 6th column (`settings.html`) went back to
  a real checkbox in both the Add and Edit modals (`allow_save_and_close`,
  labeled "เปิดใช้งานปุ่ม \"บันทึกและปิดงาน\""), and the table cell renders
  a genuine checkmark/dash based on the live flag instead of the fixed
  always-on checkmark from a few hours earlier the same day. `result_flag_
  help('save_and_close')`'s popover copy (see "Explanation popovers"
  above) was rewritten to describe this — no longer "always enabled for
  every option, cannot be disabled."
- **Client-side mirror**: `ticket_detail.html`'s `#resultSelect` `<option>`s
  gained `data-allow-close` (alongside the pre-existing `data-requires-rc`/
  `data-allow-save`), and `updateButtons()` now also disables
  `#btnSaveAndClose` when the selected option's flag says no — same shape
  `#btnSaveOnly`'s existing `allow_save` gating already used.

**Tested**: `TestClient` against a temp SQLite DB — attempting to edit the
seeded DONE option with `allow_save_and_close` unchecked leaves it `True`
in the DB regardless; unchecking it on "รออะไหล่" persists `False`; a
`save_and_close` submit against a ticket with `result=waiting_parts` is
then rejected server-side (ticket stays open, no `TicketResolutionLog`
row lying about a close that didn't happen) while a plain `save` on the
same option still works (`allow_save` untouched); closing via `result=done`
still succeeds unconditionally; `/settings?tab=options` renders the new
checkbox markup. **Not tested**: the actual disabled-button behavior and
tooltip in a live browser (no GUI display this session).

DB migration (a fresh install's `create_all()` adds this column
automatically; only needed for a deployment that already ran the
`DROP COLUMN` this file's own 2026-09-02 write-up said was safe):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE ticket_result_options ADD COLUMN IF NOT EXISTS allow_save_and_close BOOLEAN DEFAULT TRUE NOT NULL;
"
```

### Ticket result option management is now Manager-only (2026-09-17)

**Real user question, part of the same IATF/claim-delay discussion as
the "Claim-time KPI" write-up under "Dashboard chart carousel"**: since
`count_in_mttr` (and the other flags on `TicketResultOption`) directly
control what counts toward IATF MTTR/downtime reporting, who could
actually edit them? Investigating found the three mutation routes
(`options_ticket_result_new`/`_edit`/`_toggle`) had no `require_supervisor()`
call of their own — every other genuinely sensitive Settings area (AI
Mode, Backup & Restore, Data Purge, the verifier-signature toggle) does
call it explicitly, so this looked like a real gap at first.

**Correction, found while actually testing the fix, not assumed**:
`AuthGuardMiddleware.SUPERVISOR_PREFIXES` in `main.py` already includes
`"/settings"` as a whole — meaning the **entire** `/settings` path
(every tab, not just this one) has been Manager-only at the middleware
layer all along; a plain Admin-role account gets a 403 for `GET
/settings` itself, before any route-level code ever runs. So this was
never actually reachable by a non-Manager in practice — the "any admin
can edit this" concern from the earlier discussion was based on an
incomplete check (the route-level code, not the middleware layer) and
doesn't hold up.

**Fixed anyway, as defense-in-depth matching the rest of this file's own
established convention** — nearly every `/settings/*` mutation route in
`web.py` already calls `require_supervisor()` explicitly despite the
blanket middleware gate already covering it (see e.g. `system_logo_upload`,
`settings_ai_save`, `data_purge_execute`), and `settings.html` already
wraps every genuinely sensitive Settings *section* in `{% if is_supervisor
%}` even though only a Manager can ever load the page that section lives
on (see the AI Mode tab, the Backup & Restore tab) — both purely
self-documenting/future-proofing patterns, not something closing a live
hole. The three ticket-result routes and the "ผลการดำเนินการ" card now
match that same convention:
- `options_ticket_result_new()`/`_edit()`/`_toggle()` all call
  `require_supervisor(request, db)` at the top (the `toggle` route needed
  a new `request: Request` parameter added to call it at all).
- The whole "ผลการดำเนินการ" card + its Add/Edit modals in `settings.html`
  are wrapped in `{% if is_supervisor %}...{% endif %}` — matching the AI
  Mode / Backup & Restore tabs' own pattern right below it in the same
  file.

**Tested**: `TestClient` against a temp SQLite DB — a supervisor account
sees the card and every `/settings` tab renders 200; a plain Admin
account gets 403 for `GET /settings` (any tab) and for all three
`/options/ticket-result/*` POST routes, while still reaching ordinary
non-settings pages (`/tickets`) normally; the edit route still works
correctly for a supervisor.

### "เปลี่ยนสถานะ" no longer reaches DONE

The manual status card (`POST /tickets/{id}/status`,
`ticket_status()` in `web.py`) used to accept any of
`TicketStatus.ALL` — meaning an admin could mark a ticket "เสร็จแล้ว"
directly from that plain dropdown, with only a free-text note, entirely
bypassing the resolve form's Root Cause requirement. **Now restricted to
`TicketStatus.OPEN_STATES` (STALLED/WORKING only)** — `DONE` is only
ever reachable through the resolve form's "บันทึกและปิดงาน" button, so
every closed ticket always has a recorded result (and, if required, a
Root Cause). The route itself still accepts either OPEN_STATES value —
see "'เปลี่ยนสถานะ' merged into the resolve form" immediately below for
what actually calls it now that the manual dropdown is gone.

### "เปลี่ยนสถานะ" merged into the resolve form (2026-09-10)

**Real user request, discussed against how other ITSM/ticketing tools
(ServiceNow, Jira Service Management, Zendesk) model this**: the
standalone "เปลี่ยนสถานะ" card (a plain dropdown offering "กำลังดำเนินการ"/
"งานค้าง") was redundant with the resolve form right below it on the same
page — both cards could move a ticket between the same two open states,
with no clear reason to use one over the other. The user's own framing:
base status purely on which resolve button was pressed — "บันทึก" →
กำลังดำเนินการ, "บันทึกและปิดงาน" → ปิดงาน, and let "งานค้าง" only ever
happen automatically (a ticket nobody has claimed yet), never as a manual
choice. This is exactly the Open/Unassigned vs. In Progress vs. Resolved
distinction every mainstream ITSM tool already draws, so no external
research beyond that reasoning was needed to confirm the design was
sound.

**What changed**:
- **`ticket_resolve()`'s "บันทึก" (non-closing) action now sets
  `TicketStatus.WORKING` instead of `TicketStatus.STALLED`** — see the
  "Two actions on one resolve form" section above for the before/after.
  `TicketStatus.STALLED` is now reached only two ways: automatically, the
  moment a new ticket is created with nobody assigned yet (Manual Queue/
  self-pull mode — unchanged, this was always automatic), or if an admin
  explicitly reassigns/unclaims a ticket some other way. There is no
  manual "set to STALLED" control left anywhere in the UI — it was never
  actually asked for as a manual action, only described as "what happens
  automatically when nobody's claimed the work."
- **The standalone "เปลี่ยนสถานะ" card is gone from `ticket_detail.html`
  entirely.** In its place, a much smaller card — **"เปิดงานอีกครั้ง"**
  (reopen) — renders only when `ticket.status == 'done'`, with a single
  button that posts `status=working` to the same `/tickets/{id}/status`
  route (unchanged server-side; only the template stopped offering a
  full dropdown). This is still the only "undo close" path in the app —
  it just no longer doubles as a general-purpose status changer for
  tickets that are still open, since the resolve form's own two buttons
  already cover that completely now.
- **Simpler, not more redundant**: an admin working a ticket now only
  ever interacts with one card (the resolve form) for the entire open
  lifecycle of a ticket, and only sees a second, different card
  ("เปิดงานอีกครั้ง") after the ticket is already closed and needs
  reopening. No dropdown, no picking a status by hand while the ticket is
  still open.

**Not changed**: `assignment.claim_ticket()`/`assign_new_ticket()`
already flip STALLED → WORKING the moment a ticket is claimed/assigned
(round-robin or self-pull) — this was true before this redesign and
still is; `ticket_resolve()`'s own `assignment.claim_ticket()` call
(claiming for whoever submits the form, if nobody's claimed it yet) is
unaffected and still runs before the status transition.

**Tested**: `TestClient` run against a temp SQLite DB — submitting
"บันทึก" on a previously-STALLED, unclaimed ticket claims it for the
submitting user and leaves it `WORKING` (not `STALLED`); submitting
"บันทึกและปิดงาน" still closes it (`DONE`) exactly as before; the
"เปลี่ยนสถานะ" card no longer renders on any open ticket; "เปิดงานอีกครั้ง"
renders only once a ticket is `DONE` and correctly posts it back to
`working`. **Not tested**: the actual button/card rendering in a live
browser (no GUI display this session).

### Manual-claim checkmark, "บันทึกและปิดงาน" silent-no-op, and view-only mode (2026-09-16)

**Real user report, 3 screenshots of a live ticket_detail page**: three
asks bundled together — (1) add a green checkmark button next to
"มอบหมาย" that lets whoever's currently logged in claim an unassigned
ticket immediately ("โหมดรับงานแบบ Manual"), (2) clicking "บันทึกและ
ปิดงาน" did nothing at all, no error, no navigation, and (3) the "ดู"
(eye) icon on `/tickets` should open a ticket for viewing only — every
field disabled, nothing editable.

**Item 1 — self-claim checkmark**: first built inside `ticket_detail.html`'s
"มอบหมาย / เปลี่ยนผู้รับผิดชอบ" card, then **moved (same session, real
user follow-up) to `tickets_list.html`'s row action column instead** —
the user's own clarification: "ให้เอาปุ่มเช็คถูกนี้ไปไว้ข้างๆ ปุ่มลูกตา ...
ไม่ใช่เอามาไว้ข้างในใบแจ้งซ่อมนี้ ... จะได้ไม่ต้องกดมาดู แล้วกดรับงานอีกที
เพื่อลดขั้นตอน" — the point is claiming an unassigned ticket in one click
straight from the list, without opening it first (which, via the eye
icon, lands in the new read-only `?view=1` mode from item 3 below and
can't claim anything from there — the exact friction that prompted this
clarification). Final placement: a small standalone `<form
action="/tickets/{id}/claim">` sitting next to (not inside) the existing
"ดู / พิมพ์" `.btn-group`, shown only when `not t.assigned_user_id`. The
ticket_detail.html assign card is back to its original shape (current
assignee text + supervisor-only reassign picker), no checkmark there.
Icon is `bi-check-circle-fill` (a checkmark, not an arrow — the user's
own mid-request correction: "ไม่ใช่ลูกศร เมื่อสักคู่พิมพ์ผิด"), posting to
the already-existing `POST /tickets/{id}/claim` — this route already did
exactly what was asked (any admin claims an unassigned ticket for
themselves; see "Notification model" → "Quick-claim (รับงาน) button on a
bell row"), it just had no entry point outside the bell notification
before this. No route change needed, only a new caller — the route's
existing redirect to `/tickets/{id}` on success is unchanged and correct
here too (lands the admin straight on the now-fully-interactive ticket
they just claimed).

**Item 2 — the real bug, an invalid nested `<form>`**: `ticket_detail.html`'s
"ผู้ตรวจสอบ" block used to nest a second `<form method="post"
action="/tickets/{id}/verifier">` (the "ตั้งเป็นผู้ตรวจสอบ" button's own
form) directly inside the outer `<form id="resolveForm">`. Per the HTML5
parsing spec, a `<form>` start tag encountered while another `<form>` is
already open is a parse error and is silently ignored — no new form
element is created. The next `</form>` closing tag then closes whichever
form IS actually open in the real DOM, which is the OUTER
`#resolveForm`, not the inner one that was never really created. Every
field physically after that point in the source (resolution/root_cause/
preventive_action/spare_parts, and both submit buttons) ends up **outside**
`#resolveForm` in the real DOM, even though the Jinja/HTML source reads
as correctly nested. A `type="submit"` button with no form ancestor does
nothing when clicked — no error, no navigation — which exactly matches
the reported symptom. **This was a real bug, not a misunderstanding of
existing correct behavior** — confirmed by reading the HTML5 form-nesting
parsing rules directly, not by guessing.

**Fixed** by removing the nested `<form>` entirely — the verifier button
is now a plain `<button type="submit" formaction="/tickets/{id}/verifier"
formmethod="post" data-skip-validation>` living directly inside
`#resolveForm` itself. `formaction`/`formmethod` let one submit button in
a form post to a different URL without a second, invalid `<form>` tag.
Because this button is now a real submitter of `#resolveForm`, the
form's own custom JS validation listener (which blocks submission when a
visible `[required]` field is empty) had to be taught to skip that check
for this specific submitter — `e.submitter.hasAttribute('data-skip-validation')`
returns early before the required-field scan runs. `SubmitEvent.submitter`
is a standard, widely-supported browser API for exactly this. This is
the actual fix for "บันทึกและปิดงาน" too, since the same orphaning bug
was silently breaking both submit buttons in that form, not just the
verifier button.

**Item 3 — `?view=1` read-only mode**: `ticket_detail()` (`web.py`)
gained a `view: str = ""` query param; `view_only = bool(view)` is passed
into the template context. Every form on the page — claim, assign,
reopen, the resolve form's whole body, the note form, and (via a
`not view_only` check alongside the existing `is_supervisor` gate) the
resolution-log inline edit button/form — is wrapped in
`<fieldset {% if view_only %}disabled{% endif %}>`, which natively
disables every descendant control at once. Bootstrap's reboot.css resets
`fieldset` to `border:0; padding:0; margin:0;` (confirmed this app
already loads `bootstrap@5.3.3` from CDN in `base.html`), so wrapping
existing content in a fieldset introduces no visual change when
`view_only` is false. `tickets_list.html`'s eye icon now links to
`/tickets/{id}?view=1` (was the identical URL the "รหัส" code link
already used) with an updated title explaining it's read-only — the
"รหัส" link and every other entry point (bell notifications, dashboard
widgets, etc.) omit `?view=1` and stay fully interactive, unchanged.

**Also fixed the same session, follow-up user feedback on the verifier
button's own UI**: the "ตั้งเป็นผู้ตรวจสอบ" label was too long for its
space, squeezing the adjacent verifier-name `<input>` down to showing
only the first word or two of a longer name (e.g. "คุณ...") with no way
to see the rest. Shortened the button to **"เปลี่ยน"** with a `title`
tooltip explaining what it does ("เปลี่ยนผู้ตรวจสอบของใบงานนี้เป็นตัวคุณ
เอง"). The name field itself gained `text-truncate flex-grow-1` (ellipsis
instead of a silent mid-word cut) plus its own `title="{{ verifier_name }}"`
so hovering always reveals the full name regardless of how long it is —
this is the actual future-proofing for a longer name, not just a one-off
width tweak.

**Tested**: `TestClient` run against a temp SQLite DB — the checkmark
claim button renders on `/tickets`'s row action column only while
unassigned and successfully claims the ticket via a direct POST; it's
absent once assigned; the ticket_detail assign card no longer renders
any claim form at all; `POST /tickets/{id}/resolve` with
`action=save_and_close` now genuinely transitions the ticket to `DONE`
(proving the nested-form fix, since the old bug made this a client-side
no-op the server-side test can't otherwise detect — the route itself was
always correct, only the browser-rendered form was broken); no `<form>`
tag exists between `#resolveForm`'s own opening tag and the following
note-card, confirming the nesting is gone; `?view=1` renders
`<fieldset disabled>`, the plain URL does not; the tickets list's eye
icon links to `?view=1`; the verifier button (Manager view) carries
`formaction`/`data-skip-validation`, reads "เปลี่ยน" (not the old longer
label), and the name field carries `text-truncate flex-grow-1` plus a
tooltip; the Manager override route still works and still logs a
`verifier_changed` event. **Not tested**: actual rendering/clicking in a
live browser (no GUI display this session) — confirm on a real machine
that the fieldset-disabled styling looks right, the checkmark button is
visually a checkmark not an arrow, and the truncated name's tooltip
shows on hover.

### A pencil "เข้าไปทำงาน" button next to the eye, once claimed (2026-09-18)

**Real user report**: after claiming a ticket ("รับงาน", picking a
non-final result like "รออะไหล่" via "บันทึก"), coming back later to
continue meant clicking the only remaining icon left on the list row —
the "ดู" (eye) icon — which lands on the read-only `?view=1` page (see
item 3 above) with nothing typeable. The list row's checkmark claim
button had already disappeared (it only shows `{% if not
t.assigned_user_id %}`), so once claimed there was no obvious entry
point left into the real, editable page directly from the list — only
the ticket **code** link (`RT-2026-0013`) actually opens the editable
`/tickets/{id}`, and that wasn't discoverable enough in practice.

**Fixed**: `tickets_list.html`'s action-button group gained a second
icon, `bi-pencil-square` (`btn-outline-primary`, title "เข้าไปทำงาน /
แก้ไขใบแจ้งซ่อมนี้"), linking to the plain editable `/tickets/{id}` (no
`?view=1`) — shown **only when `t.assigned_user_id` is set**, i.e. only
once the ticket has actually been claimed. The user's first ask was to
have this *replace* the eye icon once assigned, but on reflection asked
to keep the eye **unconditionally** instead — a supervisor may still
genuinely want the plain read-only preview even on an already-claimed
ticket, so the pencil sits *next to* the eye rather than swapping it
out. An unclaimed ticket still only gets the eye + the "รับงาน" claim
checkmark, same as before — the pencil button doesn't exist at all
until the ticket has an assignee.

**Tested**: `TestClient` against a temp SQLite DB — an unassigned
ticket's row renders the eye icon and the claim checkmark, with zero
`bi-pencil-square` icons anywhere in that row; an assigned ticket's row
renders both the eye icon *and* the pencil (linking to the plain
`/tickets/{id}`), with the claim checkmark correctly absent. **Not
tested**: actual clicking/visual layout in a live browser (no GUI
display this session).

### Where the old hardcoded checks got generalized

Every spot that used to compare `Ticket.result` against
`TicketResult.DUPLICATE` (or loop `TicketResult.ALL`) now reads from live
`TicketResultOption` flags instead, via two helpers in `web.py`:

- **`_mttr_excluded_result_values(db)`** / **`_root_cause_excluded_result_values(db)`**
  return the **excluded**-values set (`count_in_mttr == False` /
  `requires_root_cause == False` rows), used with `.notin_()`, not an
  included-values set with `.in_()` — deliberate, so a `Ticket.result`
  value that predates this table entirely (an old `"resolved"`/
  `"breakdown"` row) still counts/requires by default, exactly matching
  pre-2026-09-01 behavior where only an exact `"duplicate"` match was
  ever excluded. Used by the dashboard's `missing_root_cause`/MTTR
  metrics and `/reports/tickets`' MTTR calc.
- **`_ticket_result_labels(db)`** merges `TicketResult.LEGACY_LABELS`
  with every live option's `{value: name}`, live values winning on
  overlap — replaces `TicketResult.LABELS` everywhere it was passed into
  a template as `TICKET_RESULT_LABELS`.
- **`knowledge.index_resolved_ticket()`** looks up the matching
  `TicketResultOption` row and skips indexing if `include_in_ai` is
  false; a `Ticket.result` with no matching row (legacy) defaults to
  included, same as before.
- **`print_templates.py`**'s `MARK_FIELD_VALUE_SOURCES["result.mark"]`
  (drives the Print Template Designer's "which value does this checkbox
  represent" picker) and its `result.text` field resolver both now query
  `TicketResultOption` directly instead of iterating `TicketResult.ALL`/
  `.LABELS`. `MARK_FIELD_VALUE_SOURCES`'s lambdas all take a `db` param
  now (even the two — category/priority — that don't need it) for a
  uniform calling convention at the one call site (`web.py`).
- **`/reports/tickets`' "ผลการแก้ไข (งานที่ปิดแล้ว)" summary table** was
  fully hardcoded to 4 named count variables
  (`resolved_count`/`waiting_parts_count`/`duplicate_count`/
  `breakdown_count`) — replaced with a generic `result_breakdown` list
  built from whatever `Ticket.result` values actually occur in the
  period, labeled via `_ticket_result_labels()`, colored via a small
  fixed `_RESULT_BADGE_CLASS` map (preserves the original 3 built-ins'
  exact badge colors; anything else — a new custom option, or a truly
  orphaned legacy value — falls back to plain grey). One side effect:
  `done` and legacy `resolved` now render as **two separate rows**
  instead of being merged into one "เสร็จสิ้น ปิดงาน" count — judged an
  improvement (distinguishes old vs. new workflow data) rather than a
  regression, since the combined total is unaffected. The per-row result
  badge in the detail table (`report_tickets.html`'s `{% if t.result ==
  'duplicate' %}...{% endif %}` chain) was left as-is — it already has a
  generic grey `{% else %}` fallback for any unrecognized value, so a new
  custom option still renders (just without a distinct color), which
  wasn't worth the extra risk of touching for a purely cosmetic gap.

**Answering the admin's own question** ("will adding options affect
reports?"): yes, every spot above needed this one-time generalization —
but it only needed doing once. Adding a new custom option going forward
requires zero further code changes; the report/dashboard/AI-indexing
logic already respects whatever flags are set on it.

- `verified_by` is pre-filled from the logged-in user's name; editable before submit. The input uses a `<datalist>` backed by `localStorage` key `verified_by_history` (max 20 entries, most-recent-first) — previous values autocomplete as the user types. No server storage needed; it's per-browser by design.
- **`root_cause` / `preventive_action` / `spare_parts` suggest previously-used values via a live search, not a preloaded top-N list (rewritten 2026-09-04)** — this is a **shared team-wide suggestion** (like the consumables catalog autocomplete), not per-browser `localStorage` like `verified_by` above — a recurring root cause is a fact the whole team benefits from seeing, not one admin's typing history. Still free text — picking a suggestion doesn't lock the field, and typing something new is always allowed. Native `<datalist>` doesn't work on a `<textarea>` (HTML spec only supports it on `<input>`), so `ticket_detail.html` implements a small custom filtered dropdown instead (`setupSuggest()`).
  - **Original version (2026-08-something through 2026-09-03)** preloaded
    the top 30 most-frequent distinct values per field
    (`SELECT field, COUNT(*) ... GROUP BY field ORDER BY COUNT(*) DESC
    LIMIT 30`) once per page load, then filtered that fixed list
    client-side as the admin typed. **Real gap, reported by the user**:
    two technicians phrasing the same root cause differently (e.g.
    "ใบพัดใหม่" vs "ซื้อใบพัดลมใหม่") show up as two separate lines in
    reports instead of one — and the suggest box couldn't help catch
    this, because a less-common-but-real prior phrasing simply fell out
    of the top-30 cap and became invisible to the box exactly when
    surfacing it would have mattered most.
  - **Fixed**: `GET /api/tickets/field-suggest?field=<root_cause|
    preventive_action|spare_parts>&q=<text>` (`_TICKET_TEXT_SUGGEST_FIELDS`
    is the allow-listed field→Column map — same "never let a client-
    supplied name pick an arbitrary column" boundary as
    `print_templates.FIELD_CATALOG`) runs a case-insensitive substring
    match (`Column.ilike()`, portable across every dialect this app
    supports — compiles to real `ILIKE` on Postgres, `LOWER(x) LIKE
    LOWER(y)` elsewhere) against the **whole** history of that field —
    every distinct matching value, not a capped preload — ranked by how
    often the exact value recurs, and returns at most **100** of them
    (bumped up from an initial 30 at the user's request, once they
    confirmed the live-search-the-full-history behavior itself was what
    they wanted; the cap only ever exists so one very broad query can't
    return an unreadable wall of results, it never limits what the search
    itself can *find*). Typing "ใบพัด" now finds *every* past phrasing
    containing it, common or rare.
    `_like_escape()` escapes a literal `%`/`_`/`\` in the typed query
    first (`.ilike(..., escape="\\")`) so a root cause that genuinely
    contains e.g. "50%" searches for that literal text instead of being
    read as a wildcard.
  - `ticket_detail.html`'s `setupSuggest()` is now async and **debounced**
    (250ms after the last keystroke) — fetches on `focus` (empty query →
    top values by frequency) and on `input` (after the debounce), with a
    request-sequence guard so a slower, now-stale earlier response can
    never overwrite a newer one's results. `ticket_detail()`'s route
    handler no longer preloads/passes `root_cause_suggestions`/
    `preventive_action_suggestions` into the template at all — every
    field's suggestions come from this one live endpoint now, including
    `spare_parts`, which had **no suggestion box at all before this**
    (a real gap, not just a design choice — the field was a plain
    `<input>` with no suggest panel).
  - **Deliberately plain substring search, not full-text/trigram/fuzzy
    matching or an AI-embedding-based semantic match** — this app's
    realistic data volume (one org's IATF repair history) makes a
    `WHERE col ILIKE '%...%'` scan over `tickets` fast with no new index
    or DB extension needed. An embedding-based *semantic* match (so
    "ใบพัดใหม่" and "ซื้อใบพัดลมใหม่" would match even with **no** shared
    substring) was considered and explicitly not built here — it would
    mean a real external embedding API call per keystroke (latency + per-
    call cost, and only available when AI Mode is configured/enabled at
    all), which conflicts with "must not be slow" far more than a plain
    SQL substring scan does. Revisit only if a real deployment's row
    count makes the substring scan measurably slow, or if the user
    explicitly asks for semantic (not just substring) matching later.

**Tested**: full `TestClient` run against a temp SQLite DB — hardware/
settings pages render; "รออะไหล่" + "บันทึก" leaves the ticket open
(STALLED), auto-claims it, no downtime computed; "เสร็จสิ้น" +
"บันทึกและปิดงาน" without Root Cause is rejected, with it succeeds
(DONE, downtime computed); the manual status route rejects `done` and
allows reopening a DONE ticket back to `working`; "งานซ้ำ" +
"บันทึกและปิดงาน" closes with no downtime; "งานซ้ำ" + "บันทึก" is
rejected (its `allow_save` defaults to false); a freshly-added custom
option ("ส่งเคลมประกัน") gets the correct default flags and successfully
resolves a ticket; the "เสร็จสิ้น ปิดงาน" system option cannot be
disabled; the dashboard renders; the new helper functions return
correct excluded-value sets and labels including the legacy fallback.
**Not tested**: `/reports/tickets` itself against this SQLite dev DB —
its MTTR calc's `_elapsed_seconds_expr()` has no SQLite branch at all
(pre-existing gap, unrelated to this change — it falls through to
MySQL's `timestampdiff()` syntax, which SQLite doesn't have), so that
route was verified by calling its new helper functions directly instead
of rendering the full page. Confirm on a real Postgres/MySQL environment.

## Ticket resolution log (`TicketResolutionLog`) — the "สรุปการดำเนินการ" box keeps a full history (2026-09-08)

**Real user report**: the "สรุปการดำเนินการ" textarea on the resolve card
overwrote itself on every save — a "รออะไหล่" note typed today and a
"เสร็จสิ้น" note typed a week later collapsed into a single field, losing
which text belonged to which save and when. The ask was for each submit
to become its own timestamped, attributed entry instead of one shared
blob, plus an edit permission split: an Admin can never edit an existing
entry's text, only a Manager (supervisor) can — and doing so must still
leave the original wording recoverable and record who changed it.

- **`TicketResolutionLog`** (`models.py`) is a brand-new, append-only
  table — one row per `POST /tickets/{id}/resolve` submit (both "บันทึก"
  and "บันทึกและปิดงาน"), unconditionally, regardless of whether the
  chosen result or the ticket's status actually changed from the
  previous submit. Columns: `ticket_id`, `action` (`save`/
  `save_and_close`), `result` (the `TicketResultOption.value` picked for
  *this* submit), `resolution` (the typed text), `actor` (who submitted
  it), `created_at`, plus `edited_by`/`edited_at` (both `NULL` until a
  Manager edits it). **`Ticket.resolution`/`.root_cause`/etc are
  untouched by this** — they still hold just the latest snapshot, since
  print (`ticket_print.html`), the Telegram close message
  (`telegram_bot.py`), MTTR/downtime, and AI Mode indexing
  (`knowledge.index_resolved_ticket()`) only ever want "the current
  state," not a full history.
- **`TicketResolutionLogRevision`** stores what a log entry's `resolution`
  text read *before* a Manager's edit overwrote it — inserted right
  before the overwrite, never after, so it's always a true "what it said
  a moment ago" snapshot. A log entry can accumulate any number of these
  across repeated edits; nothing is ever deleted from this table except
  alongside its parent ticket.
- **Edit permission is enforced server-side, not just hidden in the
  UI**: `POST /tickets/{id}/resolution-log/{log_id}/edit` calls
  `require_supervisor()` first — an Admin posting directly to this route
  (bypassing the hidden edit button) still gets a 403, same as every
  other supervisor-only action in this app. Editing to the exact same
  text is a no-op (no new revision, no `edited_by`/`edited_at` stamp) —
  only a genuine text change counts as an edit worth logging.
- **A reason is mandatory whenever the text actually changes** (added
  2026-09-08, explicit user request) — `reason` is a required field on
  the inline edit form (`required` client-side) and re-checked
  server-side (`if not reason.strip(): return flash(..., "danger")`,
  same "never trust the client attribute alone" boundary as every other
  required field in this app). Stored twice: `TicketResolutionLog
  .edit_reason` holds the reason for the *latest* edit (shown inline as
  "แก้ไขล่าสุดโดย X เมื่อ Y · เหตุผล: ..."), and each
  `TicketResolutionLogRevision.reason` holds the reason that specific
  historical edit was made for, so a box edited more than once keeps a
  distinct reason per edit, not just the most recent one. A no-op submit
  (text unchanged) never requires or stores a reason — there's nothing to
  justify if nothing actually changed.
- **UI** (`ticket_detail.html`): the old single-paragraph "ผลการแก้ไข"
  card lost its `ticket.resolution` line (now redundant) and gained a
  second card, "บันทึกการดำเนินการ", listing every `TicketResolutionLog`
  row newest-first — each as its own bordered box with a result badge,
  actor + timestamp, and the text. **Everyone** who can view the ticket
  can expand "ดูข้อความเดิมก่อนแก้" on an edited entry to read its full
  prior-version history (this is read-only transparency, not gated on
  role) — only the **edit** action itself (the "แก้ไข" button + inline
  form) is wrapped in `{% if is_supervisor %}`. The resolve form's
  "สรุปการดำเนินการ" textarea no longer pre-fills with the last saved
  text (it used to, back when the field was a single overwritten blob) —
  it now always starts blank with a placeholder explaining each submit
  becomes its own separate entry, so re-opening the ticket doesn't tempt
  a technician into re-submitting the same old text as if it were new.
- **All three ticket-deleting sites** (`data_purge_execute()`,
  `settings_full_reset()`, and `_warranty_checker_loop()`'s daily
  auto-purge in `main.py`) delete `TicketResolutionLogRevision` then
  `TicketResolutionLog` rows for the tickets being removed, before
  deleting the `Ticket` rows themselves — same "grep
  `ForeignKey(\"tickets.id\")` before trusting any of the three is
  complete" rule as `TicketKnowledge`/`TicketKnowledgeFeedback` (see
  "Data purge" → "Real production bug (2026-09-03)"). Unlike those two
  (which are *detached*, not deleted, since their data is meant to
  outlive one ticket), these two are deleted outright — a resolution-log
  entry has no meaning independent of the ticket it was written on.
- **No DB migration needed for a fresh/existing install** — both are
  plain new tables with no dialect-specific column types, so
  `Base.metadata.create_all()` creates them automatically on next app
  boot, same as `login_qr_tokens`/`print_templates` before them.

**Tested**: full `TestClient` run against a temp SQLite DB — two
resolve-form submits ("รออะไหล่" via "บันทึก", then "เสร็จสิ้น" via
"บันทึกและปิดงาน") on the same ticket produce two separate
`TicketResolutionLog` rows, each with the correct `result`/`resolution`/
`actor`; an Admin posting to the edit route gets a 403 and the row is
provably unchanged in the DB; a Manager's edit updates the row, stamps
`edited_by`/`edited_at`, and pushes the prior text into
`TicketResolutionLogRevision`; re-submitting the identical text as a
second "edit" correctly adds no second revision; `/tickets/{id}` renders
correctly for both roles, with the edit button present only for the
Manager and the entry text/history visible to both; a selective purge
(`tickets`, scope `all`) and a full system reset both correctly remove
every `TicketResolutionLog`/`TicketResolutionLogRevision` row alongside
their ticket with no FK `IntegrityError` (the exact bug class the
2026-09-03 `TicketKnowledge` incident was caused by).

## Asset tag auto-generation (`device_code`)

`Department.code_prefix` (nullable `String(20)`, e.g. `"PL"`, `"ENG"`) is
optional per department, set via Settings → ตัวเลือก → แผนก's edit modal
(the prefix field only renders there for `opt_type == 'department'`, hidden
for branch/antivirus — see the JS in `settings.html`). When set,
`_next_device_code(db, department)` in `web.py` generates `"PL-001"`,
`"PL-002"`, etc.

- **Fills gaps instead of always incrementing.** It scans `1, 2, 3, ...`
  and returns the first number NOT already used as `f"{prefix}-{n:03d}"`
  for that prefix — if `PL-002` was freed up because that asset row got
  deleted, the next call returns `PL-002` again, not `PL-006`. This is
  deliberate: admins eyeball the sequence to gauge roughly how many seats
  a department has, so burning through numbers on every add/delete
  inflates that count for no real reason.
- **Only fires when `device_code` is blank.** An explicitly typed code
  always wins — this only auto-fills what the admin left empty, at three
  points, all gated on "does this asset now have a department to derive
  a prefix from, and does it not already have a code":
  1. `/assets/{id}/transfer` — the moment a stock (or reassigned) asset
     gets an owner. **Reassigning an asset that already has a code to a
     *different* employee never regenerates it** — the tag identifies
     the physical machine, not whoever's using it today. A machine
     tagged `PL-001` stays `PL-001` when it moves from an employee who
     left to their replacement.
  2. `/assets/inbox/action` approve paths (`approve_as_collected`,
     `approve_with_emp`, `approve`) — collector submissions never set a
     device_code, so this is the main place a brand-new PENDING asset
     actually gets one, at approval time. **Calls `db.flush()` after each
     assignment inside the bulk-approve loop** — the session runs with
     `autoflush=False`, so without the explicit flush, two PENDING assets
     for the same department approved in one bulk request wouldn't see
     each other's just-assigned code and could both get `PL-001`.
  3. `/assets/{id}/edit` (`_apply_asset_form`, now takes an optional `db`
     param) — if device_code is submitted blank and the asset has (or is
     being given) an employee, generate one on save.
  `/assets/new` deliberately does **not** trigger this — that form has no
  employee/department field at all (asset creation is always "stock"
  first; ownership comes later via Transfer), so there's nothing to
  derive a prefix from at that point. It just gets one the first time it's
  transferred to someone.
- **No cross-request race protection beyond the DB's own `unique=True` on
  `device_code`.** Two admins concurrently approving different PENDING
  assets for the same department in the same instant could theoretically
  both compute the same "next" number and have the second one's commit
  fail with an `IntegrityError`. Judged not worth a retry loop for how
  rarely this small a team would hit it — if this ever becomes a real
  problem, that's where to add one.
- Migration for existing environments: `ALTER TABLE departments ADD COLUMN IF NOT EXISTS code_prefix VARCHAR(20);`

## Admin-managed asset types + unlocked hardware fields on web creation + WMI auto-detect (2026-09-25)

**Real user request, with screenshots of `/assets/new` and Settings → ตัวเลือก**: (1) "ประเภทอุปกรณ์"
(asset type) was a hardcoded 7-value enum (`AssetType.ALL` in `models.py`) with no way for an admin
to add a new one (e.g. "มือถือ" — a phone, which can't sync data the way a PC/notebook does); (2) on
`/assets/new`, the hardware fields (brand/model/CPU/RAM/etc.) were always collector-locked
read-only, even though a manually-added asset has no collector data to protect in the first place;
(3) Endpoint Smart Guard's System Info page always defaulted a brand-new machine to "PC", requiring
several extra clicks to correct to "Notebook" or anything else. **A design summary was written and
confirmed with the user before any of this was built** (their own explicit ask), including narrowing
two of the three sub-designs from what was first proposed — see the bullets below for exactly which
option was picked and why.

### 1. `AssetTypeOption` — admin-managed, same shape as `TicketResultOption`

New table (`models.py`), managed from Settings → ตัวเลือก → "ประเภทอุปกรณ์" (a 4th card, alongside
แผนก/สาขา/Antivirus — all four are now `col-md-3` instead of `col-md-4` to fit):

```python
class AssetTypeOption(Base):
    name: str          # e.g. "PC", "Notebook", or a new admin-typed value
    enabled: bool       # soft-disable, same as Branch.enabled -- an asset already using a
                        # disabled type keeps showing it (assets_list.html's `all_asset_types`,
                        # see below), it just drops out of the "pick a type" dropdowns
    is_system: bool     # protects exactly one seeded row ("Other") from being disabled/deleted --
                        # same is_system precedent as TicketResultOption's seeded "DONE" row
    sort_order: int
```

**Auto-seeded on boot** (`main.py`'s `_create_schema_and_seed()`, keyed by `Setting` flag
`asset_types_seeded`, same pattern as `topics_seeded`/`ticket_result_options_seeded`): PC, Notebook,
Monitor, Printer, UPS, Network, Server, Other (Other is the one `is_system=True` row — "Other" always
being pickable is what keeps the collector's own PC-default fallback meaningful even if every named
type somehow got disabled). `AssetType` (`models.py`) still exists but is now just fallback string
constants for code that has no `db` session handy (e.g. `ctx()` when `db is None`) — the *live*
enabled-only list is what every dropdown actually renders.

- **Two different views of the list, same split `active_branches`/`branches` already uses for
  Branch**: `ctx()`'s `"ASSET_TYPES"` (enabled-only, DB-backed when `db` is present) drives
  `/assets/new`'s type picker and every other "pick a type" dropdown; `assets_list()`'s own
  `all_asset_types` (every row, including disabled) feeds `/assets`' filter dropdown specifically so
  an old asset stuck with a since-disabled type is still filterable, not silently unreachable.
- **Add/Edit/Toggle/Delete routes** (`/options/asset_type/new`/`{tid}/edit`/`{tid}/toggle`/`{tid}/delete`)
  mirror Branch's shape exactly, plus the `is_system` guard (`options_asset_type_toggle()`/`_delete()`
  both refuse on the "Other" row, matching `options_ticket_result_toggle()`'s refusal for the seeded
  DONE option) and a live-in-use guard on delete (refuses if any `Asset.asset_type == t.name`).
  **The route path segment must exactly equal `opt_type`'s value used by the shared
  `#renameOptionModal` JS** (`settings.html`) — that script builds the edit-form's POST URL by
  string-concatenating `data-opt-type` into the path, so `data-opt-type="asset_type"` (underscore,
  matching every other `opt_type` value's convention) requires the route itself to be
  `/options/asset_type/...`, not `/options/asset-type/...` — caught and fixed before this ever
  reached the user (a hyphenated first draft would have 404'd on every edit).

### 2. Hardware fields unlocked on `/assets/new` only, with live search-suggest

**Confirmed design decision (narrower than what was recommended)**: the user was offered two
options — unlock only at web *creation*, or keep it unlocked until the asset's first real collector
sync (`Asset.last_sync IS NULL`) so a typo could still be fixed later even after saving. The user
picked the narrower one explicitly: unlock **only** at `/assets/new` (`mode == 'new'`); editing an
existing asset (`/assets/{id}/edit`) stays exactly as collector-locked as before, regardless of sync
history. Reasoning given: this is specifically for equipment that can't collector-sync at all (a
phone, an old machine bought without ever running the collector) — once saved, the row behaves like
any other collector-manageable asset.

- `asset_form.html`: `{% set collector_touched = mode != 'new' %}` (was unconditionally `true`) —
  every other collector-locked-field rule downstream of that flag is unchanged, this is the one
  switch that opens up brand-new rows only.
- **Live search-suggest, not a static preload** — `brand`/`model`/`cpu`/`cpu_gen`/`ram`/
  `storage_type`/`storage_capacity`/`os` (8 of the 9 hardware fields; `serial_number` deliberately
  excluded — it's unique per machine, suggesting past values would mislead) get `list="..."` +
  a paired empty `<datalist>`, populated live via a new debounced fetch to
  `GET /api/assets/field-suggest?field=<name>&q=<text>`. This is the **same scalable pattern** already
  proven for ticket Root Cause/Preventive Action/Spare Parts (`_TICKET_TEXT_SUGGEST_FIELDS`/
  `api_ticket_field_suggest()`) — `_ASSET_TEXT_SUGGEST_FIELDS` is the matching allow-listed
  field→Column map for assets, same `_like_escape()`-escaped case-insensitive `ILIKE`, same
  `GROUP BY` + `ORDER BY COUNT(...) DESC` (rank by how often a value actually recurs, so the most
  common past phrasing surfaces first — this is also what actively reduces near-duplicate entries
  with different spelling, the user's explicit ask), same `LIMIT 100` cap and 250ms debounce.
  **Deliberately reused, not reinvented** — the whole point of asking for "one unified, scalable
  search pattern" was not building a second, subtly-different implementation of the same idea.
- Unlike the ticket-detail version (which needed a custom JS dropdown because native `<datalist>`
  doesn't work on `<textarea>`), these are plain `<input>` fields, so the browser's own native
  `<datalist>` UI is used directly — the JS only needs to keep each field's `<datalist>` populated
  with the live results, no custom dropdown/keyboard-nav code needed at all.
- Still just free text — picking a suggestion never locks the field, and typing something entirely
  new is always allowed. This is suggestion, not enforcement, same philosophy as every other
  suggest-field in this app.

### 3. Endpoint Smart Guard: WMI chassis-type auto-detect + a confirm-before-submit picker

**Confirmed design (the user's own two candidate ideas, combined, per their explicit approval)**:
Endpoint Smart Guard used to always default a brand-new machine's `AssetType` to "PC" with no
picker at all, forcing several extra clicks on the web dashboard to correct it for a notebook. Fixed
with both halves the user proposed, together:

- **`assetInfoService.ts`'s WMI script gained a `DetectedAssetType` field** — reads
  `Win32_SystemEnclosure.ChassisTypes` (the standard SMBIOS chassis-type codes; a laptop/notebook/
  subnotebook/tablet/convertible/detachable code → `"Notebook"`, a desktop/tower/mini-tower/
  all-in-one/mini-PC code → `"PC"`), falling back to `Win32_Battery` presence as a tie-breaker
  (battery present → Notebook, else PC) only when the chassis code itself was inconclusive/missing.
  Returns `""` if genuinely nothing usable came back from either signal.
- **`AssetSyncPage.tsx` gained a "ประเภทอุปกรณ์" `<select>`**, sourced from `getOptions()`'s new
  `asset_types` list (the same live, admin-managed `AssetTypeOption` list Feature 1 built) and
  **pre-filled from `DetectedAssetType`** — but always technician-editable before submit, never
  auto-submitted silently. **Shown only when `!existingAsset`** (a genuinely brand-new, never-before-
  registered machine) — matching Feature 2's own "unlock only at creation" scope exactly: an
  already-registered asset's type is fixed by whoever approved/edited it on the web dashboard, and
  this app has no way to tell a correction apart from a mistake at that point.
- **`legacy.py`'s `_submit()` never trusts the posted `AssetType` blindly, and never applies it to an
  existing asset** — validated against the same live enabled `AssetTypeOption` list server-side
  (`_get_options()`'s own list, re-queried), and the `if is_new:` gate means a resync (daily
  auto-sync, or a technician re-running System Info later) can never silently overwrite an admin's
  later correction. An invalid/disabled type name, or no `AssetType` key at all (every already-
  deployed build, and the old PowerShell collector, which has no such field), falls straight through
  to the pre-existing `if not a.asset_type: a.asset_type = AssetType.PC` default, unchanged.
  `dailyAssetSync.ts` (which only ever resubmits an already-owned, already-registered asset — see
  "Daily auto-sync") sends `AssetType: ''` explicitly, since it should never be able to change one.

**Tested**: full `TestClient` run against a temp SQLite DB — `GET /assets/new` renders every hardware
field as an unlocked plain `<input>` with the expected `list=`/`<datalist>` pair (`serial_number`
correctly has neither); `GET /assets/{id}/edit` for an existing asset still renders the hardware
card locked exactly as before; `GET /api/assets/field-suggest?field=brand&q=...` returns a correctly
ranked/capped result, and a non-allow-listed `field` returns `[]` with no error; the legacy `/exec`
`getOptions` action returns the live `asset_types` list; submitting a new asset with a valid
`AssetType` sets it correctly; **resubmitting the same asset with a different `AssetType` leaves it
unchanged** (proves the `is_new` gate); an invalid/nonexistent type name and a submit with no
`AssetType` key at all both correctly fall back to the PC default. The Electron dashboard side
(`assetInfoService.ts`/`AssetSyncPage.tsx`/`dailyAssetSync.ts`/shared types) passes `npm run
typecheck` and a full `npm run build` clean. **Not tested**: the actual rendered `/assets/new` page,
the live `<datalist>` search-as-you-type interaction, and the real WMI chassis-type detection on a
real machine (no browser and no disposable Windows machine available this session) — confirm on a
real machine that typing in a hardware field shows live suggestions, and that a real notebook/desktop
correctly auto-detects before relying on this.

DB migration (a fresh install's `create_all()` adds this table automatically; only needed on an
existing deployment upgrading in place):
```bash
docker compose exec db psql -U itasset -d itasset -c "
CREATE TABLE IF NOT EXISTS asset_type_options (
  id SERIAL PRIMARY KEY,
  name VARCHAR(50) NOT NULL UNIQUE,
  enabled BOOLEAN DEFAULT TRUE NOT NULL,
  is_system BOOLEAN DEFAULT FALSE NOT NULL,
  sort_order INTEGER DEFAULT 0 NOT NULL,
  created_at TIMESTAMP DEFAULT now()
);
"
```

## Antivirus renewal (asset edit page)

The "ต่ออายุ" button next to `antivirus_renewal_count` on `/assets/{id}/edit`
(`asset_form.html`) is a **dedicated one-step action** — click it, a modal
opens with a date picker (pre-filled +1 year from the current expiry,
adjustable), click "ยืนยันต่ออายุ", and both `antivirus_expiry` and
`antivirus_renewal_count` update immediately via their own POST
(`/assets/{id}/renew-antivirus`) — no need to also click the page's main
"บันทึก" button afterward.

- **This replaced a much clunkier flow**: the old version required
  editing the `antivirus_expiry` field by hand *first*, then clicking
  "ต่ออายุ" (which only bumped a client-side hidden counter, not the date),
  and if the date still matched what it was at page load, a warning modal
  popped up forcing the admin back to the date field — confirmed by the
  user as too many steps for what should be one action.
- **`asset_renew_antivirus()` in `web.py` is deliberately separate from
  `asset_edit_submit()`/`_apply_asset_form()`**, not a smaller version of
  the same form post. `_apply_asset_form()` calls `form.get(k)` for every
  field in `_ASSET_TEXT_FIELDS`/`_ASSET_DATE_FIELDS` with no
  keep-existing-value fallback — a POST carrying only `antivirus_expiry`
  would `setattr` every other field (brand, model, serial_number, os, …)
  to `None`. The renew endpoint only ever touches `antivirus_expiry`,
  `antivirus_renewal_count`, and one `AssetHistory` row.
- **For an admin, only counts as a renewal if the new date is genuinely
  after the old one** (or no expiry was set before) — same "forward-only"
  semantics `log_asset_changes()` already uses for a date edited through
  the general form. A same-or-earlier date is rejected with a flash
  warning rather than silently accepted, so `antivirus_renewal_count` and
  the `AssetHistory` log can't record a non-renewal as one. **A supervisor
  is exempt from this check** — see the supervisor-override bullet below.
- **Removed the old duplicate/conflicting source of truth.** Before this,
  edit-mode had a hidden `antivirus_renewal_count` input that client JS
  incremented on every "ต่ออายุ" click, and `_override_renewal_count()`
  in `web.py` then unconditionally overwrote whatever
  `log_asset_changes()`'s own forward-date diff had just computed — two
  independent counters that could silently drift apart (e.g. the old
  "ต่ออายุโดยไม่แก้วันที่" escape hatch bumped the client counter with **no**
  corresponding `AssetHistory` row at all, since the server never saw a
  forward date change). `_override_renewal_count()` is now called only
  from `asset_new_submit()` — still legitimate there, since it lets an
  admin seed an explicit starting count when entering a pre-existing
  machine into the system (a fresh asset's first AV date shouldn't count
  as "renewal #1" the way `log_asset_changes()` would otherwise log it).
  Editing `antivirus_expiry` directly through the general edit form still
  works and still auto-bumps the count on a forward move via
  `log_asset_changes()`, unchanged — the renew button is a shortcut for
  the common case, not the only way to change the date.
- **The "ประวัติต่ออายุ Antivirus" card on `asset_detail.html`** (filtered
  to `AssetHistory` rows with `type == AssetEventType.AV_RENEWAL`) already
  existed and needed no changes — it now reads as a complete, accurate log
  of every renewal (which date it moved to and which renewal number that
  was) purely as a side effect of there being exactly one place that ever
  increments `antivirus_renewal_count` for an edit, instead of two that
  could disagree.
- **The "ต่ออายุ" button's 1-month-before-expiry lock, and the
  forward-only date rule above, both apply to admins only — a supervisor
  (`หัวหน้า`) gets neither.** Explicit user decision: a supervisor can
  click "ต่ออายุ" at any time (no date-proximity gate) and, in the same
  modal, gets an extra "จำนวนครั้งที่ต่ออายุ" number field — leaving it
  blank still does the normal +1, but typing a number overwrites
  `antivirus_renewal_count` outright (up *or* down) to whatever they
  enter. This is the sanctioned way to fix a wrong count/date after the
  fact (e.g. an accidental extra renewal, or a typo that happened to land
  on a forward date and got miscounted) without touching the database
  directly. `is_supervisor` (already injected into every template context
  by `ctx()`, computed from `request.session["role"] ==
  UserRole.SUPERVISOR`) drives the template-side lock removal + count
  field visibility; `asset_renew_antivirus()` independently re-derives
  the same check server-side before relaxing either rule — the client
  state is a convenience, never the actual security boundary, same
  principle as every other supervisor-gated action in this app. An admin
  sees the exact original behavior: date-proximity lock, forward-only
  date requirement, always exactly +1.

## Branch management

`Branch` model has an `enabled` Boolean column (default `True`). Key rules:

- **Settings → ตัวเลือก → สาขา**: max 20 branches total. Each row shows a toggle button (POST `/options/branch/{id}/toggle`) and disabled ones get a grey badge.
- **`active_branches`**: computed as `[b for b in branches if b.enabled]` in routes that drive dropdowns (`/employees` page modals, asset_detail edit modal, ticket_new_form). Never show disabled branches in dropdowns.
- **`legacy._get_options()`**: filters `Branch.enabled == True` so the collector only receives active branches.
- **`ticket_new_form()`**: queries `Branch.enabled == True` directly.
- **`ticket_print()`**: prints `ticket.branch` as plain text (not a checkbox list of all branches) — the printed F-IT-01 form only has room for the one branch that applies to this ticket, and a checkbox-per-branch layout doesn't scale once the branch count is no longer fixed at 3.
- Branch is recorded on `Ticket.branch` from `emp.branch` at ticket-creation time (bot uses employee's branch automatically — users cannot choose branch in the bot).
- **`Employee.branch` is a required field on the `/employees` add/edit modals** (both client-side `required` on the `<select>` and server-side in `employees_new()` / `employees_edit()`) — an admin cannot save a new or edited employee without picking a branch. `department` stays optional; this asymmetry is deliberate (branch drives ticket routing/reporting, department doesn't). Employees created before this rule may still have `branch = NULL`; their next edit will require picking one even if the admin only meant to change something else.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE branches ADD COLUMN IF NOT EXISTS enabled BOOLEAN DEFAULT TRUE NOT NULL;
"
```

## Report page (`/reports/tickets`)

Monthly (or date-range) summary for IATF audits. Key design notes:

- **All aggregations run as SQL** (`func.avg`, `func.sum`, `GROUP BY`) — do
  NOT revert to loading all ORM objects into Python and looping.
  The helper `_report_period()` computes `(period_start, period_end, label,
  month, year)` from either month/year or date_from/date_to params.
- **MTTR** is computed from `avg(resolved_at - created_at)` in seconds via
  `_elapsed_seconds_expr()`, divide by 60. **DUPLICATE tickets are
  excluded from MTTR** (no real repair time).
- **Branch filter**: GET param `branch=<name>` appends `Ticket.branch == branch`
  to all SQL filters. The filter bar dropdown uses all branches (not just active ones)
  so old tickets with disabled branches are still filterable.
- **DUPLICATE tickets are excluded** from `missing_root_cause` count and MTTR —
  they have no IATF obligation.
- **PDF export** is browser `window.print()` with a `@media print` CSS block
  in `report_tickets.html` that hides sidebar / navbar / filter bar. Good
  for the written summary/IATF paper trail; not a data table a user can
  filter/sort — see "Excel export" below for that.
- **Excel export** (`GET /reports/tickets/export.xlsx`, added 2026-09-04) —
  a real tabular `.xlsx` alternative to the PDF, requested by the user
  specifically because the PDF is an image/print snapshot, not something
  they can filter or search in Excel. See "Excel export (tickets)" below.
- Dashboard (`/`) also shows MTTR, Downtime, and missing-Root-Cause count for
  the current month; these three values are computed in `dashboard()`, also
  excluding DUPLICATE tickets.

### Excel export (tickets) — added alongside the PDF export, not replacing it

`GET /reports/tickets/export.xlsx` takes the exact same query params as
`/reports/tickets` (`date_from`/`date_to`/`month`/`year`/`branch`) and
downloads a real `.xlsx` of the ticket list for that period/filter — a
technician-usable table (AutoFilter dropdowns on every header, one row
per ticket, 20 columns) instead of a printed/image snapshot. The "Export
Excel" button on `report_tickets.html` sits next to (not replacing) the
existing "Export PDF" button, carrying the page's current querystring
verbatim (`request.url.query`) so exporting always means "export what
I'm looking at right now."

- **Deliberately additive, not a replacement for the PDF button** — the
  user's own framing ("เปลี่ยนเป็น export Excel แทน") could be read either
  way, but the PDF/print view still serves a real, different purpose
  (the written executive-summary report for an IATF audit trail — prose,
  KPI cards, root-cause/category/result breakdowns), which a flat ticket
  table doesn't replace. Removing it wasn't asked for explicitly enough
  to justify losing that capability; if the PDF button turns out to be
  genuinely unwanted, removing it later is one line, not a big change.
- **`_report_tickets_query(db, date_from, date_to, month, year, branch,
  today)`** is a new shared helper factored out of `report_tickets()` —
  resolves the period + branch filter and runs the one ticket-list query
  both the HTML page's detail table and the xlsx export need, so the two
  can never quietly disagree about what "the current filter" means (same
  "one function, not two independently-maintained copies" precedent as
  `_report_kpis()` for the period-over-period comparison). `report_tickets()`
  itself now calls this helper instead of duplicating the query inline.
- **Columns are deliberately broader than the printed table's** (which
  only ever had room for เลขที่/วันที่/ผู้แจ้ง-แผนก/อาการ/สาเหตุ/การป้องกัน/
  อะไหล่/DT/สถานะ/ผล) — the xlsx adds branch, linked asset's device code,
  category, priority, due date, assignee, and closed-date columns too,
  per the user's explicit ask for "ข้อมูลที่ต้องการครบถ้วน." The linked
  asset column reads `Asset.device_code` (falling back to `pc_name`) only
  when `Ticket.asset_id` is actually set — it does **not** attempt to
  parse a device name back out of free-typed description text (some
  descriptions carry a `[อุปกรณ์: ...]` prefix from bot-created tickets —
  see "AI Mode knowledge base"'s own reasoning for never parsing that
  kind of free text back into a structured field).
- **`_TICKET_CATEGORY_LABELS`** (module-level in `web.py`) was promoted
  out of a variable that used to live only inside `report_tickets()`'s
  own function body (as `cat_labels`), so the export route can reuse the
  exact same 4-value label map instead of redeclaring it — category has
  no admin-managed label table the way `TicketResultOption`/`STATUS_LABELS`
  don't either, just this one fixed enum.
- **Status labels are a 6th inline copy of the same 3-entry dict**
  (`{"stalled": "งานค้าง", "working": "กำลังดำเนินการ", "done":
  "เสร็จแล้ว"}`), matching this app's own already-documented (if
  imperfect) precedent — see "Things to NOT do" on `TicketStatus.WORKING`'s
  display label being duplicated in several places with no shared
  constant. Not fixed as part of this change; out of scope.
- **Filename is a plain UTC timestamp** (`repair-tickets-<YYYYMMDD-HHMMSS>.xlsx`),
  not the Thai period label — same reasoning as `backup_database()`'s own
  filename: non-ASCII text in a `Content-Disposition` filename risks
  header-encoding issues across browsers, and the file's actual period is
  already visible in column 3 (วันที่แจ้ง) once opened.
- Uses the same `_xlsx_safe()` control-character guard as every other
  xlsx export in this app (`assets_export`/`employees_export`/
  `consumables_export`) — a stray control character in free-typed ticket
  text would otherwise 500 the whole export via openpyxl's
  `IllegalCharacterError`, same root cause as the original production bug
  that `_xlsx_safe()` was built for.
- **`ws.auto_filter.ref = ws.dimensions`** is set explicitly — unlike the
  other xlsx exports in this app (which don't set it), this one does,
  specifically because the user's ask was "ให้สามารถใช้เครื่องมือกรองหรือ
  ค้นหาของ Excel ได้" (usable Excel filter tools) — turning AutoFilter on
  by default means the dropdown arrows are already there the moment the
  file opens, no manual "enable filter" step needed.

**Tested**: a full `TestClient` run against a temp SQLite DB — the export
route returns 200 with the correct xlsx content-type and an `attachment`
`Content-Disposition`; row data (code, reporter, linked asset's device
code, category/priority labels, assignee name, root cause, downtime,
verified_by) round-trips exactly through `openpyxl.load_workbook()`;
`ws.auto_filter.ref` is set; a branch filter with zero matching tickets
returns a header-only sheet; `/reports/tickets` itself still renders
correctly after the `_report_tickets_query()` refactor (same ticket rows,
same KPI numbers) and shows the new "Export Excel" button carrying the
current filter's querystring. **Not tested**: opening the real file in
Excel itself (no GUI/Excel available this session) — confirm on a real
machine that AutoFilter's dropdown arrows actually appear and sort/filter
correctly, and that Thai text renders correctly (it should — `.xlsx` is
UTF-8 XML internally, openpyxl handles this correctly regardless of the
terminal's own codepage, which is a separate, cosmetic issue only ever
seen when `print()`-ing Thai text to this session's own console during
testing).

### Written-report redesign (2026-09-03)

Real user feedback, with the actual exported PDF attached: the printed
report was "just numbers" — a dashboard screenshot, not something that
reads as an actual written report — and the org's own topbar (bell +
avatar icons) was visibly leaking into the printed page. Design was
discussed and confirmed with the user before building (no document
Doc No./Rev. header, no signature block — both explicitly declined;
period-over-period comparison explicitly requested).

- **Real print-CSS bug found and fixed**: the `@media print` rule hid
  `._topbar` — a class that has never existed in the rendered markup.
  `_topbar.html`'s actual root element is `<header class="app-header">`,
  so the bell/avatar always rendered straight into every printed/exported
  report. Fixed to hide `.app-header`.
- **A second bug, same investigation**: the on-screen `.page-header`
  (the H1 + Export PDF button) was never hidden in print at all — only
  `.page-header .actions` (the button) was — so the real `<h1>` and the
  template's own dedicated `.print-header` block both rendered, producing
  a literal duplicate title in the exported PDF (visible in the report
  the user attached). Fixed by hiding `.page-header` entirely in print;
  `.print-header` is the only title shown there, as originally intended.
- **บทสรุปภาพรวม (executive summary) — a written paragraph, not just
  tiles.** `_report_summary_text()` in `web.py` composes one plain-Thai
  sentence from the same numbers the KPI cards already show ("ในช่วง...
  มีใบแจ้งซ่อมทั้งหมด N ใบ ปิดงานแล้ว M ใบ (X%) เวลาซ่อมเฉลี่ย (MTTR) ...
  มีใบงานที่ปิดแล้วแต่ยังไม่ระบุสาเหตุ K ใบ") — this is what actually makes
  the page read as a report instead of a stats dump. Handles the
  zero-ticket period explicitly (own sentence, no 0/0 percentage math).
- **New 5th KPI card: "ยังไม่ระบุสาเหตุ (IATF)"** — `missing_root_cause`
  was already computed on the Dashboard (see the bullet above) but never
  surfaced on this report at all; it's exactly the kind of number an
  IATF audit report should lead with, not bury.
- **New "เทียบกับช่วงก่อนหน้า" (period-over-period) comparison** on every
  KPI card — `_previous_report_period()` picks the comparison window:
  the actual previous **calendar month** in month mode (what "last
  month" means to an admin, not just an equal-length window — months
  don't all have the same day count), or an equal-duration window
  immediately before the selected range in date-range mode (no named
  "previous month" exists there to fall back to). `_report_kpis()`
  factors the whole current-period aggregation block into one function
  so the previous-period comparison calls the *exact* same logic a
  second time, not a hand-duplicated copy that could quietly drift.
  `_pct_change()` renders "▲/▼ X% จากช่วงก่อนหน้า" — colored green/red
  only for metrics where a direction is unambiguously good/bad (MTTR,
  downtime, missing-root-cause: lower is better) and left neutral grey
  for plain volume counts (total tickets, closed count) where "more" or
  "less" isn't inherently either. A previous period with zero tickets
  shows "ช่วงก่อนหน้าไม่มีข้อมูลเทียบ" rather than a divide-by-zero or a
  meaningless "+∞%".
- **Two new breakdown tables — priority and branch — were added here,
  then moved off this page the same session** (see "Dashboard chart
  carousel" → "Priority/branch/consumables slides (2026-09-03)" below).
  The user asked for them to become charts on the Dashboard's rotating
  carousel instead of period-filtered tables here — this page never got
  to keep a final version of them; don't re-add a priority/branch table
  to `report_tickets.html`/`report_tickets()` without checking that
  section first, since the live equivalents already exist elsewhere with
  different (live, not period-filtered) scoping.
- **`_elapsed_seconds_expr()` gained a real SQLite branch** — found while
  writing this feature's own end-to-end test, not from a bug report: it
  previously only branched Postgres vs. "everything else" (assumed
  MySQL's `TIMESTAMPDIFF`), and SQLite has neither that function nor
  interval subtraction, so *any* MTTR-computing route 500'd against the
  SQLite dev DB — this is why CLAUDE.md's own testing notes on this
  route kept saying "not tested against SQLite, confirm on Postgres/
  MySQL." Fixed with `(julianday(end) - julianday(start)) * 86400`,
  SQLite's own idiom for "seconds between two datetimes." Dev-only fix —
  production never ran this branch — but it closes a real, long-standing
  gap in what can actually be tested end-to-end locally, this route
  included.

**Tested**: end-to-end via `TestClient` against a real temp SQLite DB
(the newly-added SQLite branch above is what made this possible at all)
— executive summary renders the right counts including the missing-root-
cause clause; the 5th KPI card renders; a real (non-"no data") period-
over-period comparison renders against a seeded previous-month ticket;
the print CSS correctly references `.app-header` and hides `.page-header`
(both bugs' fixes, checked directly in the rendered HTML); a period with
zero tickets renders the clean "no tickets" summary sentence instead of
crashing; a follow-up test confirms priority/branch are genuinely gone
from this page now that they moved to the Dashboard; the dashboard (a
separate route sharing no code path with these changes) still renders
normally. **Not tested**: an actual browser print-to-PDF of the real
page (no GUI display this session) — confirm on a real machine that the
topbar/duplicate-title bugs are actually gone and the summary/KPI
sections read well on a printed page, not just correct in the raw HTML.

## Excel export (`/assets/export.xlsx`)

Column order (left → right):

`ลำดับ | Status | Asset Type | Device Code | Assigned User | Department | **Branch** | Email | Phone Number | Brand | Model | Serial Number | CPU | Gen | RAM | Storage Type | Storage Capacity | OS | Antivirus Expiry | Antivirus Count | Purchase Date | Warranty Expiry | Remote ID | Supplier`

Branch is drawn from `asset.employee.branch`. The `EXPORT_HEADERS` list and
the `widths` list in `assets_export()` must stay in sync — 24 entries each.
`ลำดับ` is a plain `enumerate(query, start=1)` row counter, not a DB column
— it exists purely so the row number printed here lines up with the
`ลำดับ` column on `/assets` (`assets_list.html` computes its own from
`pagination.start_idx + loop.index0`). Both routes sort by the exact
same `Asset.asset_type, Asset.device_code, Asset.id` — if that order
ever diverges between the two, the numbers stop lining up.

**Every value written to a worksheet cell must go through `_xlsx_safe()`**
(defined next to `_fmt_date()`) — wrap the whole row list:
`ws.append([_xlsx_safe(v) for v in [...]])`. Hit in production: a
multi-drive `Asset.storage_capacity` string (WMI-detected, one segment
per physical disk — see "PowerShell quirks" for why this column has to
stay wide) carried a stray control character from a bad/OEM drive's
reported serial or model text, which openpyxl's `ws.append()` rejects
outright with `IllegalCharacterError`, 500ing the *entire* export for
*every* asset, not just the one bad row. `_xlsx_safe()` strips exactly
what openpyxl's own `ILLEGAL_CHARACTERS_RE` (control chars invalid in
XML 1.0) would otherwise reject — reused directly from `openpyxl.cell.cell`
rather than re-guessing the character ranges. `consumables_export()` in
`web.py` uses the same helper for the same reason; any new xlsx-writing
route must too.

**`/employees/export.xlsx`** (`employees_export()`) fills in the gap that
used to exist here — `/employees` had an import + template download but no
export. Columns: `No. | Name | Department | Branch | Email | Phone |
Telegram ID | Active | Asset Count | Asset Device Codes`. The last two
columns are built from one grouped query (`Asset.employee_id,
Asset.device_code` where `employee_id IS NOT NULL`) rather than N+1
per-employee lookups, so opening the file answers "who owns what" (or "who
owns nothing") without cross-referencing the assets export separately —
same intent as `/assets/export.xlsx`'s blank "Assigned User" column
already showing which assets are unassigned. Uses `_xlsx_safe()` same as
the other two exports.

## Telegram bot (`/new` flow)

Key state machine in `telegram_bot.py`:

1. User sends `/new` → picks **category** (inline keyboard)
2. Bot shows **asset list** for that category with "✏️ พิมพ์ชื่ออุปกรณ์เอง" option
3. If manual → bot asks for device name (state `device_name`), then picks priority
4. If asset selected → picks **priority** directly — **ต่ำ (low) / ปกติ (normal) / ด่วน (high)**,
   all three, matching `Priority.ALL`
5. If priority = **ด่วน (high)** → bot asks for a due date via **buttons, not typing**
   (see "Due-date picker" below) — **mandatory, no skip button**.
6. Bot asks for **description** (state `description`), sent as a **brand-new message**
   (not an edit of the prior button screen — see "Description prompt" below) showing a
   summary of what was picked — **mandatory, no skip button**. Re-prompts in place
   (editing that same new message) if the trimmed text is under `_MIN_DESCRIPTION_LEN`
   (10, mirrors `ticket_new_submit()`'s server-side check on the web form so both
   channels hold reporters to the same bar).
7. Bot shows a **review screen** (`_confirm_new_ticket()`, state `confirm`) — everything
   picked so far (category, priority, device, due date, full description) plus two
   buttons: "✅ ส่งใบงาน" (`confirm_new` — actually calls `_create_ticket()`) and
   "❌ ยกเลิก" (`end` — ends the conversation outright; per user decision this does
   **not** loop back to re-collect answers, the user must type `/new` again to restart).
   No ticket exists until "✅ ส่งใบงาน" is tapped.
8. Bot calls `_create_ticket()` which sets `ticket.due_date` and `ticket.branch = emp.branch`

**Keyboard expiry**: all inline keyboards expire after 5 minutes (`_KB_TTL = 300`) —
kept at 5 minutes deliberately (confirmed with the user, not a bug to "fix" to 10).
`_kb_expires[f"{chat_id}:{message_id}"]` holds the expiry timestamp.
`send()` and `edit()` auto-register expiry when `reply_markup` has `inline_keyboard`.
`handle_callback()` checks expiry at the top and edits the message to "หมดอายุแล้ว" for late taps.

**The `end` callback always clears `_chat_state[chat_id]`.** Found missing
during the review-screen work: tapping "ยกเลิก" mid-flow (e.g. from the
due_date or description step, both of which wait for a plain-text reply)
used to leave the old `flow`/`step` sitting in `_chat_state` since only
the *expired-keyboard* path popped it. The next unrelated text message
the user sent then got silently reinterpreted as a reply to the
abandoned question. Any future early-return branch in `handle_callback`
that ends a `/new`-flow conversation must also pop `_chat_state`.

**Downtime from bot tickets** (set at close time by `ticket_resolve()`, not at creation):
same rules as web — high+due_date → `due_date 23:59 − created_at`, else `now − created_at`.

### Due-date picker (bot, "ด่วน" priority)

Replaced free-text `วว/ดด/ปปปป` typing entirely — that was error-prone in
production (2-digit years like `69` parsed via `strptime("%d/%m/%Y")` as
the literal year 69 AD; typing the Buddhist year straight in, e.g. `2569`,
got stored as literal Gregorian year 2569 instead of being converted,
producing a `downtime_minutes` on close of ~285 million — a ~543-year gap).
Now a 3-step button flow in `telegram_bot.py`:

1. `_ask_due_date_range()` (state `due_range`) — pick a day range: buttons
   `1-10` / `11-20` / `21-31` (`duer:<range_idx>`).
2. `_ask_due_date_day()` (state `due_day`) — pick the exact day within that
   range (`dued:<day>`).
3. `_ask_due_date_month()` (state `due_month`) — pick the month, Thai
   abbreviations `ม.ค.`…`ธ.ค.` (`duem:<month>`).

**Month picker only offers months in the CURRENT YEAR, from the current
month through December — not a fixed Jan-Dec grid, and (as of
2026-09-17) not a 12-month rolling window that wraps into next year
either.** Two real production reports, in sequence:

- **First (fixed 2026-09-01)**: the month step used to show all 12
  months regardless of the current date, so picking an already-passed
  month (e.g. "ม.ค." while today is September) silently rolled forward
  to **next year's** January via `_resolve_due_date()`'s own rollover
  logic — a "ด่วน" ticket meant to be urgent ending up with a deadline
  ~4 months away, with no indication that happened. Fixed by building a
  rolling 12-month window starting at the current month, wrapping into
  next year near December.
- **Second (fixed 2026-09-17)**: the rolling window above fixed the
  first bug but introduced a new confusion the user reported directly —
  near the end of the year the button list mixed in several next-year
  months, and the button label (`ม.ค.`/`ก.พ.` etc.) never shows which
  year it means, so a reporter had no way to tell "this ม.ค." (next
  year, ~a few months away) apart from what looks like the exact same
  button shown any other month of the year. Fixed by restricting the
  window to the current year only: `_ask_due_date_month()` now walks
  `range(today.month, 13)`, keeping only months where
  `date(today.year, month, day) >= today` (the already-chosen `day`
  from step 2 might not even exist in a given month, e.g. 31 in April —
  skipped via the same `ValueError` catch `_resolve_due_date()` already
  uses). Every button shown can therefore only ever mean the current
  year — no ambiguity left to resolve.
- **Fallback for the one case where the current year genuinely has no
  valid month left**: if today is December and `day` has already
  passed within it, `valid_months` from the current-year walk is empty
  — `_ask_due_date_month()` then searches `range(1, 13)` against
  `today.year + 1` and takes the first match, so the keyboard is never
  empty. This is the only path that can still offer a next-year month;
  it's unavoidable since there is no other valid occurrence to offer.
  `_resolve_due_date()`'s own rollover logic resolves it to next year
  correctly either way once tapped.

**Year is never asked or typed.** `_resolve_due_date(day, month)` builds
the date against the current year, rolling forward to next year if that
day/month has already passed this year (e.g. picking January while today
is December means next January, not an error). Returns `None` — for a
day that doesn't exist in that month (e.g. 31 in April, or 29 Feb on a
non-leap year, including after the rollover) — which bounces the flow
back to step 1 (`_ask_due_date_range` with an inline `⚠️` error), same
re-prompt-in-place convention as every other mandatory step in this flow.
Every place the due date is shown to the reporter (`_ask_description`,
`_confirm_new_ticket`, `_create_ticket`'s success message) renders it
through `_buddhist_date()` (adds 543 to the year for display) — the
internal `due_date_str`/`due_date_obj` stays Gregorian dd/mm/yyyy
throughout, since that's what `_create_ticket()` parses and what
`Ticket.due_date` stores.

### Description prompt (bot)

`_ask_description(..., new_message=True)` sends the "พิมพ์รายละเอียดปัญหา"
prompt as a **brand-new Telegram message** the first time this step is
reached (from the due-date month picked, or directly from priority
normal/low) instead of editing the prior button screen in place — found
in review that editing in place made it easy to miss that a typed reply
was now expected, since it looked like just another button screen. The
caller must also strip the prior message's keyboard first
(`reply_markup={"inline_keyboard": []}`) so its buttons don't stay live
after the flow has moved on. Validation re-prompts (description too
short) pass `new_message=False` (the default) and edit that same new
message in place — they must NOT send yet another new message each retry.

### Ticket history hides internal events (bot `/status` → "ดูประวัติทั้งหมด")

The `history:<ticket_id>` callback in `handle_callback()` only shows
`EventType.CREATED`, `STATUS_CHANGED`, and `COMMENT` events to the
reporter — `ASSIGNED`/`CLAIMED`/`REASSIGNED` (auto-assign/round-robin,
claim, manual reassign) are internal staffing housekeeping and are
**filtered out entirely**, not just reworded. These events' `note` text
also contains raw internal language ("Auto-assigned (round-robin) to
...") that violates "UI text conventions" above if shown as-is.
`STATUS_CHANGED` renders `from_status`/`to_status` through `STATUS_LABEL`
(never the raw enum value). Don't re-add assignment events to this view
or translate them in place — the reporter has no use for who-picked-up-
the-work-and-how, only what happened to their own ticket.

### Priority (`Priority` in `models.py`)

Only 3 levels exist: `LOW` / `NORMAL` / `HIGH` (`Priority.ALL`), Thai labels in
`Priority.LABELS` (ต่ำ / ปกติ / ด่วน). **`URGENT` was removed** — it was never
actually reachable from any real UI (the bot only ever offered
normal/high; the web `ticket_new.html` form only ever offered
normal/high; the only place a raw "urgent" string could have been typed
was the free-text `PRIORITIES` `<select>` in Settings → หัวข้อแจ้งซ่อม, and
no `TicketTopic`'s `priority` is actually wired into any ticket-creation
path yet) — confirmed zero `Ticket`/`TicketTopic` rows had it before
removal. Don't re-add it.
- **Any template showing a priority value to a user must go through
  `PRIORITY_LABELS.get(p, p)`** (injected in `ctx()`, same pattern as
  `STATUS_LABELS`) — never render `{{ ticket.priority }}` raw. This was
  found broken (raw "low"/"normal"/"high"/"urgent" shown in English) in
  the priority badges on `ticket_detail.html`, `tickets_list.html`,
  `dashboard.html`, and `settings.html`'s topics table, plus the filter
  `<select>` on `/tickets` and the priority `<select>` on both topic
  modals in Settings — all fixed to use `PRIORITY_LABELS`. `TICKET_CATEGORIES`
  has the same raw-value bug in the same two topic modals (category
  `<select>`s) and in the topics table — not fixed yet, flagged for a
  future pass since it wasn't part of the priority cleanup. The bot's
  `_format_ticket()` (shown from `/status` → view a ticket) had the same
  bug too — since fixed to use `_prio_display(t.priority)`.
- `telegram_bot.py`'s Telegram-side priority label lookups (`_render_outbox`,
  `_enqueue_new_ticket_admin_pings`, `_ask_description`) all read from the
  same `Priority.LABELS` / `_PRIO_EMOJI` — don't reintroduce a separate
  hardcoded `_PRIORITY_LABEL` dict that can drift out of sync.
- Printed F-IT-01 (`ticket_print.html`) still only has 2 physical
  checkboxes ("ปกติ" / "ด่วน ภายในวันที่") — `low` groups under "ปกติ"
  (`ticket.priority in ['normal', 'low']`), matching the original paper
  form's layout, which has no 3rd box. Don't add one.

## Consumables (วัสดุสิ้นเปลือง)

`Consumable` (catalog row, one per product type) + `ConsumableIssue` (append-only
"เบิก" log) in `models.py`. Routes in `web.py` under `/consumables`.

- **Import / export** (`/consumables/import`, `/consumables/import/template.xlsx`,
  `/consumables/export.xlsx`) mirror the employee bulk-import pattern —
  `_resolve_header()` was generalized to take a `headers_map` param so both
  features share it (see `_CONSUMABLE_IMPORT_HEADERS` vs `_EMP_IMPORT_HEADERS`).
- **Import matching key**: `(name, brand, model)` case-insensitive. A row that
  matches an existing item is **skipped**, never merged — re-importing a file
  must not silently change stock counts already tracked in the system. Bulk
  import is for adding new catalog rows, not for restocking (`/consumables/{id}/restock`
  does that, deliberately, one item at a time).
- **`/consumables/export.xlsx` must stay registered before `/consumables/{cid}`**
  (same rule as `/assets/export.xlsx` vs `/assets/{asset_id}`) — Starlette
  matches routes in registration order, and `{cid}: int` would otherwise catch
  the literal path `export.xlsx` first and fail its int conversion with a 422.
  `/consumables/import/template.xlsx` doesn't have this problem — it has 3
  path segments, `/consumables/{cid}` only 2, so they never collide.
- **Autocomplete on the "เพิ่มรายการ" modal** (name/brand/model/unit): plain
  `<input list="...">` + `<datalist>` — not per-browser `localStorage` (brand/
  model are catalog facts the whole team should see suggested, not one
  admin's typing history). **Migrated 2026-09-25** off a `SELECT DISTINCT`
  over the whole `consumables` table, preloaded once into the page on every
  render — see "Admin-managed asset types..." above for why that pattern was
  flagged (no ranking, no cap, gets slower/noisier as the catalog grows). Now
  live search-as-you-type against `GET /api/consumables/field-suggest`
  (`_CONSUMABLE_TEXT_SUGGEST_FIELDS`), the same scalable, frequency-ranked,
  debounced pattern every other suggest field in this app uses —
  `consumables.html`'s datalists start empty and are populated via `fetch()`
  on focus/input, scoped to `#newItemModal` so it can't collide with a
  same-named field in another modal on the same page. `_consumables_page_ctx()`
  no longer computes or returns `name_options`/`brand_options`/`model_options`/
  `unit_options` at all.
- **Dashboard stock widget**: `dashboard()` computes `low_stock_count` /
  `low_stock_items` (top 8, `stock_qty <= low_stock_threshold`) and
  `total_consumable_types`. Rendered as an alert-strip chip (only when
  `low_stock_count > 0`) plus a card in the right column below "งานในมือเจ้าหน้าที่".
- **Issuing from an asset** (`/assets/{asset_id}/issue-consumable`): the asset
  detail page has a "เบิกวัสดุให้เครื่องนี้" button (only shown when the asset
  has an employee — there's no one to issue to otherwise) that opens a modal
  with **dynamic add/remove rows** (plain JS `cloneNode`, no framework) so one
  machine can pull several items (mouse + keyboard + ...) in a single submit.
  The form posts repeated `consumable_id` / `qty` fields, parsed server-side
  with `await request.form().getlist(...)` rather than typed `Form(...)`
  params — FastAPI's declarative form parsing doesn't have a clean way to
  bind parallel repeated-name lists. `issued_to` / `department` are taken
  from `asset.employee`, not typed in by the admin. Each valid line becomes
  its own `ConsumableIssue` row (all sharing one `asset_id` + one `note`);
  a line whose `qty` exceeds stock is **skipped with its own error message**
  in the flash, it does not fail the whole batch.
  The "เลือกรายการ" `<select>` lists every row in `consumables` — on a fresh
  install (or a fresh TrueNAS deploy before anyone has added catalog items)
  it's expected to show nothing but the placeholder option. That's not a
  bug; add items via `/consumables` (one at a time or via Excel import)
  before the dropdown has anything to offer.
- **`ConsumableIssue.asset_id`** (nullable FK → `assets.id`) links an issue to
  the asset it was issued for — `NULL` for issues made directly on
  `/consumables` (no asset context there). Asset detail page shows a
  "ประวัติการเบิกวัสดุ" card filtered to that asset; `/reports/consumables`
  shows the asset (if any) per row in its detail table.
- **`/reports/consumables`**: period report (month/year or date range, same
  `_report_period()` helper as `/reports/tickets`) filterable by department
  and by item. SQL-aggregated "by item" / "by person" top-10 tables plus a
  paginated raw log. Linked from the "รายงานการเบิก" button on `/consumables`
  — not added to the sidebar "รายงาน" link, which stays pointed at
  `/reports/tickets`.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE consumable_issues ADD COLUMN IF NOT EXISTS asset_id INTEGER REFERENCES assets(id);
"
```

## Data purge (supervisor-only tab in `/settings`)

Lives as a tab inside `/settings?tab=purge`, not a standalone page — labeled
"Backup & Restore" in the nav (the tab button + its content are wrapped in
`{% if is_supervisor %}` in `settings.html`; the admin role never sees it,
and `_settings_page_ctx()` in `web.py` silently falls back a non-supervisor's
`?tab=purge` request to the "mode" tab instead of erroring). Two
independent tools live here: the selective purge below, and the full
"เริ่มต้นระบบใหม่" reset (see "Full system reset").

- Access guard: `require_supervisor(request, db)` — raises HTTP 403 for non-supervisors.
- Deletion requires **password re-entry** (`verify_password(pw, me.password_hash)`).
- **The "ดูตัวอย่าง" preview button is a plain `GET` form** (`#purgePreviewForm`,
  `action="/settings#purge-preview-anchor"`) — a full page reload, not
  fetch/AJAX, consistent with every other form in this app. Without the
  `#purge-preview-anchor` fragment, the reload lands the browser at the
  very top of the whole `/settings` page, several cards above this one,
  making it look like clicking preview does nothing until the admin
  manually scrolls back down. The fragment matches an `id` on the button
  itself, so browsers that honor it on a GET-form navigation jump straight
  back there; `settings.html` also fires a `scrollIntoView()` fallback
  (gated on `{% if purge_preview %}`) right after the result renders, in
  case a browser doesn't preserve the fragment through form submission.
- **"ใช้เกณฑ์ IATF" (auto-fill the cutoff date to 3 years ago) has a small
  `ⓘ` tooltip button next to it** (`data-bs-toggle="tooltip"`, real user
  request — "explain what the IATF criterion means") explaining in plain
  Thai that IATF 16949 requires at least 3 years of record retention and
  that clicking the main button only fills in the date, it doesn't delete
  anything by itself. Deliberately a **separate** button from the
  date-filling one, not the same click doing both — overloading one click
  with "explain yourself" + "actually do the thing" would be confusing.
- **Selective purge lets the admin pick any combination of `types`**
  (`tickets`, `consumables`, `assets`, `employees`) plus one shared date
  scope (`scope == "all"` → no date filter, cutoff `None`; `scope ==
  "before"` → `before_date` parsed to a cutoff) applied to whichever
  types are checked. Deliberately **one shared cutoff, not a per-type
  date** — simpler form, one mental model ("everything I picked, older
  than this date").
- Helper `_purge_cutoff(scope, before_date)` → `(datetime | None, bool)` —
  the bool distinguishes "no date filter" (`scope == "all"`, always
  valid) from an actually invalid/missing custom date (`scope ==
  "before"` with nothing parseable), which the caller must reject rather
  than silently treating as "no filter".
- **`_selective_purge_plan(db, cutoff, types, ticket_cats)`** is the core
  of the "smart" behavior — it computes exactly which rows would be
  deleted while **honoring the same cross-reference guards the single-row
  delete routes already enforce**, just applied in bulk:
  - An asset still referenced by a `Ticket.asset_id` or
    `ConsumableIssue.asset_id` row that will **survive** this same
    operation is skipped (mirrors `asset_delete()`'s guard). If the
    referencing ticket/consumable is *also* being purged in the same
    request, the asset becomes eligible in that same run — the plan
    resolves tickets/consumables first, then assets, then employees, so
    this composes naturally without a second pass.
  - An employee who still owns an asset that will **survive** this same
    operation is skipped (mirrors `employees_delete()`'s soft-close
    guard) — bulk-purging old employees never orphans a currently-issued
    machine's ownership data or silently detaches it. Same composition
    rule: if that asset is *also* being purged in the same request, the
    employee becomes eligible.
  - Returns skip counts (`asset_skip`, `employee_skip`) alongside the
    actual delete-candidate ID lists, so the preview can tell the admin
    *why* fewer rows were affected than the raw date-cutoff count.
- **`_selective_purge_preview(db, cutoff, types, ticket_cats)`** wraps the
  plan into display-ready counts (`ticket_count`, `event_count`,
  `ticket_oldest`, `consumable_count`, `asset_count`, `asset_skip_count`,
  `employee_count`, `employee_skip_count`, `total`) for the preview card
  and the confirm modal — both read from the same helper so they can
  never disagree.
- Execution order in `data_purge_execute()` (only for the categories
  actually checked): `NotificationOutbox`+`TicketEvent`+`TicketKnowledge`
  (detached, not deleted — see below)→`Ticket` (if `tickets`), then
  `ConsumableIssue`→`Consumable` (if `consumables`), then
  `AssetHistory`→`Asset` (if `assets`, already pre-filtered to
  non-blocked rows by the plan), then — after nulling `Ticket.employee_id`
  for any surviving tickets, same reasoning as `employees_delete()` — 
  `Employee` (if `employees`, already pre-filtered to asset-free rows).
  This is the same FK order "Full system reset" uses, just selective and
  cutoff-filtered. Don't reorder without re-checking every FK in
  `models.py`, same caveat as the full reset.
  `NotificationOutbox` rows with `sent_at` set are kept for audit (per its
  docstring) and are *not* auto-pruned anywhere else, so almost every real
  ticket has at least one; skipping that delete 500s on the FK constraint
  for any ticket that ever sent a Telegram notification.
  Uses `.delete(synchronize_session=False)` throughout — do NOT use ORM
  cascade here, it would load every object into memory.
- Only `status == DONE` tickets are eligible for the `tickets` type; open
  tickets are never deleted, regardless of scope.
- Auto-purge toggle stored in `assignment.get_setting(db, "auto_purge_enabled")`.
- **The daily auto-purge is a separate, independent implementation** —
  `_warranty_checker_loop()` in `main.py` re-implements its own fixed
  "DONE tickets older than 3 years" `NotificationOutbox` → `TicketEvent`
  → `TicketKnowledge` (detached) → `Ticket` delete sequence rather than
  calling `data_purge_execute()` or `_purge_cutoff()`/`_selective_purge_plan()`
  — it only ever touches tickets and is intentionally untouched by the
  selective-purge redesign. Keep both in sync if the shared FK-ordering
  logic changes. It's wrapped in its own `try/except` + `db.rollback()`
  on failure, separate from the warranty/AV-expiry notification checks
  later in the same loop iteration — those two run against the *same*
  `db` session within one `with SessionLocal() as db:` block, and an
  uncaught exception from the purge would leave that session's
  transaction aborted, silently skipping the notification checks too.
  Don't merge them back into one shared `try` block.

### Real production bug (2026-09-03): purging tickets 500'd — `TicketKnowledge` FK was never cleared

**Reported by the user**: clicking "ลบข้อมูลที่เลือก..." (selective purge,
`tickets` type checked) always failed with a generic 500 error page.

**Root cause, confirmed by actually reproducing it** (not just inferred):
`TicketKnowledge.source_ticket_id` FKs to `tickets.id` (AI Mode's
similar-case corpus, indexed from resolved tickets — see "AI Mode
knowledge base") — a third FK into `tickets`, alongside the already-handled
`NotificationOutbox.ticket_id` and `TicketEvent.ticket_id`. **All three
delete sites that hard-delete `Ticket` rows** — `data_purge_execute()`,
`settings_full_reset()`, and `_warranty_checker_loop()`'s daily
auto-purge — only ever cleared the first two, never this one. On
Postgres/MySQL (real production, both enforce FK constraints strictly)
this always throws an `IntegrityError` the instant a ticket with any
knowledge row tries to delete; the app's SQLite dev DB never enforces
FKs at all (no `PRAGMA foreign_keys=ON` anywhere), so this bug was
invisible in local dev the whole time it existed — confirmed by
temporarily re-enabling SQLite's FK enforcement for a reproduction test:
without the fix, the exact same `sqlite3.IntegrityError: FOREIGN KEY
constraint failed` fires that Postgres would throw as a 500 in production.

**Fixed**: all three sites now `UPDATE ticket_knowledge SET
source_ticket_id = NULL WHERE source_ticket_id IN (...)` immediately
before deleting the matched `Ticket` rows — **detaching, not
cascade-deleting** the knowledge row. This isn't just the minimal fix;
it's the *correct* one — `TicketKnowledge`'s own docstring already says
it's deliberately kept out of the `tickets` table specifically so
imported/indexed repair knowledge can survive independently of any one
ticket's lifecycle (dashboards/reports/purges). Deleting the knowledge
row alongside the ticket would silently throw away real, still-useful
AI-search corpus data every time an old ticket gets purged — exactly the
kind of loss this table's own design was meant to prevent. A dangling
`ticket_code`/`case_date` in the similar-cases panel already degrades
gracefully: `_CANDIDATE_SQL`'s `LEFT JOIN tickets` returns NULL for a
detached row, and the panel's own JS already falls back to "จากข้อมูล
นำเข้า" whenever `ticket_code` is falsy (not just when `source !=
'ticket'`) — no template change was needed.

**Don't reintroduce this class of bug**: any future FK added that points
at `tickets.id` needs to be added to all three of these delete sites,
not just one. Grep `ForeignKey("tickets.id")` in `models.py` before
trusting any of the three "delete tickets" code paths is complete.

## Database backup (`/settings/backup-database`)

Supervisor-only, same tab as data purge (`/settings?tab=purge`) but at the
top of the page as the "do this first" action — it's read-only, not
destructive.

- Streams a real SQL dump (gzip'd) of the whole database — every table,
  relationship, and runtime setting — as `itasset-backup-<timestamp>.sql.gz`.
  This is the safe/complete option for disaster recovery or moving to a
  new machine; the per-page Excel exports (assets/employees/consumables)
  only ever cover their own table and are for quick day-to-day
  record-keeping, not a real backup.
- Uses `pg_dump` or `mysqldump` (`--single-transaction`, plus
  `--no-tablespaces` on the MySQL side) depending on `DATABASE_URL`'s
  scheme. A non-`postgres://`/`mysql://` URL (e.g. the `sqlite://` dev
  default) is rejected with "รองรับเฉพาะฐานข้อมูล MySQL หรือ PostgreSQL
  เท่านั้น" instead of attempting a dump — SQLite dev DBs are disposable
  by design.
- Restore is the built-in UI (`/settings/restore-database`, supervisor +
  typed RESTORE + password) or, on the host, `gunzip -c file.sql.gz |
  psql -h <host> -U <user> -d <db>` (Postgres) / `| mysql -h <host> -u
  <user> -p <db>` (MySQL). The UI route sniffs the uploaded dump's own
  header/body and rejects it if it doesn't match the *currently active*
  engine, whichever direction the mismatch runs (a pg dump's `\restrict`
  line fed to the mysql client is read as a `\r` reconnect → confusing
  "Unknown server host …"; a mysqldump fed to `psql` fails on its
  `ENGINE=InnoDB` MySQL-only syntax).
- **`platform/backend/Dockerfile` installs both `default-mysql-client`**
  (provides `mysqldump`/`mysql`) **and `postgresql-client`** (provides
  `pg_dump`/`psql`), plus both drivers (`PyMySQL`, `psycopg2-binary`) —
  kept side by side on purpose so the MySQL rollback path (see "Database
  dialect support") never needs an image rebuild to become usable again.
- `subprocess.CalledProcessError` / `FileNotFoundError` (mysqldump/mysql
  missing or the DB unreachable) are caught and logged via `logging.getLogger("uvicorn.error")`
  — the user sees a generic Thai failure message, never the raw stderr,
  per "UI text conventions" (no operational details in user-facing text).

## Full system reset (`/settings/full-reset`)

Labeled "เริ่มต้นระบบใหม่ (ล้างข้อมูลทั้งหมด)" in the UI. Same tab as the
selective purge above, but a separate action with much larger blast
radius — it wipes essentially all business data unconditionally, not a
filtered subset. Meant for clearing out test/pilot data before going
live, or for reusing the same deployment (same Docker image, same
runtime config, same login accounts) at a **new site** — it is
deliberately *not* a "drop and recreate the database" operation: that
would also require re-running every raw-SQL migration in this file and
re-bootstrapping the admin account, both slower and riskier than wiping
rows while keeping the schema, users, and settings intact.

- Access guard + password re-entry, same as data purge. On top of that, the
  confirmation modal (`fullResetConfirmModal`) also requires typing
  `RESET` before the submit button enables (same disabled-until-typed
  pattern as the typed-`DELETE` modals — see "Delete confirmation modals" —
  escalated to a different word specifically so admins don't autopilot
  through it via `DELETE` muscle memory from the smaller per-row deletes).
- **Always wipes, unconditionally**: `NotificationOutbox`, `Notification`,
  `TicketEvent`, `Ticket` (with `TicketKnowledge.source_ticket_id` nulled
  out immediately before it — detached, not cascade-deleted, see "Real
  production bug (2026-09-03)" under "Data purge" above), `ConsumableIssue`,
  `Consumable`, `AssetHistory`, `Asset`, `Employee` — in that exact order,
  which is the only order that satisfies every FK with no cascade
  (`Ticket.asset_id`/`employee_id`, `ConsumableIssue.consumable_id`/`asset_id`,
  `AssetHistory.asset_id`, `Asset.employee_id` all point at rows deleted
  later in the sequence). Don't reorder this without re-checking every FK
  in `models.py`.
- **Never touches** `User` (login accounts), `Setting` (runtime config —
  bot token, SMTP, app URL, assignment mode), `ApiToken`, `AuthAttempt`,
  `PasswordResetToken` — a reset must leave the system logged-in and
  configured, only the business data goes.
- **Optional, checkbox-gated**: `Department`, `Branch`, `Antivirus`,
  `TicketTopic` (the dropdown-option lists managed under Settings →
  ตัวเลือก) are only deleted when the admin explicitly checks "ล้างรายการ
  ตัวเลือก...ด้วย" in the confirm modal — left alone by default so the
  system stays immediately usable for entering new employees/assets right
  after a reset, without re-typing department/branch/AV/topic lists from
  scratch first. No FK ordering concern for these regardless of the
  checkbox: `Employee.department`/`.branch` and `Asset.antivirus` are
  plain strings, not real FKs to these lookup tables, and `Ticket.topic_id`
  *is* a real FK but `Ticket` rows are already gone earlier in the same
  unconditional sequence above.
- Helper `_full_reset_preview(db)` feeds both the always-visible counts on
  the page and the counts repeated inside the confirm modal — no query
  params to round-trip since (unlike data purge) there's no date/category
  filter, the preview is just "how much is in these tables right now."

## AI Mode knowledge base (prototype)

Settings → **AI Mode** tab (`?tab=ai`), supervisor-only (same gate as
"Backup & Restore", placed immediately before it in the nav) — surfaces
"similar cases solved before" while an admin is typing a new ticket's
description, and lets legacy case data from a previous system be imported
via Excel. This is an early prototype: scope was deliberately kept small
(see "Things to NOT do" below for what was cut and why).

**PostgreSQL-only as of the 2026-09-04 pgvector migration** (see
"Postgres-only pgvector migration + human feedback loop" below for the
full history of how this got here — it was dialect-agnostic, JSON-text +
Python/numpy cosine ranking, from 2026-07 through 2026-09-03, deliberately
avoiding pgvector so it worked the same on the MySQL rollback path too;
that tradeoff was reconsidered once ranking in Python became the actual
bottleneck at real scale). `ticket_knowledge.embedding` is now a real
pgvector column and similar-case search ranks candidates in SQL via
pgvector's `<=>` cosine-distance operator. `runtime_config.ai_config()`
force-disables `enabled` on any dialect other than `postgresql`,
regardless of the stored `Setting` value — this **is** a genuinely new
`is_postgres()`-shaped gate, replacing the "no such gate anywhere"
statement this section used to make. On the MySQL rollback path or the
SQLite dev DB, AI Mode just reads as "unavailable" (a Settings-page
banner explains why); it never 500s. Every other MySQL-support code path
in this app (`_BigBinary`, `pool_recycle`, `_nulls_last()`, Backup/Restore's
dialect branching, `_elapsed_seconds_expr()`) is untouched by this — AI
Mode is the one deliberate Postgres-only exception, not a signal that the
rest of the app is moving that direction too. Beyond the dialect gate,
it's still only active once a supervisor configures an active provider
(Gemini/OpenAI API key + model ids) and enables it in Settings.

- **Provider restricted to Gemini or OpenAI only** — Claude and Kimi
  don't expose a public embedding API, and the whole feature is
  embedding-based similarity search, so only providers that can embed
  text are useful here. One provider is "active" at a time
  (`runtime_config.KEY_AI_PROVIDER`) and handles **both** jobs AI Mode
  needs: embedding text for similarity search, and the one
  chat-completion call used to guess an Excel import's column mapping.
  There is no separate "which model writes the suggestion" dropdown —
  an earlier design considered a 4-provider write-up-generation step and
  it was deliberately cut; the ticket_new.html panel shows retrieved past
  cases **verbatim** (with a copy button), not an AI-paraphrased summary.
- **Each provider needs 3 settings, not 1**: API key, an *embedding*
  model id, and a *chat* model id — an embedding-model string
  (`text-embedding-004`) is never interchangeable with a chat-model
  string (`gemini-2.5-flash`), even for the same provider.
- **Model IDs are free-text inputs, not hardcoded dropdowns.** Both
  providers' APIs already accept an arbitrary model-id string, so a
  hardcoded dropdown would just go stale every time a new model ships.
  The only safety net a free-text field has is the "ทดสอบ" test-connection
  button on the AI Mode tab (`POST /settings/ai/test-provider`) — it does
  one live embed + one live chat call with whatever's currently saved and
  reports success/failure inline, so a typo'd model id fails loud at save
  time instead of silently at the next ticket resolve.
- **`ai_mode_enabled` can only be turned on when the active provider is
  fully configured** (key + embed model + chat model all present) —
  enforced server-side in `settings_ai_save()`, since a free-text model id
  has no other guardrail. Saving with an incomplete active provider keeps
  every other field but forces `ai_mode_enabled` back to false and flashes
  a warning, rather than silently leaving the system in a half-configured
  "enabled" state.

### Data model — `TicketKnowledge` / `KnowledgeImportBatch`

Deliberately **not** the `Ticket` table — imported legacy cases have no
real workflow status/assignee/etc., so keeping them in a separate table
means they can never leak into dashboards, reports, or IATF stats.
`KnowledgeImportBatch` is one row per Excel import run, purely for audit
(which file, who imported it, what column mapping was used).

**`embedding` is a real `pgvector` column on the ORM model**
(`models.py`'s `_EmbeddingType = Vector(EMBED_DIM).with_variant(Text(),
"mysql").with_variant(Text(), "sqlite")` — Postgres gets a genuine
`vector(768)` column; MySQL/SQLite fall back to plain `Text` purely so
`create_all()` doesn't fail trying to emit `VECTOR(768)` DDL on a dialect
that doesn't understand it — AI Mode is gated off on both anyway, so
nothing ever reads/writes through that fallback in practice). Written via
raw SQL in `knowledge.py` (`_write_embedding` → `UPDATE ... SET embedding
= CAST(:vec AS vector)`, `:vec` a plain pgvector text literal built by
`_vector_literal()`) rather than through the ORM, since the ORM's own
`Vector` bind processor only applies to values assigned through the ORM,
not a raw SQL bind parameter. `search_similar()` ranks in SQL via
pgvector's `<=>` cosine-distance operator (`similarity = 1 - distance`),
not by loading rows into Python — see "Relevance + scale overhaul" and
"Postgres-only pgvector migration" below for the two-stage history of
how ranking got here. Results are filtered by `embedding_provider`
(recorded per row) — vectors from different providers/models aren't
comparable even at the same dimension, so switching the active provider
silently excludes old rows from search until re-indexed (the "สร้าง
embedding ใหม่ทั้งหมด" button, `POST /settings/ai/reindex`).

One-time migration for a Postgres DB that predates the 2026-09-04
pgvector migration (still has the old JSON-text `Text` column) — see
"Postgres-only pgvector migration" below for the full backfill SQL. A
fresh install's `create_all()` (which now also runs `CREATE EXTENSION IF
NOT EXISTS vector` first — see `main.py`'s `_create_schema_and_seed()`)
creates the real `vector(768)` column automatically; this migration is
only needed on an *existing* deployment upgrading in place.

Embedding dimension is standardized at **768** across both providers
(`ai_providers.EMBED_DIM`) — requested explicitly from each API
(OpenAI's `dimensions` param, Gemini's `outputDimensionality` param) so
vectors from either provider are the same shape, and validated on every
embed call (`ai_providers.embed_texts()` raises if a provider returns a
different length). `models.py` imports this same constant
(`from .ai_providers import EMBED_DIM`) for the `Vector(EMBED_DIM)`
column definition — don't hardcode `768` a second time there.

`Setting.value` was also widened from `String(200)` to `Text` — some
providers' API keys run past 200 chars:
```sql
ALTER TABLE settings ALTER COLUMN value TYPE TEXT;
```

One-time migration for the 2026-09-03 relevance/scale overhaul below
(`asset_type` column + indexes on it and on the pre-existing, previously
unindexed `category` — both now used in `search_similar()`'s SQL `WHERE`
tiering, so an existing large deployment wants the index, not just the
column):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE ticket_knowledge ADD COLUMN IF NOT EXISTS asset_type VARCHAR(20);
CREATE INDEX IF NOT EXISTS ix_ticket_knowledge_asset_type ON ticket_knowledge (asset_type);
CREATE INDEX IF NOT EXISTS ix_ticket_knowledge_category ON ticket_knowledge (category);
"
```
Also requires a fresh `docker compose up -d --build app` (not a bare
`restart`) after pulling this change, same as any other
`requirements.txt` addition — `numpy` (the old Python-side ranking
dependency) was replaced by `pgvector` in the 2026-09-04 migration below.

### Where the knowledge comes from

- **Resolved tickets** — `ticket_resolve()` in `web.py` calls
  `knowledge.index_resolved_ticket(db, ticket)` right after the ticket's
  own `db.commit()`, wrapped in try/except so a flaky AI provider can
  never block or roll back the actual resolve. `TicketResult.DUPLICATE`
  tickets are excluded (no independent root_cause/preventive_action, same
  reasoning as their IATF-field exemption elsewhere in this file).
  Re-resolving a ticket deletes and re-inserts its knowledge row rather
  than accumulating duplicates.
- **Excel import** (`Settings → AI Mode`) — two-step, not one, since the
  column headers are unknown ahead of time and both auto-detection and a
  manual confirm were explicitly wanted together for accuracy:
  1. `POST /settings/ai/import/upload` — parses the `.xlsx` (same
     non-typed-`UploadFile`, `openpyxl.load_workbook(upload.file,
     read_only=True, data_only=True)` idiom as `employees_import`/
     `consumables_import`), caps at **2,000 rows** (rejected up front,
     before any AI call), asks the active provider's chat model to guess
     which column is "problem" / "solution" / "category" / "department"
     from the headers + first 5 rows, and renders
     `settings_ai_import_preview.html`.
  2. That page shows the full sample table plus 4 `<select>` dropdowns
     (2 required, 2 optional) pre-selected to the AI's guess — **the
     dropdown value is always what actually gets imported, never the raw
     AI guess directly**, so a wrong guess can't silently corrupt data.
     Every fully-parsed row rides along as a hidden `<textarea
     style="display:none">{{ rows_json }}</textarea>` (Jinja's default
     autoescaping handles this safely) rather than a staging DB table —
     simpler for a single-admin, single-sitting action with no
     abandoned-session cleanup to worry about.
  3. `POST /settings/ai/import/confirm` embeds every row in ~50-row
     batches (`knowledge.commit_import()`) **before writing anything** —
     if any batch's embedding call fails, nothing is written (no partial
     import state).

### `ticket_detail.html`'s "แผงเคสที่คล้ายกัน" (similar-cases panel)

**Moved from `ticket_new.html` to `ticket_detail.html` on 2026-09-02**
(see "Staff-note rename, AI panel relocation..." elsewhere in this file)
— it's for a technician actively working an *already-created* ticket, not
someone still typing a brand-new one. Renders only when `ai_mode_available`
(`runtime_config.ai_config(db)["enabled"]`, computed in `ticket_detail()`
— since 2026-09-04 this also folds in the Postgres-only dialect gate, see
the pgvector migration below), both markup and `<script>` wrapped in
`{% if ai_mode_available %}` so there's no dead network call when the
feature is off. Staff-only is already guaranteed structurally —
`/tickets/{id}` is never reachable from an employee_session/QR/Staff-role
login.

- **Auto-fetches once on load** using `ticket.description` (already fixed
  the moment the ticket exists — no debounce/typing to wait on, unlike
  the old `ticket_new.html` version), gated on a **15-character minimum**
  (mirrors the server's own 10-char minimum on `description` with
  headroom, and matches `GET /api/ai/similar-tickets`'s own server-side
  length gate).
- Shows retrieved past cases **as-is** (problem + solution text, a
  similarity %, and — for cases sourced from a real ticket — its ticket
  code + `case_date`) with a per-case "คัดลอก" button that copies the
  solution text to the clipboard via `navigator.clipboard.writeText()`.
  This is a plain clipboard copy, not an auto-insert into a specific
  field — deliberately generic since where the admin pastes it isn't
  fixed.
- Fails silently on any fetch error/timeout (hides the panel, never
  blocks viewing the ticket) — same defensive shape as the reporter
  search's own `try/catch`.

#### Relevance + scale overhaul (2026-09-03)

Real user report, with a screenshot: the panel surfaced a "64.2%
similar" case that had nothing to do with the current ticket (a dead
notebook "matching" a no-WiFi ticket). Root cause, confirmed by reading
`knowledge.search_similar()`'s original code: it always sliced the top
`limit` results after ranking, with **no minimum similarity floor** — so
with a thin corpus it always showed "the best of what exists," even when
nothing was actually related. A second, separate gap: `TicketKnowledge`
already had `category`/`department` columns but neither was ever used to
filter/scope the ranking, and the corpus was ranked as one flat
in-Python loop with no SQL pre-filtering at all — fine for "dozens of
rows" but a real bottleneck once a real org's history grows into the
thousands, which the user explicitly asked to be designed for up front.

Confirmed 3-part design (discussed with the user before implementing —
each point below is a decision they picked, not a default):

- **3-tier SQL pre-filter, tightest first, only widening when a tier is
  too thin** (`knowledge.search_similar()`, `_MIN_TIER_CANDIDATES = 5`):
  1. **`asset_type`** (e.g. `AssetType.PRINTER`) — the tightest, most
     relevant tier. Two tickets about different equipment are essentially
     never "the same case" regardless of how similar their wording reads
     (a printer jam and a notebook that won't boot can score deceptively
     close on pure text embedding alone). **New column,
     `TicketKnowledge.asset_type`** — populated *only* from a real linked
     `Asset.asset_type` (a controlled vocabulary,
     `AssetType.PC/NOTEBOOK/PRINTER/...`), never parsed from free-typed
     device text, so an equality match here is always trustworthy. A row
     with no linked asset (or an Excel import that didn't map this
     column) is simply `NULL` and falls through to the wider tiers
     instead of being lost.
  2. **`category`** (e.g. `hardware`) — only reached if tier 1 found
     fewer than `_MIN_TIER_CANDIDATES` rows.
  3. **the whole corpus** (for the active embedding provider) — last
     resort, only reached if tier 2 is *also* too thin.
  Each tier is its own SQL query (`_fetch_candidates()`) — cosine ranking
  only ever runs over **one tier's row count**, never every row ever
  indexed, which is what actually answers the "must stay fast with a lot
  of data" requirement (the SQL `WHERE` does the heavy filtering; Python
  only ranks what's left). The API response still includes which `tier`
  was actually used (`"device"`/`"category"`/`"all"`) for whoever wants
  it later, but **the panel itself no longer shows a "had to widen" note
  at all** — it originally showed one for both the `category` widen
  ("ไม่พบเคสประเภทอุปกรณ์เดียวกันมากพอ — ขยายผลไปทั้งหมวดหมู่เดียวกันแทน")
  and the `all` widen ("ไม่พบเคสในหมวดหมู่เดียวกันมากพอ — ขยายผลไปทั้ง
  ฐานข้อมูล"); both were removed at the user's explicit request
  (2026-09-04, two separate asks in the same session). `tierMessage()`,
  the `tierNote` element, and the `similar-tier-note` div in
  `ticket_detail.html` were deleted outright (not just made to return
  `''`) once neither tier's message was wanted — `showResults()` no
  longer takes a `tier` argument at all. Don't add a widen-explanation
  note back without being asked again.
- **`_MIN_SIMILARITY = 0.55`** (`knowledge.py`) — a case below this
  cosine score is dropped entirely, even if it's the best match found
  within its tier. This is a starting heuristic (genuinely related short
  Thai IT-ticket text pairs from either provider's embedding model run
  well above this in practice; unrelated pairs commonly land 0.3-0.6),
  not a provider-calibrated constant — revisit if real usage shows it's
  off, but don't remove the floor outright, that's what let a 64%
  "match" through as if it meant something in the first place.
- **Ranking now happens in SQL, not Python** — superseded by the
  2026-09-04 pgvector migration below. This section originally shipped
  with ranking vectorized in Python via numpy
  (`knowledge._rank_by_similarity()`, one matrix multiply of a tier's
  candidate vectors against the query vector) specifically to avoid
  pulling a tier's full row count into a per-row Python loop once a
  tier's candidate count reached into the thousands. `_fetch_candidates()`
  now does that same "rank without loading everything" job directly in
  SQL instead (`ORDER BY embedding <=> ... LIMIT :fetch_n`), which is
  strictly faster than even the vectorized-numpy version — `numpy` and
  `_rank_by_similarity()`/`_cosine()` are gone from the codebase entirely,
  not just this one function. The **3-tier SQL pre-filter itself is
  unchanged** by that later migration — only the ranking step inside each
  tier moved from Python into the same SQL query that gathers the rows.

**Shows 10 at a time with "ดูเพิ่มเติม" (load more), fetches once, no
re-embedding per click** — `search_similar()`'s default `limit` is now
**30** (was 5); the panel's JS keeps the full fetched array
(`currentResults`) client-side and reveals 10 more of it per click
(`renderList()`), so clicking "ดูเพิ่มเติม" never re-calls the API or
re-runs the (real external, latency/cost-bearing) embedding call — only
the very first fetch for a given query does that.

**New manual search box in the same panel** (`#similar-manual-input` +
"ค้นหา"), for when the auto-suggested cases genuinely aren't it —
confirmed design: it searches the **whole corpus, no device/category
scoping at all** (the escape hatch is deliberately broader than the
auto-scoped default, not the same scope with a different query string).
Reuses the exact same `GET /api/ai/similar-tickets` endpoint, just
**omitting `ticket_id`** — the route only applies tiered scoping when
`ticket_id` is present (it looks up that ticket's own `asset_type`/
`category` to seed tiers 1/2); no `ticket_id` at all means tier 3 (the
full corpus) from the very first call. An "×" button next to the input
clears back to the original auto-fetched (scoped) results without a page
reload. **A short "กรุณาพิมพ์อย่างน้อย 15 ตัวอักษร" hint** appears under
the input if "ค้นหา"/Enter is used below that length (found missing
during review — clicking ค้นหา on a too-short query used to just
silently refocus the input with no visible feedback at all, reading as a
broken button) and clears itself the moment the input grows long enough,
without needing another click.

**Empty-result states, both search paths**: when nothing clears
`_MIN_SIMILARITY` even at the widest tier, the panel stays visible and
the list shows one muted line — "ไม่พบเคสที่ใกล้เคียงเพียงพอ" — with no
tier-widening note attached (there's nothing further to widen to). The
*auto* search on ticket load is the one exception that renders nothing
at all, not even that message — if `ticket.description` itself is under
15 characters, `runSearch()` returns before ever calling the API, so the
whole card stays `display:none`; the "ไม่พบเคสที่ใกล้เคียงเพียงพอ" line
only ever appears once a real search actually ran and came back empty.

**Excel import gained a 5th, optional column mapping — "คอลัมน์ประเภท
อุปกรณ์"** (`settings_ai_import_preview.html`/`settings_ai_import_confirm()`,
`ai_providers.guess_column_mapping()`'s AI guess prompt and
`_parse_mapping_json()`'s `_MAPPING_FIELDS` tuple all extended to include
`asset_type` alongside problem/solution/category/department) — confirmed
with the user rather than leaving imported legacy cases permanently
NULL on this column. Stored as **free text exactly as typed in the
source file**, same treatment as `category`/`department` already had —
no enforced `AssetType` vocabulary, so a sheet that writes "เครื่องพิมพ์"
instead of "Printer" simply won't equality-match the tight tier-1 search
(falls through to the category/full-corpus tiers instead, same as any
other row with no asset_type at all — never lost, just less precisely
targeted).

#### Self-match exclusion (2026-09-04)

**Real production report**: reviewing an already-closed ticket, the
similar-cases panel suggested that same ticket as one of its own
"similar cases." Root cause: the auto-fetch search embeds
`ticket.description` as the query and searches the whole
`ticket_knowledge` corpus — including that same ticket's own row, which
`index_resolved_ticket()` already wrote when it was resolved. Nothing
was excluding a ticket from matching against its own indexed history.

**Fixed**: `GET /api/ai/similar-tickets`'s existing `ticket_id` param
(already sent by the panel's auto-fetch, already used to seed the
device/category tiers) now doubles as a self-match exclusion —
`knowledge.search_similar()`/`_fetch_candidates()` take a new
`exclude_ticket_id` param and add `AND (k.source_ticket_id IS NULL OR
k.source_ticket_id != :exclude_ticket_id)` to every tier's query. The
`IS NULL` half keeps Excel-imported legacy cases (which have no source
ticket at all) unaffected — only a real ticket's own row is ever
excluded, and only from *its own* panel. The manual search box still
omits `ticket_id` entirely (unchanged — deliberately un-scoped, whole-
corpus search), so it doesn't get this exclusion; not raised as a
problem and not in scope for this fix.

**The "why isn't a self-match 100%?" follow-up question has a real
answer, not a bug**: `index_resolved_ticket()` embeds `description +
"\n" + solution text` (root cause + preventive action + resolution) into
the indexed row, but the panel's auto-fetch query only ever embeds
`ticket.description` alone. Those are two different strings, so even
before this fix, a ticket could never have scored a literal 100% against
its own indexed row — the closer a ticket's description was to *also*
describing its own resolution, the closer it would drift toward 100%,
but they were never going to be identical vectors. This is expected
embedding behavior (comparing two different texts), not a similarity-
math bug — excluding the self-match entirely (above) is what actually
resolves it, not chasing the score itself.

#### Per-tier similarity floor (2026-09-10)

**Real production report, with a screenshot**: viewing a ticket for
"โน้ตบุ๊คเปิดไม่ติด เครื่องใช้งานมาแล้วประมาณ 7 ปี" (notebook won't power
on), the similar-cases panel suggested "หมึกปริ้นเตอร์...ใกล้จะหมด" (a
printer running low on ink) at 64.2% — completely unrelated equipment,
scored well above the flat `_MIN_SIMILARITY = 0.55` floor from the
2026-09-03 relevance overhaul above. The user asked whether this is just
the free embedding model being imprecise.

**Root cause, confirmed by reading the code, not guessed**: that
overhaul's whole point was "never compare a printer ticket against a
notebook ticket" — but it only works when tier 1 (`asset_type`) actually
has something to scope by. This specific ticket has **no linked
`Asset`** (visible in the screenshot: "อุปกรณ์: —") — its device is only
free-typed text in the description, which `TicketKnowledge.asset_type`
deliberately never parses out of free text (see that column's own
docstring). `GET /api/ai/similar-tickets` therefore calls
`search_similar(..., asset_type=None, category="hardware")`, and
`search_similar()`'s `if asset_type:` guard means tier "device" is never
even attempted — the search drops straight to tier "category". Category
is coarse (only `hardware`/`software`/`network`/`other`), so a
dead-notebook ticket and a low-ink-printer ticket both land in the same
"hardware" candidate pool and get ranked purely by raw text-embedding
similarity, with nothing else telling the search "these are different
equipment entirely." The embedding model itself isn't wildly wrong here
— 64% cosine similarity for two short, structurally similar Thai
IT-ticket sentences ("...ไม่ติด...มาแล้วประมาณ 7 ปี" vs
"...ใกล้จะหมด...") is a real, if imprecise, textual resemblance — the
actual bug was trusting a single flat floor to separate "textually
similar" from "actually the same kind of problem" once the tightest,
structurally-guaranteed tier (device) wasn't available at all.

**Fixed**: `knowledge._MIN_SIMILARITY_BY_TIER` replaces the single flat
`_MIN_SIMILARITY` constant as what the post-ranking accept/reject check
in `search_similar()` actually reads (`_MIN_SIMILARITY` itself is kept,
now just tier "device"'s own value, unchanged at `0.55`) — the floor a
result must clear now depends on which tier `search_similar()` actually
had to use for that request:

| Tier | Floor | Why |
|---|---|---|
| `device` (same `Asset.asset_type`) | `0.55` (unchanged) | An equality match on a real, structured asset type never lies — this tier already guarantees "same kind of equipment" before similarity even enters the picture, so the original, more lenient floor stays. |
| `category` (same broad category) | `0.70` | No equipment-type guarantee at all — "hardware" alone can't tell a notebook from a printer, so a result has to be a noticeably closer semantic match before it's trusted enough to show. |
| `all` (whole corpus) | `0.75` | Zero scoping signal whatsoever — the strictest of the three, reached only when both narrower tiers were too thin. |

Tier 1 (device) is unaffected by this fix — it was already reliable; this
only tightens the two wider, structurally-unscoped tiers a ticket with
no linked asset (or a genuinely thin device-specific corpus) actually
falls back to.

**Tested**: a unit test against `search_similar()` with `_fetch_candidates`
mocked to return canned candidate rows (no live Postgres+pgvector needed
for this part — the tiering/threshold logic itself is plain Python,
independent of the real ranking SQL) reproduced the exact screenshot
scenario — `asset_type=None`, `category="hardware"`, a genuinely related
notebook case at 0.80 and the unrelated printer case at 0.642 both in the
"category" tier's candidate set — and confirmed the printer case is now
excluded (0.642 clears the old flat 0.55 floor but not the new 0.70
category floor) while the real match still shows. **Not tested**: the
real pgvector ranking SQL end-to-end (same accepted gap as the rest of
AI Mode — see "Postgres-only pgvector migration" below, this session had
no Postgres+pgvector instance available either).

Same `Setting` key/value table as SMTP/Telegram/app-url, no dedicated
table: `ai_mode_enabled`, `ai_provider` (`"gemini"`/`"openai"`), then per
provider — `ai_{provider}_api_key`, `ai_{provider}_embedding_model_id`,
`ai_{provider}_chat_model_id`. Secrets follow the exact same `_sensitive()`
"blank submit = keep existing" contract as the Telegram token / SMTP
password.

### Postgres-only pgvector migration + human feedback loop (2026-09-04, built)

**Both plans (A: pgvector migration, B: feedback loop) are implemented
and code-complete.** The design below (kept, unedited, as "Plan A"/"Plan
B"/"Plan C") is exactly what this was built from — nothing was
renegotiated during implementation, including the one open question
("where do feedback stats get surfaced") which defaulted to the plan's
own "obvious candidate" (Settings → AI Mode tab) rather than being
re-confirmed live.

**What actually shipped, matching the plan below:**

- **`platform/docker-compose.yml`**: `db:` image → `pgvector/pgvector:pg16`.
- **`requirements.txt`**: `numpy` removed, `pgvector==0.5.0` added (no
  other new transitive dependency — the package is pure Python, no numpy
  requirement of its own).
- **`models.py`**: new `_EmbeddingType = Vector(EMBED_DIM).with_variant(
  Text(), "mysql").with_variant(Text(), "sqlite")` (`EMBED_DIM` imported
  from `ai_providers`, not re-hardcoded) — confirmed via a standalone
  `CreateTable(...).compile(dialect=...)` check that this compiles to a
  real `VECTOR(768)` column on Postgres and a plain `TEXT` column on
  MySQL/SQLite, so `create_all()` never breaks on either non-Postgres
  dialect even though the model always declares the same column. New
  `TicketKnowledgeFeedback` model (see Plan B below) — `viewing_ticket_id`/
  `knowledge_id` FKs, `similarity_score` (`Float`, stored on the **same
  0-100 scale the panel displays**, e.g. `62.3`, not the raw 0-1 cosine
  value), `helpful` (`Boolean`), `created_by`, `created_at`.
- **`main.py`**: `_create_schema_and_seed()` now runs `CREATE EXTENSION IF
  NOT EXISTS vector` (gated on `engine.dialect.name == "postgresql"`,
  so it never runs — and never needs to — against MySQL/SQLite) *before*
  `create_all()`, since the `vector` type doesn't exist until the
  extension is created and a brand-new Postgres DB's first boot would
  otherwise fail creating `ticket_knowledge`.
- **`runtime_config.py`**: new `ai_dialect_supported(db)` (`db.get_bind()
  .dialect.name == "postgresql"`) and `ai_config()` now ANDs `enabled`
  against it — the graceful-degrade gate the plan called for. A stale
  `ai_mode_enabled=true` left over from before a MySQL rollback (or a
  fresh SQLite dev DB) now reads as `enabled: False` everywhere that
  matters, never a 500.
- **`knowledge.py`**: `_write_embedding()` writes via `CAST(:vec AS
  vector)` with a new `_vector_literal()` helper (plain `[0.1,0.2,-0.3]`
  text, no whitespace); `_CANDIDATE_SQL`/`_fetch_candidates()` rank in
  SQL (`similarity = 1 - (embedding <=> CAST(:qvec AS vector))`,
  `ORDER BY ... LIMIT :fetch_n`) instead of loading a tier's rows into
  Python — `fetch_n = max(limit, _MIN_TIER_CANDIDATES)`, which still
  correctly answers the tier-widening question ("does this tier have
  enough candidates") without ever needing a separate `COUNT(*)` query,
  since a tier with fewer real rows than `fetch_n` simply returns fewer
  rows than `fetch_n`. `numpy`, `_rank_by_similarity()`, and `json`
  (no longer used anywhere in this module) are gone.
- **`web.py`**: `settings_ai_save()` refuses to enable AI Mode with an
  explicit "รองรับเฉพาะฐานข้อมูล PostgreSQL เท่านั้น" flash when
  `not runtime_config.ai_dialect_supported(db)`, checked *before* the
  pre-existing "is the active provider fully configured" check. New
  `POST /api/ai/similar-tickets/feedback` (Plan B) — same
  public-prefix/no-session-required shape as its sibling `GET
  /api/ai/similar-tickets`, `await request.form()` in → `{"ok": ...}`
  JSON out (matching `print_template_field_reposition()`'s existing
  fetch-driven-endpoint convention), never 500s on a bad/missing field or
  an id that doesn't resolve to a real row. New `_ai_feedback_band_stats()`
  + `_AI_FEEDBACK_BANDS` (55–70 / 70–85 / 85–100, on the panel's 0-100
  display scale) feeding a new `ai_feedback_bands` key in the Settings AI
  tab's context. **All three ticket-deleting sites** (`data_purge_execute()`,
  `settings_full_reset()`, and `_warranty_checker_loop()`'s daily
  auto-purge in `main.py`) now also null `TicketKnowledgeFeedback
  .viewing_ticket_id` before deleting `Ticket` rows — the new FK into
  `tickets.id` needed the same "detach, don't destroy" treatment
  `TicketKnowledge.source_ticket_id` already got after the 2026-09-03
  purge bug (see "Data purge" → "Real production bug (2026-09-03)" —
  this is exactly the "don't add a new FK pointing at tickets.id without
  updating all three sites" rule that write-up's own lesson warned about).
- **`settings.html`**: a `not ai_dialect_supported` warning banner at the
  top of the AI tab (and the "เปิดใช้งาน AI Mode" switch itself gets
  `disabled` when true, mirroring the server-side refusal), plus a new
  "ผลตอบรับจากผู้ใช้" card showing the `_AI_FEEDBACK_BANDS` breakdown
  table (or "ยังไม่มีการกดผลตอบรับ" when empty).
- **`ticket_detail.html`**: each similar-case row in "แผงเคสที่คล้ายกัน"
  gained 👍/👎 buttons next to the existing "คัดลอก" button — posts
  `{knowledge_id, viewing_ticket_id, similarity_score, helpful}` via
  `fetch()` as `URLSearchParams` (matching the route's `request.form()`
  side), dims both buttons after a click as the only visual feedback,
  and fails silently on a network hiccup (never blocks the rest of the
  panel) — same defensive shape as the panel's own auto-fetch and the
  pre-existing "คัดลอก" button's clipboard try/catch.

**Tested**: a full, real `fastapi.testclient.TestClient` run against a
**temp SQLite DB** — this can only exercise the dialect-gating,
feedback-table, and purge-FK plumbing, **not** the actual pgvector `<=>`
ranking SQL, which needs a real Postgres+pgvector instance (see the "Dev/
test impact" tradeoff in Plan A below — still accepted, still true).
Confirmed: the Postgres-only banner renders on `/settings?tab=ai` when
the live dialect is SQLite; `POST /settings/ai/save` with `ai_enabled=1`
is refused with the Postgres-only message and `ai_config()["enabled"]`
stays `False` regardless; a feedback POST with real `knowledge_id`/
`viewing_ticket_id` values inserts a `TicketKnowledgeFeedback` row with
the exact `similarity_score`/`helpful` sent; a feedback POST with a
non-existent or non-numeric `knowledge_id` returns `{"ok": false}`
without a 500; the feedback stats card renders on the Settings AI tab;
`ticket_detail.html` still renders cleanly with the AI panel hidden
(`ai_mode_available` is always `False` on SQLite); a selective purge of
`tickets` (status `DONE`) deletes the `Ticket` row while leaving the
`TicketKnowledgeFeedback` row in place with `viewing_ticket_id` nulled
(and the `TicketKnowledge` row in place with `source_ticket_id` nulled,
confirming the pre-existing 2026-09-03 fix still holds); a full system
reset does the same. Separately, `models.py`'s `_EmbeddingType` was
verified to compile to `VECTOR(768)` on Postgres and `TEXT` on MySQL/
SQLite via a standalone `CreateTable(...).compile(dialect=...)` check
(no live DB needed for that one), and the whole app (`app.main`) was
confirmed to import and boot cleanly (`create_all()` succeeds, seeding
runs) against a fresh temp SQLite DB with these changes in place.

**Not tested, same accepted tradeoff the plan below already flagged**:
the real pgvector ranking SQL (`<=>`, `CAST(... AS vector)`,
`CREATE EXTENSION IF NOT EXISTS vector`) against an actual
Postgres+pgvector instance — this session had no Docker/Postgres
available to stand one up (the "stand up a local Postgres+pgvector dev
instance" item from the plan's own checklist is still open, see below).
The SQL was written directly against pgvector's documented syntax and
the Python `pgvector` package's actual installed source was read to
confirm its `Vector` SQLAlchemy type's real behavior (`get_col_spec`,
`with_variant` interaction) before committing to this design — but
"reads correct" is not the same confirmation as a real query actually
running. **Before relying on this in production**: stand up a real
Postgres+pgvector instance (local `docker compose up` with the new
image, or a disposable one), enable AI Mode with a real provider key,
resolve a ticket, confirm a `ticket_knowledge` row gets a real
`vector(768)` value, and confirm `/tickets/{id}`'s similar-cases panel
actually returns ranked results — not just that the page renders.

**Migration for an existing Postgres deployment** (a fresh install's
`create_all()` + the new `CREATE EXTENSION` step above handles this
automatically — this block is only for a deployment that already has
`ticket_knowledge.embedding` as the old JSON-text `Text` column):
```bash
docker compose exec db psql -U itasset -d itasset -c "
CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE ticket_knowledge ADD COLUMN IF NOT EXISTS embedding_vec vector(768);
UPDATE ticket_knowledge
  SET embedding_vec = regexp_replace(embedding, '\s', '', 'g')::vector
  WHERE embedding IS NOT NULL;
ALTER TABLE ticket_knowledge DROP COLUMN embedding;
ALTER TABLE ticket_knowledge RENAME COLUMN embedding_vec TO embedding;
CREATE TABLE IF NOT EXISTS ticket_knowledge_feedback (
  id SERIAL PRIMARY KEY,
  viewing_ticket_id INTEGER REFERENCES tickets(id),
  knowledge_id INTEGER REFERENCES ticket_knowledge(id),
  similarity_score DOUBLE PRECISION NOT NULL,
  helpful BOOLEAN NOT NULL,
  created_by VARCHAR(200),
  created_at TIMESTAMP DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_ticket_knowledge_feedback_viewing_ticket_id ON ticket_knowledge_feedback (viewing_ticket_id);
CREATE INDEX IF NOT EXISTS ix_ticket_knowledge_feedback_knowledge_id ON ticket_knowledge_feedback (knowledge_id);
"
```
The `regexp_replace(..., '\s', '', 'g')` strips whitespace from the old
`json.dumps()`-produced text (which inserts a space after every comma)
before casting — pgvector's own text format has no whitespace, and while
its parser is generally lenient, stripping first removes any doubt for a
one-time backfill on real production data. **Also requires
`platform/docker-compose.yml`'s `db:` image to already be
`pgvector/pgvector:pg16`** (not plain `postgres:16`) before this runs, or
`CREATE EXTENSION IF NOT EXISTS vector` fails outright — see the
docker-compose.yml comment at the `db:` service for why.

#### Plan A — pgvector migration (design, as built)

**Scope, confirmed explicitly with the user**: this makes **AI Mode only**
Postgres-only (via pgvector) — it does **not** convert the rest of the app.
Whole-app Postgres-only was considered and explicitly rejected: the MySQL
rollback path (see "Database dialect support") costs no extra
infrastructure to keep (the shared MySQL server is already running for a
different project, `demo-lolane/wms`, regardless of what this app does),
so the only real cost of keeping it is a bit of code branching — versus a
tested fallback that exists specifically because this project's DB engine
choice already flip-flopped once for real (Postgres → MySQL July 2026 →
back to Postgres August 2026, "at the user's explicit request"). AI Mode is
different: it's new, has no existing MySQL implementation to preserve, and
directly benefits from pgvector — so it's the one place a Postgres-only
requirement is worth taking. Every other dialect-branching spot in this
file (MTTR's `_elapsed_seconds_expr()`, Backup/Restore, `_BigBinary`,
`pool_recycle`, `_nulls_last()`) stays exactly as-is, untouched by this
plan.

**Why pgvector over the current JSON-text + numpy approach**: pushes both
storage and ranking into Postgres itself — `ORDER BY embedding <=>
:query_vec LIMIT N` (cosine distance) replaces `knowledge
._rank_by_similarity()`'s Python/numpy matrix multiply — faster, and each
tier's SQL query does its own ranking instead of pulling rows into Python
to rank there. The existing 3-tier prefilter (`asset_type` → `category` →
whole corpus, see "Relevance + scale overhaul (2026-09-03)" above) keeps
its exact shape, only the ranking step inside each tier moves into SQL.

- **Schema**: `TicketKnowledge.embedding` changes from `Text` (JSON-encoded
  float list) to `Vector(768)` (`pgvector.sqlalchemy.Vector`) — the
  dimension already matches the existing `EMBED_DIM = 768` standardization
  across both providers, no change needed there.
- **`CREATE EXTENSION IF NOT EXISTS vector;`** — a real migration step, not
  automatic.
- **`platform/docker-compose.yml`'s `db:` service image must change** from
  plain `postgres:16` to **`pgvector/pgvector:pg16`** — the official
  Postgres image has no vector extension built in; `CREATE EXTENSION`
  fails outright against it. This is the one operational change that has
  to happen before any of the schema/code work, or nothing else in this
  plan can run.
- **Migration**: add the new `Vector(768)` column, backfill every existing
  row by `json.loads()`-ing the old `Text` column's value and writing it
  into the new column, then drop the old column (or rename it
  `embedding_legacy_json` and drop later once confirmed clean — safer for
  a first pass on production data).
- **Ranking rewrite** (`knowledge.py`): `_write_embedding()` writes a
  vector value instead of a JSON string; `search_similar()`/
  `_fetch_candidates()` issue `ORDER BY embedding <=> :query_vec LIMIT N`
  per tier instead of loading rows and calling `_rank_by_similarity()`;
  similarity score becomes `1 - distance`. `_cosine()`/
  `_rank_by_similarity()` (numpy-based) get deleted once nothing calls
  them.
- **Index**: start with **no index** (brute-force exact search) — this
  org's ticket volume is nowhere near the scale where an ANN index earns
  its keep, and an index adds its own maintenance (IVFFlat needs training
  data up front, HNSW needs build time). Add an HNSW index later only if
  the corpus genuinely grows large enough that latency becomes a real
  problem — don't add one preemptively.
- **Remove `numpy`** from `requirements.txt` — its only consumer in this
  codebase is the ranking code being replaced here.
- **Add `pgvector`** (the Python package) to `requirements.txt`.
- **Graceful degrade on MySQL rollback** — if `DATABASE_URL` is ever
  flipped back to MySQL (the documented rollback path), AI Mode must
  auto-disable itself with a clear Settings message, **not** 500. Add a
  dialect check (same shape as Backup/Restore's existing "reject with a
  Thai message if the DB isn't a recognized dialect" pattern) to wherever
  `ai_config(db)["enabled"]` is computed — this is a genuinely new gate
  that didn't exist before (AI Mode was previously advertised as having
  "no `is_postgres()` gate anywhere"; that claim goes away once this
  ships and needs updating in "AI Mode knowledge base" above).
- **Dev/test impact, accepted tradeoff**: SQLite can't run pgvector, so
  this feature can no longer be tested end-to-end against the SQLite dev
  DB the way every other AI Mode change so far has been (`TestClient`
  against a temp SQLite DB). Testing this properly needs a local
  Postgres+pgvector instance going forward — flag this explicitly when
  the work actually happens, don't silently claim "tested" against
  SQLite for this piece.

#### Plan B — human feedback loop

- **New table `TicketKnowledgeFeedback`**: `id`, `viewing_ticket_id` (FK
  → `tickets.id`, the ticket the admin was looking at when they saw the
  suggestion), `knowledge_id` (FK → `ticket_knowledge.id`), 
  `similarity_score` (float, a snapshot of the score shown at the time —
  don't join back to live-recompute it, since re-indexing/re-embedding
  later would silently change historical feedback's meaning),
  `helpful` (Boolean), `created_by` (username), `created_at`.
- **UI**: a 👍/👎 pair on each result row in the existing "แผงเคสที่คล้ายกัน"
  panel (`ticket_detail.html`) — fires a `fetch()` to a new
  `POST /api/ai/similar-tickets/feedback` route, dismissible/optional,
  never blocks or gates anything else on the page.
- **No automatic threshold tuning** — this data is for a supervisor to
  review manually (e.g. a breakdown of "% marked helpful" by score band:
  55–70 / 70–85 / 85+) and adjust `_MIN_SIMILARITY` by hand afterward,
  matching the existing documented philosophy for that constant ("a
  starting heuristic... revisit if real usage shows it's off, but don't
  remove the floor outright"). Don't build an auto-adjusting threshold.
- **Resolved (built without re-confirming live)**: the aggregate feedback
  stats landed on the Settings → AI Mode tab, per this plan's own "obvious
  candidate" — a small "ผลตอบรับจากผู้ใช้" card showing total/helpful counts
  per score band (55–70 / 70–85 / 85–100). This wasn't re-confirmed with
  the user in a live conversation before building (Auto Mode session,
  no one to ask) — it's a low-risk, easily-moved default per the plan's
  own suggestion, not a decision to treat as immovable if the user wants
  it somewhere else.

#### Plan C — other adjustments to make alongside A/B

1. **Gemini-as-reranker for uncertain-score-gap cases is still an open
   question, not approved** — this would reverse the earlier, deliberate
   "shows retrieved past cases verbatim, no AI-generated write-up" cut
   (see "AI Mode knowledge base" → provider restrictions above). Moving
   ranking into SQL makes computing a top-1/top-2 score gap cheap, so
   it's an easy add-on *if* wanted later — but don't implement it as part
   of this pass without asking again first.
2. **Update this file's own documentation once A/B actually ship** —
   "Database dialect support" and "AI Mode knowledge base" currently say
   AI Mode is fully dialect-agnostic with "no `is_postgres()` gate
   anywhere" and deliberately avoids pgvector; both statements become
   false the moment this plan is implemented and need rewriting in place
   (not just appending a new correction section), plus a matching
   "Things to NOT do" update.
3. Every other MySQL-support code path in the app (`_BigBinary` variant,
   `pool_recycle=3600`, `_nulls_last()`, Backup/Restore's dialect
   branching) is **unaffected** by this plan — don't touch any of it.

#### Done vs. still open

- [x] `platform/docker-compose.yml`: `db:` image → `pgvector/pgvector:pg16`
- [x] `requirements.txt`: added `pgvector==0.5.0`, removed `numpy`
- [x] `models.py`: `TicketKnowledge.embedding` → `Vector(EMBED_DIM)` (with
      a `Text` variant for MySQL/SQLite, see above)
- [x] `main.py`: `CREATE EXTENSION IF NOT EXISTS vector` added before
      `create_all()`, gated on Postgres
- [x] `knowledge.py`: rewritten to use pgvector's `<=>` operator;
      `_rank_by_similarity()`/`numpy`/`json` removed
- [x] MySQL-rollback graceful-degrade dialect gate added to
      `ai_config(db)["enabled"]` (`runtime_config.ai_dialect_supported()`)
- [x] New `TicketKnowledgeFeedback` table + model
- [x] `POST /api/ai/similar-tickets/feedback` route + 👍/👎 UI on
      `ticket_detail.html`'s similar-cases panel
- [x] Feedback stats surfaced on Settings → AI Mode tab (see the
      "resolved" note under Plan B above re: not re-confirmed live)
- [x] Rewrote the stale claims in "Database dialect support" / "AI Mode
      knowledge base" / "Things to NOT do"
- [x] All three ticket-deleting sites updated for the new
      `TicketKnowledgeFeedback.viewing_ticket_id` FK (see "What actually
      shipped" above)
- [ ] **Still open**: stand up a real Postgres+pgvector instance and
      confirm the actual `<=>` ranking SQL, `CAST(... AS vector)`, and
      `CREATE EXTENSION` work end-to-end — this session had no
      Docker/Postgres available, only a temp SQLite DB (which forces AI
      Mode off, so it could only prove the surrounding plumbing, not the
      pgvector SQL itself) and a standalone DDL-compilation check (no
      live connection). Do this before considering the migration
      production-ready, not just code-complete.
- [ ] **Still open**: run the real deployment sequence on the actual
      TrueNAS host once ready — bump the `db:` image, run the migration
      SQL block above (only on a deployment that already has the old
      JSON-text column), `docker compose up -d --build app`, then verify
      a real ticket resolve writes a real vector and the similar-cases
      panel returns ranked results.
- [ ] Plan C item 1 (Gemini-as-reranker) is still explicitly **not
      approved** — don't build it without asking again first.

## Print Template Designer

Settings → **แบบฟอร์มพิมพ์ใบแจ้งซ่อม** tab, positioned right before **AI Mode**
in the tab order — **not** supervisor-gated (every admin can manage this,
unlike AI Mode / Backup & Restore next to it). Lets an org upload its own
real paper form (PDF, Excel, or image) and mark which region is which
ticket/asset/employee field, so `/tickets/{id}/print` can render that
org's own layout instead of the one hardcoded F-IT-01 form in
`ticket_print.html` — different orgs using this self-hosted platform have
different existing paper forms.

- **`ticket_print()` checks for an active `PrintTemplate` first.** If
  `db.query(PrintTemplate).filter(PrintTemplate.is_active == True).first()`
  finds one, it renders through `_render_print_template()` instead of
  `ticket_print.html` — the built-in F-IT-01 form is otherwise unchanged
  and stays the default for orgs that never upload a custom template (or
  that deactivate theirs to fall back to it).
- **Two tagging modes by source type**, since a PDF/image page and an
  Excel sheet are fundamentally different shapes:
  - **Coordinate mode** (PDF/image): drag a resizable box over the
    rendered page; stored as `x_pct`/`y_pct`/`width_pct`/`height_pct`
    (0-1000, i.e. one decimal of percent × 10 — resolution-independent
    between the tagging preview and the print-time render, unlike raw
    pixels). A PDF page is rasterized to PNG on demand
    (`print_templates.render_pdf_page_png`, PyMuPDF) for both the tagging
    UI's background `<img>` and the print-time renderer's background —
    the original PDF bytes are kept in `PrintTemplate.source_file` but
    only ever rasterized, never stamped/edited directly.
  - **Cell mode** (Excel): click a cell in a rendered grid
    (`print_templates.excel_sheet_grid`); stored as `sheet_name` +
    `cell_ref` (e.g. `"B4"`) instead of coordinates. At render/print time
    the *original* workbook is reopened and values are written straight
    into those cells (`print_templates.fill_excel_template`), then handed
    back as a **file download**, not `window.print()` — a spreadsheet
    can't be rendered via the browser's native print the way an HTML page
    can, and reopening the original file (rather than converting it to an
    image first) is what keeps the org's own borders/merges/formatting
    exactly intact instead of rasterizing them away.

### Reposition an already-placed field + live-data preview merged into the editor (2026-09-02)

Real user question, reached after re-reading the actual code together
before proposing anything: **coordinate-mode** tagging used to be
create-once-only — drawing a new box worked, but an already-placed
marker could only be deleted and redrawn from scratch to move or resize
it, and the tagging page itself only ever showed a colored box + a
field-name label, never what would actually print (a separate,
read-only "ดูตัวอย่าง" page was the only place real ticket data showed
up). The gap this closes: a field landing in the wrong spot (a signature
sitting slightly off, say) can now be dragged/resized in place, and the
admin sees real data while doing it instead of guessing from a label.

- **`print_templates.resolve_fields(db, fields, ticket, verifier)`** —
  factored out of what used to be `_render_print_template()`'s own inline
  loop (`web.py`), now the *only* place that turns a `PrintTemplateField`
  row into its printable value (text/mark/image). `_render_print_template()`
  and `print_template_edit()` both call it, so the editor's inline preview
  and the real printed output can never show different content for the
  same field/ticket pair — one resolver, two callers.
- **`print_template_edit()` picks a preview ticket** the same way the
  existing `/preview` route already did (`_pt_pick_preview_ticket(db,
  None)` — most recently created ticket, reused rather than adding a
  second "which ticket" convention) and renders each coordinate-mode
  marker's *real* resolved value (text, checkmark, or signature/logo
  image) directly inside the box, instead of just a colored rectangle +
  field-name badge. **Excel-mode (cell-mode) editing is untouched** — its
  markers are real spreadsheet cells with their own values already
  visible in the rendered grid; there's no separate "preview overlay" to
  merge there.
- **No tickets in the system yet** (fresh install, nothing to preview
  against) is handled explicitly, not a crash — `preview_ticket` is
  `None`, the editor shows a plain warning banner instead of the "กำลัง
  แสดงตัวอย่างจากใบงาน…" line, and every marker just falls back to its old
  colored-box-plus-label look (no live content) until a real ticket
  exists.
- **New `POST /settings/print-templates/{id}/fields/{field_id}/reposition`**
  — a small JSON endpoint (returns `{"ok": ...}`, not a redirect, same
  convention as `/settings/ai/test-provider`) called via `fetch()` from
  the editor's own drag/resize JS on mouseup, so dragging never reloads
  the page mid-gesture. Coordinate-mode only (Excel fields have no
  `x_pct`/`y_pct` to move). Rejects a field that doesn't belong to the
  given `template_id`, and a non-numeric coordinate, without 500ing —
  both return `{"ok": false}` so the caller can just reload and resync
  instead of crashing.
- **Drag-to-move / drag-to-resize is plain vanilla JS on the existing
  `#ptOverlay` stage**, not a new canvas library — a `.pt-marker`'s
  `mousedown` starts a move (guarded to skip clicks on its own delete
  `<form>` or its resize handle), a small `.pt-resize-handle` div at the
  bottom-right corner starts a resize, and both track percentage deltas
  against `#ptOverlay`'s own bounding rect — the exact same `pct()` math
  the pre-existing "draw a new box" flow already used, just applied to
  moving/resizing an existing box instead of creating one. `mousemove`/
  `mouseup` listen on `window` (not the overlay) so a fast drag that
  briefly leaves the stage bounds doesn't drop the gesture. The inner
  content wrapper that renders the live text/image/mark has
  `pointer-events:none` so a drag started anywhere inside a filled-in
  box (not just its empty border) still moves the marker instead of
  being swallowed by the content underneath.
- **This only ever changes `x_pct`/`y_pct`/`width_pct`/`height_pct`** —
  which field is bound to that box, its font size, alignment, and
  `erase_background` are still only set once at creation time via the
  field-picker modal (delete + redraw to change any of those). Not in
  scope for this pass; revisit only if asked.

**Tested**: end-to-end via `TestClient` against a real temp SQLite DB —
the editor renders a coordinate-mode field's live resolved text inside
its marker plus the "กำลังแสดงตัวอย่างจากใบงาน" banner naming the real
picked ticket; `reposition` updates `x_pct`/`y_pct`/`width_pct`/
`height_pct` in the DB correctly (percentage-times-10 storage verified
directly); a field/template id mismatch and a non-numeric coordinate
both return `{"ok": false}` without a 500; the real print-time `/preview`
route still renders correctly after `_render_print_template()`'s
refactor onto the shared `resolve_fields()` helper; a template with zero
tickets in the system shows the "ยังไม่มีใบงานในระบบ" fallback instead of
crashing; the pre-existing Excel cell-mode editor page (untouched by
this change) still renders its grid correctly. **Not tested**: the
actual drag/resize mouse gesture in a real browser (no GUI display this
session) — the JS was reviewed but not click-tested; confirm on a real
machine that dragging a marker (including one containing a real
signature image) visually tracks the mouse and lands at the expected
position after the `fetch()` round-trip.

- **Every field must bind to a catalog key, never a raw expression the
  admin types.** `print_templates.FIELD_CATALOG` (grouped by
  ticket/reporter/asset/IATF/result/signature/static) is the *only*
  source of per-ticket dynamic content a `PrintTemplateField.field_key`
  can reference — this is the template-injection security boundary.
  Anything not in the catalog uses `field_key = "custom_static"` instead,
  which prints a fixed `custom_text` typed once at tagging time, **never**
  live ticket data — there is deliberately no way for an admin to type an
  arbitrary expression/Jinja snippet that gets evaluated server-side.
- **Enum/checkbox fields need one marked box per possible value, not one
  field bound to the whole enum.** `ticket.category_mark` /
  `ticket.priority_mark` / `result.mark` each require
  `PrintTemplateField.expected_value` to be set (one of
  `TicketCategory.ALL` / `Priority.ALL` / `TicketResult.ALL`) — a
  physical checkbox on a paper form represents exactly one value, so the
  admin marks a separate box per option and `print_templates
  .resolve_mark_checked()` only draws a mark on the box whose
  `expected_value` matches the ticket's live value. The tagging UI's
  field-picker modal shows an "ค่าที่ตรงกับเครื่องหมายนี้" dropdown
  (populated from `MARK_FIELD_VALUE_SOURCES`) only when a mark-type field
  is selected.
- **`erase_background` exists because the system cannot tell what's
  already in the uploaded file at a marked position.** Drawing a box only
  tells the renderer *where* to draw new content — it does not detect or
  remove whatever's already in the background image at that spot. If the
  uploaded source is a genuinely *blank* form this never matters, but if
  only a *filled* sample was available (real logo/date/signature already
  baked into the image), the new overlay would otherwise visually stack
  on top of the old content. Ticking `erase_background` on a field fills
  that box with solid white before drawing the new value — a deliberate,
  simple mitigation (not an AI-based object-removal / OCR erase), so it
  can leave visible edges if the surrounding area isn't a plain white
  background (e.g. a table grid line running through the box). A
  permanently-printed letterhead logo that never needs to change should
  **not** be marked as a field at all — leave it in the static background
  untouched; only mark a logo field (with `erase_background` on) if the
  org wants this template to track the live Settings → Branding logo
  dynamically.
- **Paper size resolves down to plain `page_width_mm`/`page_height_mm`
  on `PrintTemplate` regardless of how it was chosen** — a named preset
  (`print_templates.PAPER_SIZE_PRESETS`: A4/A3/A5/B5/Letter/Legal/F4
  — F4/Folio included since it's still common on older Thai/SEA office
  forms), a custom typed value, or "เท่ากับต้นฉบับ" auto-detect. Auto-detect
  accuracy differs sharply by source type and the upload form says so:
  **PDF** reads the exact physical page size from the file's own MediaBox
  (`print_templates.pdf_page_size_mm`, via PyMuPDF's `page.rect`) — the
  most reliable of the three, since a PDF always carries a real physical
  size. **Excel** reads `worksheet.page_setup.paperSize`/`.orientation` if
  the org's original file has print setup configured, else falls back to
  A4. **Image** has no trustworthy physical size in the file at all (a
  phone photo carries no reliable real-world dimension) — auto-detect
  isn't offered for images at all in the upload form; an admin wanting
  exact fidelity should measure the real paper and type the mm manually.
  The renderer never re-derives size from the source file at print time —
  it only ever reads the two stored mm columns, so this is a one-time
  decision made at upload.
- **Excel cell-grid preview loads the workbook non-read-only**
  (`excel_sheet_grid`'s `openpyxl.load_workbook(..., read_only=False)`) —
  `ReadOnlyWorksheet` (what `read_only=True` returns) has no
  `merged_cells` attribute, and the grid is capped at 60 rows × 30
  columns anyway, so loading the sheet fully costs nothing meaningful.
  `excel_sheet_names`/`excel_page_size_mm` stay `read_only=True` since
  they never touch `merged_cells`.
- **Preview vs. real print share one renderer** —
  `_render_print_template(request, db, tpl, ticket, is_preview=...)` in
  `web.py` is called from both `GET /settings/print-templates/{id}/preview`
  (`is_preview=True`, picks the most recent real ticket or a supplied
  `?ticket_id=`) and `ticket_print()` itself (`is_preview=False`, the
  default). `print_template_render.html` only auto-fires
  `window.print()` on load when *not* a preview — same "load then print"
  pattern `ticket_print.html` already uses — so opening a preview to check
  alignment doesn't immediately pop the browser's print dialog.
- **Long text auto-shrinks to fit its marked box before anything is
  truncated** — a small inline script in `print_template_render.html`
  reduces a text field's font size in 0.5pt steps (down to a 6pt floor)
  while its content overflows the box, since a marked box's size is
  whatever the admin drew to match the real paper form, not a size
  guaranteed to fit arbitrary ticket text.
- **`_BigBinary` (not bare `LargeBinary`) for `PrintTemplate.source_file`**
  — same MySQL 64KB `BLOB` ceiling reasoning as `User.signature`/
  `Branding.logo`/`Branding.font_file` (see "Branding" above); a scanned
  multi-page PDF or a real Excel file routinely exceeds that.
- **No DB migration needed for a fresh MySQL environment** —
  `print_templates`/`print_template_fields` are both plain new tables
  with no MySQL-specific column types, so `Base.metadata.create_all()`
  creates them automatically on next app boot, same as
  `login_qr_tokens` before it. Only relevant if an *existing* MySQL
  deployment needs these tables before its next `up -d --build app`.

## Endpoint Control (install blocking + activity-log pull)

### Status checkpoint (2026-08-29) — Phase 3 (WebSocket redesign) shipped, read this first

**Supersedes the "Phase 3, redesigned" design-only section further below**
— that section's "concrete shape agreed on so far" and "open, unresolved
for next session" lists are now history (mostly implemented as sketched;
a few points were deliberately resolved differently once actually
building them surfaced a better shape). Not committed yet — review the
diff before committing.

**Done this session, in order:**

1. **Reverted the Phase 3 first-attempt networking** (see "Phase 3, first
   attempt (superseded)" below) for real, not just in prose:
   `client/process-control-service/EndpointNetworkWorker.cs` deleted
   (backed up outside the repo, not committed anywhere — it was never
   committed to begin with) and `Program.cs` /
   `ProcessControlService.csproj` / `appsettings.json` /
   `appsettings.Development.json` reverted via `git checkout --` back to
   their last-committed state. `client/process-control-service/` is back
   to zero network code, exactly as the redesign called for.
2. **Backend: the persistent-connection design, built and end-to-end
   tested** — `platform/backend/app/routers/endpoint.py` gained
   `@router.websocket("/ws")` (full path `/api/endpoint/ws`), and
   `endpoint_control.py` gained the in-process connection registry
   (`register_connection`/`unregister_connection`/`is_connected`/
   `connected_serials` — a plain `dict[str, WebSocket]`, safe because
   `platform/backend/Dockerfile`'s CMD is bare `uvicorn app.main:app`
   with no `--workers`, confirmed still true) plus `push_export_request()`
   and a new alert function, `fire_install_activity_alert()`. Message
   protocol, as actually implemented:
   - Auth is the query-param static secret only (`?serial=...&token=...`)
     — a background dashboard process has no browser session/Bearer
     token to present. A bad token or unknown serial closes the socket
     immediately (`4401`/`4404`).
   - On connect: stamps `EndpointDeviceStatus.last_seen_at` (kept as a
     passive last-seen audit trail, see below) and immediately pushes any
     already-PENDING `EndpointLogExport` for that asset — this, not a
     poll loop, is what makes "catch up after being offline" work.
   - Device → server: `export_result` (`{exportId, csv}` or `{exportId,
     error}`), `install_activity` (`{added, removed}` — the dashboard's
     own Pause Review diff), `ping` (replied `pong`).
   - Server → device: `export_request` (`{exportId, dateFrom, dateTo}`),
     pushed either immediately on connect (pending export) or the moment
     a Manager requests one while the device is already connected.
3. **Dropped the `asyncio.Future`/await-for-reply design** that the
   "concrete shape" section below had sketched for
   `settings_endpoint_request_export()` — building the "must not block
   navigation" UI/UX requirement (also below) made it clear that design
   was self-contradictory: awaiting the device's reply *inside* the HTTP
   handler, even on a background asyncio Future, still makes that HTTP
   response (and therefore the browser tab, for a normal `fetch` await)
   wait up to the timeout. The route that actually shipped is simpler and
   correct instead: `POST /settings/endpoint/request-export` creates the
   `EndpointLogExport` row, pushes it immediately if the device is
   connected (fire-and-forget from the route's own point of view), and
   returns right away with `{ok, exportId, connected}` — no waiting, no
   `asyncio.Future`/`_pending_export_replies` map. The websocket handler
   updates the DB row the moment `export_result` actually arrives,
   *independent* of whether any HTTP request is still around to care. A
   new `GET /settings/endpoint/export/{export_id}/status` route lets the
   browser poll for that completion instead.
4. **"Online" is now genuinely live, not a last-poll timestamp** — both
   `endpoint_control_list()` and `endpoint_control_detail()` in `web.py`
   now compute the online badge via `endpoint_control.is_connected(asset
   .serial_number)`. Resolves the "retire vs. keep `EndpointDeviceStatus`"
   open question from before: **kept**, as a passive last-seen audit
   trail (`touch_device_status()` still stamps it on every connect), just
   no longer what drives the badge. `/endpoint-control`'s list page needed
   no progress UI at all for this, as predicted — it's a plain "รีเฟรช"
   link, since a reload already reflects live registry state.
5. **`endpoint_control_detail.html`'s export-request form is now
   `fetch`-driven with a simulated progress bar** — posts via `fetch`
   (not a normal form submit, so the tab is never frozen), then polls the
   new status route every 1.5s, filling toward 90% and jumping to 100% on
   completion (same "no real byte-level progress exists, so simulate and
   snap to 100%" pattern the PowerShell collector's item 4/8 progress
   bars already use). Gives up animating after a 20s window if the device
   hasn't replied yet — the export itself stays PENDING regardless (untouched,
   not cancelled) and will complete automatically the moment that device
   next connects, same as if the admin had simply navigated away.
6. **New `WebNotificationKind.ENDPOINT_INSTALL_ACTIVITY`** +
   `endpoint_control.fire_install_activity_alert(db, asset, added,
   removed)` — fired from the websocket handler's `install_activity`
   branch. Same Manager-only / `notifyEnabled` gate as `fire_block_alert()`,
   but a **separate** notification kind (this is a diff report, not a
   single blocked attempt) and explicitly no-ops on an empty diff (the
   "just turned protection on" report carries no diff at all — see next
   point).
7. **Dashboard-side (`client/dashboard/`), new
   `src/main/endpointBridge/{endpointBridgeConfig.ts,endpointBridge.ts}`**:
   - `EndpointBridgeConfigService` — same "plain JSON file under
     `app.getPath('userData')`, live-editable, no reinstall" pattern as
     `appSettings.ts` (see "UI redesign" → design-system precedent
     elsewhere in this file, and Phase 2's own `AppSettingsService`).
     Resolves the "where does config live" open question: **runtime file,
     not a build-time bake** — this dashboard has no per-org build
     pipeline the way the PowerShell collector's `client/config.json`
     does, so baking it in wasn't actually available as an option. Empty
     by default (`apiBaseUrl: '', apiToken: ''`) — the bridge is inert
     until an admin fills this in.
   - `EndpointBridge` — the actual persistent client, using the `ws`
     npm package (added as a real dependency, `^8.18.0`, plus
     `@types/ws` — Electron 31's bundled Node has no stable global
     `WebSocket` client). Exponential-backoff reconnect (3s doubling to a
     60s ceiling) and a 25s keepalive `ping`. Device identity reuses
     `systemInfoService.getHardwareInfo().serialNumber` — no new WMI
     call. `reportInstallActivity(added, removed)` is the one method
     `main/index.ts` calls into; everything else (connect lifecycle,
     `export_request` → CSV reply) is internal.
   - Export replies are built from `monitoringService.getEventsInRange()`
     + `eventsToCsv()` — **all** LogStore categories (app-session, system,
     process-blocked, file-opened, USB), not just process-blocked events,
     per the redesign's own instruction. This is simpler than the
     reverted `EndpointNetworkWorker.cs`'s two-section CSV (which had to
     stitch together two separate `.jsonl` files) precisely because
     `LogStore` already unifies every category in one place.
   - Wired into `main/index.ts`: starts/stops alongside
     `monitoringService`/`processControlService`/`usbControlService`.
     `processControlService.onPauseReviewReady` now also calls
     `endpointBridge.reportInstallActivity(diff.added, diff.removed)`
     (the real, possibly-non-empty diff). The `processControl:enable`
     IPC handler checks `processControlService.getStatus().rules.enabled`
     **before** calling `.enable()` and, only on a genuine
     disabled→enabled transition, reports an *empty*-diff
     `install_activity` right there — deliberately **not** wired via a
     generic `onStatusChanged` listener, because `resumeNow()`/
     `resumeFromPause()` also flip `rules.enabled` true and already
     report their own (possibly real) diff via `onPauseReviewReady`; a
     generic edge-trigger would have double-reported that same
     transition.
   - A "Central server" card was added to the dashboard's own
     `SettingsPage.tsx` (apiBaseUrl + apiToken, same save-card shape as
     the Displayed Name card right above it) so this is actually
     configurable without editing a JSON file by hand. New i18n keys in
     both `en.json`/`th.json`. `npm run typecheck` and `npm run build`
     both pass clean.
8. **`/api/endpoint/rules`, `/api/endpoint/alert`, `/api/endpoint/log-upload`
   (the original REST routes) were left in place, not deleted.** Nothing
   currently calls them — `process-control-service`'s `Worker.cs` still
   has zero network code by design (stays purely local; see the
   architecture pivot below) — but deleting working code on a guess about
   future need wasn't judged worth the risk this session. Revisit only as
   part of the Phase 4 Settings-tab simplification below, not casually.

**A real bug was caught by writing the end-to-end test, not by code
review** — same lesson the 2026-08-19 checkpoint already learned once for
a different mistake (missing `db.commit()`): the first draft of the
websocket handler carried the loaded `Asset` ORM object itself across
every subsequent `with SessionLocal() as db:` block for the connection's
entire lifetime (which can be hours). `fire_install_activity_alert()`
accesses `asset.employee` — a lazy-loaded relationship — and the
`Asset` was detached the instant the `with` block that first loaded it
exited, so this would have raised `DetachedInstanceError` the first time
a real `install_activity` message arrived on a connection that had been
open for more than one `with` block. Fixed by carrying only `asset_id`
(a plain int, safe across sessions) for the life of the connection and
re-querying a fresh `Asset` inside the one short-lived session block that
actually needs `.employee` (`db.get(Asset, asset_id)` right there, not a
detached reference from connect time).

**Tested**: end-to-end via `fastapi.testclient.TestClient` against a real
temp SQLite DB (same convention the 2026-08-19 checkpoint set) — bad
token / unknown serial both close the socket; a valid connect registers
in `is_connected()`; `ping`/`pong`; an `install_activity` message with a
real diff fans out one `Notification` per active supervisor (correctly
zero for an empty diff); disconnect unregisters; an export requested
while the device is offline stays `pending` and is pushed the instant
that device's next connection arrives; an export requested while already
connected pushes immediately. All passed. **Not tested**: the actual
Electron dashboard's `ws` client against a real backend (only `tsc`
`--noEmit` and a full `electron-vite build` were run — both clean, which
confirms every import/type resolves and the bundle produces output, not
that a real connection round-trips) — confirm the full loop (dashboard
launches → connects → shows up in `/endpoint-control` as online → a
requested export completes) on a real machine with a real
`apiBaseUrl`/`apiToken` configured before relying on this.

### Phase 4 (2026-08-29, same day) — Settings tab simplified, done

Done as its own follow-up in the same session, once Phase 3 above had
already shipped and been tested. Implements exactly what the "Not yet
built" list right below used to say, and **does** decide the
`/api/endpoint/rules` question it deferred: deleted.

- **`endpoint_control.py`'s `get_rules()`/`set_rules()`/`DEFAULT_RULES`/
  `KEY_RULES` are gone entirely** — replaced with two flat functions,
  `notify_enabled(db)` / `set_notify_enabled(db, enabled)`, storing a
  plain `"1"`/`"0"` string under a new `Setting` key
  (`endpoint_notify_enabled`), the same style as the sibling
  `get_export_ttl_hours()`/`set_export_ttl_hours()` right next to them —
  not a JSON blob for a single boolean. Confirmed via grep before
  removing anything that `rules["enabled"]` (the org-wide enforcement
  toggle) and `trustedFolders`/`blockedFilenames`/`commandPatterns` were
  read by **nothing** except the settings-tab UI and the now-deleted
  `GET /api/endpoint/rules` route — no enforcement logic anywhere
  (dashboard-side or Worker.cs) ever consulted the central copy, which is
  exactly what "no longer authoritative anywhere" meant. `fire_block_alert()`
  and `fire_install_activity_alert()` both switched from
  `get_rules(db).get("notifyEnabled", True)` to `notify_enabled(db)`.
- **`GET /api/endpoint/rules` deleted from `routers/endpoint.py`** — the
  poll-based rules/pending-export discovery route, fully superseded by
  `/ws`'s on-connect push (see the Phase 3 checkpoint above). `/alert`
  and `/log-upload` were **not** touched — left in place for the same
  reason documented at Phase 3 (a plausible future tier-2 real-time block
  alert from `Worker.cs`, a genuinely different concern from `/ws`'s
  `install_activity` diff), not an oversight.
- **`POST /settings/endpoint/rules` renamed to `POST
  /settings/endpoint/notify`** and trimmed to a single `notify_enabled`
  form field (was `enabled`/`notify_enabled`/`trusted_folders`/
  `blocked_filenames`/`command_patterns`). `settings.html`'s Endpoint
  Control tab lost the entire "กฎการบล็อกการติดตั้งโปรแกรม" card's
  enabled-toggle + three textareas, replaced by one smaller "การแจ้งเตือน"
  card holding just the notify switch, with a one-line note that block
  rules now live on each device's own dashboard. The "อายุไฟล์ที่ดึงมา"
  (export TTL) card is untouched.
- **`_settings_page_ctx()`'s `endpoint_ctx` trimmed** to
  `endpoint_notify_enabled` + `endpoint_export_ttl_hours` only.
- **End-to-end tested** via `TestClient` against a real temp SQLite DB:
  `GET /api/endpoint/rules` now 404s; `/settings?tab=endpoint` renders
  with the old `enabled`/`trusted_folders` fields verifiably absent from
  the HTML; `POST /settings/endpoint/notify` flips `notify_enabled(db)`
  both directions; the old `POST /settings/endpoint/rules` path 404s. Also
  re-ran the full Phase 3 websocket smoke test unchanged as a regression
  check (bad token/unknown serial reject, connect/registry, ping-pong,
  install_activity notification fan-out, offline/online export flow) —
  all still passed, confirming this refactor didn't disturb Phase 3.

### Per-device enforcement status (2026-08-29, same day) — read-only, done

Confirmed with the user explicitly: the central backend gets **read-only
visibility** into each device's local Process Control on/off state, not
remote control — Phase 3's local-primary pivot already made each device's
own dashboard the sole place enforcement is actually toggled, and that
stays true. This only adds *reporting*.

- **`EndpointDeviceStatus` gained a new nullable column,
  `process_control_enabled`** (`Boolean`, `None` = "never reported").
  Needs a real `ALTER TABLE` on any deployment that already has this
  table from before this column existed (see the DB migration note next
  to the model) — unlike the table itself, `create_all()` won't add a
  missing column to an existing table.
- **New websocket message, device → server: `{"type": "status",
  "enabled": bool}`** — handled in `routers/endpoint.py`'s `/ws` handler
  by calling the new `endpoint_control.set_enforcement_status(db,
  asset_id, enabled)`. Never writes anything back to the device; purely
  records what it reported.
- **`endpoint_control.device_statuses()` now returns the whole
  `EndpointDeviceStatus` row** per asset id instead of just
  `last_seen_at` — both call sites in `web.py`
  (`endpoint_control_list()`/`endpoint_control_detail()`) updated to read
  `.last_seen_at`/`.process_control_enabled` off it.
- **UI**: `/endpoint-control`'s device cards and `/endpoint-control/{id}`'s
  status card both show a three-state badge — "เปิดการป้องกัน" (green),
  "ปิดการป้องกัน" (red), or "ยังไม่มีรายงาน"/"ยังไม่มีรายงาน" (grey, `None`)
  — with a one-line note on the detail page that this is status *only*,
  control still lives on the device's own dashboard.
- **Dashboard-side**: `EndpointBridge.reportEnforcementStatus(enabled)`
  is called from `main/index.ts`'s existing
  `processControlService.onStatusChanged` listener for live updates, and
  the constructor also takes a `getEnforcementStatus: () => boolean`
  getter (`() => processControlService.getStatus().rules.enabled`) that
  fires once on every successful `ws.on('open')` — so a fresh or
  reconnected connection always reports current truth immediately,
  without needing a message queue for anything sent while disconnected
  (same "best-effort, no queue" philosophy as `reportInstallActivity()`).
- **Tested** via `TestClient` against a real temp SQLite DB: a `status`
  message updates `device_statuses()`'s returned row correctly in both
  directions (True/False), and both `/endpoint-control` and
  `/endpoint-control/{id}` render the correct badge text after each. All
  passed. `npm run typecheck` on the dashboard also passed clean after
  the `EndpointBridge` constructor signature change.

### Phase 5 (2026-08-29, same day) — bundled installer, done

Confirmed with the user explicitly (this was flagged as a real
architectural fork, not a "sensible default" call): **one combined Inno
Setup installer**, exactly as this file's own Phase 5 description said —
not two separate installers coordinated some other way. This is a real,
deliberate reversal of the collector's previous portable/no-admin/USB
distribution model, not an oversight — see "Common tasks" above for the
full new build sequence and the two reversed decisions it documents.

- **`client/installer.iss` rewritten** to bundle all three components:
  the collector at `{app}\ITAssetSync.exe` (root, unchanged relative
  position — its session-cache-next-to-the-exe logic and baked-in icon
  don't care about the parent folder), the dashboard's unpacked Electron
  build at `{app}\Dashboard\*`, and process-control-service's publish
  output at `{app}\Service\*`. `AppId` kept **unchanged** from the
  collector-only version (`{{704978EA-2B8A-4DB4-A4E4-7E190F1C866D}`) so
  Windows' installer registry still recognizes this as an upgrade of the
  same product, not a fresh install alongside an old one.
- **Service registration** (`sc.exe create`/`description`/`sdset`/
  `failure`/`failureflag`/`start` in `[Run]`, stop+delete in
  `[UninstallRun]`) copied verbatim from the already-proven pattern in
  `client/dashboard/installer/installer.iss` (kept as its own separate,
  standalone installer for anyone who wants just the dashboard+service
  without the collector — not deleted).
- **Running-app protection, for both apps, not just the dashboard**:
  `IsCollectorRunning()` uses Inno's built-in `CheckForMutexes()` against
  the collector's own `Global\ITAssetSync_SingleInstance` named Mutex
  (see ITAssetSync.ps1's "Single-instance guard") — no CLI flag needed
  for this one, unlike the dashboard, whose single-instance guard is
  Electron's `requestSingleInstanceLock()`, not a raw kernel Mutex Inno
  could check directly, so it still goes through its existing hidden
  `--is-another-instance-running` flag. Both checks run before install
  (`PrepareToInstall`) and before uninstall (`InitializeUninstall`), via
  one shared `WaitUntilAppsClosed()` retry/cancel loop — explicit
  `CheckForMutexes()` calls at both points rather than relying on the
  `[Setup] AppMutex` directive (which some Inno versions only check at
  install time, not uninstall) for the collector side.
  Uninstall stays password-gated the same way the standalone dashboard
  installer already did (unchanged verify-password-file flow via the
  dashboard's own `--check-uninstall-password-required`/
  `--verify-uninstall-password-file` flags), just repointed at
  `{app}\Dashboard\Endpoint Smart Guard.exe`. The collector has no
  equivalent password concept, so only the dashboard gates uninstall.
- **`PrivilegesRequired=admin`**, `DefaultDirName={autopf}\ITAssetSync`
  (was `lowest` / `{localappdata}\Programs\ITAssetSync`).
  `AllowRootDirectory=yes` removed (installing a service to a USB root
  makes no sense). `[Tasks] desktopicon` is back, covering both apps —
  removed at the collector's own request when it was portable-only, but
  that reasoning doesn't apply to a fixed Program-Files install.
- **Verified by actually compiling it**, not just review: built all
  three components for real on this machine (`build.ps1`; `npm run
  dist:win` in `client/dashboard`, which had already produced
  `dist\win-unpacked\Endpoint Smart Guard.exe` from an earlier session;
  `dotnet publish -c Release -r win-x64 --self-contained false` in
  `client/process-control-service`, freshly run this session) and ran
  the real `ISCC.exe` against the rewritten script — compiled clean,
  produced a real `client\output\ITAssetSync-Setup-v5.0.exe`.

### Collector dropped from the bundle (2026-08-29, same day, later)

**Real install, done for the first time** (the "not run" gap the Phase 5
write-up above flagged) surfaced a real, confirmed UX bug: the finish
page showed two separate "Launch X" checkboxes — "Launch IT Asset Sync"
(the collector) and "Launch Endpoint Smart Guard" — with two separate
desktop icons to match. Explicit user decision once this was seen for
real: **drop the collector from the bundled installer entirely.** By the
time Phase 5 was originally built, the collector still had unique
functionality (Windows Config) the dashboard couldn't yet replace, which
justified installing it as a genuine second program. Phase 2 (Windows
Setting, deep-links) closed that gap in a later session, so keeping it
as a co-equal, separately-launched program stopped making sense the
moment "one program" was actually true — the two-icon finish page was
simply the first place that became visible.

- **`client/installer.iss`**: the collector's `[Files]` entry, both its
  `[Icons]` (Start Menu + desktop), and its `[Run]` "Launch" line are all
  gone. `UninstallDisplayIcon` repointed from the (no-longer-installed)
  collector exe to the dashboard exe.
- **`MyCollectorExeName`/`MyCollectorMutex` are kept, not deleted** —
  purely for **upgrade cleanup**: a machine that installed an *older*
  version of this same installer (same `AppId`, so Inno treats a
  same-machine re-run as an upgrade, not a fresh install) may still have
  a leftover `ITAssetSync.exe` + its shortcuts on disk, which Inno does
  **not** remove automatically just because the new script no longer
  declares them. A new `[InstallDelete]` block removes the leftover exe
  and both shortcut files; `IsCollectorRunning()`'s mutex check (still
  called from `WaitUntilAppsClosed()`) guards against trying to delete a
  copy that's still actively running — on a machine that never had the
  collector this whole path is a no-op (the mutex never exists).
- **The raw collector is unaffected** — `ITAssetSync.ps1`/
  `ITAssetSync.exe` still build and work exactly as before via
  `client\build.ps1`; this was only ever about the *combined* installer
  no longer treating it as a second first-class program. An org that
  wants only the collector, with no interest in Endpoint Control at all,
  still gets it standalone the same way as always.
- **`AppVersion` bumped 5.0 → 5.1** for this bundle — no automatic link
  to any other component's own version number (collector, dashboard
  `package.json`, or the service's `.csproj`); bump it by hand on every
  real change to what this installer does.
- **Verified by actually recompiling** (`ISCC.exe` against the edited
  script) — compiled clean, produced
  `client\output\ITAssetSync-Setup-v5.1.exe`. **Still not run**: a real
  install/uninstall pass of *this* version, or the upgrade-over-an-
  existing-install path the new `[InstallDelete]` block specifically
  exists for — confirm both on a disposable/VM machine before relying on
  this, same caveat Phase 5 already carried forward.
- **Unrelated build-environment note, worth remembering for any future
  `npm run dist:win`**: `electron-builder --win --dir` still tries to
  download and extract a macOS code-signing bundle (`winCodeSign`) even
  for a Windows-only, unsigned build, and extracting it fails in this
  sandbox with "Cannot create symbolic link: A required privilege is not
  held by the client" (no `SeCreateSymbolicLinkPrivilege` / Developer
  Mode / admin available here) — confirmed via the local
  `electron-builder` cache showing **hundreds** of failed
  download-and-retry attempts going back months, so this has silently
  never worked in this sandbox on its own before. Neither
  `CSC_IDENTITY_AUTO_DISCOVERY=false` nor
  `--config.win.verifyUpdateCodeSignature=false` avoid the download.
  **Workaround that unblocked this session**: manually extract one of
  the already-downloaded `.7z` copies with `7za.exe x ... -xr!darwin`
  (the actually-needed Windows tooling, `rcedit-x64.exe`/`rcedit-ia32.exe`
  plus the `windows-*`/`openssl-ia32`/`linux`/`appxAssets` folders, is
  unrelated to the two broken `darwin/*` symlinks and extracts cleanly on
  its own) into
  `%LOCALAPPDATA%\electron-builder\Cache\winCodeSign\winCodeSign-2.6.0`
  (the stable, version-named final path electron-builder expects — every
  failed attempt instead extracts to a throwaway random-numbered temp
  folder and never reaches this rename-on-success step) — once that
  directory exists, electron-builder recognizes the cache as already
  populated and skips downloading/extracting again entirely.

**Not yet built:** nothing outstanding from this file's own Endpoint
Control plan — Phases 3, 4, 5, and the per-device status flag are all
done as of this session. Only genuinely open items are the two "not
tested" gaps flagged above (a real install/uninstall pass, and real
different-DPI/real-machine verification of the dashboard's websocket
client) — both need a disposable/VM machine this session didn't have.

### Real user report (2026-09-07): "Process Control" shows "service isn't running" even after Run as Administrator

**Reported by the user**, screenshot attached: enabled the app, went to
Process Control, saw "The ITAssetSyncProcessControl background service
isn't running - reinstall or restart it to use this feature" despite
having run the program elevated (Run as Administrator).

**Not a code bug — confirmed by directly checking this machine**:
`sc.exe query ITAssetSyncProcessControl` returned "the specified service
does not exist as an installed service." **Running `Endpoint Smart
Guard.exe` (even elevated) never installs or starts the
`ITAssetSyncProcessControl` Windows Service** — there is no service-
installation code anywhere in the dashboard's main process (confirmed via
grep: no `sc.exe`/`ServiceController` calls in `src/main`). The service
is registered in exactly one place: `client/installer.iss`'s `[Run]`
section (`sc.exe create`/`description`/`sdset`/`failure`/`failureflag`/
`start`), which only runs as part of the full Inno Setup installer
(`ITAssetSync-Setup-v5.x.exe`). Elevating the dashboard exe by hand
elevates *that process only* — it has no effect on whether the separate
LocalSystem service exists. `ProcessControlService.pollHeartbeat()`
(`processControlService.ts`) correctly reports `'failed'` whenever
`%ProgramData%\ITAssetSync\ProcessControl\heartbeat.json` is missing or
stale, which is exactly what happens when the service was never
installed at all — this is the UI doing its job, not malfunctioning.

**Fix for the user**: either (1) run the actual compiled installer
(`ITAssetSync-Setup-v5.3.exe`, built from `client/installer.iss` — see
its own "Common tasks" build sequence), which registers and starts the
service automatically, or (2) for quick dev/test purposes only, run
`client\process-control-service\install-service.ps1` as Administrator —
it publishes (if needed) and registers+starts the service directly
without going through the full installer.

**Secondary risk found the same day, then fixed on explicit user request
("file size doesn't matter, I want it to install once with everything
included")**: `process-control-service` used to be published with
`--self-contained false`, meaning the target machine had to already have
the .NET 9 Runtime installed or the service would fail to start (same
"service isn't running" symptom, just with the service actually
registered this time) — `installer.iss` never checked for or bundled
that runtime. **Fixed**: `ProcessControlService.csproj` now sets
`<RuntimeIdentifier>win-x64</RuntimeIdentifier>` +
`<SelfContained>true</SelfContained>` as project defaults (so even a
bare `dotnet publish -c Release` with no `-r`/`--self-contained` flags
still produces a self-contained build, not just whatever the command
line happens to say), and every documented publish command
(`install-service.ps1`, `installer.iss`'s own header comment, "Common
tasks" below) was updated from `--self-contained false` to `true`.
Deliberately **not** `PublishTrimmed` — this service uses WMI/
`System.Management` and reflection-adjacent hosting/logging code that
trimming's static analysis can silently break, and the user asked for
reliability over a smaller file, not the reverse. Output folder shape is
unchanged (`bin\Release\net9.0-windows\win-x64\publish\`, just now with
the runtime's own DLLs alongside the app's), so `installer.iss`'s
`Source: "{#MyServiceSourceDir}\*"` needed no path change.

**Tested**: re-published (`dotnet publish -c Release -r win-x64
--self-contained true`) — publish output size confirmed jumped from
~1.2MB (framework-dependent) to real self-contained-sized output
carrying the .NET runtime DLLs (`coreclr.dll`, `System.Private.CoreLib.dll`,
etc. — absent from the old framework-dependent publish, present now); a
fresh `ISCC.exe client\installer.iss` compile succeeded with the larger
service payload folded in. **Not tested**: installing on a genuinely
.NET-runtime-free machine (this dev box already has .NET 9 installed, so
it can't by itself prove the dependency is actually gone) — the file-size
jump is the closest available confirmation this session that a real
runtime got bundled in, not just a config comment.

### Real production bug (2026-08-31): elevated post-install launch broke reopening the dashboard

**Reported by the user, on the real install/uninstall pass the checkpoint
above flagged as still needed**: checked "Launch Endpoint Smart Guard" on
the installer's finish page, the dashboard opened and worked fine. Closed
it (which — by this app's own design — hides it to the tray rather than
quitting; see `main/index.ts`'s `performCloseToTray()`). Double-clicking
the Desktop icon to reopen it afterward did **nothing visible** — no
window, no error — while Task Manager still showed 3 `Endpoint Smart
Guard` processes running.

**Root cause**: `installer.iss` has `PrivilegesRequired=admin` (needed to
register the `ITAssetSyncProcessControl` Windows Service), and every
`[Run]` line — including the `Description: "Launch {#MyDashboardName}"`
post-install line — inherits that elevation by default. So the *first*
launch (right after install) ran the dashboard at **admin/elevated**
integrity level. Every *later* launch (double-clicking the Desktop/Start
Menu shortcut) runs at normal, non-elevated integrity. Electron's
`app.requestSingleInstanceLock()`/`'second-instance'` mechanism uses an
OS-level IPC channel to notify the already-running instance — and
Windows' UIPI (User Interface Privilege Isolation) blocks a
lower-integrity process from reaching a higher-integrity one over that
channel. The result: the new (unprivileged) launch attempt can't
successfully signal the still-running (elevated, hidden-to-tray)
instance, so nothing visibly happens, while the original process — never
actually quit, just hidden — keeps running exactly as Task Manager showed.

**Fixed**: added Inno Setup 6's `runasoriginaluser` flag to the
post-install "Launch" `[Run]` line in **both** `client\installer.iss`
(the bundled installer) and `client\dashboard\installer\installer.iss`
(the standalone dashboard-only installer — same `PrivilegesRequired=admin`
+ same missing flag, same latent bug, fixed as a precaution even though
this session's repro was only against the bundled one). This flag makes
that one line run with the original, non-elevated logged-on user's token
instead of inheriting the installer's elevation — so the first launch
after install has the exact same privilege level as every subsequent
double-click, and the single-instance IPC channel never crosses a UIPI
boundary. The `sc.exe` lines above it are untouched and still need to run
elevated (service registration genuinely requires admin).

**Also fixed while tracing this** (found, not the root cause, but a real
bug in the same file): `main/index.ts`'s `before-quit` handler cleared
`statusPollTimer` but never `idleLockTimer` — the latter's `setInterval`
was created in `app.whenReady()` and had no corresponding
`clearInterval()` anywhere. Electron's `app.quit()` force-terminates the
process regardless (so this wasn't why the process kept running), but
it's a genuine leftover-timer leak worth closing now that it was found —
added `if (idleLockTimer) clearInterval(idleLockTimer)` alongside the
existing `statusPollTimer` clear.

**Not yet tested against a real install**: `npm run typecheck` passes
clean on the `main/index.ts` change; the `.iss` flag change needs a real
recompile + install/uninstall pass (checked "Launch", closed to tray,
double-clicked to reopen) to confirm the fix actually resolves the
symptom — same "no disposable/VM machine this session" limitation as
every other real-install gap already flagged in this section.

### Real production report (2026-08-31, same day): System Info's owner section showed a useless "try again" error

**Reported by the user**, right after the fix above: with a real Api Key
file imported (Central server URL showing correctly in Settings), the
System Info page's hardware card rendered fine (confirming the
2026-08-31 `serverState` split above is working correctly) but the owner
section showed only "Owner information unavailable / Something went
wrong. Please try again." — no actionable information.

**Root cause, by elimination, not by inspecting the live server (no
access to it from this session)**: `getOptions()`/`getAsset()` only have
one realistic failure path once past the network/RSA-authenticity layer
(which would have shown the distinct `serverUnreachable` message instead)
— `legacy.exec_endpoint()`'s own token check, which returns exactly
`{"ok": false, "error": "Unauthorized"}` with no `message` field.
`AssetSyncPage.tsx`'s `resolveErrorMessage()` had no case for that raw
backend error string, so it fell into the generic bucket. The most likely
real-world trigger: the shared Api Key was regenerated (see "Endpoint
Smart Guard device enrollment: 'Generate Api Key'" — regenerating
invalidates the previous value everywhere, immediately, by design) after
this particular device's file was created/imported, or this device
imported a file that was already stale by the time it got here.

**Fixed**: added an explicit `error === 'Unauthorized'` case to
`resolveErrorMessage()` mapping to a new, actionable
`assetSync.errors.unauthorized` string ("this device's Api Key isn't
valid anymore — ask an IT Manager to generate a new one and import the
file again") in both locales, instead of the content-free generic
fallback. This doesn't fix the underlying token mismatch (that's a
config/process issue — regenerate + redistribute the `.itkey`, per
"Endpoint Smart Guard device enrollment"), but it means the next time
this happens the device tells the technician exactly what to do without
needing to escalate to figure out why.

**Verified**: `npm run typecheck` passes clean. Not verified against a
real "Unauthorized" response from a live backend (no access to the
production server or its currently-active Api Key from this session) —
the mapping is derived from reading `legacy.exec_endpoint()`'s source
directly, not from reproducing the error live.

### Status checkpoint (2026-08-26) — architecture pivot, read this first

**Supersedes the plan implied by the 2026-08-19 checkpoint below** (that
checkpoint's own "Done this session" log is still accurate history — only
the forward plan changed, not what already shipped). Session prompted by
the user wanting to stop maintaining two diverging copies of the
install-blocking engine: a separate personal project, **BrokenHart**
(product name "Endpoint Guard" — Electron/React local dashboard +
`.NET` Windows Service), had moved substantially ahead of the minimal
single-file port that was in `client/process-control-service/`. Decisions
below were confirmed explicitly with the user (via clarifying questions,
not assumed):

- **Rules authority flips to local-primary.** Each employee machine's own
  dashboard (see below) is now the source of truth for *that machine's*
  block rules — not the central FastAPI backend. This is a real reversal
  of the model the 2026-08-19 checkpoint was built against (org-wide rules
  set by a Manager in Settings, pushed to every device). The central
  backend's job stays exactly what's already shipped and does **not**
  change: aggregate block alerts to Managers (`fire_block_alert()` →
  `WebNotificationKind.ENDPOINT_BLOCKED`), and serve on-demand log pulls
  (`/endpoint-control` pages). It stops being a rules *source*.
- **A full local admin dashboard installs on every employee machine** —
  not a central-IT-only tool. Password-locked (BrokenHart's existing lock
  screen + recovery-code design), Electron/React, talks to
  `process-control-service` purely through local files under
  `%ProgramData%\ITAssetSync\...` (rules.json / events.jsonl /
  heartbeat.json per subsystem) — no HTTP between the dashboard and the
  service itself.
- **Branding**: BrokenHart / "Endpoint Guard" → ITAssetSync throughout,
  same rename convention already applied to the service
  (`BrokenHartProcessControl` → `ITAssetSyncProcessControl`,
  `%ProgramData%\BrokenHart\` → `%ProgramData%\ITAssetSync\`). Applies
  equally to the not-yet-copied dashboard when that happens.
  **Donate feature is dropped entirely** — BrokenHart's `DonateButton.tsx`/
  `DonateModal.tsx` (support-the-developer QR code + easydonate.app link)
  has no place in this product; don't bring it over when the dashboard is
  copied in.
- **Distribution flips to installer-based.** This **reverses** the
  "ITAssetSync.exe itself is the only distributed artifact — explicit user
  decision (2026-07-30)" note under "Common tasks" below (portable-only,
  copy-to-USB) — that decision predates Endpoint Control existing at all.
  Registering a Windows Service needs admin/UAC at install time regardless
  of anything else, so portable-only stops being viable once this ships.
  `client/installer.iss` (at the time this was written, still
  optional/manual) was planned to become the primary distribution
  method, bundling ITAssetSync.exe + process-control-service + the
  dashboard in one Inno Setup package. **Done now** — see the "Phase 5"
  checkpoint further up this section; the "Common tasks" note has been
  rewritten to match.

**Done this session**: `client/process-control-service/` refreshed from
BrokenHart's current source (`Models.cs`, `Worker.cs`,
`SystemMonitorWorker.cs`, `UsbPolicyWorker.cs`, `Program.cs`,
`ProcessControlService.csproj`, `appsettings*.json`,
`Properties/launchSettings.json`), renamed throughout per the convention
above, confirmed `dotnet build` succeeds and zero `BrokenHart` references
remain outside `bin/`/`obj/`. This brought in real capability the old
single-file port never had:
- **Tamper-resistant trust tiers** in `Worker.cs`'s `Evaluate()`:
  `TrustedFolders`/`HiddenTrustedFolders` (folder-level), plus new
  `AllowedApplications` (admin-added, exact path or install-folder
  prefix) and `ApprovedApplications` (a snapshot of what the Windows
  uninstall registry already reported installed as of the last
  enable/resume — replaces trusting *any* pre-existing file by mtime,
  which the old design did). `ApprovedComponent` adds a size/mtime
  fingerprint check per discovered `.exe` inside an approved app's
  folder, so swapping an approved binary's *contents* at the same
  trusted path is still caught.
- **Real Win32 path resolution** (`QueryFullProcessImageName` via
  P/Invoke, 2 quick attempts) as the primary lookup, with the old
  WMI-based `Win32_Process` query kept only as a fallback — fixes a real
  production bug where 32-bit installers (K-Lite, Advanced IP Scanner)
  ran to completion because the WMI-only lookup lost the race against a
  self-extracting stub that hands off to a child process fast.
  Evaluation now also runs on `Task.Run` off the WMI event-delivery
  thread (a slow/failed lookup for one process used to backlog and
  starve every process-start event behind it) and kills the entire
  process tree (`Kill(entireProcessTree: true)`), with a
  `_recentlyBlockedPids` short-window cache so a child spawned by an
  already-blocked parent gets killed too even if the child's own
  path/command-line looks trusted in isolation.
- `SystemMonitorWorker` (suspend/resume + network-availability →
  `Monitoring\events.jsonl`) and `UsbPolicyWorker` (removable-storage
  Group-Policy-equivalent registry enforcement, allow/read-only/block/
  whitelist modes → `UsbControl\policy.json`/`heartbeat.json`) are new
  `BackgroundService`s, both registered in `Program.cs` alongside the
  existing `Worker`.
- A `debug.log` diagnostic (`DebugLog()` in `Worker.cs`) writes every
  block-evaluation decision to a plain-text file under the same
  ProcessControl ProgramData folder — marked `// TEMPORARY` upstream in
  BrokenHart, kept as-is since it's still useful and low-cost; don't
  strip it out without checking whether it's still earning its keep.

**Phase 2 — dashboard brought in + rebranded (done, separate session same
day).** `BrokenHart/dashboard` (Electron + React, electron-vite +
electron-builder) copied into `client/dashboard/` — `node_modules/`,
`dist/`, `out/` excluded and gitignored, everything else copied verbatim
except the specific touchpoints below. `npm install`, `npm run typecheck`,
and `npm run build` all pass clean; a full grep of `client/dashboard/` for
`BrokenHart`, `Endpoint Guard`, and `easydonate` returns nothing outside
`node_modules/`. `npm run dist:win` (electron-builder's own `--dir`
packaging step) fails in this dev sandbox on an unrelated, pre-existing
electron-builder quirk — it always tries to download+extract a macOS
code-signing bundle (`winCodeSign`) regardless of Windows-only targets,
and extracting it needs `SeCreateSymbolicLinkPrivilege` (Developer Mode or
admin) this shell doesn't have. BrokenHart's own CLAUDE.md already
documented electron-builder "frequently fails in the dev sandbox" for the
same reason — not a regression from this rename, and not something to fix
by editing project config.

- **Two-tier naming, a new decision this round** (confirmed with the
  user): the dashboard's **technical identity** — `package.json`
  name/author, `electron-builder.yml` `appId`/`productName`, the installer
  `AppId` GUID (freshly regenerated, never reuse BrokenHart's — it
  identifies a specific product to Windows' installer registry),
  `MyAppExeName`, `OutputBaseFilename`, `RunOnceId`s, and the
  uninstall-verify temp-file prefix — is fixed at **"Endpoint Smart
  Guard"** (`app.bitsoft.endpointsmartguard`, publisher `Bitsoft`) and can
  only change via a real reinstall on every machine. Separately, the
  **in-app displayed name** (window title, tray tooltip/menu, sidebar
  branding text, the lock-screen "`<name>` is locked" headline) is a
  **new, runtime-editable setting** — `src/main/appSettings.ts`
  (`AppSettingsService`, a plain JSON file under `app.getPath('userData')`,
  same tier as `lockManager.ts`'s state file, not `%ProgramData%\...` since
  it's a per-user cosmetic preference, not a contract with the Windows
  Service) — defaulting to `"Touch Me If You Can"`, editable any time from
  a new "ชื่อที่แสดง" field on `SettingsPage.tsx` with no reinstall needed.
  New IPC (`appSettings:get-display-name`/`set-display-name`, push event
  `appSettings:display-name-changed`) and a `useDisplayName()` renderer
  hook (`src/renderer/src/hooks/useDisplayName.ts`) wire the 4 render
  sites live. Long names ellipsis-truncate (Tailwind's `truncate` +
  `min-w-0` on the flex parent, a native `title=` attribute for the hover
  tooltip) rather than marquee/scroll — explicitly rejected as jank-prone,
  an accessibility problem, and resize-bug-prone.
- **ProgramData namespace stays `ITAssetSync`, unchanged** — the three
  files that share `%ProgramData%\...\{ProcessControl,Monitoring,
  UsbControl}\` with the Windows Service (`processControlService.ts`,
  `usbControlService.ts`, `systemMonitorRelay.ts`) keep the Phase 1 rename
  (`'BrokenHart'` → `'ITAssetSync'`) — this is the shared IPC contract
  with `client/process-control-service/`, not the dashboard's own product
  name, and must always match it regardless of what "Endpoint Smart
  Guard"/the display name are set to.
- **Donate feature removed**: `DonateButton.tsx`/`DonateModal.tsx` and the
  QR asset deleted outright; their 2 usages (`Topbar.tsx`,
  `SettingsPage.tsx`) removed; the `donate.*` i18n key block and
  `topbar.donate` dropped from both `en.json`/`th.json`. `SettingsPage.tsx`
  now ends with the new Displayed Name card in the space Donate used to
  occupy.
- Other renames along the way: `en.json`/`th.json`'s
  `usbControl.status.failed`/`processControl.status.failed` error strings
  (mention the Windows Service by name) → `ITAssetSyncProcessControl`;
  default export filenames in `main/index.ts`
  (`endpoint-guard-recovery-code.egrec` → `endpoint-smart-guard-recovery-
  code.esgrec`, `endpoint-guard-logs.*` → `endpoint-smart-guard-logs.*`,
  `endpoint-guard-approved-catalog.json` → `endpoint-smart-guard-approved-
  catalog.json`); `i18n/index.ts`'s `LANGUAGE_STORAGE_KEY` → the
  dashboard's own `'endpointsmartguard.language'`; the internal PowerShell-
  embedded C# helper class in `appUsageTracker.ts` → generic
  `AppForegroundWindow` (purely cosmetic, no external contract depends on
  the name); a handful of `processControlService.ts` prose comments that
  said "Endpoint Guard" reworded to "the dashboard" so they don't go stale
  again if the display name changes.
- **Not visually verified** — this session has no GUI display to launch
  `npm run dev` against and screenshot. `typecheck`/`build` passing
  confirms every import/JSX/module boundary resolves and the app bundles;
  it does not confirm the title/tray/sidebar actually render the display
  name correctly, that the Settings save round-trips, or that ellipsis
  truncation looks right in practice — do that on a real machine before
  considering Phase 2 fully done, not just code-complete.

**Phase 3, first attempt — SUPERSEDED, needs to be reverted next session.**
Built the same day as the write-up below, then reconsidered a few hours
later in a follow-up conversation: the user was worried that a LocalSystem
Windows Service silently making an outbound HTTP call every 30 seconds,
forever, is exactly the traffic *pattern* antivirus/EDR heuristics flag as
malware C2 beaconing — regardless of the payload being completely benign.
This is the same category of concern `Worker.cs`'s own top comment already
raises about looking like normal software rather than something suspicious
(there: avoiding a hidden elevated PowerShell process; here: avoiding
periodic unexplained outbound connections from a SYSTEM-privileged
service). The write-up immediately below is kept as an accurate record of
what was built and why at the time, but **do not treat it as current** —
see "Phase 3, redesigned" further below for the direction to actually
build next, and don't just re-enable this polling code as-is.

**Phase 3, first attempt (superseded) — device-to-backend networking.**
New `client/process-control-service/EndpointNetworkWorker.cs`, a
fourth `BackgroundService` registered alongside `Worker`/`UsbPolicyWorker`/
`SystemMonitorWorker` in `Program.cs` — deliberately **not** added as HTTP
calls inside `Worker.cs` itself, so a slow/unreachable backend can never
add latency to (or backlog) the latency-sensitive block-evaluation path
there. Coordination between the two workers is file-based, same as the
dashboard's existing coordination with `Worker.cs`: `EndpointNetworkWorker`
tails `ProcessControl\events.jsonl` for new blocked-process events rather
than `Worker.cs` calling out to it directly.

- **Config**: `Endpoint:ApiBaseUrl`/`Endpoint:ApiToken`, read via
  `IConfiguration` (ASP.NET Core's standard config system — `appsettings.
  json` + environment-specific overrides, already available for free since
  this is a `Host.CreateApplicationBuilder` app). The tracked
  `appsettings.json`/`appsettings.Development.json` ship both empty;
  real values belong in a new **`appsettings.Production.json`** (gitignored,
  same treatment as `client/config.json` — filled in on the build machine
  before `dotnet publish`, matches the Windows Service's actual default
  `DOTNET_ENVIRONMENT` once installed). Empty is a valid "not configured
  yet" state — the worker logs one warning and skips all network calls
  rather than crashing, so ProcessControl/UsbControl/SystemMonitor keep
  working locally on a machine whose networking hasn't been configured yet.
- **Auth**: `?token=<ApiToken>` query param on every request — the
  Phase A/legacy static-secret path (see "Authentication model"), not
  Bearer — a headless service has no user session to hold a JWT for.
- **Device identity**: `Win32_BIOS.SerialNumber` via WMI, queried lazily
  and cached (same "WMI might not be ready yet at boot, retry" shape as
  `Worker.cs`'s `TryStartWatcher()`) — the same `Asset.serial_number` key
  the PowerShell collector already upserts on, no new device-identity
  scheme introduced.
- **Alerts**: every 30s, reads any new lines appended to `ProcessControl\
  events.jsonl` since a persisted line-count cursor
  (`ProcessControl\alert-cursor.txt`) and `POST`s each to
  `/api/endpoint/alert`. Stops at the first failure in a batch and leaves
  the cursor unmoved, so a network blip retries the same events next
  cycle rather than dropping them.
- **`GET /api/endpoint/rules?serial=`** is polled purely for its heartbeat
  side effect (`touch_device_status` — the online/offline badge on
  `/endpoint-control`) and its `pendingExport` field — its `rules` field
  is deserialized (to keep the JSON parseable) but never read or enforced,
  since rules are local-primary now (this machine's own `rules.json`,
  edited via the dashboard, is the enforcement source of truth — see
  above). **Don't wire this worker up to enforce whatever `rules` returns.**
- **Log export**: on a `pendingExport`, builds a two-section CSV —
  `ProcessControl\events.jsonl` (blocked installs) first, then a
  blank-line-separated `## System Events` appendix from `Monitoring\
  events.jsonl` (suspend/resume/network, for context on whether the
  machine was even online during the requested range) — filtered to the
  requested `dateFrom`/`dateTo`, compared in **UTC** (no per-device
  timezone concept exists anywhere in this feature yet). `POST`s the
  result to `/api/endpoint/log-upload`; a CSV-build failure still reports
  an `error` back rather than leaving the export stuck pending forever.
  Tracks the last-uploaded export id in memory only (not persisted) — a
  service restart before the next `pendingExport` poll would re-upload
  once, harmless since the server just overwrites the same row.
- `dotnet build` confirmed clean (0 warnings/errors); a full grep for
  `BrokenHart` across `client/process-control-service/` still returns
  nothing outside `bin/`/`obj/`.
- **Not tested against a real backend** — no real `ApiBaseUrl`/`ApiToken`
  were configured or exercised this session (would need a live FastAPI
  instance + a real `Asset.serial_number` row to test against). Confirm
  the full round trip (block → alert appears on `/endpoint-control`;
  request a log export → CSV shows up) on a real deployment before
  relying on this.

**Phase 3, redesigned (design only — nothing built yet, read this before
touching any of Phase 3's code).** Reached after several rounds of
back-and-forth with the user clarifying what "pull activity logs" and
"send block/install data" should actually mean in practice. Three
requirements came out of that conversation, and they don't all fit the
polling design above at once:

1. **No continuous/real-time background network traffic from the
   machine at all** — the AV-suspicion concern above. Ruled out: any
   fixed-interval poll loop, however infrequent, if it's the *only*
   mechanism (the user was offered a slower-poll compromise — e.g. once
   every few minutes instead of every 30s — and explicitly turned it
   down in favor of the option below once the tradeoff was explained).
2. **Clicking "refresh" on `/endpoint-control` (the device list) should
   show which machines are online *right now*, not a stale
   last-poll timestamp** — and clicking into one specific device's
   detail page to request a log pull should feel close to instant, not
   "queued for whenever the device next happens to check in."
3. **Block/install reporting should not be a live stream of every
   single blocked attempt.** Instead: report once when Process Control
   is turned on ("lock" — confirmed with the user this means *enabling
   Process Control itself*, i.e. `processControl:enable`/the padlock
   icon — **not** the dashboard's own password Lock Now/Logout screen,
   a separate and unrelated concept in this codebase), then report again
   only once a full **disable-or-pause → [programs get installed while
   unprotected] → re-enable** cycle completes. The payload for that
   second report should be the **Pause Review diff** — the dashboard
   already computes exactly this (`processControlService.ts`'s
   `pauseSnapshot`/`checkPauseReview()`/`PauseReviewResult`, rendered in
   `PauseReviewModal.tsx` today purely for the local admin's own
   information) — added/removed installed programs across that window,
   not a raw list of every blocked-process event in between.

**Requirements 1 and 2 together only work with a persistent-but-quiet
connection, not polling — confirmed explicitly with the user after
walking through why:** a plain request/response HTTP call (however
infrequent) can only ever be *device-initiated* — a corporate employee
machine sits behind NAT/a firewall with no way for the FastAPI backend to
"call in" to it on demand, the same reason a phone with no number can't
receive incoming calls. The only way to get "the server can ask a specific
device something the instant an admin clicks a button" without the device
having to poll frequently is a connection the device opens **once** and
leaves sitting open (a WebSocket): near-silent while idle (occasional tiny
protocol-level keepalive pings only — the same pattern a browser tab with
a live chat widget, or Slack's desktop app, already uses everywhere
without tripping AV), but the server can push a message down it and get a
reply immediately whenever something actually needs to happen. The user
picked this over the simpler polling fallback once this was explained.

**This moves the persistent connection into the Electron dashboard
(`client/dashboard/`), not `client/process-control-service/` — a real
design decision with concrete reasons, not an arbitrary choice:**
- `PauseReviewResult` (requirement 3's actual payload) is computed
  **only** in the dashboard's `processControlService.ts` today — the
  Windows Service (`Worker.cs`) has no equivalent snapshot/diff logic at
  all and would have to duplicate it in C# for no reason.
- The dashboard's own `LogStore`/`MonitoringService`
  (`src/main/monitoring/logStore.ts`, `logExporter.ts`) already track
  the richer activity-log categories a Manager actually wants
  (app-session usage, files opened, USB device connect/disconnect,
  system events) — `LogsPage.tsx`'s own category list. The .NET
  service's plain `events.jsonl` files only ever covered blocked-installs
  and suspend/resume/network — noticeably thinner.
- A normal user-mode Electron app (runs only while someone is logged in,
  no elevated/SYSTEM privilege) holding one persistent outbound
  connection is a *smaller* AV red flag than the same pattern coming from
  a LocalSystem-privileged background service — the exact class of
  concern that started this redesign in the first place.
- **Consequence: `client/process-control-service/EndpointNetworkWorker.cs`
  and its `Program.cs`/`ProcessControlService.csproj`/
  `appsettings.json`/`appsettings.Development.json` wiring (the "Phase 3,
  first attempt" write-up above) need to be reverted** — the .NET service
  goes back to zero network code, exactly local enforcement
  (`Worker.cs`/`UsbPolicyWorker.cs`/`SystemMonitorWorker.cs`/`Models.cs`)
  the way Phase 1 left it. Do this cleanup **first**, before adding the
  dashboard-side client, so there's no dead/confusing duplicate
  networking code sitting in two places at once.

**Concrete shape agreed on so far** (still design, not implemented):
- **Backend**: a new `@router.websocket(...)` route in
  `routers/endpoint.py`, something like `/api/endpoint/ws`. Device
  connects with `?serial=...&token=...` on the handshake (WebSocket
  handshakes carry query params like any HTTP request) — same
  static-secret check as `require_device_auth()`, adapted to
  `websocket.close(code=...)` instead of raising `HTTPException` on a
  bad token. **Confirmed safe to use a plain in-process Python dict**
  (`{serial: WebSocket}`) as the connection registry, not
  Redis/pub-sub — `platform/backend/Dockerfile`'s `CMD` runs bare
  `uvicorn app.main:app` with no `--workers` flag, i.e. always exactly
  one process, so in-memory state can't get split across workers that
  can't see each other.
- **Online/offline becomes "is this serial currently in the connection
  registry," not `EndpointDeviceStatus.last_seen_at`/`ONLINE_THRESHOLD`**
  — accurate the instant `/endpoint-control`'s list page renders, no
  extra round-trip needed for the "refresh" click at all (loading the
  page already reflects live registry state). Open question for next
  session: retire `EndpointDeviceStatus`/`touch_device_status`/
  `is_online()` outright, or keep the table as a passive last-seen audit
  trail alongside the new live check — not decided yet.
- **On connect**, look up any PENDING `EndpointLogExport` for that
  asset (`endpoint_control.pending_export_for_asset()`, already exists)
  and immediately push an `export_request` message if one exists — this
  is what makes "catch up after being offline" work with *no* poll loop
  anywhere: a device that was asleep/offline when a Manager requested an
  export just picks it up the moment it reconnects on its own.
- **`settings_endpoint_request_export()` in `web.py` becomes `async
  def`** (FastAPI supports async and sync route handlers side by side
  freely — this is the only route in the whole app that would be async;
  its existing `db: Session = Depends(get_db)` sync dependency keeps
  working unchanged, FastAPI runs sync dependencies in a threadpool
  automatically even under an async route). Being async lets it directly
  `await` the connected device's reply via an `asyncio.Event`/`Future`
  living on the *same* event loop as the WebSocket handler — no
  cross-thread `run_coroutine_threadsafe` scheduling needed, since both
  sides are native coroutines here. Bounded timeout (e.g. 10-15s); on
  timeout (device not currently connected, or slow), fall back to
  today's behavior — leave the export PENDING, picked up automatically
  next time that device connects.
- **Message protocol** (plain JSON frames over the socket, not decided
  in full detail yet, rough shape so far):
  - Server → device: `{"type": "export_request", "exportId": <int>,
    "dateFrom": "...", "dateTo": "..."}`.
  - Device → server (reply): `{"type": "export_result", "exportId":
    <int>, "csv": "..."}` or `{..., "error": "..."}` — same
    `complete_export()`/`fail_export()` handling `routers/endpoint.py`'s
    old `POST /api/endpoint/log-upload` already had; whether the new
    WebSocket path reuses that HTTP route's logic as a plain function
    call or the HTTP route gets retired outright isn't decided yet.
  - Device → server (pushed anytime, unsolicited): something like
    `{"type": "install_activity", "addedApps": [...], "removedApps":
    [...]}` for requirement 3 above. **`endpoint_control.py` needs a new
    function for this** — `fire_block_alert()`'s existing shape is
    "one specific blocked process," not "a diff list of what changed";
    don't try to force this payload through the existing function
    unchanged.
- **Dashboard-side**: a new main-process module (no name decided yet,
  e.g. `src/main/endpointBridge.ts`) holding a persistent WebSocket
  client (Node's `ws` package — not a dependency yet, needs adding) with
  reconnect-with-backoff. Device identity: reuse
  `systemInfoService.ts`'s existing `getHardwareInfo().serialNumber`
  (already queries `Win32_BIOS.SerialNumber` via PowerShell) — no new
  WMI call needed, don't reinvent this. Sends the `install_activity`
  push from wherever `processControlService.ts`'s pause→resume
  transition already fires today. Replies to `export_request` by
  querying `LogStore`/`eventsToCsv()` across the requested date range
  and all categories, not just process-blocked events.
- **Open, unresolved for next session** (don't assume any of these are
  decided): exact reconnect/backoff timing and keepalive-ping interval
  for the dashboard's WebSocket client; where the dashboard's own
  `ApiBaseUrl`/`ApiToken` config lives (baked at build/install time like
  `client/config.json`, or a runtime-configured file under
  `app.getPath('userData')` — not chosen yet); the exact
  `fire_install_activity_alert()`-equivalent function's signature and
  notification wording in `endpoint_control.py`; whether the WebSocket
  endpoint needs any rate-limiting/abuse protection against a
  misbehaving or compromised device sending excessive messages.

**Phase 3, redesigned — UI/UX for the two `/endpoint-control` pages
(confirmed with the user, still not built).** Prompted by the user asking
how other RMM/EDR tools (TeamViewer, AnyDesk, ConnectWise, CrowdStrike,
SentinelOne, etc.) solve this — confirmed they all use the same
persistent-agent-connection model as the WebSocket design above (an
agent's "online" status is purely "is its connection currently registered
with the broker," never the server dialing back into the device), so this
design isn't a novel guess, it matches real precedent. Also confirmed no
extra tool/library is needed beyond FastAPI/Starlette's built-in WebSocket
support — a message broker (Redis/NATS pub-sub) would only become
necessary if the backend ever ran as more than one process/instance,
which it doesn't today (see the single-`uvicorn`-process note above).

- **`/endpoint-control` (device list) needs no loading/progress UI at
  all.** Since "online" is just an in-memory registry lookup (no per-device
  round trip), the page renders close to instantly on a plain reload — a
  simple "รีเฟรช" link/button is enough, don't build a progress bar for
  this page, it would be solving a delay that doesn't exist under this
  design.
- **`/endpoint-control/{asset_id}`'s "ขอดึงข้อมูล" (request export) button
  is where a progress indicator actually earns its place** — this is the
  one action that genuinely waits on a live device reply (up to the
  10-15s timeout mentioned above). Confirmed design: a percentage progress
  bar that fills as the request is in flight.
- **Must not block navigation while waiting** — this app is server-rendered
  Jinja + plain `<form>` POSTs everywhere else, but a normal form POST
  freezes the tab until the response comes back, which would prevent
  "leave this page while it's still loading" entirely. The request-export
  action needs to become **JavaScript-driven (`fetch`) instead of a normal
  form submit**: fire the request in the background, poll a small
  status/progress signal every 1-2s to animate the bar, and let the admin
  navigate to any other page immediately — when they come back to this
  device's detail page later, the completed (or still-pending) export
  just shows up in the existing exports history table as normal, no need
  to keep watching the bar to completion. Exact polling endpoint/shape
  not designed yet — likely a lightweight status check keyed by
  `exportId`, separate from the full page render.
- **Multiple Managers using this concurrently needs no extra work** —
  already covered by the existing per-`exportId` design: two Managers
  requesting a pull from the same device at the same moment each get
  their own `EndpointLogExport` row and their own awaited reply matched
  by `exportId`, so they can never cross-deliver to the wrong request.

**Not yet built** (fully superseded by the 2026-08-29 checkpoints above —
Phase 3, Phase 4, Phase 5, and the per-device status flag are all done
now, kept here only as history of what this list originally said):
- **Phase 4 — simplify the central Settings → Endpoint Control tab.**
  Drop the block-rule editor fields (`blockedExtensions`/`trustedFolders`/
  `blockedFilenames`/`commandPatterns` — currently editable via
  `settings_endpoint_rules_save()`) since they're no longer authoritative
  anywhere once Phase 3 ships. Keep only `notifyEnabled` + export TTL,
  which stay genuine central concerns (whether Managers get pinged, how
  long a pulled log sticks around).
- **Phase 5 — installer.** Extend `client/installer.iss` (borrowing
  BrokenHart's own `dashboard/installer/installer.iss` service-
  registration pattern — `sc.exe create` + the same ACL-hardening `sdset`
  this repo's `install-service.ps1` already uses) to bundle
  ITAssetSync.exe + process-control-service + the rebranded dashboard
  into one Inno Setup package, and promote it from optional/manual to
  the primary distribution method. Update the "Common tasks" portable-
  only note (and its "Things to NOT do" entry) once this actually ships.
- A per-device enforcement-enabled flag for pilot-vs-fleet rollout
  control — unaffected by this pivot, still not built.

### Status checkpoint (2026-08-19) — read this first when resuming

**Not committed yet** — everything below is uncommitted working-tree
changes (`git status`: `.gitignore`, `CLAUDE.md`, `platform/backend/app/main.py`,
`models.py`, `routers/web.py`, `templates/base.html`, `templates/settings.html`
modified; `client/process-control-service/`, `app/endpoint_control.py`,
`app/routers/endpoint.py`, `templates/endpoint_control_list.html`,
`templates/endpoint_control_detail.html` new). Review the diff before
committing — nothing has been split into logical commits yet.

**Done this session, in order** (each step end-to-end tested via
`fastapi.testclient.TestClient` against a real temp SQLite DB — not just
import-checked; two real missing-`db.commit()` bugs were caught this way,
see below):
1. Copied BrokenHart's `process-control-service` (.NET Worker Service —
   WMI `Win32_ProcessStartTrace` install blocking) into
   `client/process-control-service/`, renamed to `ITAssetSyncProcessControl`.
   Builds clean (`dotnet build`). **Still has zero network code** — see
   "Not yet built" below.
2. Backend foundation: `app/endpoint_control.py` (rules/alerts/exports
   logic), `app/routers/endpoint.py` (device-facing `/api/endpoint/*`,
   real 401s not `/exec`'s `{"ok":false}`/200 quirk), `EndpointLogExport`
   + `EndpointDeviceStatus` tables, `WebNotificationKind.ENDPOINT_BLOCKED`,
   a Settings → Endpoint Control tab.
3. Per user request: split the device browser out of the Settings tab
   into its own page (`/endpoint-control` list + `/endpoint-control/{id}`
   detail, own sidebar nav item, card-per-device with online/offline);
   added the `notifyEnabled` rule (separate on/off from enforcement,
   default `True`) gating whether a block actually pings the bell/Telegram;
   added `EndpointDeviceStatus`-based best-effort online tracking, stamped
   on every `/api/endpoint/rules` poll.

**Two real bugs found and fixed by testing, not by code review** — both
the same root cause: several `runtime_config`/`assignment` helpers
(`set_value()`, `web_notify()`) deliberately only `db.add()`/mutate and
leave committing to the caller (so multi-field saves can batch into one
transaction) — easy to forget when writing a new route against them:
1. `settings_endpoint_rules_save()` / `settings_endpoint_export_ttl_save()`
   called `endpoint_control.set_rules()`/`set_export_ttl_hours()` (which
   call `runtime_config.set_value()`) with no `db.commit()` after — every
   save would have silently no-op'd in production while flashing "saved
   successfully". Fixed by adding `db.commit()` in both routes.
2. `routers/endpoint.py`'s `post_alert()` called
   `endpoint_control.fire_block_alert()` (which calls `web_notify()`,
   itself just `db.add()`) with no `db.commit()` after — a real blocked-install
   event would never have actually produced a bell/Telegram notification.
   Masked in initial testing because the *disabled*-notify path (an early
   `return` with nothing added) happened to still "pass"; only caught once
   a test exercised the *enabled* path too. Fixed by adding `db.commit()`.
   **Lesson for any future new route against these helpers: always test
   both the enabled and disabled paths, and re-read this pattern before
   assuming a helper committed for you.**

**Not yet built** (superseded by the 2026-08-26 checkpoint above — that
one's Phase 3/Phase 5 replace the two networking/installer bullets below;
kept here only as history of what this list originally said):
- Networking `client/process-control-service/Worker.cs` — still zero
  `HttpClient`/network code. Needs the poll loop against
  `/api/endpoint/rules`, alert posting, log upload.
- Extending `client/installer.iss`/`build.ps1` to publish + register the
  service alongside `ITAssetSync.exe` (first admin/UAC prompt this
  installer will ever need).
- A per-device enforcement-enabled flag for real pilot-vs-fleet rollout.

**Next actionable step tomorrow**: decide whether to commit what's here
first (recommended — it's a complete, tested slice on its own) before
starting the Worker.cs networking work, which is the next-riskiest piece
per the risk list below.

**Two surfaces, both supervisor-only** (`require_supervisor()`, same gate
as AI Mode / Backup & Restore, plus enforced again at the middleware level
via `AuthGuardMiddleware.SUPERVISOR_PREFIXES`):
- **`/endpoint-control`** (own sidebar nav item, own icon — not a Settings
  tab) — the device browser: one card per synced machine (icon by
  `asset_type`, owner, online/offline badge), click through to
  **`/endpoint-control/{asset_id}`** for that device's recent block alerts
  and the log-pull form/export list. A card-grid-with-drill-in-detail UI
  doesn't fit a Bootstrap tab pane, which is why this is its own page and
  not folded into Settings.
- **Settings → Endpoint Control tab** — only org-wide *config* now: the
  block-rule editor, the "แจ้งเตือนกระดิ่ง + Telegram เมื่อมีการบล็อก" toggle,
  and the export TTL. Links out to `/endpoint-control` for the operational
  device view. (Earlier version of this feature put the device
  picker + export table directly in this tab — moved out once the device
  browser was built; don't move it back.)

Lets a Manager block risky program installs on employee machines and pull
each machine's detailed activity log on demand. The install-blocking
*enforcement* piece (a Windows Service that
actually watches `Win32_ProcessStartTrace` and kills matching processes) was
ported from an earlier local-only prototype (`client/process-control-service/`)
that has zero network code yet — **only the server side described below is
built and wired up so far.** Networking that service (polling
`/api/endpoint/rules`, POSTing to `/api/endpoint/alert` and
`/api/endpoint/log-upload`) and extending `client/installer.iss` to install
it alongside `ITAssetSync.exe` are separate, not-yet-done follow-up work.

**Three data tiers, deliberately not one** (this is the actual design, not
an implementation detail to simplify away):
1. Asset/AV/owner data — unchanged, still goes through `/exec`.
2. **Alerts** (a blocked install just happened) — small, sent immediately,
   permanent. `WebNotificationKind.ENDPOINT_BLOCKED` +
   `endpoint_control.fire_block_alert()` reuses the existing
   `web_notify()`/bell infra — but only fans out to `UserRole.SUPERVISOR`
   accounts, not every admin (`eligible_admins()`-style query would be
   wrong here — this is the one notification kind that's Manager-only by
   design, matching "who can see monitoring data"). **Gated on its own
   `rules["notifyEnabled"]` flag** (default `True`), independent of
   `rules["enabled"]` (enforcement) — a Manager can want enforcement
   without a notification for every single block, or vice versa; don't
   collapse these into one flag. The bell always fires when
   `notifyEnabled` is on; the Telegram mirror on top of that still follows
   each recipient's own existing "รับแจ้งเตือน Telegram" toggle
   (`User.notify_telegram`, via `web_notify()`'s existing per-user mirror)
   — there's no separate Telegram-specific switch for this notification
   kind, same as every other kind that goes through `web_notify()`.
3. **Activity logs** — pulled on demand only, never continuously synced.
   A Manager picks a device + date range on `/endpoint-control/{asset_id}`
   (`POST /settings/endpoint/request-export`, with a `back` field so it
   redirects to wherever it was submitted from — the device detail page
   normally, still `/settings?tab=endpoint` if ever posted from there) →
   a pending `EndpointLogExport` row is created → the device's poll loop
   (once built) sees it via `GET /api/endpoint/rules?serial=...`'s
   `pendingExport` field and uploads the **full requested range fresh,
   every time** (never an incremental diff against a last-synced cursor —
   this was an explicit product decision) via `POST /api/endpoint/log-upload`.

**Online/offline status (best effort)** — `EndpointDeviceStatus` (one row
per asset, `last_seen_at`) is stamped by `endpoint_control.touch_device_status()`
every time `GET /api/endpoint/rules` is polled; `endpoint_control.is_online()`
just checks that timestamp is within `ONLINE_THRESHOLD` (5 minutes). A
brand-new table rather than a column on `Asset`, same "no `ALTER TABLE` on
an existing deployment" reasoning as `EndpointLogExport`. **This will show
every device as offline/unknown until the service is actually
network-enabled** (see "Not yet built" below) — an explicitly accepted
"best effort, fine if it can't report" outcome per the user's own request,
not a bug to chase before that's done.

**Device auth is Bearer-or-legacy-token, same precedence as `/exec`**
(`routers/endpoint.py`'s `require_device_auth()` mirrors
`legacy.exec_endpoint`'s check) — but **raises a real 401**, unlike `/exec`,
which returns `{"ok": false}` with HTTP **200** (a documented,
`/exec`-specific historical quirk from matching the old Apps Script
contract — new endpoints must not copy that shape forward). A device
identifies itself by `Asset.serial_number` in a `?serial=` query param —
no new device-identity scheme; this is the same key the PowerShell collector
already upserts on.

**Log-export storage: a DB blob + `expires_at`, never a file on disk.**
`EndpointLogExport.csv_data` is `_BigBinary`, same reasoning as
`User.signature`/`Branding.logo` — the `app` container has no persistent
volume, so anything written to its filesystem is lost on the next
`docker compose up -d --build app`. `endpoint_control.complete_export()`
sets `expires_at` (from the configurable `endpoint_export_ttl_hours`
setting, default 48h); `endpoint_control.cleanup_expired_exports()` deletes
rows past that, called from the existing daily `_warranty_checker_loop` in
`main.py` (own try/except, same "must not poison the shared `db` session"
reasoning as the auto-purge block right above it in that same function) —
that loop only runs once/24h, so an export can in the worst case linger a
few hours past its nominal TTL; judged acceptable for a disposable,
re-fetchable-on-demand export rather than justifying a second thread. A
manager re-requesting after expiry just triggers a fresh pull — this table
is a cache, not a source of truth (that stays on the device, bounded by its
own local retention, same as before this feature existed).

**CSV values go through the same control-character stripping as
`_xlsx_safe()`** (`endpoint_control._csv_safe()`, a local copy of the same
`ILLEGAL_CHARACTERS_RE` regex, kept local rather than importing web.py's
private helper so this module's only import direction is *into* web.py,
not the reverse) — window-title/process-path text from WMI is exactly the
kind of freeform data that caused a real `IllegalCharacterError` production
bug in the assets Excel export once already; same risk here.

**Block rules live in the `Setting` key/value table**
(`endpoint_control.KEY_RULES`, JSON-encoded), not a new table — reuses
`runtime_config.get_value()`/`set_value()`'s existing pattern rather than
inventing a second config mechanism. **`enabled` defaults to `False`** —
pilot machines opt in explicitly, this must never default to on the moment
a device is installed. The Settings tab's rule editor doesn't expose
`blockedExtensions` yet (stays at the `.exe`/`.msi` default) — a deliberate
first-pass scope cut, not an oversight.

**No DB migration needed for a fresh environment** — `endpoint_log_exports`
and `endpoint_device_status` are both plain new tables,
`Base.metadata.create_all()` creates them automatically on next app boot,
same as `login_qr_tokens`/`print_templates` before them.

**Migration IS needed on a deployment that already has `endpoint_device_status`
from before the per-device enforcement-status column was added** (see the
"read-only status reporting" checkpoint under this file's Endpoint Control
section) — `create_all()` only creates missing *tables*, never adds a
missing *column* to one that already exists:
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE endpoint_device_status ADD COLUMN IF NOT EXISTS process_control_enabled BOOLEAN;
"
```

**Not yet built** (see the integration plan; do this only as deliberate,
separately-scoped follow-up, not folded into an unrelated change):
- Networking `client/process-control-service/Worker.cs` — it currently has
  zero HTTP client code. Needs an `HttpClient` poll loop hitting
  `/api/endpoint/rules`, alert posting on block, and log upload once a
  `pendingExport` appears. Decide fail-open (keep enforcing off the
  last-known-good local `rules.json`) vs. fail-closed before writing this.
- Extending `client/installer.iss`/`build.ps1` to `dotnet publish` and
  register the service (via `sc.exe`, mirroring the ACL hardening in
  `client/process-control-service/install-service.ps1`) alongside
  `ITAssetSync.exe` — this will be the first time this installer needs an
  admin/UAC prompt.
- A per-device enforcement-enabled flag for real pilot-vs-fleet rollout
  control (today's `enabled` flag in rules is org-wide, not per-asset).

## Endpoint Smart Guard: single unified program (Phase 1 — asset sync folded in)

### Status checkpoint (2026-08-29) — read this first when resuming

**Naming note, read this before anything else in this section**: the
page Phase 1 originally shipped as **"Asset Sync"** was **renamed to
"System Info"** later the same session, at the user's request — real
code change, not just a doc update
(`en.json`/`th.json`'s `nav.assetSync`/`assetSync.title` strings; the
underlying route `/asset-sync`, component `AssetSyncPage.tsx`, IPC
channel names (`assetSync:*`), and shared types
(`@shared/assetSync`) were deliberately **left unchanged** — this was a
display-label change only, not an internal rename, to avoid unnecessary
churn for what's purely a UI naming decision). Its sidebar **position**
was also briefly moved to the very top (above Dashboard), then reverted
back to its original spot — see "Current sidebar order" below for where
it actually landed. **"System Info" now refers to this page — the
Phase 1 hardware-info/asset-sync-to-server page — not a new page for the
Windows Config work below.** An earlier version of this checkpoint used
"System Info" to name the
*Windows Config* redesign instead; that's superseded by this rename and
was wrong the moment this naming collision was noticed — Windows Config
does not get its own top-level nav page at all anymore, see below.

**Phase 1 (asset sync folded into the dashboard, now labeled "System
Info"): shipped and tested, not committed yet.** See "What was actually
built this session" below for the full list — new `assetSync/*`
main-process modules (WMI info gathering, `/exec` HTTP client, RSA
server-authenticity check ported to Node) plus the page itself. `npm run
typecheck`/`build` both pass; the backend plumbing was exercised for
real against a local dev backend and (for the RSA check specifically)
against the real production backend. Not yet click-tested in a real
running Electron window (no GUI display available this session).

**Phase 2 (Windows Config, redesigned as deep-links): built and tested,
not committed yet.** See "Phase 2 design — Windows Config, redesigned as
deep-links" below for the complete, finalized item-by-item table this
was implemented from — every open question that table once had was
resolved through direct back-and-forth with the user before this was
built, including two items empirically verified for real on the actual
target Windows 11 machine in an earlier session (not just remembered
from the old PowerShell code):
- Item 4 (Display Language): confirmed to drop the old "set as display
  language" radio buttons entirely — `ms-settings:regionlanguage` alone
  is the whole button now.
- Item 5 (Input Hotkey): the classic `rundll32.exe
  shell32.dll,Control_RunDLL input.dll` route was actually run on this
  machine and confirmed **broken** on this Windows 11 build (process
  launches, no window ever appears). `ms-settings:typing-advanced` was
  run and screenshot-verified to open the correct page instead — that's
  the one to implement.
- **Placement, decided last and superseding every earlier note in this
  checkpoint that said otherwise**: Windows Config does **not** get its
  own sidebar entry at all. It becomes a **new tab inside the existing
  Settings page**, labeled **"Windows Setting"** (English term, used
  verbatim in both `en.json`/`th.json`, same convention as "Auto
  Queue"/"Manual Queue" on the web backend's own Settings page — see
  "โหมดรับงาน" in this file). This was a deliberate simplification once
  "System Info" claimed the "new top-level nav page" slot instead.

**What was actually built, matching the design table exactly:**
- **`client/dashboard/src/shared/windowsSetting.ts`** — the shared
  `WindowsSettingDeepLink`/`WindowsSettingResult`/`WingetDoneResult`
  types and the `WindowsSettingApi` contract, following the exact same
  shape as `shared/assetSync.ts`/`shared/processControl.ts`. Added to
  `AppApi` in `shared/api.ts` as `windowsSetting`.
- **`client/dashboard/src/main/windowsSetting/windowsSettingService.ts`**
  — items 1/2/4/5/6 are `shell.openExternal()` against a
  `DEEP_LINK_URIS` map (`ms-settings:about` /
  `ms-settings:delivery-optimization` / `ms-settings:regionlanguage` /
  `ms-settings:typing-advanced` / `ms-settings:dateandtime`) — no
  admin/elevation code in this app for any of them. **Item 5's URI was
  later corrected to `ms-settings:typing`** after a real user reported it
  broken on a different real machine — see "Things to NOT do" for the
  full story; don't revert to `typing-advanced`. Item 3 (`control.exe
  intl.cpl`) and item 7 (`netplwiz.exe`) go through `execFile()` instead,
  since neither is a `ms-settings:` URI. Item 8 (winget) uses
  `child_process.spawn()` (not `execFile`, since this needs incremental
  streaming, not one buffered result) with the exact args from the
  design table (`upgrade --all --include-unknown --silent
  --accept-package-agreements --accept-source-agreements`), forwarding
  `stdout`/`stderr` chunks and the exit code out via two callbacks the
  service exposes (`setWingetListeners`). Item 10 (SmartCleanAI) spawns
  a `detached` + `unref()`'d `powershell.exe -NoExit -Command
  "& ([scriptblock]::Create((irm 'https://debloat.raphi.re/')))"` — a
  real, visible console window independent of this app's own lifetime,
  same command the old PowerShell dialog used.
- **`main/index.ts`** — `windowsSettingService` instantiated in
  `whenReady()` alongside the other services, its winget
  output/done callbacks wired to `mainWindow?.webContents.send(...)`
  (the same push-event pattern `monitoring:event`/
  `processControl:status-changed` already use — there was no prior
  `spawn()`-plus-streaming-IPC precedent anywhere in this app, so this
  is the first one). `registerIpcHandlers()` gained six
  `windowsSetting:*` channels.
- **`preload/index.ts`** — the matching `windowsSetting` block on the
  exposed `api` object, including `onWingetOutput`/`onWingetDone`
  subscriptions following the same listener/unsubscribe idiom as every
  other push-event API in this file (e.g. `usbControl.onStatusChanged`).
- **`client/dashboard/src/renderer/src/components/settings/
  WindowsSettingTab.tsx`** — new component, one card for the 7
  deep-link items (icon + title + description + "Open" button, per-item
  inline error text on failure), one card for winget (Run button,
  scrolling terminal-style output panel capped at 500 lines, done/error
  status), one card for SmartCleanAI (Run button → inline Yes/No confirm
  — kept deliberately, unlike the deep-link items, matching the design
  table's explicit call-out that item 10 does not get to skip
  confirmation the way item 8 does).
- **`SettingsPage.tsx`** — this page had no tabs at all before; added a
  local `useState<'general' | 'windowsSetting'>` tab switcher (same
  hand-rolled button-pair pattern `LogsPage.tsx` already uses for its
  own `activity`/`programs` tabs, since there's no shared `Tabs`
  component in this app to reuse) with every pre-existing card now
  living under the `'general'` tab and `<WindowsSettingTab />` rendered
  under `'windowsSetting'`.
- **i18n**: `settings.tabs.general`/`settings.tabs.windowsSetting` (the
  latter is the literal string "Windows Setting" in both `en.json` and
  `th.json`, confirmed in the design as an English term kept verbatim,
  same convention as "Auto Queue"/"Manual Queue" on the web backend) and
  a new top-level `windowsSetting.*` block for every item/winget/
  smartClean string, added to both locale files in the same nesting
  position.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: an actual click-through in a running Electron window (no
GUI display available this session) — confirm the deep-link buttons
really open the right Windows page, winget's output actually streams
live, and the SmartCleanAI confirm-then-launch flow works, on a real
machine before relying on this.

### Real production bug (2026-09-07): SmartCleanAI's "Run" did nothing — switched to a bundled local script

**Reported by the user**: clicking Run (item 10) after confirming did
nothing visible — no console, no error, no window. Root cause: the
command was `irm https://debloat.raphi.re/ | iex`-shaped (`powershell.exe
-NoExit -Command "& ([scriptblock]::Create((irm '...'))"`) — a live
"download a remote script and execute it" pattern, which is exactly what
Windows Defender/EDR/AMSI heuristics commonly kill on sight (same class
of concern already documented for Endpoint Control's abandoned
LocalSystem-polling design — see "Phase 3, first attempt (superseded)").
No error surfaced either way, since `runSmartClean()` never attached an
`error` listener to the spawned child — an async spawn failure would
have silently thrown and could have crashed the whole main process
(Node's default behavior for an unlistened `EventEmitter` 'error' event),
not just failed quietly.

**Fixed**: `Win11Debloat.ps1` (the actual tool behind `debloat.raphi.re`
— confirmed by fetching and reading it: that URL is itself just a
bootstrapper that downloads the full repo zip from GitHub via
`Invoke-RestMethod` and unzips it before running, so bundling *that* file
alone would not have removed either the network dependency or the
download-and-execute pattern) plus its `Config`/`Regfiles`/`Scripts`/
`Schemas`/`Assets` support folders are now vendored directly into the
repo at `client/dashboard/resources/win11debloat/` (from the "Source
code (zip)" GitHub release asset, ~1.6MB) and shipped via
`electron-builder.yml`'s new `extraResources` entry
(`resources/win11debloat` → `win11debloat`, landing at
`process.resourcesPath/win11debloat` in the packaged app — outside the
asar, since `powershell.exe` as an external process has no notion of
Electron's asar virtual filesystem and needs a real file on disk).
`windowsSettingService.ts`'s `runSmartClean()` now spawns
`powershell.exe -NoProfile -ExecutionPolicy Bypass -File
<bundled path>` (not `-Command`, so `$PSScriptRoot`-relative references
to the support folders resolve correctly) instead of the remote
`irm | iex`, checks `existsSync()` first, and attaches a no-op `error`
listener on the child so a spawn failure can never take the whole app
down. `main/index.ts` resolves the bundled path (`app.getAppPath()` in
dev, `process.resourcesPath` when packaged) and passes it into
`WindowsSettingService`'s constructor. `installer.iss` needed **no
change** — its existing `Source: "...\dist\win-unpacked\*"` recursive
copy already picks up the new `resources\win11debloat\` folder
automatically.

**Tradeoff, accepted**: the org now owns updating the bundled script by
hand instead of always getting whatever's live upstream — judged worth
it for reliability (no network dependency at click time, no more
"download-and-execute" pattern for AV/EDR to flag) and for pinning a
known-good version instead of trusting an unpinned shortlink (this was
already flagged as the one deliberate risk in this item's own original
design writeup, above).

**Tested**: `npm run typecheck`/`npm run build` pass clean; a full
`npm run dist:win` confirmed `dist\win-unpacked\resources\win11debloat\`
contains the real files and the compiled `out/main/index.js` references
the new path/error-handling code; a full `ISCC.exe client\installer.iss`
compile (after a fresh `dotnet publish` for process-control-service)
succeeded and visibly compressed every `win11debloat\*` file into the
resulting `ITAssetSync-Setup-v5.3.exe`. **Not tested**: actually clicking
Run in a live installed app (no GUI display this session) — confirm on a
real machine that Win11Debloat's own GUI opens correctly from the
bundled copy.

**Goal, confirmed explicitly with the user**: stop shipping two separate
programs (the WPF/PowerShell collector `ITAssetSync.exe` and the
Electron dashboard `Endpoint Smart Guard.exe`) and fold the collector's
asset-sync duty into the dashboard, so IT only ever installs/runs one
program per machine (the Phase 5 bundled installer already puts both on
disk together — this phase is about not needing two separate windows/
logins to actually use them). Confirmed decisions, in order:

1. **Brand: "Endpoint Smart Guard"** — the unified app keeps the
   dashboard's existing identity, not "IT Asset Sync". "IT Asset Sync"
   stays the name of the *backend platform* (the FastAPI + web dashboard)
   and of the still-separately-distributable collector `.exe` for orgs
   that don't want Endpoint Control at all (see "Endpoint Control" Phase
   5's "Common tasks" reversal note).
2. **No per-user backend login.** The unified app's entry gate stays
   exactly what it already was — the dashboard's own local admin
   password (`LockManager`/`LockScreen`, unchanged, offline-capable).
   **This was a deliberate reversal mid-design**: the first draft of this
   plan proposed replacing `LockScreen` with a real `POST
   /api/auth/login` screen (backend user accounts, Bearer token caching
   — the same model `ITAssetSync.ps1`'s `Show-LoginDialog`/
   `Ensure-LoggedIn` already use). The user explicitly rejected that:
   keep BrokenHart's own local-password gate ("ไม่ต้องดึงไอดีจาก server
   แล้ว"). Asset-sync-to-server security instead comes from two things
   that were already proven, human-credential-free mechanisms elsewhere
   in this codebase:
   - The same shared static `API_TOKEN` (Phase A auth, see "Authentication
     model") the websocket (`/api/endpoint/ws?token=...`) already uses —
     one "Central server" Settings card (`EndpointBridgeConfigService`)
     now covers *both* the websocket connection and asset-sync HTTP
     calls, since they're the same secret on the same backend.
   - The RSA server-authenticity check (`Test-ServerSignature` in
     ITAssetSync.ps1, see "Server-authenticity signing" above), ported to
     Node — `client/dashboard/src/main/assetSync/serverAuth.ts`. Same
     algorithm exactly: a 32-byte random nonce, `POST
     /api/auth/verify-server`, verify the returned signature (RSA
     PKCS1v15 + SHA256) against an embedded public key, skip the check
     entirely for `localhost`/`127.0.0.1`. The public key
     (Modulus/Exponent, copied verbatim from `client/config.json`) is
     hardcoded as a plain TS constant, committed to git — **this is safe
     precisely because it's the public half of the key pair, not a
     secret** (see "Server-authenticity signing"'s own explanation of why
     these two values are safe to share). **Verified against the real,
     live production backend** (`https://it-tools.bitsoft.app`), not just
     against a mock: a real nonce/signature round-trip verified `true`,
     and a deliberately-corrupted signature byte verified `false` —
     confirms the Node port is byte-for-byte compatible with the
     PowerShell original and with what's actually deployed.
   - **Known, accepted tradeoff**: the old Bearer-token/user-login path
     (Phase B) gave `/exec` submissions a real per-user audit trail
     (`AssetHistory.actor` = the logged-in username, not just
     `"legacy"`). Going back to Phase-A-only for this app's submissions
     loses that — every submission from this app is attributed to
     `"legacy"` in the audit trail, the same as it always was for a
     collector build that never logged in. This was surfaced to the user
     as a known consequence of the "no login" decision, not silently
     dropped.
3. **Windows Config dialog (`Show-SystemSettingsDialog`, ~800 lines, 10
   items) is explicitly Phase 2, not in scope yet.** Porting 10 items of
   registry/DISM/sc.exe/winget/local-account-password Windows admin
   tooling into Node/Electron is a much larger effort than the
   login+asset-sync+dashboard consolidation and was deliberately deferred
   — confirmed with the user. **`ITAssetSync.ps1`/`ITAssetSync.exe` are
   untouched and still fully functional standalone** — nothing was
   deleted from them; this phase is purely additive on the dashboard
   side. An org that only needs Windows Config today keeps using the old
   `.exe` for that until Phase 2 ships.

### What was actually built this session

- **`client/dashboard/src/main/assetSync/serverAuth.ts`** —
  `isServerAuthentic(apiBaseUrl)`, the Node port described above. Uses
  Node's built-in `crypto` (`createPublicKey` with a JWK import of the
  raw Modulus/Exponent — base64 standard converted to base64url — then
  `verify('RSA-SHA256', ..., { padding: constants.RSA_PKCS1_PADDING })`).
  No new npm dependency needed.
- **`client/dashboard/src/main/assetSync/assetInfoService.ts`** —
  `getAssetSystemInfo()`, a near-verbatim port of `Get-SystemInfo` from
  `ITAssetSync.ps1` (same WMI classes, same CPU-generation regex
  heuristics, same brand/model fallback chain, same combined
  `"type size [SN: serial]"` storage string) via the same
  spawn-`powershell.exe`-and-parse-JSON technique
  `systemInfoService.ts`'s `getHardwareInfo()` already uses — kept as a
  **separate** function/script rather than extending `getHardwareInfo()`,
  since the two serve different consumers with different schemas (the
  dashboard's own "device info" panel vs. this asset-sync form) and
  merging them would have made `getHardwareInfo()`'s existing callers
  carry fields they don't need. **Verified with real WMI output on this
  real machine** (not just code review) — correctly read the real BIOS
  serial, both NVMe drives with serials, and derived `CPUGen: "GEN 13"`
  from a real "13th Gen Intel(R) Core(TM) i5-13420H" string.
- **`client/dashboard/src/main/assetSync/assetSyncClient.ts`** — the
  `/exec` HTTP client (`getOptions()`/`getAsset(serial)`/`submit(data)`),
  matching `platform/backend/app/routers/legacy.py`'s contract exactly
  (POST body `{token, action, ...}`, `action: "submit"`'s `data` object
  keyed by the same PascalCase names as `FIELD_MAP`). Calls
  `isServerAuthentic()` once per configured URL (cached, invalidated on
  config change) rather than before every single call — same
  once-per-session cadence `Ensure-LoggedIn`'s one-time
  `Test-ServerAuthentic` call already uses, not a per-request tax.
  Shares `EndpointBridgeConfigService` (the same apiBaseUrl/apiToken the
  websocket bridge uses) rather than a second config store.
- **`client/dashboard/src/shared/assetSync.ts`** — the shared types
  (`AssetSystemInfo`, `AssetSyncOptions`, `ExistingAssetRecord`,
  `AssetSubmitData`, `ExecResult<T>`), following the same
  shared-types-not-defined-in-main pattern as `shared/processControl.ts`.
- **New IPC surface** (`assetSync:get-system-info`/`get-options`/
  `get-asset`/`submit`) wired in `main/index.ts` and `preload/index.ts`,
  exposed as `window.api.assetSync.*`.
- **`client/dashboard/src/renderer/src/pages/AssetSyncPage.tsx`** — new
  page, new sidebar nav entry, second position right after Dashboard.
  Shipped first as "Asset Sync"; **renamed to "System Info"** later the
  same session — see the "Naming note" at the top of this section. Its
  position was also briefly moved to the very top of the sidebar (above
  Dashboard), then explicitly moved back to its original second-position
  spot per a follow-up request — **final, current order: Dashboard →
  System Info → App & Web Tracking → Process Control → USB Control →
  Logs → Settings.** Component file name, route (`/asset-sync`), and IPC
  channel names were deliberately left unchanged through all of this;
  only the nav label/page title string changed. `Laptop` icon kept as-is.
  On mount: fetches hardware info + `getOptions()` in parallel, then
  `getAsset(serial)` to check for an existing owner.
  - **Existing-owner lock, ported from the WPF form's behavior**: if the
    asset already has a `User`, the entire form is replaced with a
    locked notice naming the current owner + department — no edit
    fields, matching `ITAssetSync.ps1`'s "machine already has owner in
    backend → whole form locked" rule exactly (see "PowerShell quirks" →
    submit-button rules).
  - **Employee auto-fill-and-clear, ported from the same bug-fix this
    codebase already has documented** ("PowerShell quirks" →
    "Employee dropdown selection must always overwrite Email/Phone/
    Telegram ID/Dept/Branch... clearing them when the newly-picked
    employee has no value on file") — `handleEmployeeBlur()` always
    overwrites Department/Branch/Email/Phone/TelegramChatId from the
    matched employee, including clearing to `''` when the employee has
    no value, never leaving the previous selection's stale text in
    place. Uses a native `<input list="...">`/`<datalist>` (matching this
    app's own already-established "server-rendered `<datalist>`, not
    custom JS autocomplete" convention used elsewhere for exactly this
    kind of "suggest from a list, but allow typing something new" field)
    rather than reimplementing WinForms `AutoCompleteMode.SuggestAppend`.
  - **Submit-button enable rule ported exactly**: enabled when
    `stockOnly` is checked, or when an employee name is typed — matches
    `ITAssetSync.ps1`'s documented submit-button rules verbatim.
  - **Stock-only / no-expiry checkboxes** mirror the WPF form's
    `cbStock`/`cbNoExpiry` semantics (stock disables the person fields
    and sends them empty; no-expiry sends `AVExpireDate: ''`, which
    `_apply_asset_form`/`_submit` already treat as "clear the field").
  - Handles `ownership_conflict` (shows the server's own conflict
    message), `not_configured` (Central server never set up), and
    `server_not_authentic` (network or signature failure — same generic
    wording either way, matching `Test-ServerAuthentic`'s
    never-reveal-which-check-failed principle) as distinct,
    user-visible states.
- **New i18n keys** (`nav.assetSync`, `assetSync.*`) in both
  `en.json`/`th.json`. The existing "Central server" Settings card's
  description text was updated to mention asset registration, not just
  Endpoint Control, since it's now genuinely dual-purpose.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
The full main-process pipeline (`getAssetSystemInfo()` →
`AssetSyncClient.getOptions()`/`getAsset()`/`submit()`) was exercised for
real against a local dev backend (`http://127.0.0.1:8765`, a real
temporary SQLite DB) via `tsx` — real WMI hardware info was fetched, a
real employee was resolved/created via `submit()`, and a follow-up
`getAsset()` correctly reflected the update. `isServerAuthentic()` was
additionally verified against the real production backend (see above).
**Not tested**: the actual React page in a running Electron window (no
GUI display available this session to click through/screenshot) — the
backend plumbing feeding it is proven correct, but the page's own
rendering/interaction was only confirmed via a clean production build,
not a live click-through. Confirm the page renders and the full
click-through (fill form → submit → see it reflected in `/assets/inbox`
on the web dashboard) on a real machine before relying on it.

### Real production bug (2026-08-31): a dead server connection blanked the whole System Info page

**Reported by the user**: opening System Info while the Central server was
unreachable/misconfigured showed nothing but "Could not reach the server.
Check the Central server settings." — no hardware info at all, even
though that section is 100% local (`getSystemInfo()`, plain WMI via
PowerShell, no network call whatsoever).

**Root cause**: the original `useEffect` fetched local hardware info and
the server's `getOptions()` via one `Promise.all()`, and treated them as
one all-or-nothing `loading`/`loadError` pair — a `getOptions()` failure
set `loadError` and returned early, discarding the `systemInfo` that had
already arrived successfully in the very same `Promise.all()`. The
full-page early-return (`if (loadError || !systemInfo) return <error
page>`) then hid everything, hardware card included.

**Fixed**: split the two concerns into independent state. `loading`/
`loadError` now cover *only* the local `getSystemInfo()` call (the one
genuinely unrecoverable case — "couldn't even read this machine's serial
number" — still shows the full-page error, since there's nothing to
display without it). A new `serverState` (`'loading' | 'ok' | { 'error',
message }`) covers the server-dependent half — `getOptions()` +
`getAsset()`, via a shared `loadServerData()` helper — and only gates the
owner-assignment section below the hardware card, which is the only part
that actually needs departments/branches/employee list/ownership lookup.
The hardware card itself now renders unconditionally the moment local
info is available, regardless of server reachability.

The existing "Sync latest" button was repointed at the same
`loadServerData()` helper (previously it only called `getAsset()`, not
`getOptions()`) — it now doubles as a "retry connecting" action for the
owner section when the initial load's `serverState` came back `'error'`,
not just a way to refresh an already-successfully-loaded page.

New i18n keys: `assetSync.serverLoading` / `assetSync.serverErrorTitle`
(both locales) for the owner section's own loading/error panels,
distinct from `assetSync.loading` (the local-hardware-info spinner) and
the existing `assetSync.errors.*` messages (reused inside the new
`resolveErrorMessage()` helper, which both the initial load and the sync
button now share instead of duplicating the same three-way
`not_configured`/`server_not_authentic`/generic branching).

**Verified**: `npm run typecheck` and `npm run build` both pass clean.
Same "no GUI display this session" limitation as every other
`AssetSyncPage.tsx` change so far — confirm on a real machine (server
unreachable → hardware card still shows; server back up → "Sync latest"
recovers the owner section without a page reload) before relying on it.

### Real production bug (2026-09-07): employee auto-fill only fired on blur, not on selecting a name

**Reported by the user**: picking an owner name shouldn't require then
separately picking department/branch/phone/Telegram by hand — the whole
point of auto-fill (see the "Employee auto-fill-and-clear" bullet above)
is that selecting a known employee fills in everything else on file for
them, so there's nothing left for a technician to type wrong or
mismatch. In practice this felt like it wasn't happening.

**Root cause**: the auto-fill logic (`handleEmployeeBlur()`, now
`applyEmployeeName()`) was wired to the employee `<input list="...">`'s
`onBlur` only. Clicking a suggestion out of a native `<datalist>`
dropdown sets the input's value (and fires `onChange`) but does **not**
move focus out of the field the way tabbing away or clicking elsewhere
does — so `onBlur` never fired at the moment the name was actually
picked, only later if/when the technician happened to click away.

**Fixed**: the match-and-autofill logic now runs from the input's
`onChange` (every keystroke and every datalist-selection value change),
via a new `applyEmployeeName(name)` that sets `employeeName` and, only
when it exactly matches a known employee, overwrites
Department/Branch/Email/Phone/TelegramChatId in the same state update —
same "always overwrite on match, including clearing an empty field,
never leave a stale value" rule as before, just triggered at the right
moment. `onBlur` is kept pointed at the same function too, as a harmless
no-op safety net for any edge case that sets the value without going
through `onChange`.

**Verified**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual datalist-click interaction in a live browser
window (no GUI display this session) — confirm on a real machine that
clicking a suggested name immediately fills Department/Branch/Email/
Phone/Telegram ID with no extra click needed.

### Real production report (2026-09-18): "Could not read this machine's serial number" was a dead end

**Reported by the user**, on an unregistered (never-synced) machine —
System Info sat on "Reading hardware information..." for a while, then
showed nothing but "Could not read this machine's serial number." with
no button of any kind. Asked whether this page pulls from the Central
server at all, since it felt slow, and suggested adding a manual "sync"
button so it wouldn't have to reload everything every time.

**Answering the actual question, confirmed by reading the code**: the
System Info page has **two independent halves**, and only one of them
ever talks to the server (see "Real production bug (2026-08-31): a dead
server connection blanked the whole System Info page" above for the
split's own history):
- **The hardware card is 100% local** — `getAssetSystemInfo()`
  (`assetInfoService.ts`) spawns one `powershell.exe` process running a
  single WMI script (CPU/RAM/disks/GPU/BIOS/network adapters/Windows
  activation status, all in one process so the WMI provider startup
  cost is only paid once — see that file's own comment). This is what
  the slow "Reading hardware information..." step actually is; it never
  reaches the network at all. A 15s timeout on the `execFile()` call is
  the ceiling — on a VM/eval machine, or one where a WMI class query
  hangs (`Get-NetAdapter`, `Get-PhysicalDisk`, the
  `SoftwareLicensingProduct` activation lookup are the likeliest slow
  ones), this can genuinely take that long before failing.
- **A manual "Sync latest" button already exists** — but only for the
  *other* half (departments/branches/employee list + this machine's
  existing-owner record, fetched from the server via `getOptions()`/
  `getAsset()`). It's exactly the button the user asked for; it was
  already built (see "Real production bug (2026-08-31)" above) and
  already answers "does this sync other data too" — yes, the owner/
  antivirus/department fields, on demand, no polling.

**The real bug, found while tracing this**: that "Sync latest" button
only ever renders in the page's *main* return branch, which requires
`systemInfo` to already be set — i.e. the local hardware read must have
already succeeded. On the exact screen the user saw (`loadError` set,
`systemInfo` still `null`), the early-return error branch rendered
`loadError`'s text and **nothing else at all** — no retry button, no
sync button, no way forward short of closing and reopening the whole
app. A machine that fails this local WMI read even once (this specific
case) had no recourse.

**Fixed**: `AssetSyncPage.tsx` gained a `retryCount` state the load
`useEffect` depends on, and the error branch now renders a "ลองใหม่"
(Retry) button that bumps it — re-running the exact same local hardware
read from scratch, no app restart needed. This is deliberately a
**retry** of the local WMI read, not the existing "Sync latest" button
relabeled or reused — the two are different operations (local hardware
re-read vs. a server-side owner/options re-fetch) and conflating them
would have made the retry button's actual effect ambiguous.

**Not fixed, and shouldn't be**: this doesn't make the WMI read itself
faster, or cache it across app restarts — the hardware here (a real
physical machine's disks/GPU/CPU) can genuinely change between runs (a
disk swap, a RAM upgrade), and this page's whole purpose is submitting
*current* hardware state to the server, so silently reusing a stale
cached read would be the wrong fix for a page whose entire job is "tell
the server what's true right now."

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual retry click in a live browser, or reproducing
the original "no serial number" failure on a real VM/eval machine (no
GUI display and no such machine available this session) — confirm on a
real machine that the retry button re-triggers the WMI read and, on a
machine that genuinely can't read a serial (e.g. a VM with a blank BIOS
serial and no `Win32_ComputerSystemProduct.UUID` either), still fails
cleanly with the same message rather than looping.

### Follow-up (2026-09-18, same day): the retry button didn't fix the user's actual machine — root cause was never "no retry path," and a second bug (SmartCleanAI silent again) pointed at a stale installed build

**Real user follow-up, same session**: (1) the retry button above didn't
help — navigating away from System Info and back (which remounts the
page and re-runs the exact same load effect the retry button also
triggers) still hit the same generic error every time on this specific
machine; (2) SmartCleanAI's "Run anyway" did nothing at all when
clicked — silent, no console window, no error — and the confirm dialog's
own wording in the screenshot read "Downloads and runs Win11Debloat...
This downloads and runs third-party code..." — the **old, pre-fix**
text.

**That second report is the actual key finding.** Grepping the current
source confirmed `en.json`/`th.json`'s `smartClean.subtitle`/`.confirm`
strings already read "Runs Win11Debloat (**bundled with this app**)..."/
"This runs third-party code..." (no "downloads"), and
`windowsSettingService.ts`'s `runSmartClean()` already spawns the
bundled local `Win11Debloat.ps1` via `-File`, not a remote `irm | iex` —
both exactly matching the 2026-09-07 fix documented above, both already
**committed** (`fdc59f9`), not sitting as an uncommitted change. The
screenshot showing the *old* wording therefore isn't a code bug at
all — it means **the app the user actually ran predates that commit**.
This is the single most useful, concrete signal in both of today's
reports: whatever build is currently installed on that machine is
stale, built before at least the 2026-09-07 SmartCleanAI fix (and, most
likely, before the 2026-08-31 System Info hardware/server-state split
and this same day's retry-button fix too, given the timeline) — the fix
for SmartCleanAI here is **rebuild the installer from current source and
reinstall it on that machine**, not a further code change; there is
nothing left in source to fix for that specific symptom.

**For System Info specifically, "even the retry didn't help" is real
information, not a dead end** — it means the local WMI read
(`getAssetSystemInfo()`) is failing *deterministically* on this
hardware, not intermittently, and the previous fix (a retry button) was
only ever a UI-recourse fix for the "no way to retry without restarting
the app" gap — it was never a fix for *why* the read fails, because
until today nothing captured that reason anywhere. That gap is fixed
now: `assetInfoService.ts`'s `getAssetSystemInfo()` (a thin,
diagnostic-discarding wrapper used by `dailyAssetSync.ts`, which has no
UI to show anything anyway) is superseded for user-facing callers by a
new `getAssetSystemInfoDiagnostic()`, which always returns *why* instead
of a bare `null`:
- `powershell.exe` itself erroring or being killed by the 15s timeout —
  the `error.message` (and a stderr excerpt, if any) is included.
- It ran and exited 0, but stdout wasn't valid JSON — a stdout excerpt is
  included (catches a stray warning/banner printed before the real JSON,
  which would otherwise silently break `JSON.parse` with no clue why).
- It ran fine and returned real JSON, but `SerialNumber` came back
  empty — a distinct, plain-language explanation ("this machine's BIOS
  serial number and hardware UUID are both empty/blank — common on some
  VMs or bare-motherboard builds") instead of collapsing into the exact
  same generic message as an outright script failure.
`AssetSyncPage.tsx`'s error screen now shows this as a small "รายละเอียด
ทางเทคนิค:" (technical detail) line under the existing generic message —
still keeps the retry button (a genuinely flaky WMI hang is still a real
possibility worth retrying), but a *deterministic* failure will now show
the same detail on every retry, which is itself the confirmation that
it's not transient. `AssetSystemInfoDiagnostic` was added to
`@shared/assetSync.ts` and threaded through the
`assetSync:get-system-info` IPC channel/preload — `dailyAssetSync.ts`'s
own call site is untouched (still calls the old `getAssetSystemInfo()`
wrapper, which just discards the detail, since that background task has
no UI to show it in anyway).

**Practical next step for this specific machine, once rebuilt**: reopen
System Info and read the new detail line. If it names a genuinely empty
serial+UUID, that's real, unfixable-in-software hardware (a VM template,
or a motherboard with no serial burned in) — there's no software fix for
that, only manually typing a placeholder serial isn't supported by
design (see `assetInfoService.ts`'s own comment: `SerialNumber` is never
fabricated). If it instead names a `powershell.exe` error/timeout, that
points at something environment-specific (a locked-down WMI namespace, a
corrupted WMI repository, group policy) worth investigating on that one
machine directly — not something this session could diagnose further
without access to it.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual detail line rendering against a real
`powershell.exe` failure (no such machine available this session) —
confirm on the real reporting machine, once rebuilt, that the detail
line actually shows and names something actionable.

### A blank Serial Number used to blank the whole hardware card (2026-09-18, same day)

**Real user report**: "if a field is empty, put a `-` mark, but other
fields that aren't empty should show normally, not not show at all."
Confirmed by reading `AssetSyncPage.tsx`'s load effect: `if (!info ||
!info.SerialNumber)` treated an empty `SerialNumber` exactly like a
total WMI-read failure — even if `info` came back with every other
field populated (CPU, RAM, brand/model, etc. all read fine), the whole
hardware card was discarded and the full-page error shown instead. Only
a genuinely null `info` (the script itself errored, or its output wasn't
valid JSON) is a real dead end with nothing to display; a present `info`
with just an empty serial still has everything else worth showing.

**Fixed**: the gate is now `if (!info)` only. `systemInfo` is set (and
the hardware card renders normally — each individual empty field already
falls back to "-" via `InfoRow`'s own `value || '-'`, unchanged) whenever
`info` exists at all, regardless of whether `SerialNumber` is present.
A new `systemInfo && !systemInfo.SerialNumber` check replaces the
owner-section (`serverState`-driven loading/error/locked/form) with a
dedicated notice instead — registration genuinely can't proceed without
a serial (there is nothing to identify this machine by), so `canSubmit`
now also requires `systemInfo?.SerialNumber` — but the notice only
replaces the *owner* section, not the hardware card above it, and shows
the same diagnostic detail line `getAssetSystemInfoDiagnostic()` already
returns for exactly this case ("BIOS serial + UUID both empty/blank"),
plus its own retry button (bumps the same `retryCount` the full-failure
error screen's retry button already uses).

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual rendering in a live browser (no GUI display
this session) — confirm on a real machine with a genuinely blank
serial+UUID that the hardware card now shows every other real field
normally, with only "Serial number" itself reading "-", and that the
owner-section notice (not a full-page blank) explains why registration
is disabled.

### Manual serial entry — a real escape valve for genuinely blank hardware (2026-09-18, same day)

**Real user follow-up, same session**: "fix it so there's SOME way to
identify the owner regardless — some old machines just don't report it,
but there still has to be something that can identify the machine."
Confirmed this is a real, non-hypothetical gap for this org, not an edge
case worth leaving as a hard dead end.

**Added, inside the exact notice block the previous fix above just
introduced**: a text input + "ใช้หมายเลขนี้" (Use this number) button, for
when even a retry can't get WMI to read a serial. `handleConfirmManualSerial()`
folds the typed value straight into `systemInfo.SerialNumber` itself
(`setSystemInfo({...systemInfo, SerialNumber: value})`) rather than
threading a second, parallel "effective serial" value through
`canSubmit`/`handleSubmit`/`handleSync`/the hardware card's own Serial
Number row — once folded in, every one of those already works
correctly with zero further change, since as far as they're concerned a
real serial simply arrived (a little late). `isManualSerial` only exists
to append a small "(กรอกเอง)"/"(manual)" note to that one displayed row
afterward, so it stays clear later this value didn't come from the
hardware itself. Confirming also immediately triggers the normal
`loadServerData()` call (owner lookup, department/branch/employee list)
with the now-non-empty serial, so the page falls straight through to the
ordinary owner section instead of staying on the notice.

**Deliberately a human decision, not this app fabricating a value on
its own** — `assetInfoService.ts`'s own existing comment already
explains why `getAssetSystemInfoDiagnostic()` never invents a
`SerialNumber`: there's no way for *software* to guess a value that's
guaranteed unique across the fleet. A *technician*, on the other hand,
can look at the physical machine and choose something that actually is
unique (a printed asset-tag sticker already on the case, an org-assigned
inventory number, etc.) — the hint text next to the input says exactly
this, and warns explicitly that whatever's typed must not collide with
another machine's value. `Asset.serial_number` has no DB-uniqueness
constraint (confirmed via `models.py` — it's `index=True` only), so a
collision wouldn't crash anything, but it would make `_get_asset()`/
`_submit()` treat the two physical machines as the same asset server-side
— a real, if survivable, mistake this hint exists to head off, not
something the app can validate for uniqueness itself (it has no visibility
into what other machines' serials are).

**Both this and the previous fix's state reset on retry** — `manualSerialInput`/
`isManualSerial` are cleared alongside `loadError`/`missingSerialDetail`
at the top of the load effect, so a `retryCount` bump (the notice's own
retry button) always starts from a clean slate if the auto-read
genuinely succeeds this time.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual manual-entry flow in a live browser (no GUI
display this session) — confirm on a real machine with a genuinely
blank serial that typing a value and confirming actually reaches the
owner section, that the hardware card's Serial Number row then shows
the typed value with the "(manual)" note, and that submitting actually
registers the asset under that value.

### SmartCleanAI required admin but never actually asked for it (2026-09-18, same day)

**Real user follow-up, same session, after rebuilding with the
2026-09-07 bundled-script fix**: "is admin required? SmartCleanAI still
does nothing when clicked." Confirmed directly by running the bundled
`Win11Debloat.ps1` for real, unelevated: it prints "Win11Debloat must be
run as Administrator." and then blocks on an interactive `Read-Host
"Restart as Administrator? (y/n)"` — the script has always required
admin and has always tried to self-elevate this way, unmodified from
upstream.

**Root cause, confirmed by grep, not guessed**: the old PowerShell
collector's Windows Config dialog deliberately never added `-Verb RunAs`
to this item's own `Start-Process` call — see "Things to NOT do" and
"Windows Config dialog", item 10 — because that whole dialog's item 10
button was only ever *enabled* once the dialog itself was already
running elevated, so the spawned child already inherited that elevation
for free. **That precondition doesn't exist in the redesigned Electron
"Windows Setting" tab at all** — confirmed via grep: `WindowsSettingTab.tsx`
has zero elevation checks anywhere (by design, see its own top-of-file
comment — 7 of the 10 items are plain deep-links that need no elevation
handling in this app). This app itself is normally **not** run elevated,
so `runSmartClean()`'s spawned `powershell.exe -File ...` was never more
elevated than the app itself — every click fell through to the script's
own interactive Y/N self-elevation prompt, sitting inside a console
window that's easy to miss or not recognize as needing a keypress, which
is exactly what read as "nothing happened."

**Fixed**: `runSmartClean()` now requests elevation itself, up front, via
a hidden intermediary `powershell.exe -WindowStyle Hidden -Command
"Start-Process powershell -Verb RunAs -ArgumentList ..."` — Node's
`spawn()` has no native equivalent to the Win32 "runas" `ShellExecute`
verb, only `Start-Process -Verb RunAs` does, so a one-line PowerShell
shim is the standard way to request it from a non-shell process. The
first thing the user now sees after clicking "Run anyway" is a normal
Windows UAC consent prompt — declining it is a silent no-op (same as
declining UAC anywhere else in Windows), accepting it launches the real
script in its own new elevated console exactly as before. The script
itself is untouched (still vendored verbatim, still has its own
`Read-Host` self-elevation path) — its own check now simply always
passes, since the process it's running in is already elevated by the
time it starts.

**Follow-up, same day: the first fix attempt above still didn't work —
found and fixed the actual real bug.** The user reported the exact same
symptom on the real, freshly-installed v5.6 build: clicking "Run
anyway" produced no UAC prompt at all, nothing visible. This session's
own tool shell turned out to share the same interactive desktop session
(Session 1, the real active console session — confirmed directly via
`query session` + `[Diagnostics.Process]::GetCurrentProcess().SessionId`,
both showing `1`, and `Get-Process` finding the real running "Endpoint
Smart Guard" processes in that same session), so this was reproducible
and debuggable for real, not blocked by "no desktop" as first assumed.

Isolated via a controlled marker-file test (an elevated command that
writes a file, so success/failure can be checked without relying on
seeing a window): running `Start-Process powershell -Verb RunAs
-ArgumentList ...` directly from an interactive PowerShell session
worked every time. Running the **exact same command**, nested inside a
hidden shim spawned via Node's `child_process.spawn()` — the actual
code path `runSmartClean()` uses — silently failed every time: the
outer shim exited cleanly (code 0, no thrown error), but the elevated
grandchild it was supposed to launch never appeared. Narrowed to the
exact cause by testing 5 variants that independently toggled `detached`
and `windowsHide`: **`detached: true` on the shim is what breaks its own
nested `Start-Process -Verb RunAs` call** — every `detached: true`
variant failed (marker file never written), every `detached: false`
variant succeeded (marker file written correctly), and `windowsHide`
made no difference in either direction. This machine's UAC is also
configured to elevate without prompting (`ConsentPromptBehaviorAdmin =
0`, confirmed via the registry) — which is why no visible consent
dialog was ever expected here either way, but that setting is unrelated
to the actual bug; the same `detached: true` breakage would silently
swallow the elevation on a machine with a normal prompting UAC config
too, just manifesting as "no UAC prompt at all" there instead.

**Fixed for real**: removed `detached: true` from the shim's `spawn()`
call (`child.unref()` removed alongside it, since it only matters
for a detached child). The shim doesn't need to survive independently
of this app's own lifetime — it only ever runs `Start-Process` and
returns; the actual elevated process it launches via `-Verb RunAs` is
already its own separate process tree regardless of whether the shim
that requested it was detached.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
The fix's mechanism was verified directly and rigorously on this real
machine (not guessed) — a marker-file write succeeded through the exact
nested elevation pattern once `detached: true` was removed, and a
`Start-Process -Verb RunAs`-elevated Notepad launched successfully as
an independent sanity check of the underlying elevation mechanism
itself. The real bundled `Win11Debloat.ps1` path was also run through
the corrected spawn call directly (not just the marker-file toy case) —
a new `conhost.exe` appeared at the matching timestamp, consistent with
its console launching, though its own window/command-line details
couldn't be read from a non-elevated query (a separate, expected
cross-integrity-level visibility restriction, not itself a failure
signal) — deliberately did not interact with its live interactive menu
further, to avoid accidentally triggering a real system change on this
dev machine. Confirm on the actual reporting machine that clicking "Run
anyway" now genuinely opens Win11Debloat's console.

### SmartCleanAI's console flashed and closed immediately, even with elevation now working (2026-09-18, same day)

**Real user follow-up, same session, after the v5.7 `detached` fix
above**: "it runs through now [the UAC prompt appears and is accepted],
but a console window opens and disappears right away — no program at
all." Genuine progress from the previous report (elevation itself now
works), but a new, different failure right after.

**Root cause, found in the vendored script itself, not guessed**:
`Win11Debloat.ps1` has its own explicit guard, right after its
`param()` block:
```powershell
if ($PSVersionTable.PSEdition -eq 'Core') {
    Write-Host "Win11Debloat requires Windows PowerShell 5.1, but it is running under PowerShell $($PSVersionTable.PSVersion) (pwsh / Core edition)." -ForegroundColor Red
    ...
    exit 1
}
```
It refuses to run under PowerShell 7 (`pwsh`/Core) at all — it depends
on Windows-PowerShell-5.1-only modules (`Appx`'s `Get-AppxPackage`/
`Remove-AppxPackage`, and `Get-ComputerRestorePoint`) that don't load
under Core. Hitting this `exit 1` with no `-NoExit` on the console is
exactly "opens and closes immediately, nothing visible long enough to
read." `runSmartClean()`'s `Start-Process powershell -Verb RunAs`
launched the elevated target via the **bare name** `powershell` —
normally resolves to real Windows PowerShell via the `App Paths`
registry key regardless of whether PowerShell 7 is also installed
(`pwsh.exe` is a different filename, doesn't register itself as
`powershell`), and reproducing this directly on this session's own dev
machine (confirmed via `Get-Command powershell`: resolves correctly to
`C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe`, and `pwsh`
isn't even installed here) could **not** reproduce the Core-edition
exit — but relying on bare-name PATH resolution at all is one more
thing that can differ machine to machine (a different PATH order, a
shim, a `doskey` alias, an App Execution Alias) for no real reason, when
the actual requirement is unambiguous: always the genuine v1.0 Windows
PowerShell, never whatever `powershell` happens to resolve to on a given
machine. A modern IT workstation plausibly having PowerShell 7 installed
alongside Windows PowerShell (common — many tools bundle/install it)
made this a real, not just theoretical, risk.

**Fixed**: added `WINDOWS_POWERSHELL_EXE` — a constant built from
`process.env.SystemRoot`/`WINDIR` joined to the fixed relative path
`System32\WindowsPowerShell\v1.0\powershell.exe` — and pinned **both**
the outer elevation shim's own `spawn()` target and the `Start-Process`
call's elevated target to this exact path, instead of the bare name
`powershell`/`powershell.exe` either place. This removes the ambiguity
entirely regardless of what else is installed or how PATH is
configured on any given machine — the script's own guard becomes
unreachable, since it will now always genuinely be Windows PowerShell
5.1 (Desktop edition) that runs it.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
Deliberately did **not** re-run the real elevation flow again this
attempt, to avoid leaving yet another orphaned elevated Win11Debloat
console idling on this real, shared dev machine (a couple already sit
open from the previous fix's own verification, sitting idle at the
tool's own interactive menu, never given any input — harmless, but
Task Manager-visible; close them by hand if this machine is ever used
for something else). The change itself is a small, low-risk,
standard "pin to a known-good full path instead of PATH-resolving a
bare name" pattern — confirm on the actual reporting machine (which is
what would have PowerShell 7 installed, if that's genuinely the cause
here) that Win11Debloat's console now stays open and shows its real
menu.

### Tray "Quit" now stays quit until manually reopened (2026-09-18, same day)

**Real user request, same session**: right-clicking the tray icon →
"Quit \<display name\>" (the password-gated full-exit action, distinct
from a plain window close, which only hides to tray — see
`performCloseToTray()`) should leave the app closed **permanently**,
not have it silently come back at the next Windows login — only a
deliberate manual reopen (double-clicking the shortcut/icon again)
should bring it back.

**Root cause this was actually missing**: `app.whenReady()` calls
`app.setLoginItemSettings({ openAtLogin: true, ... })` **unconditionally
on every real launch** (see "Daily auto-sync" → "auto-start at Windows
login" above) — by design, so the app is always running by the next
reboot without anyone needing to remember to reopen it. That's correct
for every ordinary case (a plain window close, a crash, a Task Manager
kill) but was never meant to survive an admin *deliberately* choosing
to quit via the password-gated tray action — before this fix, quitting
that way still left the Windows Startup registration in place, so the
app would just relaunch itself at the very next login regardless of
that explicit choice.

**Fixed**: new `disableAutoLaunchOnQuit()` helper (`main/index.ts`) —
calls `app.setLoginItemSettings({ openAtLogin: false })` — invoked from
**both** of `requestQuit()`'s two real-quit paths: the no-password-set
fail-open branch, and the `lock:confirm-exit` IPC handler (after the
admin password is actually verified). **Deliberately not called from
`performCloseToTray()`, or from the generic `app.on('before-quit', ...)`
cleanup handler** (which fires for *every* quit reason, including these
two, since they call `app.quit()`) — only these two specific,
deliberate, password-confirmed "Quit" actions should disable the login
item; a plain minimize-to-tray, a crash, or an OS shutdown were never a
decision to stop auto-starting and must not be treated as one.
`whenReady()`'s own unconditional `setLoginItemSettings({ openAtLogin:
true, ... })` call re-registers it the next time the app genuinely
starts again (a manual double-click) — no extra step needed to restore
normal auto-start-at-login behavior once reopened.

**Tested**: `npm run typecheck` passes clean. **Not tested**: the
actual end-to-end behavior on a real machine (quit via tray → reboot/
re-login → confirm the app does NOT auto-launch → manually reopen it →
confirm it now shows up in Windows' Startup Apps list again) — no
real reboot cycle available this session; confirm on a real machine.

### System Info's local WMI read timeout raised 15s → 15 minutes, with a manual-entry fallback on total failure too (2026-09-18, same day)

**Real user report, with the new diagnostic detail line actually doing
its job**: "Technical detail: powershell.exe did not finish within 15s
(killed/timed out)" — the exact message `getAssetSystemInfoDiagnostic()`
now surfaces (see the earlier section this session), on a real, slower/
older machine. Investigated directly on this session's own dev machine
first: ran every individual WMI call `getAssetSystemInfo()` makes
(`Win32_OperatingSystem`, `Win32_BIOS`, `Win32_Processor`,
`Get-PhysicalDisk`, `Win32_ComputerSystem`/`Product`, `Win32_BaseBoard`,
`Win32_VideoController`, `SoftwareLicensingProduct`,
`Win32_PhysicalMemory`/`Array`, `Get-NetAdapter`) individually via
timed background jobs, and the exact combined script end to end — every
single one completed in a few seconds at most, nowhere near 15s. This
machine genuinely isn't the slow one; the real report is from a
different, actually-old machine this session has no access to, so the
specific slow WMI class on *that* machine couldn't be identified
directly — meaning any specific timeout number chosen here is a guess,
not a measured value.

**Went through several rounds with the user in real time, settling on a
combined fix rather than one specific number**:
1. First raised `timeout` on the `execFile()` call from 15s to 30s.
2. The user clarified this page must not give up early at all if it can
   be helped — the whole point of this read is registering the
   machine's owner, so waiting longer is strictly better than failing
   fast when the read would have succeeded given more time. Raised to
   60s.
3. Asked directly whether 60s was actually enough — honestly answered
   no, since the real reporting machine's own true completion time is
   unknown (it was killed at the old 15s ceiling before it could
   finish, so there's no way to know if it needed 16s or 200s).
4. Settled on 30 minutes (`ASSET_INFO_TIMEOUT_MS`, a named constant
   referenced by both the `execFile()` call and the timeout message
   text so they can't drift out of sync) **plus** a real fallback path
   for once even that's exceeded — see below — rather than continuing
   to guess a single number that might just repeat the same report at a
   new ceiling.
5. Immediate same-day follow-up: 30 minutes was judged too long a wait
   before the manual-entry fallback actually kicks in — brought back
   down to **15 minutes**. The fallback path (below) is what actually
   does the load-bearing work here regardless of the exact number, so
   shortening the ceiling only ever means reaching that fallback sooner
   on a machine that's going to hit it anyway.

**The fallback, the actual point of the final design**: on a total read
failure (exec error/timeout, or unparseable output), `getAssetSystemInfoDiagnostic()`
now resolves a **blank-but-usable fallback `AssetSystemInfo`** (a new
`fallbackInfoOnReadFailure()` — `PCName`/`CurrentUser` filled in via the
already-existing, previously-unused `getFallbackPcName()`/
`getFallbackCurrentUser()` helpers, which read `os.hostname()`/
`os.userInfo()` directly with no WMI round-trip at all; every other
field blank) instead of a bare `info: null`. This is what actually lets
`AssetSyncPage.tsx`'s existing missing-serial notice — manual serial
entry included, see "Manual serial entry — a real escape valve for
genuinely blank hardware" above — take over on a **total** failure too,
exactly like it already did for "WMI ran fine but the serial itself is
blank." No renderer changes were needed at all: `AssetSyncPage.tsx`'s
`if (!info.SerialNumber)` branch already existed and already does the
right thing the moment `info` stops being `null`. The page's own
`if (!info)` full-page-error branch is kept as a defensive fallback
(never trust that main always behaves exactly as documented) but should
never actually trigger in practice now.

**A related, smaller real gap found in the same investigation**: the
page's own `loading` screen — shown for the whole duration of this now-
much-longer possible wait — was a single static text line with **no
spinner or any other animation at all**, exactly the kind of screen a
user watching a long wait would reasonably read as frozen. Added the
same `<RefreshCw className="animate-spin" />` icon this page already
uses in its `serverLoading`/`syncing` states.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: the actual end-to-end fallback flow on a real machine
whose WMI read genuinely fails (no such machine available this
session) — confirm that after 15 minutes (or immediately via a
simulated failure), the missing-serial notice with manual entry
actually appears instead of a dead-end error, and that a manually
typed serial then flows through to a successful registration exactly
like the "blank serial" case already does.

### Not yet built (beyond Phase 2)

- **Decided (2026-08-29, once Phase 2 shipped): the standalone collector
  is dropped from the bundled installer** — see "Endpoint Control" Phase
  5's "Collector dropped from the bundle" for what actually changed.
  `ITAssetSync.ps1`/`ITAssetSync.exe` themselves are untouched and still
  buildable/distributable standalone (`client\build.ps1`) for an org that
  wants only the collector with no interest in Endpoint Control — this
  was specifically about the *combined* installer no longer installing
  both as separate programs with separate icons.
- **A real click-through test of `AssetSyncPage.tsx`** on a machine with
  a display — see "Not tested" above.
- **A real click-through test of the new "Windows Setting" tab** — see
  Phase 2's own "Tested"/"Not tested" note above.
- **Deciding what happens to the local-lock-screen vs. this new page's
  relationship long-term** — e.g. should submitting asset data require
  the app to be unlocked (it does today, implicitly, since the whole app
  is gated behind `LockScreen`), or could an unattended/kiosk-style
  first-run flow ever be wanted. Not raised as a problem yet, just an
  open question nobody has asked for a change on.

### Phase 2 design — Windows Config, redesigned as deep-links (implemented, see the checkpoint above)

**Confirmed with the user, session after Phase 1 shipped — this was the
design, implemented as-is in a later session (see the checkpoint
above).** The starting question was "can this collapse to one page" — the answer
turned out to be yes, and much more simply than a literal 1:1 port of
the old 800-line PowerShell dialog would suggest, because most of that
dialog's complexity (2 tabs, `dialogLock`/`batchState`, factory-function
closures, async Runspace jobs, restart tracking) existed to make
*this app* safely perform registry/WMI writes on the user's behalf. The
new design mostly stops doing that: **for 7 of the 10 items, the button's
entire job is to open the relevant native Windows Settings/Control Panel
page and let the admin make the change through Windows' own UI** — no
registry write, no elevation handling, no restart-prompt tracking, and
no "needs admin" label, all owned by this app, needed at all for those
items, because Windows' own Settings app already handles its own
UAC prompts and its own "this needs a restart" messaging natively.

**One flat page, no tabs.** The old "Need Restart" / "Non Restart" 2-tab
split (see "UI redesign (collector .exe)" → "2-Tab Windows Config
Dialog") existed only because ticking a restart-needing item together
with a non-restart item risked losing track of pending state across a
shared batch. That risk doesn't exist anymore: every item below is its
own independent, immediately-actionable button — there is no shared
"Apply" batch at all, so there's nothing to track across tabs. Every
"ต้องรีสตาร์ทเครื่อง" / "ไม่ต้องรีสตาร์ทเครื่อง" label and every "[ต้อง Admin]"
suffix is dropped from the UI text for the same reason: this app isn't
the one making the change or triggering the restart anymore, so it has
nothing accurate left to say about either.

**Per-item design:**

| # | Item | New mechanism | Notes / confidence |
|---|---|---|---|
| 1 | เปลี่ยนชื่อเครื่อง (Rename) | Open `ms-settings:about` (Settings → System → About, has "Rename this PC") | High confidence — well-established URI |
| 2 | Delivery Optimization | Open `ms-settings:delivery-optimization` | High confidence — well-established URI |
| 3 | System Locale | Open the legacy `intl.cpl` applet (Region dialog) | High confidence the applet itself is right, but it lands on the **Region** dialog, not directly on "Change system locale" — the admin still clicks the "Administrative" tab → "Change system locale" button themselves once there (no known direct URI to that specific sub-dialog on modern Windows). Still a real simplification over the old registry-writing approach. |
| 4 | Display Language | Open `ms-settings:regionlanguage` — **confirmed: the two "set as display language" (ไทย/อังกฤษ) radio buttons are dropped entirely, not carried over** | **Already precedented in this exact codebase** — `ITAssetSync.ps1`'s current "Add a language" button already does exactly this (see "Item 4 (Display Language): auto-install replaced by an 'Add a language' button"). `ms-settings:regionlanguage` already exposes the same "set as display language" toggle directly in Windows' own UI, so this item becomes a single deep-link button with no extra controls next to it — the `rbDispSetTh`/`rbDispSetEn` radios and their `Set-WinUILanguageOverride` call are not ported. |
| 5 | Input Hotkey (สลับภาษา) | Open `ms-settings:typing-advanced` (Settings → Time & language → Typing → Advanced keyboard settings) | **Empirically verified on the real target Windows 11 machine, both directions.** `rundll32.exe shell32.dll,Control_RunDLL input.dll` (the classic Windows 7–10 route) was tested for real and **confirmed broken** on this Windows 11 build — the process launches but no window ever appears (Microsoft has quietly dropped this legacy entry point). `ms-settings:typing-advanced` was tested and confirmed to open exactly the right page (screenshot-verified). From there the admin clicks the page's own "Input language hot keys" link once to reach the classic "Text Services and Input Languages" dialog's "Advanced Key Settings" tab — the same one-extra-click shape as item 3 (System Locale), not a new exception. No direct URI reaches that classic dialog on its own; this is the certain path. |
| 6 | Time Zone | Open `ms-settings:dateandtime` | High confidence — well-established URI |
| 7 | รหัสผ่านบัญชี Windows (local account) | Launch `netplwiz.exe` (equivalently `control.exe userpasswords2`) | High confidence, still present in current Windows 11. Matches the *original* feature's own requirement better than `ms-settings:signinoptions` would (that URI only ever manages the *currently logged-in* account's own password) — `netplwiz` shows every local account and lets the admin pick one and click "Reset Password", same "target any account, not just whoever's logged in" behavior this feature always needed (see "Item 7's account combo" under "Windows Config dialog"). Windows itself prompts for elevation via UAC if/when needed — this app never needs to check `Test-IsElevated` for this button at all. |
| 8 | อัปเดตโปรแกรมทั้งหมด (winget) | **Keep as a real feature**, reimplemented in Node | No Windows Settings page does this, so this is the one item (besides #10) that still needs this app to actually run something: `winget upgrade --all --include-unknown --silent --accept-package-agreements --accept-source-agreements` via `child_process.spawn`, streaming stdout/stderr into a log panel. Much simpler to get right in Node than the original PowerShell version was — Node's `spawn()` gives async, non-blocking stdout/stderr streams natively, so none of the original's hard-won lessons (never invoke a scriptblock on a raw Thread, two independent reader Runspaces to avoid a pipe-buffer deadlock, `Register-ObjectEvent`'s batching problem) apply at all; those were all PowerShell/WinForms-message-pump-specific problems. `--include-unknown` must be kept for the same reason as before (without it winget silently skips packages whose installed version it can't determine). |
| 9 | เปิด/ปิด Windows Update | **Dropped entirely** | Explicit user decision — not ported, not kept as a stub. All four enforcement layers this item used to write (AU policy registry, `wuauserv` service, scheduled tasks, `SetDisableUXWUAccess`) go away with it. |
| 10 | SmartCleanAI | **Keep as a real feature**, reimplemented in Node | Same command as today, just launched from Node instead of PowerShell: spawn a new visible console running `powershell -NoExit -Command "& ([scriptblock]::Create((irm 'https://debloat.raphi.re/')))"`. **The pre-run confirmation dialog must be kept** even though the "needs admin" *label* is being removed elsewhere — those are two different concerns: this item downloads and runs unpinned third-party code with (likely elevated) system access, and that risk doesn't go away just because this app stopped displaying an admin-required badge for the *other* 9 items. Don't drop the confirm on the theory that "we're removing admin language everywhere now." |

**Electron mechanics for items 1–7** (all "open X", no admin/elevation
code in this app at all):
- `ms-settings:...` URIs — open via Electron's `shell.openExternal()`,
  which resolves a `ms-settings:` URI through Windows' own URI-handler
  registration, same as a browser link.
- `intl.cpl` / `netplwiz.exe` — these are not URLs, so
  `shell.openExternal()` doesn't apply; use
  `child_process.execFile('control.exe', ['intl.cpl'])` and
  `child_process.execFile('netplwiz.exe', [])` (both resolve via PATH on
  every Windows install) instead.

**Net effect on complexity**: the ~800-line `Show-SystemSettingsDialog`
(2 tabs, `dialogLock`/`batchState`, `New-Tab1Continuation`/
`New-Tab2Continuation` factory functions, `Start-DOModeJob`/
`Start-WingetJob`, restart/logout prompts) collapses to one flat list of
9 buttons (items 1–8, 10 — #9 dropped), where 7 of them are a
one-line `shell.openExternal()`/`execFile()` call each, and only 2
(winget, SmartCleanAI) need the kind of "confirm → spawn → stream
output" logic the old dialog needed for *every* item. No shared Apply
button, no restart tracking, no elevation checks anywhere in this app.

**Placement — confirmed, nothing left open in this design:** Windows
Config does not get a sidebar page of its own. It's a new tab inside the
existing Settings page, labeled **"Windows Setting"** (English term,
used verbatim in both `en.json`/`th.json`) — see the "Naming note" at
the top of this whole section for why an earlier draft of this document
said "System Info" here instead (that name got claimed by the renamed
Phase 1 page before this placement question was settled). Current
sidebar order (for reference, unaffected by this Phase 2 work):
`Dashboard → System Info → App & Web Tracking → Process Control → USB
Control → Logs → Settings`.

### Three Phase 2 deep-link items replaced with direct classic-applet launches, plus a real `launchDetached()` elevation bug fixed (2026-10-07)

**Real on-machine re-verification, prompted by the user asking to re-test
item 5 (Input Hotkey) and re-check items 1/6 (Rename/Time Zone) for the
same "lands on the general page, one extra click away" gap** — using the
exact same EnumWindows-before/after-diff methodology this file's own
Phase 2 design table was originally built from (not trusted from memory):

- **Item 5 (Input Hotkey)**: `ms-settings:typing` (the then-current fix,
  see "Don't use `ms-settings:typing-advanced`..." under "Things to NOT
  do") still lands on the general Typing page, one "Advanced keyboard
  settings" click away from the real control. Tested
  `control.exe input.dll,,{C07337D3-DB2C-4D0B-9A93-B722A6C106E2}{HOTKEYS}`
  (the classic CLSID-addressed Control Panel applet, same `{GUID}{HOTKEYS}`
  CLSID the old `rundll32 shell32.dll,Control_RunDLL input.dll,,...` route
  already used — see "PowerShell quirks") — confirmed via EnumWindows
  diff to open "Text Services and Input Languages" **directly**, no extra
  click. The `rundll32`-fronted version of the same CLSID was re-tested
  too and confirmed still broken (no window appears) — `control.exe`
  itself is the part that matters, not the CLSID.
- **Item 1 (Rename)**: `ms-settings:about` lands on the general About
  page, "Rename this PC" further down. `SystemPropertiesComputerName.exe`
  (no arguments) confirmed via the same diff to open System Properties
  **directly** on the Computer Name tab, "Change..." button right there.
- **Item 6 (Time Zone)**: `ms-settings:dateandtime` lands on the general
  Date & time page. `control.exe timedate.cpl` confirmed via the same
  diff to open the classic Date and Time dialog **directly**, "Change
  time zone..." right on its first tab.
- **Items 2/4 (Delivery Optimization, Display Language) are unchanged** —
  re-confirmed no classic Control Panel applet exists for either (both
  are Windows 10/11-era Settings-only features), so both still go through
  `shell.openExternal()`. `WindowsSettingDeepLink` (`shared/windowsSetting.ts`)
  narrowed from 5 members to just these 2; `DEEP_LINK_URIS` in
  `windowsSettingService.ts` dropped the other 3 entries. Three new
  dedicated methods — `openInputHotkeys()`, `openRenamePc()`,
  `openTimeZone()` — were added to `WindowsSettingApi`/the service/
  preload/`main/index.ts`'s IPC handlers instead, mirroring the existing
  `openSystemLocale()`/`openLocalAccountPassword()` shape (non-ms-settings
  classic-applet launches already had their own dedicated methods, not
  `openDeepLink()`). `WindowsSettingTab.tsx`'s `DEEP_LINK_ITEMS` for
  `rename`/`inputHotkey`/`timeZone` now call these new methods instead of
  `openDeepLink('rename'|'input-hotkey'|'time-zone')`; both locale files'
  descriptions for these three items were rewritten to say "opens X
  directly" instead of "click Y there" (there's no second click anymore).

**A real, separate bug was found and fixed while re-testing, not by
inspection alone**: `launchDetached()` (used by every non-ms-settings
item: `openSystemLocale`/`openLocalAccountPassword`/the three new
methods) built on `execFile()` + a non-zero-exit-code-means-error
callback — but `control.exe`/`netplwiz.exe`/`SystemPropertiesComputerName.exe`
routinely exit non-zero even after opening a real window successfully
(confirmed directly: both plain Node `execFile` and `spawn()` reproduced
this against `intl.cpl`, already in production use, not just the new
targets), so **every click through this path was reporting a false
"ไม่สามารถเปิดได้" error** regardless of whether the tool actually opened.
First fix attempt switched to `spawn()` + `'spawn'`/`'error'` events
instead of the exit code (a GUI tool's own exit code has no meaning to
whoever launched it) — this is correct and necessary, but **testing it
for real surfaced a second, more serious bug underneath**: `spawn()`
reported `ok:false` with `spawn SystemPropertiesComputerName.exe EACCES`
and the identical error for `netplwiz.exe`, on every attempt, on this
real dev machine. Chased down to the actual Win32 error via .NET's
`[System.Diagnostics.Process]::Start()` with `UseShellExecute=$false`
(the same `CreateProcess` path `spawn()`/`execFile()` use) against both
targets directly — both threw **Win32 error 740,
`ERROR_ELEVATION_REQUIRED`**, not a generic permissions problem.
`SystemPropertiesComputerName.exe` and `netplwiz.exe` **both carry a
manifest that requires administrator privileges merely to start**, not
just to make a change inside them — confirmed this isn't new to the
`openRenamePc()` addition, `netplwiz.exe` via `openLocalAccountPassword()`
had silently had this exact same bug since that method was first added
(it has always used `execFile()`/plain `CreateProcess`, which categorically
cannot honor an elevation-required manifest at all, regardless of exit-code
vs. event-based error detection — fixing the exit-code bug alone would
still have left this path broken, just with a different, equally-wrong
error).

**The actual fix**: `launchDetached()` was replaced with
`launchViaShellExecute()` — a hidden `powershell.exe -WindowStyle Hidden
-Command "Start-Process -FilePath '<path>' -ArgumentList '<arg>'"` shim,
the same mechanism `runSmartClean()` already uses one method below it in
the same file, minus `-Verb RunAs` (deliberately — letting the target's
own manifest decide whether elevation is needed, rather than forcing it
unconditionally the way SmartCleanAI's confirm-gated admin action does).
`Start-Process` performs a real `ShellExecute`, which is what actually
honors a `requireAdministrator` manifest (showing the normal Windows UAC
consent prompt, or silently auto-approving it on a machine whose UAC
policy is configured that way — confirmed directly: `Start-Process`
against both targets from this exact non-elevated shell succeeded where
plain `CreateProcess` failed with 740) — `CreateProcess` (what `spawn()`/
`execFile()` always call, with or without `shell: true`) has no mechanism
to request or honor this at all. Applied uniformly to **every** item that
goes through this helper, including `control.exe` targets that don't need
elevation and already worked fine via plain `CreateProcess` — so a future
admin-only classic applet added to this tab can never silently
reintroduce this same failure. Same `WINDOWS_POWERSHELL_EXE` absolute-path
constant `runSmartClean()` already uses (never the bare `powershell` name
— see that method's own comment for why), and the same "no `detached:
true` on this shim" rule (confirmed by that method's own prior testing
to silently break a nested `Start-Process` call).

**Tested, for real, not just compiled**: `npm run typecheck`/`npm run
build` both pass clean. The actual compiled behavior was verified end to
end on this real machine via the exact EnumWindows-before/after-diff
methodology this whole feature was designed against — not just "the
promise resolved `ok:true`":
- The original `launchDetached()` (`execFile`, exit-code-based) was
  confirmed to report a false error for `intl.cpl` despite a real window
  opening.
- The intermediate `spawn()`+event version was confirmed to correctly
  report `ok:true` for `control.exe` targets (`intl.cpl`/`timedate.cpl`/
  the input-hotkeys CLSID — all three opened real, confirmed-via-diff
  windows) but to report `ok:false` with a real, reproducible `EACCES`
  for `SystemPropertiesComputerName.exe`/`netplwiz.exe` specifically.
- `[System.Diagnostics.Process]::Start(UseShellExecute:$false)` against
  both failing targets directly reproduced the same failure with the
  real Win32 error code exposed: 740 (`ERROR_ELEVATION_REQUIRED`).
- The final `launchViaShellExecute()` design was run against all 5
  targets (`openSystemLocale`/`openTimeZone`/`openInputHotkeys`/
  `openRenamePc`/`openLocalAccountPassword`) in one pass: all 5 reported
  `ok:true`, and an EnumWindows diff confirmed 4 genuinely new windows
  appeared ("Region", "Date and Time", "Text Services and Input
  Languages", "User Accounts"); the 5th (`SystemPropertiesComputerName.exe`
  → "System Properties") reused an already-open instance from an earlier
  manual test in the same session rather than opening a second window —
  confirmed via `Win32_Process.CreationDate` that this is this specific
  classic dialog's own singleton behavior (it activates an existing
  instance instead of spawning a duplicate), not a failure of the new
  launch path — and separately confirmed that instance really was
  running elevated (a non-elevated `Stop-Process`/`taskkill` against it
  was refused with "Access is denied"), which is itself further
  confirmation that a `ShellExecute`-based launch really did trigger (or
  silently auto-approve) the manifest's elevation requirement, exactly as
  intended.
- The `netplwiz.exe` ("User Accounts") and `SystemPropertiesComputerName.exe`
  ("System Properties") windows opened during this verification are both
  still running elevated and were left open on this dev machine (neither
  could be closed from this non-elevated session) — same "harmless
  leftover elevated test window, close by hand later" precedent already
  documented elsewhere in this file for SmartCleanAI testing.
**Not tested**: an actual click-through inside the running Electron app
itself (no GUI display available this session) — the service-level logic
was exercised directly via equivalent standalone Node scripts against the
real compiled command strings, not by clicking the real buttons in a
live window. Confirm on a real machine that each button's click still
feels instant and that a genuine (non-silently-auto-approved) UAC prompt
appears correctly for Rename/Local account password on a normally-
configured machine.

### Device Information moved off Dashboard onto System Info (2026-08-29, later)

Real user feedback: the Dashboard page's "Device Information" card
(`DeviceInfoPanel.tsx`, backed by `systemInfo.getHardwareInfo()` —
serial number, brand/model, OS, CPU, RAM, GPU, storage) was redundant
next to the System Info page's own, more detailed hardware card (backed
by `assetSync.getSystemInfo()` — the near-verbatim port of the old
collector's `Get-SystemInfo`), and the user specifically didn't want two
different hardware summaries on two different pages.

- **`DeviceInfoPanel.tsx` deleted outright**, its usage removed from
  `DashboardPage.tsx`, and its now-unused `deviceInfo.*` i18n keys
  removed from both locale files. **`systemInfo.getHardwareInfo()` and
  its IPC channel are NOT dead code** and must stay — `EndpointBridge`
  still calls it for this machine's serial number (device identity for
  the websocket connection), and `getInstalledPrograms()` (the sibling
  API on the same `SystemInfoApi`) still backs `LogsPage.tsx`'s
  "Installed Programs" tab. Only the Dashboard-page *display* of this
  data was removed, not the underlying service.
- **System Info's own hardware card was missing 3 fields the old
  collector's PC Info panel always showed** — confirmed by grepping
  `ITAssetSync.ps1`'s `Add-WpfReadOnlyRow` calls directly: **Mainboard**,
  **BIOS** (version), and **GPU**. All three were already being *fetched*
  (`AssetSystemInfo.Mainboard`/`.BIOSVersion`/`.GPU`, already submitted
  to the server on save) but never actually *rendered* on this page — a
  real, confirmed gap, not a hypothetical one. Added as three more
  `InfoRow`s (`CircuitBoard`/`Microchip`/`Monitor` icons respectively).
  Conversely, System Info already shows `MacAddress`/`OSBuild`, which the
  old collector's panel never displayed at all — the two field sets were
  never a strict superset of each other in either direction; don't
  assume "port everything from the old collector" is a one-way street.
  `CurrentUser` was deliberately **not** added as a display row — the
  old collector never showed it as a labeled field either, only used it
  internally as a default value candidate (see `ITAssetSync.ps1` line
  ~1584); adding a UI row for it would be new scope, not parity.

### Log retention default changed 30 days → 3 years (2026-08-29, later)

`DEFAULT_RETENTION_SETTINGS` in `shared/monitoring.ts` (the fallback a
fresh install's `settingsStore.ts` uses when no local retention-settings
file exists yet, and `SettingsPage.tsx`'s own initial `useState` before
the real value loads) changed from `{ value: 30, unit: 'days' }` to
`{ value: 3, unit: 'years' }` — explicit user decision. Sizing context
that came up in the same conversation, worth keeping in mind for any
future default-retention discussion: this monitoring data (app-session/
system/process-blocked/file-opened/usb-device events) is stored
**per-machine only**, never centrally aggregated (only pulled on-demand
via Endpoint Control) — a real machine's own "Log storage used" reading
was 109.7 KB across 8 days at the time this was decided, so even a heavy
user's 3-year local footprint should land in the tens-of-MB range per
machine, not a real disk-space concern.

### Non-functional search box removed from Topbar (2026-08-29, later)

`Topbar.tsx`'s "Search devices, users, or logs..." input had no `value`/
`onChange`/state binding at all — a leftover from the original BrokenHart
UI design that was never actually wired up. Typing into it silently did
nothing, which read as a real bug to a user who tried it. Removed
outright (replaced with a plain `flex-1` spacer to keep the other topbar
controls right-aligned as before) rather than left in place or built out
— building real cross-page search (devices/logs/etc.) was explicitly
deferred, not requested. The unused `topbar.search` i18n key was removed
from both locale files too.

### Daily auto-sync (2026-09-07)

**Real user question, traced back to a real gap**: the Dashboard's
"ไม่อัปเดตข้อมูลเกิน 60 วัน" warning (see "Long tables & scroll-to-top
button" → "Audit sweep (2026-09-04)" for its explanatory tooltip) counts
assets whose `Asset.last_sync` hasn't moved in 60+ days — and
`last_sync` only ever updates when a human opens an asset-sync tool and
manually clicks submit (`legacy._submit()` only stamps it on
`action == "submit"`, never on a plain `getOptions`/`getAsset` lookup —
see `routers/legacy.py`). A machine in daily active use could still sit
"stale" for months, since ordinary use (turning it on, opening other
programs) never touches this at all. The user asked whether this daily
re-sync should live in the legacy PowerShell collector or in Endpoint
Smart Guard — **confirmed: Endpoint Smart Guard only**, since it already
runs continuously in the background (Process Control/USB Control need
it to) and already has an asset-sync client (`assetSync/
assetSyncClient.ts`) doing the identical `/exec` job — the legacy
collector is launched deliberately and rarely reopened once a machine is
set up, which is the actual reason this problem exists in the first
place.

**Built**: `client/dashboard/src/main/assetSync/dailyAssetSync.ts`'s
`runDailyAssetSyncIfDue(client)`, called once from `main/index.ts`'s
`app.whenReady()` handler right after `assetSyncClient` is constructed
— fire-and-forget (`.catch(() => {})`), never blocking startup.

- **Checked only at app start, never a background interval/poll loop of
  its own** — matches the "no continuous beaconing" reasoning already
  established for `EndpointBridge`'s own persistent-but-quiet connection
  (see "Endpoint Control" → "Phase 3, first attempt (superseded)"): this
  app already starts once per boot/login and stays resident, so "checked
  at every start, skip if already done today" is a good proxy for "once
  a day while the machine is genuinely in use" with zero new scheduled
  network activity.
- **Last-success timestamp persisted in a plain JSON file**
  (`asset-sync-state.json` under `app.getPath('userData')`, same tier as
  `AppSettingsService`'s own state file — not `%ProgramData%`, since it's
  a per-install cosmetic/scheduling detail, not a contract with the
  Windows Service) — `{lastSuccessAt: <epoch ms>}`, only ever updated
  **on a successful submit**. A failed attempt (server unreachable, not
  yet configured) leaves the timestamp untouched, so the very next app
  start tries again rather than waiting a full day from a failed attempt
  — an extra sync landing a day early is harmless (the server just
  overwrites the same row), so this deliberately favors "retry readily"
  over "strict once-per-24h."
- **Only ever re-submits an already-registered asset** — calls
  `client.getAsset(serial)` first and bails out silently unless
  `existing.asset.User` is non-empty (a real owner already on file, the
  same "non-empty User means owned" convention `ExistingAssetRecord`'s
  own doc comment already states). A never-registered machine (no
  record, or a stock/no-owner asset) has nothing safe to auto-fill —
  Department/Branch/Email need a human pick the first time — and is left
  entirely to System Info's existing manual flow, unchanged.
- **Resubmits fresh hardware info + the existing owner's fields
  unchanged** — rebuilds `AssetSubmitData` from a fresh
  `getAssetSystemInfo()` call (so CPU/RAM/storage/OS-build etc. stay
  current) plus `existing.asset`'s own User/Department/Branch/Email/
  Phone/TelegramChatId/Antivirus/AVExpireDate verbatim — never asks the
  user anything, never changes ownership. `StockOnly` is always sent
  `false`, since only an owned asset (this function's own precondition)
  ever reaches the submit call.
- **No IPC/renderer involvement at all** — this is a silent, main-process
  -only background action with no UI of its own (no toast, no visible
  status), matching the "auto" framing the user asked for.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: an actual real submit against a live backend, or a real
multi-day run proving the "once per day" gating behaves correctly over
real elapsed time (no GUI display and no live Central server configured
this session) — confirm on a real machine with a real `.itkey` imported
and a real already-registered asset before relying on this: first launch
after import should trigger an immediate sync (no prior state file), a
second launch the same day should skip it (log/verify via the state
file's `lastSuccessAt`), and `Asset.last_sync` should visibly move on
the web dashboard after a real successful run.

**Follow-up, same day — auto-start at Windows login.** The daily-sync
feature above only ever runs when this app actually starts, and the
user asked a sharp follow-up question that exposed a real gap: **there
was no auto-start mechanism at all anywhere in this codebase** (searched
both the Electron app itself and `client/installer.iss` — neither
registers a Startup/Run entry). The app only ever ran because someone
ticked "Launch" right after install or manually reopened it — turning
the computer on was never the same thing as opening the program, so a
rebooted machine that nobody manually reopens would silently stop
running Process Control/USB Control enforcement *and* the daily sync
both, for as long as it stayed unopened. Confirmed with the user: fix
this by making Endpoint Smart Guard auto-start at every Windows login.

- **`main/index.ts`'s `app.whenReady()` now calls
  `app.setLoginItemSettings({ openAtLogin: true, args: ['--auto-launch'] })`**
  unconditionally on every real launch — cheap and idempotent (Electron/
  Windows no-ops if the value's already set), so this needs no separate
  "first run only" guard or Settings toggle.
- **`--auto-launch` is a custom CLI flag passed back by Windows on the
  login-triggered relaunch, checked via `process.argv.includes(...)`**
  (`isAutoLaunch`, computed at module scope) — deliberately not
  Electron's own `app.getLoginItemSettings().wasOpenedAtLogin`
  detection, which has real platform-specific quirks; a custom flag is
  unambiguous and matches this exact file's own existing convention for
  CLI-flag-driven behavior (`--is-another-instance-running`,
  `--check-uninstall-password-required`, `--verify-uninstall-password-file`
  — see the uninstall-CLI dispatch at the top of `main/index.ts`).
- **An auto-launched instance starts hidden in the tray instead of
  popping the window up** — `createWindow()`'s `ready-to-show` handler
  now only calls `mainWindow?.show()` when `!isAutoLaunch`. Deliberately
  **not** implemented by calling `performCloseToTray()` right after
  creation — that function has its own side effects (arms the lock,
  can show a Process Control nag) that assume a real "the user just
  closed this" moment, not "starting up already hidden"; skipping the
  initial `.show()` call is the simpler, correct equivalent. The window
  object still exists and is fully functional the moment it's revealed
  — the tray icon's existing `click` handler (`mainWindow?.show()` +
  `.focus()`) already works unchanged, no new code needed to make a
  hidden-since-launch window reopenable.
- **No Settings toggle to disable auto-start was requested or built** —
  if this ever needs to become opt-out, `openAtLogin` would need to
  become a stored, user-configurable value (same tier as
  `AppSettingsService`'s display-name setting) instead of a hardcoded
  `true` on every launch; don't add that speculatively without being
  asked.

**Tested**: `npm run typecheck` and `npm run build` both pass clean.
**Not tested**: an actual Windows login after a real install to confirm
the registered Startup entry actually exists (`shell:startup` / Task
Manager's Startup Apps tab) and that a login-triggered launch really
does arrive with `--auto-launch` and stays hidden — no real
install/reboot cycle available this session.

**Real rebuild, done in a later session (2026-09-07, same day)**: both
the daily-sync feature and the auto-start fix above had only ever been
verified via `npm run typecheck`/`npm run build` (compile-only, writes
to `out/`) — the actual distributable had gone stale. Rebuilt for real:
`npm run dist:win` in `client/dashboard` (fresh `dist/win-unpacked/
Endpoint Smart Guard.exe`), `dotnet publish -c Release -r win-x64
--self-contained false` in `client/process-control-service` (fresh
`publish/` output — this component's own source hadn't changed, but the
bundled installer needs a `publish/` folder to exist), then `ISCC.exe
client/installer.iss` — compiled clean, produced
`client/output/ITAssetSync-Setup-v5.3.exe`. Confirmed the new code
actually made it into the rebuilt bundle by grepping the compiled
`out/main/index.js` for `auto-launch`/`asset-sync-state`/
`runDailyAssetSyncIfDue` — all present (the previous `dist/win-unpacked`
build, dated Aug 31, predated both features entirely). **Still not
tested**: same gap as above — a real install/reboot cycle on a real or
disposable machine to confirm the Startup entry registers and a
login-triggered launch actually arrives hidden with `--auto-launch`, and
that the daily sync fires for real against a live backend.

Replaces the original Phase 3 design's manual "Central server" entry
form (a free-typed Server URL + API token pair in Settings) with a
Manager-driven, file-based enrollment flow — explicit user decision,
reached after a real security question ("if someone copies this token,
what does the RSA server-authenticity check actually protect against?"
— answer: it stops the client trusting a *fake server*, it does nothing
to stop a *valid* token being reused against the *real* server; that's
what this feature is actually for).

**Confirmed design, after two rounds of narrowing with the user:**
- **One shared token for every device, not per-device.** A per-device,
  individually-revocable token scheme (reusing the existing `ApiToken`
  Bearer-token model built for Phase B collector logins) was proposed
  first, but explicitly rejected — the user wants exactly one value
  across the whole fleet, where **regenerating immediately invalidates
  whatever was there before, everywhere at once** (an org-wide kill
  switch if a device's key file ever leaks — "generate a new one, the
  old one already stopped working, so it doesn't matter if whoever had
  it left"). This is deliberately simpler than `ApiToken`, and doesn't
  reuse it — `ApiToken` remains exactly what it was (per-user Bearer
  tokens for Phase B collector logins), untouched by this feature.
- **Stored as a plain DB-backed `Setting` value**
  (`runtime_config.KEY_ENDPOINT_API_TOKEN`, via the same
  `get_value()`/`set_value()` pattern as the Telegram bot token / SMTP
  password), compared directly (`token == runtime_config
  .endpoint_api_token(db)`) wherever device auth already happens — same
  as the static `.env` `API_TOKEN` it sits alongside. **Not hashed** —
  consistent with how the static token and other DB-stored secrets
  (SMTP password, TOTP secrets) already work in this app; see
  `runtime_config.py`'s own module docstring on the DB already being
  inside the trust boundary.
- **Checked ALONGSIDE the static `.env` `API_TOKEN`, never replacing
  it**, in all three device-auth checkpoints: `legacy.exec_endpoint()`,
  `routers/endpoint.py`'s `require_device_auth()`, and the `/api/endpoint
  /ws` websocket handshake. This keeps every already-deployed PowerShell
  collector `.exe` (built with the static token baked into
  `config.json`) working untouched — this feature is additive, not a
  migration.
- **Web UI**: a new "Generate Api Key" card inside the existing
  Settings → Endpoint Control tab (`?tab=endpoint`, already
  supervisor-only end to end, so no new gating needed) —
  `POST /settings/endpoint/api-key/generate` (`require_supervisor()`)
  generates a fresh `secrets.token_urlsafe(32)`, overwrites the DB
  value, and re-renders the settings page with the raw token shown/
  downloadable **exactly once, in that one response only** — same
  "shown once, never retrievable again" convention as the recovery
  code / TOTP setup secret elsewhere in this app. A plain `confirm()`
  fires before generating whenever a key already exists (regenerating
  is disruptive — every device on the old file needs a new one — but
  reversible-by-redo, not a typed-word-modal-tier action).
- **Download file format**: base64-encoded JSON
  (`{"serverUrl": ..., "token": ...}`), built and downloaded
  client-side via a `data:` URI (`<a download>`, matching this app's
  other client-side "download a generated value" patterns), extension
  `.itkey`. This is **obfuscation, not real cryptography** — deliberate,
  discussed tradeoff: a passphrase-based encryption scheme was
  considered and rejected as adding friction with no real gain here,
  since the actual security boundary is "only a Manager can generate
  it" + "old values die immediately on regenerate", not keeping the
  file's *contents* secret from a sophisticated attacker who already
  has the file.

**Dashboard side (`client/dashboard/`) — this REPLACES the "Central
server" manual entry form, not a mode alongside it:**
- `EndpointBridgeConfigService` (`main/endpointBridge/
  endpointBridgeConfig.ts`) rewritten: the stored config file
  (`endpoint-bridge-config.bin`, renamed from the old plaintext `.json`
  — a fresh file, not migrated, since the old plaintext config held at
  most a URL with no real secret in any deployment so far) is now
  **encrypted at rest via `safeStorage`** (Windows DPAPI, tied to this
  Windows user account) — same mechanism `LockManager`/`LogStore`
  already use for the lock password / log encryption key. This stops a
  plain copy of the config file (backup, USB stick, another machine)
  from handing over a readable token; it does **not** protect against
  something with a live, decryption-capable session on this exact
  machine/user account — a different threat this can't address, same
  caveat as every other `safeStorage` use in this app.
- **The real token never round-trips to the renderer, ever, not even to
  redisplay it** — `getView()` returns only `{apiBaseUrl, hasApiToken}`
  (`EndpointBridgeConfigView`), never the actual value; only `get()`
  (main-process consumers — `assetSyncClient.ts`, `EndpointBridge`'s
  websocket connection) sees the real config. This was itself a
  standalone bug fix along the way: the OLD manual-entry form fetched
  and displayed the real token in a `PasswordField` with a hold-to-
  reveal eye button — the eye button only hid it visually; the real
  value was already sitting in the renderer's React state/DevTools
  regardless of whether it was ever pressed. Removing the manual-entry
  form entirely (see below) made this moot, but the principle — a real
  access-control credential must never be sent to the renderer just to
  redisplay it — applies to any future secret this app manages too.
- **`setConfig`/`getConfig` IPC replaced with `getStatus`/
  `importApiKeyFile`.** `importApiKeyFile()` opens a native
  `dialog.showOpenDialog` file picker (filtered to `.itkey`), reads +
  base64-decodes + JSON-parses the file, validates the
  `{serverUrl, token}` shape, and saves via
  `EndpointBridgeConfigService.setFromKeyFile()`. There is no manual
  URL/token text-entry anywhere in this app any more.
- **New first-run gate, `ApiKeyGate.tsx`** — shown in `App.tsx` right
  after the existing `LockScreen` password/recovery-code setup
  completes (`status.state === 'unlocked'`), for as long as
  `endpointBridge.getStatus().hasApiToken` is false. Deliberately no
  skip/cancel path — "without a real server URL + token this app has
  nothing to talk to, so there is nothing useful it could do in the
  meantime anyway" was the reasoning; matches the user's explicit
  requirement that the app must be unusable until a valid file is
  imported. Once imported, the app proceeds to the normal `HashRouter`
  and never asks again (same persistence model as `LockScreen`'s
  password).
- **Settings page's old "Central server" card replaced** with a
  read-only status line (current `apiBaseUrl`, or "not configured") plus
  an "Import Api Key file" button — for the case a Manager regenerates
  the key later and this device needs the new file. No way to type a
  URL/token by hand exists anywhere in the UI.

**Tested (backend only, via a real `fastapi.testclient.TestClient` run
against a temp SQLite DB)**: generate → raw token appears in that one
response and persists in the `Setting` row; the static `.env` token
still authenticates `/exec`; the newly generated token authenticates
both `/exec` and the `/api/endpoint/ws` websocket; a bogus token is
rejected on both; regenerating immediately invalidates the previous
token everywhere while the new one works; a non-supervisor (Admin role)
gets a 403 attempting to generate. **Not tested**: the dashboard side
end-to-end (no GUI display this session) — confirm the real click-through
(Generate on the web → download `.itkey` → fresh install's `ApiKeyGate`
→ import → app proceeds → asset sync / websocket actually connect) on a
real machine before relying on it.

### Real production bug (2026-08-29, later): downloaded `.itkey` file always failed to import

**Reported by the user**: imported a freshly-downloaded `.itkey` file into
`ApiKeyGate.tsx` and got "That file isn't a valid Api Key file." every
time, on the very first real attempt to use this feature end-to-end (the
"Not tested" gap flagged directly above this section — confirmed to have
actually been broken, not just untested).

**Root cause: a `data:...;base64,<encoded>` URI does not save the base64
*text* to disk — it saves the *decoded* bytes.** `settings.html`'s
download script built the file this way on purpose (see "Download file
format" above — the intent was an obfuscated, not-plaintext-at-a-glance
file), but a `data:` URI's `;base64,` marker tells the browser "this
payload is base64-encoded", so when `<a download>` saves it, the browser
decodes it first — the actual downloaded `.itkey` file therefore
contained the **plain JSON text** (`{"serverUrl":...,"token":...}`), not
the base64 string the filename/design intended. Meanwhile
`main/index.ts`'s `endpointBridge:import-api-key-file` handler reads the
file's raw text and unconditionally `Buffer.from(raw, 'base64')`s it,
expecting *that* to be the base64 layer — base64-decoding plain JSON text
produces garbage, `JSON.parse` throws, and the importer reports
`invalid_file`. Every `.itkey` ever downloaded before this fix is
affected; there was no scenario where this worked.

**Fixed** in `settings.html`'s download script: build a `Blob` from the
base64 string and download it via `URL.createObjectURL(blob)` instead of
a base64 `data:` URI — a Blob's bytes are saved exactly as given, with no
implicit decode step. `main/index.ts`'s import side was already correct
and needed no change. **Requires a backend redeploy
(`docker compose up -d --build app`) and a fresh "Generate Api Key" —
any `.itkey` file downloaded before this fix is unrecoverably broken and
must be regenerated, not just re-downloaded.**

**Lesson for any future "download a generated value as an obfuscated
file" feature in this app**: a base64 `data:` URI is for embedding
already-base64-encoded *binary content* (an image, a PDF) so the browser
renders/saves the *decoded* result — it is the wrong tool whenever the
goal is a file whose saved bytes must literally *be* the base64 string.
Use a `Blob([theString])` + `URL.createObjectURL()` for that case instead.

### `endpoint_api_token_generated_at` / `_generated_by` (2026-08-29, later)

Added at the user's request, right after the bug above was fixed — the
"Generate Api Key" card had no way to tell whether the currently-active
key was generated five minutes ago or a year ago, or by whom.

- Two new flat `Setting` keys, same `get_value()`/`set_value()` pattern as
  every other runtime config value: `KEY_ENDPOINT_API_TOKEN_GENERATED_AT`
  (an ISO datetime string) and `KEY_ENDPOINT_API_TOKEN_GENERATED_BY` (the
  generating user's `username`, read from `request.session.get("user")`
  at the moment `/settings/endpoint/api-key/generate` runs). Both are
  stamped alongside `KEY_ENDPOINT_API_TOKEN` in the same request/commit —
  **purely informational**, never read by any auth/expiry check.
  `runtime_config.endpoint_api_token_generated_at(db)` parses the stored
  string back to a `datetime` (returns `None` if empty/unparseable, e.g. a
  key generated before this existed).
- Rendered on `/settings?tab=endpoint` next to the "ตั้งค่าไว้แล้ว" badge
  as "(สร้างล่าสุด: dd/mm/yyyy HH:MM โดย \<username\>)" — same
  `strftime('%d/%m/%Y %H:%M')` convention every other timestamp display in
  this app already uses (see `endpoint_control_detail.html`). Only
  rendered when present, so a pre-existing key from before this change
  just shows the bare badge with no parenthetical, no error.
- No DB migration — both are plain new rows in the existing `settings`
  key/value table, not new columns.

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

## Staff accounts: signatures + manual assignment

### Signature images (F-IT-01 print)

`User.signature` (`LargeBinary`) + `User.signature_mime` — an uploaded
PNG/JPG, capped at 300KB, stored as raw bytes **in Postgres**, not on
disk: the app container has no persistent volume for arbitrary uploads
(only `../docs` is mounted, and that's read-only), so anything saved to
the container's own filesystem is lost on the next `up -d --build app`.
Storing it in the same table as everything else also means it's covered
by the existing `mysqldump` backup with zero extra work.

- Uploaded from the consolidated per-user edit modal on
  `/settings?tab=staff` (`users_set_signature()` in `web.py`) — any
  logged-in admin can manage this, same as every other action already on
  that tab (that page has never been supervisor-gated as a whole).
- Served via `GET /users/{id}/signature-image` (raw bytes + correct
  `Content-Type`, 404 if none) — used as an `<img>` src both in the edit
  modal's preview and on `ticket_print.html`.
- **"ผู้ซ่อม"** on the print (`ticket.assignee`) shows that user's own
  signature directly — it's already a real FK, no extra config needed.
- **"ผู้ตรวจสอบ"** — **redesigned 2026-09-10, see "'ผู้ตรวจสอบ' — org-wide
  default + per-ticket override" below for the current design.**
  `Ticket.verified_by` is still a plain text column (not a FK), but it's
  no longer free-typed and no template/route treats it as the source of
  truth — the new `Ticket.verified_by_user_id` FK, resolved via
  `_resolve_ticket_verifier()`, is. `runtime_config.KEY_VERIFIER_SIGNATURE_USER_ID`
  (below) is the **org-wide default for every ticket** (not a legacy
  fallback), overridable per-ticket only by a Manager clicking "ตั้งเป็น
  ผู้ตรวจสอบ" on that specific ticket. It's still set via
  `POST /settings/verifier-signature` (**supervisor-only**,
  `require_supervisor()`), restricted to
  supervisor-role (Manager) users only.
  - **UI**: not a standalone dropdown card, and not inside the per-user
    edit modal either — a per-user "ใช้ลายเซ็น" switch inline in the
    **staff table's สถานะ column** on `/settings?tab=staff` (right under
    the account-status badge, alongside the "ใช้งานบัญชี" switch — see
    "Staff table สถานะ column" below), rendered only for Manager-role
    rows (`u.role == 'supervisor'`; the row doesn't exist at all for
    Admin-role users). Turning a switch on posts that row's own `user_id`
    to `/settings/verifier-signature`; turning off the currently-active
    one posts `""`. Since the setting only ever holds one id, turning a
    different user's switch on naturally replaces whoever was active — no
    separate "off" step needed, but the switch's `<form>` still confirms
    first (`onsubmit="return confirm(...)"`, naming the currently-active
    person) since the previous person's switch will silently flip back to
    off. The route itself also rejects a target with no `signature`
    uploaded (mirrors the switch's disabled+tooltip state client-side —
    never trust the disabled attribute alone as the real boundary).
    Deleting the active verifier's own signature
    (`/users/{id}/signature/delete`) auto-clears the setting in the same
    request, so the switch can never show on-and-disabled at once.

DB migration (run once on each environment):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE users ADD COLUMN IF NOT EXISTS signature BYTEA;
ALTER TABLE users ADD COLUMN IF NOT EXISTS signature_mime VARCHAR(30);
"
```

### "ผู้ตรวจสอบ" — org-wide default + per-ticket override (2026-09-10)

**Real user report, with 3 screenshots**: on the printed F-IT-01, the
"ผู้ตรวจสอบ" **name** showed the ผู้ซ่อม (repairer)'s name instead of the
actual verifying manager's, even though the printed **signature** image
was already correct.

**Root cause, confirmed by reading the code, not guessed**: before this
change, `Ticket.verified_by` was a genuinely free-typed field —
`ticket_detail.html`'s resolve form pre-filled it with the logged-in
user's name purely as a *default*, editable before submit, with a
`localStorage`-backed `<datalist>` history for convenience. Meanwhile
the **signature** shown next to it came from a completely independent
source: the single org-wide `KEY_VERIFIER_SIGNATURE_USER_ID` default
(one Manager, toggled via the staff table's "ใช้ลายเซ็น" switch — see
"Signature images" above). In practice, whoever actually clicks
"บันทึก"/"บันทึกและปิดงาน" is very often the repairer themself — and
unless they remembered to manually overwrite "ผู้ตรวจสอบ" with the real
verifying manager's name, the printed name silently stayed the resolver
(the repairer), while the signature kept showing the separately-
configured Manager — two independent sources that were never guaranteed
to agree.

**First fix attempt (superseded within the same session, kept here only
as history)**: locking "ผู้ตรวจสอบ" to whoever submits the resolve form
(`Ticket.verified_by_user_id` stamped from the session in
`ticket_resolve()` on every submit). The user reviewed this and asked
for something different — see below for what actually shipped.

**Final design, confirmed by the user**: "ผู้ตรวจสอบ" is the org-wide
`KEY_VERIFIER_SIGNATURE_USER_ID` default for every ticket (**not** a
fallback — it's the everyday, primary source now), **unless a Manager
has explicitly overridden it for that one specific ticket** via a new
"ตั้งเป็นผู้ตรวจสอบ" button, visible only to supervisors. This is a
genuine architectural reversal from the first attempt above — resolving
a ticket no longer touches the verifier at all:

- **`ticket_resolve()` no longer touches `verified_by`/
  `verified_by_user_id` in any way** — neither field is set/read there
  any more, on either "บันทึก" or "บันทึกและปิดงาน". Whoever happens to
  submit the resolve form has no bearing on who "ผู้ตรวจสอบ" is.
- **New `POST /tickets/{id}/verifier`** (`ticket_set_verifier_self()` in
  `web.py`) — the only place `Ticket.verified_by_user_id`/`.verified_by`
  are ever written. Manager-only (`me.role == UserRole.SUPERVISOR`, a
  plain 403 otherwise — the button itself is also only rendered for
  `is_supervisor` in the template, but the server-side check is the real
  boundary). Sets both fields to whichever Manager clicks it,
  **immediately** (its own POST, independent of the resolve form and its
  own commit) — overriding the org-wide default for *this ticket only*,
  every other ticket is unaffected. **Logged**: a new
  `EventType.VERIFIER_CHANGED` `TicketEvent` row (`actor` + a note
  naming the new verifier) is added in the same request, so
  `ticket_detail.html`'s "ประวัติ" timeline shows who changed it and
  when — satisfies the user's explicit "เก็บ Log ตรงนี้ไว้ด้วย" ask.
- **`_resolve_ticket_verifier(db, ticket)`** (`web.py`) is the *one*
  place that decides whose `User` row is "ผู้ตรวจสอบ" for a given ticket
  — `ticket.verified_by_user_id` (the per-ticket override) **first**,
  else the org-wide `KEY_VERIFIER_SIGNATURE_USER_ID` default. Every
  caller that needs the verifier's signature or name goes through this
  one function: `ticket_print()`, `print_template_edit()`'s live
  preview, both branches of `_render_print_template()` (coordinate-mode
  HTML and Excel cell-mode), `ticket_detail()`, and the tickets xlsx
  export (`report_tickets_export()`). This mirrors the same "one
  resolver, every caller" precedent `print_templates.resolve_fields()`
  already established for the Print Template Designer.
- **The printed/exported NAME is never read from the `Ticket.verified_by`
  text column directly anywhere anymore** — `ticket_print.html`,
  `print_templates.py`'s `"result.verified_by"` field resolver (now
  takes the same `verifier` object every image resolver already did),
  `ticket_detail.html`'s "ผลการแก้ไข" card, and the tickets xlsx export
  all render `(verifier.full_name or verifier.username)` from the live-
  resolved `User`, never the stored text. This is deliberate and
  important: the org-wide toggle can change at any moment behind a
  ticket's back, and reading a stale stored name would silently
  reintroduce the exact name/signature mismatch this whole redesign
  exists to prevent. `Ticket.verified_by` (text) still exists as a
  column and is still written by the override button (for anything that
  wants a quick raw-column read), but nothing treats it as the source of
  truth for display/print any longer.
- **No fallback for a missing signature — the box just stays blank.**
  Explicit user correction: don't fall back to some *other* person's
  signature if the resolved verifier (default or override) hasn't
  uploaded/drawn one yet — `ticket_print.html`'s existing `{% if
  verifier and verifier.signature %}` guard already does exactly this
  (unchanged), so no code change was needed there, only confirming the
  behavior stayed correct through the redesign.
- **The per-ticket override hotlink**: `ticket_detail.html` shows "ผู้
  ตรวจสอบยังไม่มีลายเซ็นต์ — อัปโหลดหรือวาดลายเซ็นต์ที่หน้าตั้งค่า" (linking
  to `/settings?tab=staff&open_modal=editModal-{{ verifier_id }}`) when
  the *currently-resolved* verifier — default or override, not
  necessarily the viewer — has no signature yet. Any logged-in admin can
  manage any user's signature from the staff table already (see
  "Signature images" above), so the link always points at the right
  person's own edit modal regardless of who's viewing the ticket.
- **The org-wide toggle (`KEY_VERIFIER_SIGNATURE_USER_ID`, the "ใช้ลายเซ็น
  ผู้ตรวจสอบ" switch) is unchanged and is the everyday path** — not a
  fallback for legacy data (there is no legacy-ticket concept here; every
  ticket, old or new, resolves the same way).

**Signature image positioning + consistent sizing** (same batch, real
user feedback: "move the signature right and down a bit, closer to the
dotted line, and make the box the same size/position for both ผู้ซ่อม and
ผู้ตรวจสอบ"): `ticket_print.html` previously rendered each `<img>` with
identical *inline* styles (`max-height:16mm; max-width:100%;
margin:0 auto;`) for both blocks — already nominally "the same," but
visually inconsistent in practice because an uploaded photo of a paper
signature typically carries far more internal whitespace/padding than a
hand-drawn digital signature (which fills its canvas edge-to-edge — see
"Assign-button fix + digital signature drawing"), so the two could look
differently sized/positioned even under identical CSS. Fixed with a
shared `.sig-img-box` class (both blocks now use the exact same markup,
not two independently-styled `<img>` tags): a fixed `16mm`-tall flex box
with `align-items:flex-end; justify-content:flex-end`, pushing whichever
image is inside it toward the bottom-right corner — closer to the "……"
dotted placeholder text in `.role` right below it, and identical for
both ผู้ซ่อม and ผู้ตรวจสอบ regardless of source. **Known limitation, not
fixed by this change**: this doesn't crop or normalize an uploaded
image's own internal whitespace — two signatures with very different
amounts of blank padding baked into the uploaded file itself will still
look different in scale even inside an identically-sized/positioned box.
Fixing that would need real image-processing (auto-crop to the ink's
bounding box) and wasn't asked for; flag it if a user reports this again
specifically about upload-vs-drawn scale, not position.

DB migration (a fresh install's `create_all()` adds this column
automatically):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS verified_by_user_id INTEGER REFERENCES users(id);
CREATE INDEX IF NOT EXISTS ix_tickets_verified_by_user_id ON tickets (verified_by_user_id);
"
```

**Tested**: `TestClient` run against a temp SQLite DB — resolving a
ticket (either "บันทึก"/"บันทึกและปิดงาน") leaves `verified_by_user_id`
`None` (never touched); the print route resolves to the org-wide
default's name + signature when no override exists; a non-supervisor
gets a 403 posting `/tickets/{id}/verifier` directly and never sees the
button on the page; a Manager's override POST immediately updates
`verified_by_user_id`/`.verified_by` and adds a `verifier_changed`
`TicketEvent`; the print route then shows the *overridden* verifier's
name with a correctly **blank** signature box (the override target had
no signature uploaded) instead of falling back to anyone else's; the
"ผู้ตรวจสอบยังไม่มีลายเซ็นต์" hotlink correctly targets the *resolved*
verifier's own edit modal, not the viewer's. **Not tested**: the actual
printed layout and the override button's click interaction in a live
browser (no GUI display this session) — confirm on a real machine that
the signature image sits correctly and the button visibly updates the
page.

### Staff table columns (`/settings?tab=staff`)

`ใช้งานบัญชี` (account active) and `ใช้ลายเซ็น ผู้ตรวจสอบ` (verifier
signature, Manager rows only — renamed from the shorter `ใช้ลายเซ็น` on
2026-09-10 for clarity, see "'ผู้ตรวจสอบ' — org-wide default + per-ticket
override" below) each have **their own dedicated table column** —
`User ID | ตำแหน่ง | สถานะ | ใช้งานบัญชี | ใช้ลายเซ็น ผู้ตรวจสอบ | จัดการ` — not inside
the per-user edit modal, and not crammed together inside the สถานะ
column either. Both of those were tried first and both were explicitly
rejected after the user actually looked at the rendered page:

- **Attempt 1 (in the modal)**: the edit modal was tall enough to need
  scrolling, and the สถานะ column read as mostly empty whitespace next
  to one lone badge.
- **Attempt 2 (stacked inside the สถานะ column, under the badge)**: this
  fixed the modal-height/empty-column problem but created a new one —
  the `<th>สถานะ</th>` header is `text-center`, but a wide column now
  full of left-aligned badge+button+label content made the header text
  visually land nowhere near the actual "ปกติ" badge beneath it, and two
  toggle rows crammed into one already-narrow cell read as overlapping/
  cluttered, not "spread out."
- **Final: give each control its own column.** This is also just the
  standard shape other admin-table UIs use for this (one clearly-labeled
  column per boolean/state, not multiple concepts sharing one cell) —
  the column header itself is the label now, so the cell only needs the
  pill button, nothing else. The สถานะ column went back to holding only
  the status badges (`ปกติ`/`ปิดใช้งาน`/`ล็อก`/etc. + optional 2FA badge),
  `text-center` again, matching its header. An Admin-role row's
  ใช้ลายเซ็น cell renders a plain "—" (not blank, not the control) since
  the feature genuinely doesn't apply to that row.

**Don't re-merge these back into the สถานะ column or into the edit
modal** — both were tried, both were rejected for concrete, observed
reasons above, not just preference.

- **Each toggle is a compact "On"/"Off" pill button (`.status-toggle-btn`,
  `.btn-success`/`.btn-secondary`), not a Bootstrap switch.** A real
  `.form-check.form-switch` was tried first (structurally correct,
  mirroring the pre-existing `.switch-provider` AI Mode toggle) but read
  poorly in practice once actually looked at on a real screen — a tiny
  colored track is ambiguous at a glance, and gets worse once dimmed by
  the opacity Bootstrap applies to a switch the current admin can't
  toggle (their own "ใช้งานบัญชี"). Explicit literal text ("On"/"Off",
  in English — same as the "Auto Queue" rename below, not "เปิด"/"ปิด")
  reads unambiguously without that failure mode. `.status-toggle-btn`
  reuses plain `.btn-success`/`.btn-secondary` — the same green/grey this
  page's own `badge.bg-success`/`badge.bg-secondary` already uses for
  ปกติ/ปิดใช้งาน — rather than inventing a new color. **Don't go back to
  a switch input for these,** and don't convert the icon-button toggles
  used elsewhere in this app (notify-Telegram/Email, etc.) to match —
  this was a scoped, explicit request for these specific controls.
- "ใช้งานบัญชี" posts to the existing `/users/{id}/toggle-active` (a bare
  flip with no body param — see "Common tasks"'s toggle routes — so the
  form needs no hidden input, just `onchange="this.form.submit()"` on the
  checkbox itself); disabled for the row matching `current_user_id`
  (can't deactivate your own account, same guard the route already
  enforces server-side).
- "ใช้ลายเซ็น" keeps the exact same disabled+tooltip-wrapper and
  confirm-before-replacing behavior described above — only its position
  moved, not its logic.
- The edit modal's สถานะการใช้งาน list is now 3 rows (ว่างรับงาน,
  รับแจ้งเตือน Telegram, รับแจ้งเตือนทาง Email) — ใช้งานบัญชี and
  ใช้ลายเซ็น were removed from it entirely, not duplicated.
- **The remaining "ว่างรับงาน" row itself stayed in the modal** (unlike
  ใช้งานบัญชี/ใช้ลายเซ็น above, this one was never moved to the table),
  restyled from the icon toggle to the same `.status-toggle-btn` On/Off
  pill used in "Staff table สถานะ column" above (explicit user decision,
  same session as the Auto Queue/Manual Queue rename below) — its
  `/users/{id}/toggle-available` route and `User.is_available` semantics
  are completely unchanged, only the control shape and (see next bullet)
  its label.
- **Label history for this per-person toggle: "ว่างรับงาน" → "Auto Queue"
  → "พร้อมรับงาน" (2026-09-02, current)**. It was briefly relabeled "Auto
  Queue" in the same session the org-wide `/settings?tab=mode` radio was
  renamed to "Auto Queue"/"Manual Queue" (see "โหมดรับงาน" below) — a
  **real user later reported genuine confusion** from seeing "Auto Queue"
  in two different places in the UI (this per-person toggle in the staff
  modal, and the org-wide assignment-mode radio) and asked whether they
  were the same setting and could be merged into one. They're not
  mergeable — `eligible_admins()` (the round-robin picker **and** the
  self-pull pool-notification target list, confirmed via `assignment.py`/
  `telegram_bot.py`) filters on `User.is_available` regardless of which
  org-wide `assignment_mode` is active, so a per-person "away" flag is
  meaningful under *either* mode and can't collapse into the org-wide
  setting. The actual problem was purely the **shared label text**, not
  the architecture — fixed by renaming just this per-person toggle to
  **"พร้อมรับงาน"** (Available), leaving the org-wide radio's "Auto
  Queue"/"Manual Queue" labels untouched. **Don't rename it back to
  "Auto Queue"** on the theory that the shared name was ever the point —
  it wasn't; the two settings living on two different tables and
  answering two different questions (org policy vs. one person's current
  status) is what always mattered, and giving them visibly different
  names is what actually stops the confusion, not a coincidental naming
  match.

### A lone account in the system is always Manager

If the `users` table has exactly **one row, total, regardless of role**,
that account's ตำแหน่ง is forced to Manager and can't be changed — the
`<select>` in the "ข้อมูลพื้นฐาน" card is rendered `disabled` (plus a
hidden `role=supervisor` input so the form still submits the right value
despite the disabled control not submitting anything itself), and
`users_set_basic()` in `web.py` independently forces
`role = UserRole.SUPERVISOR` server-side whenever
`db.query(func.count(User.id)).scalar() == 1` — **before** the existing
"last admin" demote guard, not after, since forcing to Manager is always
the safe direction and should never trip that guard's error message.
Explicit user decision: several actions are Manager-only (manual ticket
assign, verifier signature, full system reset, data purge) — if the
system's only account were stuck as Admin, there'd be nobody left who
could reach any of them. This is a **different** condition from the
pre-existing `_other_active_admin_exists()` check right below it, which
only ever looks at `role == ADMIN` rows and protects against losing the
last *Admin*, not the last account overall — both guards coexist,
checked in that order (solo-account force first, then the last-admin
guard only when not solo).

### Manual ticket assignment (หัวหน้า only)

The "มอบหมาย / เปลี่ยนผู้รับผิดชอบ" card on `ticket_detail.html` (pick any
staff member from a dropdown, `POST /tickets/{id}/assign`) already existed
before AI Mode/signatures — it was open to any logged-in admin. It's now
**supervisor-only**: `ticket_assign()` calls `require_supervisor()`, and
the template only renders the form for `is_supervisor` (non-supervisors
still see who's currently assigned, just not the picker). This is
separate from `/tickets/{id}/claim` ("รับงาน" self-pull), which stays
open to any admin — claiming an unassigned ticket for yourself and
reassigning someone else's ticket are different levels of authority.

### โหมดรับงาน — how the two existing modes actually behave

**UI labels are Thai again as of 2026-09-25** — the `/settings?tab=mode`
radio options read "มอบหมายอัตโนมัติ" (`round_robin`) / "ดึงงานเอง"
(`self_pull`). These were briefly English ("Auto Queue"/"Manual Queue",
explicit decision at the time — see history below) and reverted back to
Thai during the same session's UI critique fix pass, once re-confirmed
with the user via `AskUserQuestion`: the *original* reason for going
English was that the org-wide radio's label collided with the
per-person availability toggle, which was ALSO called "Auto Queue" at
the time — a real, reported source of confusion ("is this the same
setting?"). That per-person toggle was renamed to "พร้อมรับงาน" (Thai)
in a later, separate fix (see "Staff table สถานะ column" below) — once
that happened, the collision this English label existed to avoid no
longer exists, so reverting to Thai was judged safe and was the
recommended, user-confirmed choice (also restores consistency with the
rest of the app's all-Thai UI text convention). Only the display text
changed — `AssignmentMode.ROUND_ROBIN`/`SELF_PULL` and every internal
reference below are untouched, and this doc keeps using the Thai/
internal names since they're what the code actually says.

- **ตามลำดับ (`AssignmentMode.ROUND_ROBIN`)**: `assign_new_ticket()` in
  `assignment.py` auto-assigns every new ticket to the next eligible
  admin/supervisor in round-robin order (by user id) the moment it's
  created, and flips status straight to `WORKING` — someone is already
  responsible, so it never sits in the "งานค้าง" pile.
- **ดึงเอง (`AssignmentMode.SELF_PULL`)**: new tickets stay `STALLED`
  (unassigned, in the pool) and every eligible admin gets notified; any
  of them can claim it via the "รับงาน" quick-claim button on their
  notification bell (`_topbar.html`) — first to click gets it,
  `claim_ticket()` raises if someone else beat them to it.
- Both modes still allow a supervisor to override via the "มอบหมาย" card
  above at any time, regardless of how the ticket was originally assigned.

## Assign-button fix + digital signature drawing (2026-09-02, built)

**Both parts of this batch are implemented, matching the design write-up
below exactly** — nothing was renegotiated during implementation.

1. `ticket_detail.html`'s assign-form submit button: dropped the
   `bi-arrow-right-circle-fill text-success` icon entirely, replaced with
   plain text **"ยืนยัน"** on the same `btn-primary` background. Same
   form/action, no behavior change.
2. `settings.html`'s existing "ลายเซ็นสำหรับใบพิมพ์" card (per-user edit
   modal, `/settings?tab=staff`) gained a **"อัปโหลดรูปภาพ" / "วาดลายเซ็น"**
   Bootstrap nav-pills + tab-pane pair. The upload tab is the original
   file-input form, untouched. The draw tab is a 320×120 `<canvas>` (a
   `SignaturePad` instance, `backgroundColor: 'rgba(0,0,0,0)'`, created
   lazily on `shown.bs.tab` so it's never sized against a hidden
   element), the 3 confirmed color swatches (ดำ `#000000` / น้ำเงิน
   `#0d6efd` / น้ำเงินเข้ม `#1a3a6b`), a "ล้าง" button, and a "บันทึก"
   button. `signature_pad@4.1.7` loads from jsdelivr, same CDN this app
   already uses for Bootstrap/ApexCharts. "บันทึก" does exactly what the
   design called for: `pad.toDataURL('image/png')` → `fetch()` that URL
   to get a `Blob` → `FormData` under the `file` key → `POST
   /users/{id}/signature` (the *existing* upload endpoint, completely
   unchanged) → on the 303 redirect, `window.location.href = r.url` so
   the page reloads through the existing `flash(..., open_modal=...)`
   mechanism and lands back on the same reopened modal, same as a normal
   form submit. **No backend/model/route change anywhere** — confirmed
   by the design below and true in the actual implementation too, since
   the endpoint only ever cared about content-type + size, both of which
   a small transparent-background canvas export satisfies trivially.

**Re-confirmed with the user during implementation** (matches what this
section already recorded below, asked again and the answer didn't
change): "ผู้ตรวจสอบ" stays strictly Manager-only (the existing
`KEY_VERIFIER_SIGNATURE_USER_ID` toggle, server-enforced); "ผู้ซ่อม"
stays unrestricted — it shows whichever `User.signature` belongs to
`ticket.assignee`, regardless of role, no new Admin-only gate. No
assignment-eligibility code was touched.

**Not yet tested in a live browser** (no GUI display this session) —
Jinja-parsed both templates cleanly, but confirm on a real machine before
relying on it: open `/settings?tab=staff`, edit a user, switch to "วาด
ลายเซ็น", draw something, click "บันทึก", and confirm the image round-trips
correctly onto a printed ticket.

<details>
<summary>Original design write-up this was built from</summary>

**Confirmed design, discussed and signed off with the user.** Resume
with the keyword **"ทำงานตาม checkpoint ลายเซ็นดิจิตอล 2026-09-02"** (or
point at this section by name) if any of it ever needs revisiting.

### 1. "มอบหมาย" button — fix the invisible icon

`ticket_detail.html`'s assign-form submit button currently renders a
green arrow icon (`bi-arrow-right-circle-fill text-success`) on the
button's own blue (`btn-primary`) background — reported by the user as
unreadable (green-on-blue, low contrast). **Fix**: drop the icon
entirely, show plain visible text **"ยืนยัน"** instead (Bootstrap's
`btn-primary` already renders white text by default, so removing the
green icon class is enough — no new color needed). Purely cosmetic, same
`btn-primary` background, same form/action, no behavior change.

### 2. Digital ("drawn") signature — an alternative to image upload, not a new feature

**Confirmed by re-reading the actual code before proposing anything**:
almost everything the user described already exists and works —
- "ผู้ซ่อม" already shows whoever `ticket.assignee` is, name + their own
  `User.signature`, automatically (`ticket_print.html:257-267`) — no
  ticket-by-ticket configuration needed, already dynamic.
- "ผู้ตรวจสอบ" already shows one org-wide default Manager's signature
  (`runtime_config.KEY_VERIFIER_SIGNATURE_USER_ID`, settable via the
  "ใช้ลายเซ็น" toggle in the staff table — one Manager at a time, already
  enforced) — see "Staff accounts: signatures" above.
- Both the built-in F-IT-01 print (`ticket_print.html`) **and** the
  Print Template Designer's custom-template renderer
  (`print_templates.py`'s `signature.assignee`/`signature.verifier`
  field resolvers) already read from the same `User.signature`/
  `signature_mime` bytes generically — a digital signature lands in
  **both** the moment it's saved, no template changes needed either
  place.
- The print-time `<img>` sizing (`max-height:16mm; max-width:100%;`,
  `ticket_print.html:258-259`/`271-272`) already fits any image
  proportionally without distortion — no changes needed for "แสดงในกรอบ
  พอดีสวยงาม" either.

**One nuance flagged and explicitly confirmed with the user (not a bug,
not something to fix)**: "ผู้ตรวจสอบ" is strictly Manager-only, enforced
server-side (`settings_verifier_signature()` rejects any target whose
`role != UserRole.SUPERVISOR`) — that half matches the user's own
framing exactly. "ผู้ซ่อม" is **not** structurally Admin-only, though —
it's just "whoever `ticket.assignee` currently is," and ticket
assignment eligibility (`UserRole.ALL`, both round-robin and self-pull)
includes Manager accounts too, so a Manager who happens to be assigned a
ticket would have *their* signature show at "ผู้ซ่อม", not just Admins.
Raised this explicitly and the user confirmed: **leave as-is, no
Admin-only restriction on "ผู้ซ่อม"** — in practice this is an Admin
almost always anyway (Managers doing hands-on repair work assigned via
round-robin is rare), and narrowing ticket-assignment eligibility itself
was never asked for and is out of scope here regardless.

So the **only genuinely new work** is: let a user *draw* a signature
instead of uploading an image file, as an alternative input method
feeding the exact same storage. **No backend route, model, or print
template changes are needed at all** — a drawn signature becomes a PNG
`Blob` client-side and gets POSTed to the *existing*
`POST /users/{id}/signature` endpoint (`web.py`, `users_set_signature()`)
exactly like a real file upload does today; that endpoint already only
cares about content-type (`image/png`/`image/jpeg`) and size (≤300KB),
both trivially satisfied by a small signature-sized canvas export.

**Confirmed decisions** (from a 3-question round with the user):
- **Drawing library: [signature_pad](https://github.com/szimek/signature_pad)
  via CDN** (`https://cdn.jsdelivr.net/npm/signature_pad@4/dist/signature_pad.umd.min.js`
  — pin the exact version at implementation time), not a hand-rolled
  vanilla-canvas drawing loop — chosen over vanilla JS for noticeably
  smoother, more natural-looking strokes (pressure/velocity-based line
  width) with minimal added risk (one small, single-purpose, widely-used
  library, loaded the same CDN-script way `base.html` already loads
  Bootstrap/Bootstrap Icons/ApexCharts — this app has never restricted
  itself to zero dependencies, just to *not reaching for a framework*).
- **Signature colors: 3 fixed swatches, not a full color picker** — ดำ
  `#000000`, น้ำเงิน `#0d6efd`, น้ำเงินเข้ม `#1a3a6b` — matches the pen
  colors actually used on real paper signatures; a full color wheel
  would be pointless choice for this use case. `signature_pad`'s
  `penColor` option is reset live when a swatch is clicked.
- **No live preview added to the "ปิดงาน / บันทึกผลการแก้ไข" resolve
  card** — explicitly declined by the user; seeing the verifier's
  signature for the first time on the actual printed F-IT-01 (existing
  behavior, unchanged) is enough. Don't add a signature preview to
  `ticket_detail.html`'s resolve form as part of this work.

**Where the UI goes**: inside the *existing* "ลายเซ็นสำหรับใบพิมพ์" card
in the per-user edit modal on `/settings?tab=staff`
(`settings.html:356-375`) — already reachable by any logged-in admin for
their own row (per-role split into ผู้ซ่อม/ผู้ตรวจสอบ happens entirely
downstream, at print time, via the existing assignee/verifier logic
above; there is nothing role-specific to build into the signature
*input* UI itself). Add a small tab/toggle inside that same card:
**"อัปโหลดรูปภาพ"** (the existing file input, untouched) vs. **"วาดลายเซ็น"**
(new):
- A `<canvas>` sized to roughly the print signature box's own aspect
  ratio (the box renders at `max-height:16mm`, roughly a 8:3-ish wide
  rectangle — pick concrete canvas pixel dimensions at implementation
  time, e.g. ~320×120).
- `SignaturePad` initialized with `backgroundColor: 'rgba(0,0,0,0)'`
  (transparent canvas — a drawn signature should look identical to an
  uploaded transparent-background PNG once printed, not carry a visible
  white/colored rectangle behind the strokes).
- 3 color-swatch buttons (see above) + "ล้าง" (clear the canvas,
  `SignaturePad.clear()`) + "บันทึก" (export + upload).
- On "บันทึก": `pad.toDataURL('image/png')` → convert to a `Blob` → build
  a `FormData` with that blob under the `file` key (same field name the
  existing upload form already posts) → `fetch(POST
  /users/{id}/signature)` → reload the modal/page the same way the
  existing upload form's normal submission already does (a real page
  navigation is fine here, no need for this to feel like a SPA — matches
  every other form in this app).
- Whichever method (upload or draw) was used *last* is simply what's
  currently stored — no `signature_source`/`is_digital` flag or any
  other new column; the two input methods are indistinguishable once
  saved, by design (the print/serving side never needs to know which one
  produced the bytes).

**Not part of this work** (explicitly out of scope, confirmed with the
user): no resolve-form signature preview (see above); no per-ticket
verifier override (still one org-wide default, unchanged); no
`signature_source` tracking/badge in the settings UI.

</details>

## Dashboard chart carousel

Five-slide Bootstrap carousel in `dashboard.html` showing Ticket Trend /
Asset Status donut / Asset Type bar / Branch bar / Claim-time-by-staff bar
(added 2026-09-03 and 2026-09-17 respectively, see below).

- **Default state**: auto-advancing, reset fresh on every login. `ride: false`
  in the markup only stops *Bootstrap's own* auto-start — the page's own
  script calls `applyPaused(isPaused())` on load, and `isPaused()` returns
  `false` when there's no stored choice yet, so `cycle()` still starts
  immediately by default.
- **Interval**: **15 000 ms** per slide. Set via `{ ride: false, interval: 15000 }` in `getOrCreateInstance()` AND `data-bs-interval="15000"` on the element — both must match.
- **Why not `interval: false`**: passing `false` causes Bootstrap's `cycle()` to ignore the HTML attribute and fall back to its 5 s default, making slides switch too fast.
- **Pause persistence is per-login, not permanent**: stored in
  `sessionStorage` key `dashboardCarouselPaused` (not `localStorage` —
  `sessionStorage` is what actually makes "resets on next login" possible,
  since it's scoped to the browsing session). Re-asserted on every
  `slid.bs.carousel` event so manual arrow clicks don't restart
  auto-advance. **`login.html` explicitly clears this key** on every visit
  to the login page — without that, an admin who pauses the carousel then
  logs out and back in in the *same browser tab* (without closing it)
  would still see it paused, since `sessionStorage` alone only resets on
  tab close, not on logout/login. Clearing it at the login page is what
  guarantees "next login always starts rotating again."
- **Chart resize**: `window.dispatchEvent(new Event('resize'))` is fired on `slid.bs.carousel` so ApexCharts inside previously-hidden slides recalculate their width correctly.
- The pause button (`#chartPauseBtn`) toggles between play/pause icon and calls `carousel.cycle()` / `carousel.pause()`.

### Branch slide added; priority chart considered and dropped; consumables usage merged into the existing stock card (2026-09-03)

Real user request, right after the report-page redesign shipped the same
session: the ตามความสำคัญ/ตามสาขา tables that had just been added to
`/reports/tickets` were asked to move to the Dashboard instead — joining
the existing rotating carousel as charts — plus a brand-new consumables-
usage view in the same spirit. What actually shipped, after two rounds of
the user reviewing the real result and asking for changes, is narrower
than the first pass: **only the branch chart ended up as a new carousel
slide.** Both tables were removed from `report_tickets.html`/
`report_tickets()` entirely either way (see "Report page" → "Written-
report redesign" above) — never left duplicated in both places at any
point.

- **Branch (new carousel slide, bar chart)** — **this month's** ticket
  volume (`Ticket.created_at >= month_start`, the same `month_start` the
  IATF metrics block in `dashboard()` already computes) regardless of
  open/closed status — a volume/hotspot view ("which branch is filing
  the most tickets this month"), not a backlog view, so closed tickets
  still count here. No fixed small enum of branch names to hardcode a
  color map for (branch is admin-managed free text) — cycles through a
  shared `PALETTE` array of 10 colors by index instead, same pattern this
  file's asset-type/asset-status charts use for their own fixed enums,
  just without a fixed keyset.
- **Priority donut was built, then explicitly dropped** — a first pass
  added a 5th "ใบแจ้งซ่อมตามความสำคัญ" donut slide (currently-open tickets,
  broken down ด่วน/ปกติ/ต่ำ). Shown the real result, the user pointed out
  its single most useful number — the ด่วน (high-priority, open) count —
  is **exactly** `urgent_count`, the value already shown in the red
  "งานเร่งด่วน N" badge above the fold on this same page (confirmed: same
  filter, `Ticket.priority == Priority.HIGH` + `status.in_(OPEN_STATES)`,
  just aggregated differently). A whole carousel slide whose main number
  already exists elsewhere on the same page, for the sake of also
  showing the much-less-actionable ปกติ/ต่ำ split, wasn't judged worth the
  space — removed outright, not merely hidden or disabled. **Don't
  re-add this without addressing that overlap first** (e.g. only if the
  ปกติ/ต่ำ breakdown itself becomes something the user actually wants to
  see, not as a rationale to reintroduce the ด่วน slice redundantly).
- **Consumables usage did NOT become a 6th carousel slide** — a first
  pass built it as a standalone horizontal-bar chart slide (top 10 items
  by quantity issued this month), but the user asked for it to be merged
  with the pre-existing "สต็อกวัสดุสิ้นเปลือง" sidebar card instead of
  living as a separate widget in a separate part of the page. Landed as
  **two Bootstrap tabs inside that one card** (renamed "วัสดุสิ้นเปลือง"):
  "ใกล้หมด" (the original low-stock list, unchanged content/logic) and
  "ใช้มากสุด" (new — `consumable_usage_items`, top 10 by
  `SUM(ConsumableIssue.qty)` `GROUP BY` item, `issued_at >= month_start`,
  rendered as the same list-with-badge visual language as the existing
  tab, not a chart). Deliberately still a distinct *question* from
  "ใกล้หมด" (remaining inventory vs. actual consumption this month) —
  only the presentation merged, not the underlying data or its meaning.
  `dashboard()`'s `chart_data` no longer has a `consumable_usage` key at
  all — that data now reaches the template as a plain `consumable_usage_items`
  list (same shape/pattern as the pre-existing `low_stock_items`), not
  through the JSON blob the ApexCharts slides read from.
- **Empty-state handling**: the branch slide gets the same treatment as
  the pre-existing 3 slides lacked — `renderEmptyChart(elId, message)`
  renders a centered muted "ยังไม่มีใบแจ้งซ่อมในเดือนนี้" message instead of
  calling `.render()` on an empty series, since (unlike asset counts,
  which are essentially never zero) a small/new org can genuinely have
  no tickets at all this month. The "ใช้มากสุด" tab has its own
  plain-Jinja `{% else %}` empty message, matching how "ใกล้หมด" already
  handled its own empty case.
- **Carousel indicator count**: 3 → 4 (`data-bs-slide-to="0"` through
  `"3"`) — a fixed, hand-written list in the markup (this carousel has
  never been built from a Jinja loop), so adding a future slide needs the
  same manual indicator-button addition, easy to forget.

**Tested**: end-to-end via `TestClient` against a real temp SQLite DB —
the branch slide heading renders and the priority slide/`#chart-priority`/
`#chart-consumables` elements are confirmed absent; the carousel has
exactly 4 indicators; the `chart_data` JSON payload carries the correct
branch value for seeded data (checked via the `ensure_ascii`-escaped Thai
string `tojson` actually emits, not the literal UTF-8 text, since this is
inside a `<script>` JSON blob); the "วัสดุสิ้นเปลือง" card renders both the
"ใกล้หมด" and "ใช้มากสุด" tabs with real seeded content (this part *is*
literal UTF-8 text, being plain Jinja list markup, not a JSON blob); the
priority/branch tables are confirmed still gone from `/reports/tickets`.
**Not tested**: the actual rendered branch chart, tab-switching
interaction, and full carousel auto-rotation in a live browser (no GUI
display this session, same limitation as the report-page redesign
above) — confirm on a real machine before relying on this.

### Click-a-bar drill-down by department (2026-09-07)

Real user request: clicking a bar in "อุปกรณ์ตามประเภท" (asset type) or
"ใบแจ้งซ่อมตามสาขา" (branch, this month) should break that one slice down
further by department, instead of the bar being purely decorative.

- **No new API route** — `dashboard()` in `web.py` computes two extra
  grouped-by-department breakdowns (`asset_type_by_dept`,
  `branch_by_dept`) alongside the existing `asset_type`/`by_branch`
  aggregations and embeds them in the same `chart_data` JSON blob the
  page already ships — a click just looks up the already-loaded data,
  no extra round-trip. Both breakdowns are keyed by the **exact same
  display name** the summary chart already uses for that bar
  ("Unknown"/"ไม่ระบุสาขา" etc.), so a click can never fail to find its
  own bucket.
- **Department source differs per chart, since neither table has its own
  department column in the relevant place**: `asset_type_by_dept` joins
  `Asset` → `Employee.department` (an asset has no department of its
  own — only its owning employee does; `outerjoin` so an unassigned
  asset still counts, bucketed as "ไม่มีผู้ใช้งาน"); `branch_by_dept`
  groups on `Ticket.department` directly (already snapshotted at
  ticket-creation time, same field the printed F-IT-01 and reports use),
  filtered to the same `Ticket.created_at >= month_start` window the
  `by_branch` summary already uses, falling back to "ไม่ระบุแผนก" for a
  ticket with no department on file.
- **UI**: a shared `#chartDrilldownModal` (one modal, reused by both
  charts) renders a horizontal ApexCharts bar chart of the clicked
  slice's department breakdown, built from `chart-asset-type`'s and
  `chart-branch`'s own `dataPointSelection` event handler — no fetch,
  the breakdown data is already sitting in `CHART.asset_type_by_dept`/
  `CHART.branch_by_dept`. A small "คลิกแท่งกราฟเพื่อดูแยกตามแผนก" hint
  line was added under both chart headers so the click affordance isn't
  purely discoverable by accident.
- **Doesn't touch the asset-status donut or the ticket-trend chart** —
  only the two bar charts whose bars represent a category that can
  itself be split by department (type, branch); a donut slice (asset
  status) or a time-series point (trend) has no equally natural
  department drill-down and wasn't asked for.

**Tested**: via `TestClient` against a real temp SQLite DB — seeded 2 PC
assets (one per department) + 1 unassigned notebook + 1 ticket with a
department, confirmed the rendered page's `CHART` JSON blob (found via
`const CHART = ...`) carries correctly-grouped `asset_type_by_dept`
(`{"pc": [{"name": "QC", "value": 1}, {"name": "Engineering", "value":
1}], "notebook": [{"name": "ไม่มีผู้ใช้งาน", "value": 1}]}`) and
`branch_by_dept` entries; Jinja-parsed the whole template cleanly.
**Not tested**: the actual click → modal → chart render in a live
browser (no GUI display this session) — confirm on a real machine that
clicking a bar opens the modal with a correctly-rendered horizontal
breakdown chart before relying on it.

### Claim-time KPI (2026-09-17) — 5th slide, deliberately not an IATF number

**Real user question, following a discussion about whether slow ticket-
claiming affects IATF 16949 compliance and whether it can be gamed**: the
user described a suspected real pattern — an admin delays claiming a
ticket, then once they finally act, records it as "รออะไหล่" via "บันทึก"
(which never sets `downtime_minutes` — see "Two actions on one resolve
form") — and asked whether this "cheats" the reported downtime, and
whether an internal (non-IATF) "time to claim" metric should exist
alongside the real compliance numbers.

**What investigating the actual code found, before building anything**:
- `downtime_minutes` (the real IATF/MTTR number) is **not** gameable this
  way — it's always computed as `now() − created_at` at the moment of
  actual close (`ticket_resolve()`, action=`save_and_close`), regardless
  of how long the ticket sat unclaimed or how many non-closing "บันทึก"
  saves happened first. A slow claim still shows up in full once the
  ticket is eventually closed under an option with `count_in_mttr=True`.
  The real (much narrower) distortion is a **reporting-period
  attribution** issue: a ticket left open across a month boundary won't
  count toward *that* month's MTTR until it's actually closed, whichever
  month that ends up being — not a way to make time vanish, just a way
  for it to land in the "wrong" month.
- The one genuine, structural lever that *can* permanently exclude
  tickets from MTTR/downtime reporting is the `count_in_mttr` flag on
  `TicketResultOption` itself (Settings → ตัวเลือก → ผลการดำเนินการ) —
  see "Ticket result option management is now Manager-only" right below,
  which locks this down.
- `Ticket.assigned_at` already exists and is already stamped correctly on
  every claim/assign/reassign path (`assignment.py`) — it was just never
  surfaced in any report or dashboard before this. No schema change
  needed to build this KPI, only a new aggregation + chart.

**What shipped**: a 5th, **last** carousel slide, "เวลาเฉลี่ยก่อนมีคนรับงาน"
— average hours from `Ticket.created_at` to `Ticket.assigned_at`, grouped
by whoever claimed it, for tickets created this month with `assigned_at`
set (an unclaimed ticket has no claim time yet, not a zero one). Sorted
**slowest-first** server-side (`dashboard()` in `web.py`) so the person
worth looking at is always the top bar, no client-side re-sort needed.
**A horizontal bar chart, explicitly not a donut/pie** — the user asked
for no pie chart here, and a per-staff ranking comparison is the actual
point, which a donut can't show as legibly as a sorted bar can.

- **Deliberately kept separate from the IATF metrics block just above it
  in the same route** — this is an internal ops/behavior metric, not a
  compliance number. It doesn't feed `count_in_mttr`, doesn't appear on
  `/reports/tickets`, and doesn't affect `downtime_minutes` in any way —
  its only job is to make a pattern of habitually slow claiming visible
  at a glance, which the real (always-honest) downtime number can't
  surface on its own since it's aggregated across everyone, not broken
  out per person.
- **Scoped to this month**, matching the branch chart's own scoping
  right next to it in the same route, for the same "live snapshot, not
  a historical report" reasoning.
- Empty state (`renderEmptyChart()`) shows "ยังไม่มีใบแจ้งซ่อมที่ถูกรับใน
  เดือนนี้" when nothing's been claimed yet this month — same pattern
  every other carousel chart already uses.
- **Carousel indicator count is now 5** (`data-bs-slide-to="0"` through
  `"4"`) — see "Dashboard chart carousel" → "Don't add a new carousel
  slide..." below for why this has to be updated by hand.

**Tested**: `TestClient` against a temp SQLite DB — seeded a ticket
claimed ~48h after creation and one claimed ~12 minutes after, plus one
still-unclaimed ticket; the rendered `CHART.claim_time_by_staff` JSON
blob correctly lists the slow claimer first (48.0 hours) ahead of the
fast claimer (0.2 hours), and the unclaimed ticket contributes nothing
to either. **Not tested**: the actual rendered bar chart and carousel
slide order in a live browser (no GUI display this session).

## Long tables & scroll-to-top button

- **`.table-wrap.scrollable`** (add alongside the existing `.table-wrap` class): caps a table at `65vh` with a sticky header, so a long table scrolls inside its own card instead of growing the whole page. Used on `/employees` (no pagination — a ~300-person org, a search-as-you-scroll box beats page numbers), and on `/assets`, `/tickets`, `/consumables` **alongside** their existing `_pagination.html` bar (assets/tickets) — the combo means a 50-row page still scrolls in a fixed-height box with the header pinned, instead of pushing the whole page tall before you reach the pager. New paginated list pages should get `.scrollable` too, not just the bare pagination bar. Any list page NOT expected to grow large (e.g. a details sub-table like `asset_detail.html`'s or `consumable_detail.html`'s own history tables, scoped to one entity's realistic activity) can stay plain `.table-wrap`.
- **The max-height/overflow-y must live on `.table-responsive`, not `.table-wrap`** ([app.css](platform/backend/app/static/app.css)). Bootstrap's `.table-responsive` already sets `overflow-x: auto`, which makes *it* the scroll container the sticky `thead th` resolves against. Putting the vertical scroll on the outer `.table-wrap` instead leaves the header scrolling away with the body — looks fine until you actually scroll.
- **Scroll-to-top button**: `#scrollTopBtn` in `base.html`, styled by `.scroll-top-btn` in `app.css`, site-wide (every logged-in page, not just long tables). Shows once `window.scrollY > 400`, smooth-scrolls to `0` on click. Hidden in `@media print`.

### Audit sweep (2026-09-04) — 3 real gaps found and fixed

Real user concern: worried that a page with a lot of real data (a busy month of tickets, a big backlog of pending assets, a long login-attempt history) would just keep growing the whole page taller instead of scrolling in place. Swept every template with a `<table>` for one missing `.table-wrap`/`.list-wrap` or `.scrollable`, cross-checked against whether that page's query actually has a row cap. Found 3 real, unbounded-or-effectively-unbounded pages that had been missed when `.scrollable` was rolled out elsewhere, all fixed the same way (wrap the existing `.table-responsive` in `.table-wrap.scrollable`, no query changes needed):

- **`/assets/inbox`** (`assets_inbox.html`) — `_assets_inbox_ctx()` loads **every** `PENDING` asset with no `LIMIT` at all. Normally small (admins clear it quickly), but a big batch of collector submissions arriving faster than they're approved could genuinely grow this long. Was a plain `<div class="card"><div class="card-body p-0">` wrapper (not even `.table-wrap`) — swapped to `<div class="table-wrap scrollable">` to match every other global list page's convention.
- **`/settings/audit`** (`audit_log.html`) — `audit_log_view()` already caps at `.limit(200)`, but 200 unscrolled rows still makes for a very tall page. Had a bare `.table-wrap` with no `.scrollable`. Added it.
- **`/reports/tickets`**'s detail table (`report_tickets.html`) — `tickets_in_period` has no cap at all (every ticket in the selected period/branch, could be hundreds for a wide date range) and had no `.table-wrap` wrapper whatsoever, just a bare `.table-responsive`. Added the wrapper.

**Checked and deliberately left alone** (confirmed via the actual query behind each, not just by eye):
- Every Dashboard widget (`ใบงานล่าสุด`/`กิจกรรมล่าสุด` at `.limit(8)` each, ประกัน/Antivirus expiring lists at `.limit(12)` each, `low_stock_items` at `.limit(8)`) — all server-side row-capped small enough that a scroll cap would add nothing.
- `/reports/consumables`'s detail table — already has real `_pagination.html` pagination (not just a scroll cap), same as `/assets`/`/tickets`.
- `/endpoint-control`'s device grid — already paginated (`per_page=24`), a card grid not a table, unrelated mechanism (see "Endpoint Control").
- `asset_detail.html`/`consumable_detail.html`'s own per-entity history sub-tables (ประวัติ, ประวัติต่ออายุ Antivirus, ประวัติการเบิกวัสดุ) — the documented "details sub-table" exception above; scoped to one asset/consumable's own realistic activity, not a global list.
- Settings' staff table (`.table-wrap`, no `.scrollable`) — bounded by org headcount (an IT department's own account count), realistically never large enough to matter.
- Print Templates list, AI Mode's import-batch list (`.limit(10)`) — config/audit lists that don't grow the way ticket/asset/login-attempt data does.

**Dashboard's "ไม่อัปเดตข้อมูลเกิน 60 วัน" chip also got a `ⓘ` tooltip** (same `data-bs-toggle="tooltip"` pattern as the data-purge IATF hint) explaining what it actually means, per a real user question: it counts assets whose `Asset.last_sync` (last time that machine's data was submitted back to the server) is more than 60 days old — the underlying hardware/owner data on file for those machines may no longer reflect reality. Purely explanatory; doesn't change what counts as "stale" or the `stale_cutoff` logic itself.

## Dark "futuristic" theme reskin (2026-09-25, later the same day)

**Real, explicit user request, with reference material**: after the P0-P2
critique fix pass below shipped (light theme, still the app's original
identity), the user dropped a reference design bundle — "Lindgo – Futuristic
Fintech SaaS Dashboard Design (Community)", a Figma-community React/Tailwind
export — into the repo root and asked for the app to be restyled to match it,
**"ทุกหน้า ทั้งหมดต้องออกมาโทนเดียวกัน"** (every single page must come out in
the same tone).

**A real design concern was raised and explicitly overridden by the user,
not silently skipped.** Before implementing, the actual visual language was
checked against the reference's own source (`App.tsx`/`SummaryCards.tsx` —
near-black gradient bg, animated blurred glow orbs, glassmorphic cards,
neon-glow borders) and against real screenshots the user then shared
(confirming: near-black bg, glass cards with a thin cyan border, filled
colored icon tiles, soft colored status pills, a bright cyan-gradient active
sidebar item). This is the same "dark mode + glassmorphism + glow" pattern
this session's own design tooling had already flagged, elsewhere, as a
saturated, generic AI-generated-UI tell — and it's a real tension with the
P0/P1 legibility work that had *just* shipped for this app's 40+ audience
(light-on-dark small text is harder to parse at a glance than dark-on-light,
and this app's own DESIGN.md commits to a light "Quiet by default" identity
for exactly that audience). This was raised explicitly via `AskUserQuestion`
before touching any code — the user's answer was **"มืดจริงตาม Lindgo
(เข้ม+เรืองแสง)"** (go fully dark/glowing, as shown), a real, informed choice
after the tradeoff was explained, not a default assumed on the user's
behalf. Implemented as asked, with contrast handled carefully throughout
(every new color pairing below was computed, not eyeballed) so the dark
theme doesn't reopen the exact legibility problems the earlier fix pass
just closed.

### Why this reskin could cascade to every page from one file

This app's CSS (`app.css`) was already strictly token-based — "Source of
truth for every color the system uses... templates never inline hex" was
already the stated design (see the top of `app.css`) *before* this reskin,
not something built for it. That discipline is what made "every page, same
tone" tractable in one pass: flipping the `:root` token block's *values*
(same variable *names* — `--ink`, `--muted`, `--surface`, `--content-bg`,
`--hairline`, `--sidebar-*`, `--accent-sky*`, `--state-*`) cascades to
every rule in the file that reads them, and every one of this app's ~40
Jinja templates already extends `base.html` and uses the same shared
`.card`/`.table`/`.badge`/`.kpi`/Bootstrap-class vocabulary — so no
template-by-template rewrite was needed for the vast majority of the app.
A full audit (below) confirmed the few places that genuinely needed direct
edits.

### What changed

- **Core tokens** (`app.css` `:root`): near-black `--content-bg`
  (`#070a10`)/`--surface` (`#0d111a`, one step lighter for card
  separation)/`--surface-hover`/`--surface-soft`; near-white `--ink`
  (`#f8fafc`)/`--body-text` (`#e2e8f0`); `--muted` → `#94a3b8` (slate-400 —
  computed ~7.4:1 against both the new page and card backgrounds, a much
  easier fix than the light-theme's own `--muted` computation earlier the
  same day, since a dark background has far more luminance headroom below
  "white" than a light background has above "black"); `--hairline` →
  `rgba(255,255,255,.10)`; sidebar → near-black, blending into the page
  (matches the reference: no visible seam); accent brightened from the old
  light-theme sky tones to `#22d3ee`/`#06b6d4` (cyan-400/600) so it pops
  against near-black instead of white.
- **State-color band redesigned as "soft pill on dark"** — every badge
  family (`bg-status-*`/`bg-prio-*`/`bg-type-*`/`bg-asset-*`, 20 variants
  total) went from the light theme's solid-700-fill-plus-white-text to a
  translucent ~16%-opacity tint of the hue as background + the same hue at
  bright 400-tier as text + a faint matching border — the exact
  "Success/Pending/Failed" pill treatment the reference screenshots show.
  Verified by computing two representative pairs by hand (not just
  assumed to generalize): amber ink-on-soft-bg composited over the card
  surface came out ~8.7:1, slate ink-on-soft-bg ~5.7:1 — both comfortably
  clear AA, and the 16%-opacity choice is what makes every other hue in
  the family safe too (a 16% tint over near-black stays overwhelmingly
  dark regardless of which hue is tinted in).
- **KPI tiles**: the `border-left` "coded stripe" — flagged repeatedly,
  by this session's own design-quality tooling, as *the* most recognizable
  AI-generated-UI tell — was removed outright rather than kept as the
  previously-documented "permitted, DESIGN.md §4" exception. Replaced with
  what the reference actually uses for the same per-KPI color signal: the
  existing `.icon` element (same DOM, no template change) restyled as a
  solid-filled, rounded colored tile with a white glyph, instead of a bare
  colored icon floating on the card.
- **`.inbox-banner`** (the pending-asset-approval banner) had the *other*
  real side-stripe in the file (`.inbox-banner { border-left: 4px solid
  ...}`, previously left alone as out-of-scope during the earlier critique
  pass) — fully retokenized off its hardcoded light-blue palette *and* had
  its border-left removed in the same pass, since a full-app dark reskin
  was already touching every hardcoded light color in this file anyway.
- **Sidebar active nav item**: the reference shows a solid cyan-gradient
  fill for the active row. First pass used white text on it (matching the
  file's existing `.nav-link:hover`'s white-on-transparent pattern) —
  computed contrast for white against the gradient's lighter stop came out
  ~1.8:1, a real, caught-before-shipping failure. Fixed to near-black text
  (`#04141c`) instead, which clears AA across the whole gradient (~5.4:1
  at the darker stop, ~11:1 at the lighter stop) — same reasoning as why
  the KPI icon tiles stay white-on-*saturated*-500 rather than
  white-on-a-lighter-tint.
- **Bootstrap dark mode**: `base.html` now sets `data-bs-theme="dark"` on
  `<html>`, so every Bootstrap component this app doesn't explicitly
  re-skin (modals, dropdowns, offcanvas, alerts, the default table) picks
  up Bootstrap 5.3's own built-in dark palette automatically instead of
  staying white. `app.css` layers a `[data-bs-theme="dark"] { --bs-*: ...
  }` block on top mapping Bootstrap's own variables to this app's tokens,
  so Bootstrap's generic dark gray becomes this app's specific near-black
  + cyan identity everywhere Bootstrap itself renders something. Added an
  explicit `.form-control`/`.form-select`/`.input-group-text`/
  `.form-check-input` skin on top of that — left to Bootstrap's own
  default, a form control's background would have resolved to the *page*
  background (`--bs-body-bg`), making an input sitting inside a card blend
  into the page behind the card instead of reading as its own field;
  `--surface-soft` (one step lighter than the page) is used instead, plus
  a cyan focus ring matching the rest of the page's one accent color.
- **Login/error card**: `.login-card`/(the shared `.error-card` shell)
  gained an explicit border (previously relied on a plain drop shadow for
  definition, which reads as nothing against an already-near-black shell)
  and a soft cyan glow alongside the shadow, so the card still visibly
  "floats" above the page the way DESIGN.md's original single-dramatic-
  shadow intent described, just carried by a glow instead of a shadow
  (shadows have nothing to contrast against on a page that's already dark).
- **ApexCharts** (`dashboard.html`, all 6 chart instances — trend,
  asset-status donut, asset-type bar, the drill-down modal's bar, branch
  bar, claim-time bar): added `theme: { mode: 'dark' }` + `chart.background:
  'transparent'` to each. Axis labels/gridlines/data-label colors were
  *already* reading from a `TOK` object that resolves live CSS custom
  property values at runtime (`getComputedStyle(...).getPropertyValue(...)`)
  — this is what let those flip to the new dark tokens with **zero** JS
  changes, the same token-driven payoff as the rest of the reskin. Only
  ApexCharts' own internal defaults (tooltip/legend chrome, which aren't
  driven by CSS variables at all) needed the explicit `theme.mode` opt-in,
  or they'd have kept rendering as stray white popups against the new dark
  cards. Series fill colors (`STATUS_COLORS`/`TYPE_COLORS`/`PALETTE`) are
  untouched — colored chart fills don't need to invert for a dark theme,
  only text/chrome does.
- **Carousel controls**: the old `filter: invert(35%)` on Bootstrap's
  built-in prev/next arrow icons (tuned to darken them for the light
  theme) was removed — Bootstrap's own `data-bs-theme="dark"` already
  swaps those SVGs to a white-stroke variant, so the old filter would now
  actively work against the theme instead of for it. Indicator dots:
  inactive → translucent white, active → `var(--accent-sky)` (was a
  hardcoded `#3b82f6`/`#cbd5e1` pair unrelated to the rest of the page's
  one-accent system).

### Deliberately left alone

A full audit for hardcoded light colors that would break under the new
tokens found exactly 5 templates with inline `style="...#hex..."`, and all
5 are legitimate, functional exceptions — not leftover light-theme drift:
`ticket_print.html`/`print_template_render.html` (the printed F-IT-01 paper
form replica — printed on real paper, has to stay white regardless of the
on-screen theme, same as before this reskin), the digital-signature drawing
`<canvas>` in `settings.html` (a signature is drawn in ink on a white
surface, matching what it looks like once actually printed), the TOTP QR
code container in `totp_setup.html` (QR scanners rely on high light/dark
module contrast — a dark-background QR code risks failing to scan on real
phone cameras), and one uploaded-logo preview swatch in `settings.html`
(shown on a neutral white patch on purpose, so an admin can judge a logo
that might have transparency or be designed for a light background,
regardless of the app's own current theme). None of these were touched.

### Tested / not tested

**Tested**: `app.css` braces remain balanced after every edit; a full
`TestClient` smoke run across 18 different pages/tabs (dashboard, tickets,
assets, asset-new, employees, consumables, every settings tab, both report
pages, endpoint-control, login, login-qr) all return 200 with
`data-bs-theme="dark"` present on the rendered `<html>` tag; all 6
dashboard chart configs confirmed to carry `theme: { mode: 'dark' }`;
several representative color pairings (soft-pill badges, the sidebar active
item, `--muted` against both new backgrounds) were computed by hand (WCAG
relative luminance), not eyeballed, the same discipline as the earlier P0
contrast fix pass. **Not tested, the same limitation flagged on every UI
change this session**: the actual rendered look in a live browser — no
browser/screenshot tool was available in this environment at any point
during this reskin. Everything above was verified by reading the rendered
HTML/CSS and computing contrast math, never by looking at it. Confirm on a
real machine, ideally with a real screenshot shared back, before
considering this visually final — a token-driven reskin this size can
still have a spacing/sizing/readability issue that only shows up by eye,
not by grep.

## UI critique fix pass (2026-09-25) — typography floor, contrast, layout, raw-enum leaks

Real user request: "รีวิว หน้าเว็ปหน่อยว่า ควรแก้ไขอะไรเพิ่มเติมไหม แล้วเรื่อง ui พอจะปรับให้มันดูทันสมัยเหมาะกับคนวัย 40+ ได้ไหม" —
review the app's UI and modernize it for legibility/comfort at a 40+ Thai
audience. Ran a structured dual-agent design critique (Nielsen heuristics +
a deterministic pattern scan) against the site, scored 24/40, with 2 P0 and
3 P1 findings plus a P2. The user explicitly asked to fix **all of them
together**, not staged — this section is that fix pass.

### P0 — typography floor (14px minimum for Thai text)

Bootstrap's own defaults (`.badge`'s `.75em`, `<small>`'s `.875em`, several
hand-picked `.7rem`-`.85rem` values across `app.css`) undercut the 14px
floor Thai glyphs need to keep stroke definition — badges, the
`.status-toggle-btn` pills (staff table), table headers, and most
"secondary" text (dates/times, KPI labels/deltas, notification timestamps,
`.pending-pill`, `.alert-fyi`, `.active-chip`, `.expiring-*`,
`.first-run-status`, `.app-user-role`, `.sidebar-foot`) all raised to
`0.875rem` (14px) in `app.css`. The pre-existing "Thai-glyph readability
floor" rule (`.table small` etc., previously `0.85rem`/~13.6px) was raised
to the true `0.875rem` and its own comment updated. **Left alone,
deliberately**: `.sidebar .nav-link .badge` and `.app-bell-badge` (small
numeric counters in genuinely tight chrome — digits don't lose stroke
definition the way Thai glyphs do), `.app-user-chev` (an icon glyph, not
text), and the `<kbd>` keyboard-shortcut hint inside the help popover (a
different, non-Thai typographic convention).

### P0 — WCAG AA contrast failures (computed, not estimated)

- **Days-until pills** (`.days-badge.expired/.soon/.warn/.ok`): the four
  `--state-*-ink` tokens were 600-tier colors on their own 100-tier
  `--state-*-soft` backgrounds, computing to 2.7–3.9:1 against the 4.5:1
  floor. Darkened to the 800-tier (`#991b1b`/`#92400e`/`#854d0e`/`#065f46`)
  — the same well-established "800-on-100" pairing, comfortably clearing
  AA.
- **`.quick-chip.active`**: white text on `--accent-sky` (`#38bdf8`, a
  light/mid sky tone meant for icons and thin accents) computed to 2.1:1.
  Switched to `#0369a1` (sky-700) — the same darker-sky value already
  proven ≥4.5:1 elsewhere in this file (`badge.bg-type-Notebook`).
- **`--muted`** (`#64748b`, every caption/label/footnote/timestamp in the
  app reads from this one token) computed to 4.36:1 against
  `--content-bg` — just under the 4.5:1 floor. Darkened to `#5e6d86`
  (~4.8:1), a one-place token fix that also silently improved every other
  "muted-on-something-lighter-than-content-bg" pairing in the app (they
  were all passing more comfortably than the content-bg case to begin
  with).
- **`.activity-item .time`**: a separate hardcoded `#94a3b8` (not the
  `--muted` token), computing to ~2.56:1 on white — a real, worse-than-
  muted failure found during the audit, not in the original critique's
  named list. Switched to `var(--muted)`.
- **`.scroll-top-btn`**: white icon on `--accent-sky-deep` (`#0ea5e9`)
  computed to ~2.77:1 — under even the 3:1 floor WCAG 1.4.11 requires for
  a graphical control. Also independently flagged (Minor Observations) as
  visually inconsistent with the sidebar's own accent blue. Both fixed by
  switching to the same `#0369a1`/`#075985` (sky-700/800) pairing used
  above.

**Deliberately not touched**: the bulk of the design-hook's raw
"design-system-color" advisory findings (literal hex values outside
DESIGN.md's formal token list) — almost all of them are pre-existing
badge/state colors that already carry their own inline contrast-ratio
justification in comments (e.g. the whole "--- Badges ---" block), not
insertions from this session. Mass-converting them into new CSS custom
properties is a separate, much larger token-consolidation refactor, out
of scope for this fix pass. `.brand-fx-gradient` (flagged as
"gradient-text") is a deliberate, admin-toggleable branding feature (see
"Branding" above) — opt-in, not decorative-by-default AI-slop — left
alone. The KPI tiles' `border-left` (flagged as "side-tab") is the
pre-existing, explicitly-documented DESIGN.md §4 data-signal exception
(color varies by KPI meaning) — left alone.

### P1 — ticket_detail.html: primary action was buried

The "ปิดงาน / บันทึกผลการแก้ไข" resolve form — the one card an admin
interacts with for the entire open lifecycle of a ticket (see "'บันทึก'
vs 'บันทึกและปิดงาน'" above) — was the **3rd card** in the narrow
`col-lg-5` right column, after "มอบหมาย / เปลี่ยนผู้รับผิดชอบ" and the
conditional "เปิดงานอีกครั้ง" card, meaning it sat well below the fold and
needed scrolling to reach even on desktop. **Reordered** (pure `<div>`
block move, no behavior change — every form/element id inside is already
unique and self-contained) so the resolve card is now the **first** card
in that column; "มอบหมาย" and the conditional "เปิดงานอีกครั้ง" card follow
it. Their own internal prose ("...การ์ด 'ปิดงาน / บันทึกผลการแก้ไข'
ด้านล่าง...") was updated to "ด้านบน" to match the new position.

**Duplicate "บันทึก" button labels, different meanings**: the resolve
form's non-closing save button (`#btnSaveOnly`, "บันทึก") and the
"เพิ่มบันทึกของเจ้าหน้าที่" staff-note form's submit button both read the
bare word "บันทึก" on the same page — two different actions, same label,
no other visible cue telling them apart. Fixed by relabeling the note
button to **"บันทึกข้อความ"** (save the note specifically) — the resolve
form's own "บันทึก"/"บันทึกและปิดงาน" pairing is left untouched, since it's
extensively documented/tested elsewhere and unambiguous on its own; only
the less-established generic label needed to change.

**Deliberately not touched**: the "เปลี่ยน" (verifier-change) button's
placement — not actually named as an issue in the critique's own numbered
finding, only inferred by an earlier draft of this write-up; left as-is.

### P1 — Dashboard: "animated stat wall" quieting

- **Duplicate "ขาด Root Cause"**: shown once as a clickable alert-strip
  chip (only when the count is >0) *and* again as a 7th, equal-weight KPI
  tile (which also carried its own separate "all clear" green state at
  0). Removed the KPI tile entirely — down to **6 KPI tiles** — the
  alert-strip chip is now the only place this number lives, same "doesn't
  render when 0" convention every other chip in that strip already uses.
  The IATF metrics row went from 3 tiles (`col-sm-4`) to 2 (`col-sm-6`).
- **KPI tile fade-in stagger animation** (`@keyframes kpi-rise`, a
  60ms-per-tile staggered entrance) removed entirely from `app.css` — a
  purely decorative flourish across 6-7 equal-weight tiles is exactly
  what reads as an "animated stat wall," conflicting with this app's own
  "Quiet by default" principle. The `--kpi-index` custom property is left
  in `dashboard.html`'s markup (harmless, just unused by any CSS now) in
  case a future, more restrained use for it comes up.
- **Stray punctuation**: the MTTR and Downtime KPI tiles rendered
  `"X ชั่วโมง. Y น."` (a stray period after "ชั่วโมง", flagged in Minor
  Observations) — fixed to `"X ชั่วโมง Y น."` in both places.
- **Deliberately NOT touched**: the dashboard chart carousel's
  auto-advance-by-default-on-every-login behavior. The critique's own
  wording bundled this in as part of the same "stat wall" complaint, but
  this is a real, explicit, previously-confirmed product decision with
  its own "Things to NOT do" entries in this file (see "Dashboard chart
  carousel") — reversing it here, inside a UI-critique pass, would
  silently override a decision the user made deliberately in an earlier
  session. Flagged back to the user instead of unilaterally changed.

### P1 — Asset form grey-on-grey (mostly already fixed by Feature 2)

The critique's 3rd P1 finding was two things bundled together: (a) a real
functional gap — `collector_touched` was hardcoded `true`, so a manually-
added non-PC asset (a phone, a printer) couldn't have brand/model/serial
typed in at all — and (b) the readonly hardware fields' grey-on-grey
contrast. (a) was **already fixed earlier the same session** by Feature 2
(see "Admin-managed asset types..." above — `collector_touched` is now
`mode != 'new'`). (b) is fixed as a side effect of the `--muted` token
darkening above — `.form-control[readonly]` renders `color: var(--muted)`
on `background-color: var(--surface-soft)` (`#f1f5f9`, close enough to
`--content-bg` that the same computed-contrast fix applies, ~4.8:1).

### P2 — raw enum values reaching the UI

Two genuine leaks, both a `TicketEvent` rendered with no label lookup:
- **`e.type`** (`models.py`'s `EventType` — `"created"`/`"status_changed"`/
  `"comment"`/etc., literal snake_case English) rendered raw in
  `ticket_detail.html`'s "ประวัติ" timeline and `dashboard.html`'s
  "กิจกรรมล่าสุด" feed. New `EVENT_TYPE_LABELS` dict added to `ctx()`
  (same shape/placement as the pre-existing `STATUS_LABELS`), both
  templates switched to `EVENT_TYPE_LABELS.get(e.type, e.type)`.
- **`e.from_status`/`e.to_status`** (raw `TicketStatus` values) rendered
  raw in the same two places (e.g. literally "stalled → working" —
  CLAUDE.md's own "Ticket history hides internal events" section already
  documented this as fixed on the **Telegram bot's** history view, but
  the **web** timeline/activity-feed had the identical bug independently).
  Both switched to `STATUS_LABELS.get(..., ...)`.
- **`TicketCategory`** in `/settings?tab=topics`'s topics table badge and
  both topic Add/Edit modal `<select>`s — a previously-known, explicitly-
  deferred gap (see this file's own "Priority" section: "`TICKET_CATEGORIES`
  has the same raw-value bug... not fixed yet, flagged for a future
  pass"). Fixed now, in the same pass, by reusing the existing
  `_TICKET_CATEGORY_LABELS` dict (`web.py`, already built for the reports
  xlsx export) — exposed via `ctx()` as `TICKET_CATEGORY_LABELS`, so
  there's still only one place this mapping is declared.

**Deliberately not touched**: the English/Thai terminology mixing the
critique also flagged under this same P2 line ("On"/"Off", "Auto Queue"/
"Manual Queue" alongside Thai labels) — every one of these is an
explicit, previously-confirmed user decision with its own "Don't revert"
entry in this file (see "โหมดรับงาน", "Staff table สถานะ column"). A
generic critique's "terminology consistency" preference doesn't override
a specific decision this app's own owner already made and asked to be
remembered.

**Tested**: full `TestClient` smoke run across `/`, `/tickets`,
`/tickets/{id}`, `/assets`, `/assets/new`, `/employees`, `/consumables`,
every `/settings` tab, `/reports/tickets`, `/endpoint-control` — all
200. Verified directly: the KPI tile count dropped from 7→6 and the
"ขาด Root Cause" text appears exactly once (was twice) once a ticket
exists; the resolve card now renders before the "มอบหมาย" card in source
order; the relabeled note button renders; every raw-enum leak (event
type, from/to status, ticket category) is confirmed absent from the
rendered HTML with real seeded data covering each case;
`app.css`'s braces remain balanced (351/351) after every edit. **Not
tested**: the actual visual rendering in a live browser (no GUI display
this session, same limitation as every other UI change in this app's
history) — confirm on a real machine that the contrast/typography/layout
changes look right before considering this fully done, and revisit
whether the carousel auto-advance default should change (flagged above,
deliberately left for the user to decide).

## Modal validation UX (keep-open + inline errors)

Every add/edit modal in the app (employees, assets, consumables, settings
sub-resources, Excel import, data-purge password) follows one convention
instead of the old `flash(url, msg, "danger")` redirect, which used to
close the modal and lose whatever the admin had typed:

- `form_error()` in `routers/web.py` re-renders the **same page template
  directly** (status 400, no redirect) with `open_modal` (the target
  modal's `id`), `form_errors` (dict of field → message), `form_values`
  (repopulate what was typed), and optional `form_warning`.
- Each convertible modal sets `data-reopen="{% if open_modal == 'thisModalId' %}true{% endif %}"` on the `.modal` element. A single generic script in
  `base.html` finds `.modal[data-reopen="true"]` on page load and calls
  `bootstrap.Modal.getOrCreateInstance(el).show()`.
- Every field's `is-invalid` class / `.invalid-feedback` text is **always**
  guarded by `open_modal == '<that specific modal id>'` — required for
  per-row modals (e.g. `editEmp-{{ emp.id }}`) that share a field name
  like `name` across many rows; otherwise one row's error highlights
  every row.
- Shared JS-driven modals (one DOM element reused across rows, e.g.
  `renameOptionModal` for department/branch/antivirus, or `editEmpModal`
  in `assets_inbox.html`) need the reopened form's `action` attribute and
  field values set **server-side** from `form_values` (including the row
  id, e.g. `opt_type`/`opt_id`/`eid`) — the JS `show.bs.modal` pre-fill
  only runs on a real button click (`e.relatedTarget` is `null` on a
  programmatic reopen), so it can't restore state by itself.
- "Allow duplicate but confirm" fields (currently: Employee **email**
  only — **not** full name, **not** Telegram ID, see "Employee linkage"
  above) render `form_warning` as an `alert-warning` banner with a
  `<button type="submit" data-confirm-flag="confirm_duplicate">ยืนยันเพิ่ม</button>`.
  **Do not give this button its own `name`/`value` pair** — a submit
  button's name/value can get silently dropped from the submitted form
  data if anything disables that button while the `submit` event is
  still being handled (which is exactly what the double-submit guard
  below does), turning every "confirm" click into a silent no-op that
  just redisplays the same warning forever. `data-confirm-flag="x"`
  + the click listener in `base.html` sets a hidden `<input name="x">`
  instead, which the guard never touches.

### Reopen-on-success too (the per-user edit modal)

The convention above only ever reopened a modal on a **validation error**
(`form_error()`, a direct re-render, no redirect). The per-user edit
modal on `/settings?tab=staff` needed the same "stay open" behavior for
**every** action fired from inside it — save ข้อมูลพื้นฐาน, save
Telegram ID, every พร้อมรับงาน/notify-Telegram/notify-Email toggle,
signature upload/delete, password reset, unlock, disable-2FA — including
on plain success and on non-validation errors ("ไม่พบผู้ใช้", "นี่คือ
แอดมินคนสุดท้าย", etc.), not just field-validation failures. Those all go
through `flash()` (a redirect), not `form_error()`, so `form_error()`'s
mechanism alone didn't cover them.

- **`flash(url, msg, kind, open_modal=None)`** (`web.py`) grew a fourth,
  optional param — when given, it's appended to the redirect URL as
  `&open_modal=<id>`.
- **`GET /settings` (`settings_page`)** grew a matching `open_modal: str
  = ""` query param, folded into the context passed to the template only
  when non-empty. This is what lets the value survive the redirect round
  trip and reach the same `{% if open_modal == 'editModal-' ~ u.id %}` /
  `data-reopen` mechanism `form_error()` already drives — no template
  changes were needed, it's the exact same mechanism, just fed from a
  redirect's query string instead of a direct re-render.
- Every `flash()` call inside `users_set_basic`, `users_set_telegram`,
  `users_set_signature`, `users_delete_signature`,
  `users_reset_password`, `users_unlock`, `users_disable_totp`,
  `users_toggle_available`, `users_toggle_notify_telegram`, and
  `users_toggle_notify_email` passes `open_modal=f"editModal-{user_id}"`
  — success and error paths alike (an error case flashing without it
  would still close the modal, just as disruptively as a plain success
  did before this).
- **`users_toggle_active` (ใช้งานบัญชี) and `settings_verifier_signature`
  (ใช้ลายเซ็น) deliberately do NOT get `open_modal`** — both moved out of
  this modal into their own staff-table columns (see "Staff table
  columns" above), so there's no modal open to reopen when either fires;
  they're plain table-row buttons.
- `users_delete`/`users_new` (delete-user confirm, add-new-user modal)
  are intentionally unchanged — deleting a row has nothing to reopen,
  and closing "เพิ่มเจ้าหน้าที่" after a successful create (so the new row
  is visible in the now-updated list) is the expected behavior for a
  *create* modal, unlike an *edit* modal where the admin is often making
  several small changes in one sitting and wants to stay in context.

**Don't add a new action inside the per-user edit modal without wiring
`open_modal=f"editModal-{user_id}"` into every `flash()` call it can
reach** — the whole point of this section is that *nothing* inside that
modal should close it except an explicit ปิด/X click.

The double-submit guard mentioned above (`base.html`, the inline script
right after the bootstrap bundle `<script>` tag) disables all submit
buttons in a form on `submit` to stop double-clicks from creating
duplicate records. Any new "this button's value matters" submit control
(not just a plain "save this form") must use `data-confirm-flag` instead
of `name`/`value`, or add `data-no-submit-guard` on the `<form>` if the
guard's disable-and-spinner behavior is actively wrong for that form.

**Same bug, multi-value case:** `assets_inbox.html`'s bulk action bar
(`อนุมัติที่เลือก` / `เก็บเข้าสต็อกที่เลือก` / `ลบถาวร`) hit this in production —
confirmed via added logging that `action` arrived as `''` (empty) even
though the correct `ids[]` came through fine, so every row got silently
skipped as "unrecognized action" no matter how many were selected.
`data-confirm-flag` alone doesn't fit here since these buttons need
*different* values (`approve_as_collected` / `stock` / `reject`), not a
single boolean flag. Fix: one shared `<input type="hidden" name="action"
id="inbox-action-input">` inside the form, each button carries
`data-action-value="..."` instead of `name`/`value`, and a `click`
listener on `[data-action-value]` sets the hidden input's value before
the browser's default submit proceeds. Same principle as
`data-confirm-flag` — never let a value that matters live on the submit
button itself in a form the double-submit guard touches — generalized
to N possible values instead of one flag.

## Filter-preserving redirects (`/employees`)

Saving from the add/edit employee modal used to always bounce back to the
bare `/employees` list, dropping whatever `?q=` / `?department=` / `?branch=`
filter the admin had active — annoying when editing several rows in the
same filtered department one after another. Pattern to reuse for any other
list page that gains a filter bar + row-level modals:

- The filter bar's current values are rendered into **hidden inputs**
  (`filter_q` / `filter_department` / `filter_branch`) inside every form
  that can mutate a row from that list page — both the page-level "add"
  modal and each row's "edit" modal (`employees.html`).
- The route reads those hidden fields and rebuilds the list URL with
  `_employees_list_url(filter_q, filter_department, filter_branch)`
  instead of hardcoding `_EMP_FLASH_URL`, for **both** the success
  redirect and the validation-error reopen (`_employees_page_ctx(db, q=...,
  department=..., branch=...)` so the background table behind the
  reopened modal shows the same filtered set, not the full list).
- This only applies when redirecting back to the list itself. `employees_edit()`'s
  existing `next` param (redirecting back to `/assets/{id}` or `/assets/inbox`
  instead) still takes priority — filters are irrelevant there.

Same convention extended to `/consumables` (hidden-field style, since its
mutations are same-page modals like employees) and to `/assets` (a
different mechanism, since assets spans separate pages rather than modals):

- **`/consumables`**: `filter_category` / `filter_q` / `filter_low` hidden
  inputs inside every mutating form (เบิก, เพิ่มสต็อก, the shared delete
  modal, เพิ่มรายการ). Routes rebuild the redirect with
  `_consumables_list_url(filter_category, filter_q, filter_low)` instead of
  hardcoding `"/consumables"`, and `form_error()` reopens pass
  `_consumables_page_ctx(db, category=..., q=..., low=...)` so the
  background table matches. `/consumables/import` was left on the bare
  redirect — it's a bulk action, not something triggered from a filtered
  row.
- **`/assets`**: can't reuse the hidden-field pattern directly because
  editing/deleting/releasing/transferring an asset spans three separate
  pages (list → detail → edit, not a modal on the list itself) and the
  asset list has far more filter params (`type`, `status`, `department`,
  `branch`, `q`, `av`, `stale`, `page`) than is practical to thread as
  named fields everywhere. Instead, `assets_list.html` captures the whole
  active query string as one opaque value (`{% set list_qs =
  request.url.query %}`) and appends it as `?back=<urlencoded list_qs>` to
  every row's detail/edit link. From there `back` just rides along:
  `asset_detail.html`'s "กลับ" link renders it raw (`/assets?{{ back }}`,
  since it's already a valid query string); every other place that embeds
  `back` as a value inside a *new* URL (the edit link, the hidden `<input
  name="back">` in `asset_form.html`, the redirect after save) re-encodes
  it with `| urlencode` / `urllib.parse.quote` first, since it may itself
  contain `&`/`=`. `asset_edit_submit`, `asset_release`, `asset_transfer`,
  and `asset_delete` all read `back` from the posted form and fold it back
  into their redirect target so the chain survives edit → save → release →
  transfer → delete without dropping back to the unfiltered list at any
  step. `asset_new_submit` doesn't participate — there's no list filter to
  return to when creating a brand new row.

## Branding (app name, logo, custom font) + "remember ID" login

Everything an admin can restyle about the app's identity, all from
Settings → ระบบ. The branded app name + logo render on **every** surface,
including the pre-auth guest pages (login, QR "Smart Login").

- **The name shown everywhere comes from `brand` in `ctx()`**, which reads
  `runtime_config.brand_bundle(db)` — NOT `settings.app_name` (the env
  default). This was the original bug: the sidebar/login hardcoded "IT
  Asset & Repair" and `ctx()` passed the env name, so editing "ชื่อระบบ"
  in Settings had no visible effect. Templates render the name via the
  `_branding.html` macros (`brand_name`, `brand_logo`), imported **with
  context** (so the macros can see `brand`). `brand_bundle()` does exactly
  two queries (one `IN()` for the style strings, one existence check for
  logo/font — it never loads the blobs), since it rides on every page.
- **Guest pages must pass `db` to `ctx()`** or they fall back to the env
  name with no branding — `login_form`, `totp_challenge_form`, forgot/
  reset all pass `db` now. `ctx(request)` with no db is the only unbranded
  path (kept for `main.py`'s error page, which must not depend on a
  working DB session — it supplies a static default `brand` dict inline).
- **Name styling**: `brand_font` (a full CSS font-family stack from a fixed
  dropdown of web-safe fonts — no external load), `brand_effect` (one of
  `runtime_config.BRAND_EFFECTS`: none/gradient/glow/shadow/outline,
  rendered by the `.brand-fx-*` classes in app.css), and an optional custom
  colour (`brand_color` + `brand_color2` for the gradient's 2nd stop).
  Colours are only persisted when the "กำหนดสีเอง" checkbox is ticked;
  otherwise stored `""` so the name inherits the per-context theme colour
  (white in the sidebar, ink on the login card) and looks exactly as before
  — effect=none + no colour is visually identical to the pre-feature state.
  A live `#brand-preview` in the General card mirrors the choices via inline
  JS. Effects read `currentColor`, so they adapt to whichever surface.
- **Logo** (`Branding` singleton table, id=1): uploaded PNG/JPG/SVG/WEBP
  (≤500KB) shown on login, QR login, and above the name in the sidebar.
  **Only rendered when `brand.has_logo`** — a logo-less install keeps the
  original inline icon+name layout untouched (the `.has-logo` modifier that
  switches to a stacked layout is only added when a logo exists), so
  nothing shifts unless a logo is actually set. Served at the public
  `GET /branding/logo`.
- **Custom font for the app NAME ONLY** (`Branding.font_file`): uploaded
  .woff2/.woff/.ttf/.otf (≤2MB), served at public `GET /branding/font` and
  wired via an `@font-face { font-family: 'BrandCustomFont' }` injected in
  `base.html`'s head **only when `brand.has_font`**. Picking "★ ฟอนต์ที่
  อัปโหลด" in the font dropdown stores `brand_font = "'BrandCustomFont',
  sans-serif"`, so only `.brand-name` uses it — the rest of the UI stays on
  Sarabun. This is the robust "looks identical on every device" answer: a
  web page can't rely on client-installed fonts (and can't enumerate them
  without the Chromium-only Local Font Access API), so the font must be
  served by the app.
- **`_BigBinary` (models.py) — do NOT use bare `LargeBinary` for uploaded
  files.** SQLAlchemy `LargeBinary` maps to MySQL **`BLOB` (64KB ceiling)**,
  which silently fails to store a 300KB signature / 500KB logo / 2MB font.
  `_BigBinary = LargeBinary().with_variant(LONGBLOB, "mysql")` is used for
  `User.signature`, `Branding.logo`, and `Branding.font_file`. On SQLite
  (dev) it stays a normal BLOB (no small limit). Existing prod DBs need the
  one-time migration below; a fresh DB gets LONGBLOB automatically via
  `create_all()`.
- **"จดจำ ID" — the custom client-side username-remember dropdown
  (`localStorage` key `remembered_usernames`, checkbox + `#id-dropdown`
  + per-entry "×" + "ลบทั้งหมด") was removed entirely (explicit user
  decision, 2026-08-01).** `login.html` now relies solely on the
  browser's own native autofill/password manager for remembering a
  username — no custom JS, no localStorage, nothing app-specific. This
  reverses the earlier "both systems coexist" design (see prior versions
  of this file / git history if that context is ever needed) — the org
  decided one system was simpler and less confusing than two competing
  dropdowns on the same field.
- **`login.html`'s username/password fields use standard `autocomplete`
  values** (`"username"` / `"current-password"`), not `"off"`/
  `"new-password"`. An earlier version deliberately used the latter to
  suppress the browser's own save-password prompt and credential
  dropdown (back when a custom "จดจำ ID" dropdown, since removed, existed
  alongside it) — that stopped working once Chrome started ignoring
  `autocomplete="off"` on login forms (a deliberate, well-known Chrome
  policy change), so it was reverted to the standard values. Now that the
  custom dropdown is gone too, standard `autocomplete` is simply correct:
  it lets the browser's own OS-backed password manager (something no
  amount of app-side JS can safely replicate) save and autofill both
  fields together, the way every user already expects.

Migration (run once on an existing MySQL env; fresh installs are automatic):
```bash
docker compose -f platform/docker-compose.yml exec app python -c "
from sqlalchemy import text
from app.database import engine
with engine.begin() as c:
    for s in [
        'ALTER TABLE branding MODIFY logo LONGBLOB',
        'ALTER TABLE branding ADD COLUMN font_file LONGBLOB',
        'ALTER TABLE branding ADD COLUMN font_mime VARCHAR(50)',
        'ALTER TABLE branding ADD COLUMN font_name VARCHAR(120)',
        'ALTER TABLE users MODIFY signature LONGBLOB',
    ]:
        try: c.execute(text(s))
        except Exception as e: print('skip', s, e)
"
```

## Staff-note rename, AI panel relocation, settings/Endpoint Control list UX, transfer + timeline permissions (2026-09-02, built)

**All 6 parts below are implemented, same session.** The design write-up
that follows is kept as-is (it's what this was actually built from) —
only this status line changed. What shipped, matching each numbered
item's own design exactly:

1. `ticket_detail.html`'s comment card retitled "เพิ่มบันทึกของเจ้าหน้าที่"
   with a placeholder ("บันทึกสถานะงานหรือรายละเอียดที่ต้องการส่งต่อให้
   เจ้าหน้าที่คนถัดไป") — cosmetic only, `ticket_note()` untouched.
2. The "มอบหมาย" button's icon is now
   `bi-arrow-right-circle-fill text-success` (was `bi-person-plus`).
3. The AI Mode "แผงเคสที่คล้ายกัน" panel moved from `ticket_new.html` to
   `ticket_detail.html` — auto-fetches once on load from
   `ticket.description` (no debounce, unlike the old typed-field
   version), gated on the same `ai_mode_available` check
   (`runtime_config.ai_config(db)["enabled"]`, computed in
   `ticket_detail()` now instead of `ticket_new_form()`/
   `ticket_new_submit()`, both of which had it removed). `GET
   /api/ai/similar-tickets` and `knowledge.search_similar()` both gained
   a `case_date` (`COALESCE(t.resolved_at, t.created_at)`, formatted
   `dd/mm/yyyy`, shown only for `source == 'ticket'`) —
   `_format_knowledge_case_date()` in `web.py` handles both a real
   `datetime` (Postgres/MySQL's raw-SQL driver behavior) and a plain ISO
   string (SQLite dev's raw-SQL behavior via `text()`), found while
   testing against a temp SQLite DB — the naive `.strftime()` call
   500'd there even though it would have worked fine against
   Postgres/MySQL.
4. `.list-wrap.scrollable` (parallel to the existing `.table-wrap
   .scrollable`) added to `app.css`. Department/Branch/Antivirus's
   `<ul class="list-group">` lists and the ผลการดำเนินการ table
   (`settings.html`, tab `options`) each got a plain client-side
   search-as-you-type input (`data-list-filter="<target id>"`, one
   generic script wires up every `[data-list-filter]` input — no
   server round-trip) plus the scroll cap.
5. `/endpoint-control` gained `q`/`department` filters + real pagination
   (`paginate()`, `per_page=24`), mirroring `/assets`' own filter-row +
   `data-auto-submit` + `_pagination.html` pattern — added for fleet
   scale (500+ devices), where the old unfiltered flat grid was
   impractical.
6. `User.can_transfer_tickets` (default `False`) / `User.can_view_timeline`
   (default `True`) — two new columns, two new dedicated staff-table
   columns ("โอนงานได้"/"ดูประวัติได้", same On/Off `.status-toggle-btn`
   pill pattern as ใช้งานบัญชี/ใช้ลายเซ็น) and toggle routes
   (`/users/{id}/toggle-transfer-tickets`,
   `/users/{id}/toggle-view-timeline`). `ticket_assign()`'s check
   broadened from `require_supervisor()` to a new `_can_transfer_tickets(me)`
   helper (`me.role == SUPERVISOR or me.can_transfer_tickets`); the
   "ประวัติ" timeline card in `ticket_detail.html` is now wrapped in
   `{% if can_view_timeline %}`, computed the same way via
   `_can_view_timeline(me)`. A supervisor always passes both checks
   regardless of either column's value on their own row — **both
   staff-table cells render as a plain disabled, always-"On" pill for a
   supervisor row**, not an editable toggle, since toggling either off
   would have had no real effect anyway (a confusing, do-nothing control
   otherwise). **No explanatory tooltip on it** — a first version added
   one ("หัวหน้ามีสิทธิ์นี้เสมอ ปิดไม่ได้"), removed at the user's explicit
   request during a wider UI-copy audit for information disclosure (see
   "UI copy audit" below) — the disabled state control itself already
   communicates "can't be changed here" without narrating the underlying
   permission-bypass rule. Self-claim (`/tickets/{id}/claim`) is
   untouched.

**Migration** (existing deployments — a fresh install's `create_all()`
adds both columns automatically):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE users ADD COLUMN IF NOT EXISTS can_transfer_tickets BOOLEAN DEFAULT FALSE NOT NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS can_view_timeline BOOLEAN DEFAULT TRUE NOT NULL;
"
```

**Tested**: full `TestClient` run against a temp SQLite DB — note title/
placeholder/button text and assign-button icon changed; a plain admin
sees the restricted-assign message and gets a 403 from `/assign` until
granted `can_transfer_tickets` (then 303); toggling `can_view_timeline`
off hides the "ประวัติ" card for that admin while a supervisor still
sees it regardless; the AI panel renders on `/tickets/{id}` when AI Mode
is enabled and is completely absent from `/tickets/new`;
`/api/ai/similar-tickets` returns a correctly-formatted `case_date` for
a real ticket-sourced match; the staff table shows both new columns;
`/endpoint-control`'s `q`/`department` filters and empty-result state
work; the Department/Branch/Antivirus/ผลการดำเนินการ lists render their
search inputs and `list-wrap scrollable`/`table-wrap scrollable`
wrappers.

**Correction (2026-09-02, later same day) — the search input WAS
actually broken, a real jsdom-vs-real-browser gap.** A jsdom
`runScripts: 'dangerously'` execution of the rendered Settings page (see
the paragraph this replaces, from an earlier pass) reported the
`data-list-filter` search working — this was a false positive. A real
user reported "พิมพ์ในช่องค้นหาแล้วไม่มีอะไรเกิดขึ้น" (typed in the search
box, nothing happened) with a screenshot showing the department list
still fully unfiltered after typing "QMS". Re-verified with a real
Chromium instance (Playwright) instead of jsdom, against the actual
running app (not a static HTML snapshot): **the filter's JS ran
correctly and did set the matched-out rows' `style.display = 'none'`
—  but the rows never visually hid**, reproducible 5/5 times.

Root cause: every row in these lists is a
`<li class="list-group-item d-flex justify-content-between align-items-center">`
— **Bootstrap's `.d-flex` utility class compiles to `display: flex !important`**,
and a stylesheet `!important` declaration overrides a *non-important*
inline style regardless of the inline style's normally-higher
specificity. `row.style.display = 'none'` is non-important, so `.d-flex`
silently won every time — the JS wasn't broken, the *effect* of the JS
was invisible. jsdom's CSS engine doesn't enforce this `!important`
cascade rule the same way a real browser does, which is exactly why
jsdom reported success while every real browser failed — **jsdom
`getComputedStyle()` is not a reliable proxy for what a real browser
renders when `!important` utility classes are anywhere in play; a
finding that matters visually needs a real-browser check (Playwright/
Chromium), not just jsdom.**

Fixed in `settings.html`'s shared `data-list-filter` script: instead of
`row.style.display = 'none' | ''`, hide via
`row.style.setProperty('display', 'none', 'important')` (an inline
`!important` *does* beat a class-selector `!important`, since inline
retains its specificity edge within the important tier too) and restore
via `row.style.removeProperty('display')` (falls back to whatever the
row's own classes would render, `.d-flex` included, instead of guessing
a value). Re-verified with the same real-Chromium harness: department/
Antivirus/ผลการดำเนินการ all filter correctly and correctly restore every
row when the search box is cleared, 3/3 runs each, no console errors.

**UI copy audit (2026-09-02, same day, follow-up)**: the user flagged the
supervisor-row tooltip above ("หัวหน้ามีสิทธิ์นี้เสมอ ปิดไม่ได้") as
unnecessary detail and asked for a wider pass over the app's UI text for
anything that discloses internal permission/security logic. Removed that
tooltip outright (see item 6 above). Broader grep sweep across every
`title="..."` attribute in `templates/` plus the login/forgot-password/
reset-password flows found nothing else worth changing:
- `authenticate()` in `auth.py` already returns one generic
  `GENERIC_FAIL_MSG` ("ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง") for every failure
  reason (unknown user, wrong password, locked, disabled) — no username
  enumeration, already documented in its own docstring.
- `forgot_password_submit()` already always shows the same "ถ้าบัญชีมีอยู่
  จริง..." message regardless of whether the account exists — same
  no-enumeration property, also already documented.
- The handful of other disabled-state tooltips already in this app
  (`"จำเป็นต้อง upload รูปภาพลายเซ็นก่อน"`, `"เป็นตัวเลือกหลักของระบบ
  ปิดใช้งานไม่ได้"`, `"ผู้ใช้คนเดียวในระบบต้องเป็น Manager เสมอ"`, etc.)
  are pre-existing, visible only to an already-logged-in admin/supervisor
  viewing their own internal settings tables, and describe ordinary
  business rules rather than an exploitable bypass — left as-is.
No external tool/skill was needed for this pass — it's the same
"no operational details, no internal terminology" discipline this file's
own "UI text conventions" section already documents; applying it to a
new tooltip is not a new skill, just the existing convention.

<details>
<summary>Original design write-up this was built from</summary>

**Confirmed design for a 6-part batch, discussed and signed off with the
user across two rounds of questions.** Resume with the keyword **"ทำ 6
งานที่ค้างใน CLAUDE.md ตาม checkpoint 2026-09-02"** (or just point at
this section by name) if any of it ever needs revisiting — every open
question below has an answer.

### 1. Rename "เพิ่มความเห็น" → "เพิ่มบันทึกของเจ้าหน้าที่"

Cosmetic only. `ticket_detail.html`'s comment card title + placeholder/
button text. The route (`POST /tickets/{id}/note`) and its
`EventType.COMMENT` logging are unchanged — this was never anything
more than an internal staff note that happens to render in the "ประวัติ"
timeline; the old label just undersold what it's for.

**Confirmed the two properties the user specifically asked about are
already true today, by reading the code — no extra work needed beyond
the label itself**, for the real use case this is for (technician #1
hands a case to technician #2, and writes what the problem is / where
they got to, so #2 doesn't start from zero):
- **Who wrote it + when, already shown**: `ticket_detail.html:79-81`
  renders `{{ e.actor or 'system' }}` and
  `{{ e.created_at.strftime('%Y-%m-%d %H:%M') }}` for every event in the
  "ประวัติ" list, comments included — `ticket_note()`'s
  `assignment.add_event(..., actor=request.session.get("user", "web"),
  note=note.strip())` already stamps both. This already answers "ใครส่งต่องาน
  ให้ใคร เมื่อไร" with zero new code.
- **Already staff-only, structurally**: an `employee_session`/QR-login/
  Staff-role reporter can never reach `/tickets/{id}` at all (see
  "Employee self-service login (QR)" / "Staff role" — their allow-list is
  only `/tickets/new` + `/logout`), so neither the note nor the "ประวัติ"
  card it lives in can ever be seen by a reporter. A plain `COMMENT`
  event also never triggers `enqueue_status_notification()` (only a real
  status change does) — so a staff note never leaks out to the reporter
  via Telegram either. "เห็นกันแค่ภายในเท่านั้น" is already the case.

### 2. "มอบหมาย" button icon

`ticket_detail.html:109` — swap `<i class="bi bi-person-plus">` for a
green arrow icon (e.g. `bi-arrow-right-circle-fill` + a `text-success`
class, keeping the button's own `btn-primary` background) — user's own
words: "รูปคนที่มีเครื่องหมาย + เป็นรูปลูกศรสีเขียวจะเข้าใจง่ายกว่า".
Purely cosmetic, no behavior change.

### 3. AI Mode "แผงเคสที่คล้ายกัน" panel moves from `/tickets/new` to `/tickets/{id}` (an already-created ticket)

**Current behavior** (confirmed by reading the code, not assumed):
- Renders **only** on `ticket_new.html:177-191`, gated by
  `ai_mode_available` (`web.py:2135-2138` and the validation-error
  re-render at `:2346-2349`):
  ```python
  ai_mode_available = (
      not is_employee_session
      and runtime_config.ai_config(db)["enabled"]
  )
  ```
  `ai_config(db)["enabled"]` can only ever be `True` if the active
  provider already has a key + both model ids saved (`settings_ai_save()`
  refuses to persist `enabled=true` otherwise, `web.py:3356-3360`) — so
  there is no state where the panel shows but has nothing configured to
  actually query.
- Backing endpoint `GET /api/ai/similar-tickets` (`web.py:3510-3531`) is
  generic — takes free-text `q`, returns up to 5 matches via
  `knowledge.search_similar()`. No ticket-new-specific logic lives in the
  endpoint itself, so reusing it from `ticket_detail.html` needs no
  backend change beyond wiring up a new caller.
- **Confirmed answer to "does it show which case / what date"**: each
  result already shows the problem + solution text **verbatim** (no AI
  paraphrasing), a similarity %, and — only when `source == 'ticket'` —
  the source ticket's code (`ticket_new.html:575-576`:
  `` ใกล้เคียง ${m.similarity}% · จากใบงาน #${m.ticket_code} `` or
  `· จากข้อมูลนำเข้า` for an Excel-imported legacy case with no real
  ticket behind it), plus a "คัดลอก" button that copies the solution
  text. **It does NOT currently show a date at all** —
  `knowledge.search_similar()`'s raw SQL (`knowledge.py:133-143`) never
  selects `created_at`/`resolved_at`, so there is nothing to show yet.
  **Plan**: add the source ticket's `resolved_at` (fall back to
  `created_at` if somehow null) to that SQL's `SELECT`, thread it through
  `search_similar()`'s returned dict and `/api/ai/similar-tickets`'s
  JSON, and render it next to the ticket code (e.g. "แก้ไขเมื่อ
  12/03/2026") — only for `source == 'ticket'` rows, since an imported
  legacy row has no real ticket date to show at all.

**What's changing**: the panel's whole reason for existing shifts from
"help while typing a brand-new ticket's description" to "help a
technician who's actively working an EXISTING ticket look up how similar
past cases were actually fixed" — the user's own framing: "เอาไว้ใช้เป็น
Tooltip สำหรับเจ้าหน้าที่เท่านั้นที่จะเห็น เพื่อดูข้อมูลเก่าๆที่เคยแก้ไปจะได้
ทราบถึงปัญหาและแก้ไขได้ตรงจุด". Concretely:

- Remove the panel + its JS entirely from `ticket_new.html` (177-191 and
  the fetch/render script around line 544+) — the user was explicit this
  is instead-of, not also-on-ticket-new.
- Add it to `ticket_detail.html`, staff-only — already implicitly
  guaranteed: an `employee_session`/QR-login/Staff-role session can only
  ever reach `/tickets/new` + `/logout` (see "Employee self-service login
  (QR)" and "Staff role" — `/tickets/{id}` is never in that allow-list),
  so no new gate is needed beyond `ai_mode_available`'s existing
  `runtime_config.ai_config(db)["enabled"]` check; `ticket_detail()`
  needs to compute and pass that same variable into its own context.
- **Trigger: auto-fetch once on page load using `ticket.description`**,
  not a live-typed debounced search like `ticket_new.html`'s — the
  description is already fixed the moment the ticket exists, so there's
  no reason to wait for the admin to type anything. (`ticket_new.html`'s
  500ms-debounce/15-char-minimum pattern was built for a still-being-typed
  field; that reasoning doesn't apply here.) Simplest implementation:
  render the box with a loading spinner, fire the same
  `/api/ai/similar-tickets?q=<ticket.description>` call on
  `DOMContentLoaded`, render results the same way `ticket_new.html`
  already does (verbatim text, similarity %, source label + date, copy
  button) — reuse that exact rendering logic/markup rather than
  reinventing it.
- Fails silently (hides the box) on any fetch error/timeout or an empty
  result list, same defensive shape `ticket_new.html`'s version already
  has — never blocks anything on the page.

### 4. Settings option lists (Department/Branch/Antivirus/ผลการดำเนินการ): search + height cap — confirmed

The existing `.table-wrap.scrollable` convention (`app.css:153-166`, see
"Long tables & scroll-to-top button") only targets `.table-responsive`/
`<table>` markup — the Settings option lists are plain
`<ul class="list-group">` (`settings.html`, e.g. Department ~line 419,
Branch ~460, Antivirus ~506, the new ผลการดำเนินการ table added
2026-09-01), so the existing CSS selectors don't apply as-is. Plan:

- A parallel `.list-wrap.scrollable` CSS rule (or an equivalently-scoped
  selector) capping a `<ul class="list-group">` at roughly the same
  ~50-65vh with `overflow-y: auto`, mirroring `.table-wrap.scrollable`'s
  intent for list markup instead of table markup.
- A small live-filter text input above each list — pure client-side
  (`input` event, filter `<li>` rows by matching text content, no server
  round-trip) — no new pattern invented here, this is the same
  "search-as-you-type, no page reload" idea already used elsewhere in
  this app (e.g. the various typeahead/autocomplete fields), just applied
  to filtering an existing list instead of suggesting values.
- Applies to **all** of Department, Branch, Antivirus, and the
  ผลการดำเนินการ table (2026-09-01's new addition) — the user explicitly
  asked for every long-list page to get this, not just Department.
- Endpoint Control's device grid gets the same scroll-cap/search-input
  visual treatment too (see item 5 below for its *filtering* logic,
  which is a separate, server-side concern) — the user's own framing was
  "ปรับทุกหน้าเลย" (fix this on every page), not just Settings.

### 5. Endpoint Control (`/endpoint-control`) filters for scale (500 devices) — confirmed

Confirmed by reading the code: `endpoint_control_list()`
(`web.py:4999-5032`) currently takes **zero** query params and renders
every device in one flat, unfiltered grid — `endpoint_control_list.html`
has no search box, no department dropdown, no pagination at all.
`/assets` already has the exact shape this needs
(`assets_list()`, `web.py:3895-3907` signature — `type, status,
department, branch, q, av, warranty, stale, page` — department/branch
filters at `:3935-3941`, free-text `q` via `ilike` over device_code/
serial_number/employee name/pc_name/brand/model at `:3960-3972`,
`paginate(..., per_page=50)` at `:3985-3988`; template filter-row at
`assets_list.html:21-62`, a GET form with a text input + `<select
data-auto-submit>`s, `data-auto-submit` triggering an immediate
resubmit on change so the URL stays shareable/bookmarkable).

**Plan**: mirror that pattern exactly onto `/endpoint-control` — add `q`
(free text over device_code/pc_name and the owning employee's name) and
`department` params to `endpoint_control_list()`, add the same
filter-row markup (search input + department `<select
data-auto-submit>`) to `endpoint_control_list.html`, and wire up
`paginate()` + `_pagination.html` the same way `/assets` already does.
No new UI pattern to invent — this is a direct reuse of a
already-proven, already-styled existing pattern.

### 6. Ticket transfer + timeline-visibility permissions — confirmed, all sub-questions answered

**Confirmed with the user, all three of their own answers preserved
verbatim in intent:**
- **(4.1) Timeline**: purely a visibility restriction on the *existing*
  "ประวัติ" history card (`ticket_detail.html:67-88`, currently renders
  unconditionally for anyone who can view the ticket at all — confirmed
  no gate exists today). **No new timeline UI, no new log table** — the
  existing `TicketEvent`-backed history (CREATED/ASSIGNED/CLAIMED/
  REASSIGNED/STATUS_CHANGED/COMMENT, already spanning "from opening to
  closing") is exactly what the user wants gated, not replaced.
- **(4.2) Transfer**: reuses the *existing* "มอบหมาย / เปลี่ยนผู้รับผิดชอบ"
  card and its `POST /tickets/{id}/assign` route
  (`ticket_assign()`, `web.py:2508-2524`, currently `require_supervisor()`
  only at line 2516) — just broadened to also allow a non-supervisor
  admin who has the new permission checked. **Not a new/separate
  transfer feature or route** — same form, same picker, same event
  logging (`EventType.REASSIGNED`), just relaxed gating.
- **(4.3) Self-claim untouched**: `POST /tickets/{id}/claim`
  (`ticket_claim()`, `web.py:2527-2542`) has no role/permission check
  today and stays exactly that way — the new permission only ever
  controls handing a ticket to *someone else*, never pulling one in for
  yourself.

**New `User` columns** (`models.py`, same plain-Boolean style as
`is_available`/`notify_telegram`):
- `can_transfer_tickets` — gates broadened access to the assign card:
  `ticket_assign()`'s check becomes `is_supervisor or (me and
  me.can_transfer_tickets)`, and the template's `{% if is_supervisor %}`
  wrapper around the assign form (`ticket_detail.html:98`) needs the
  same broadened condition passed into context. A supervisor already has
  this via `is_supervisor` regardless of the flag's value — the flag only
  ever *adds* permission to a non-supervisor admin, never removes
  anything from a supervisor.
- `can_view_timeline` — gates the "ประวัติ" card's visibility. **Must
  default `True`** (`Column(Boolean, default=True, nullable=False)`,
  same precedent as `notify_telegram`) — every admin already sees this
  card today with zero restriction, so a `default=False` column would
  silently hide it from every existing account the instant this ships.
  The checkbox is there to let a supervisor *remove* it from someone
  later, not to make everyone re-opt-in. Supervisors always see it
  regardless of their own flag's value, same reasoning as above.
- **UI placement**: two more dedicated columns on the `/settings?tab=staff`
  table (not stuffed into the per-user edit modal) — same "give each
  boolean its own column with a compact On/Off `.status-toggle-btn` pill"
  pattern already settled in "Staff table columns" above, for the same
  reason that redesign happened (a modal already carrying several toggles
  reads as cluttered/empty-in-the-wrong-place; a dedicated column with the
  column header as the label doesn't). New toggle routes
  `/users/{id}/toggle-transfer-tickets` / `/users/{id}/toggle-view-timeline`
  (bare flips, no body param, matching every other toggle route's shape
  in this file).

**DB migration** (both new columns, once `create_all()` has made the
table itself on a fresh install — an *existing* deployment needs the
`ALTER TABLE`):
```bash
docker compose exec db psql -U itasset -d itasset -c "
ALTER TABLE users ADD COLUMN IF NOT EXISTS can_transfer_tickets BOOLEAN DEFAULT FALSE NOT NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS can_view_timeline BOOLEAN DEFAULT TRUE NOT NULL;
"
```

</details>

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

## Things to NOT do

- Don't call `web_notify()` with the default `mirror_telegram=True` at a
  call site that already adds its own `NotificationOutbox` row for the
  same event (currently `assign_new_ticket()`'s round-robin path and
  `_enqueue_new_ticket_admin_pings()`'s pool-broadcast path) — see
  "Notification model". It double-sends: the dedicated nicely-formatted
  push plus a redundant generic `BELL_MIRROR` echo.
- Don't call `_create_ticket()` directly from the description text step —
  it must go through `_confirm_new_ticket()` first (see "Telegram bot
  (`/new` flow)"); the user explicitly wants a review screen with an
  explicit ✅ ส่งใบงาน tap before a ticket is actually created.
- Don't remove `_chat_state.pop(chat_id, None)` from the `end` callback
  branch in `handle_callback()` — without it, cancelling mid-flow leaves
  stale `/new` state that silently hijacks the user's next unrelated
  text message.
- Don't re-add `Priority.URGENT` or an "ข้าม" skip button on the bot's
  due-date/description steps — see "Priority" under "Telegram bot (`/new`
  flow)". Both steps are mandatory by design now; a "ด่วน" ticket with no
  deadline and a ticket with no description both defeat the point of
  asking.
- Don't bring back free-text `วว/ดด/ปปปป` typing for the bot's due-date
  step — see "Due-date picker (bot, ด่วน priority)". It's what produced a
  ~543-year-off `downtime_minutes` in production (Buddhist year typed
  straight into a Gregorian `strptime`). Buttons only; year is always
  implicit, never typed.
- Don't revert `_ask_due_date_month()` back to a fixed Jan-Dec 12-button
  grid, and don't bring back the 12-month rolling window that wraps into
  next year either — see "Due-date picker (bot, ด่วน priority)". The
  fixed-grid version let a reporter silently pick an already-passed
  month that rolled into next year with no indication; the later
  rolling-window fix stopped that but introduced a *different*,
  user-reported confusion — next-year months mixed into the list with
  no year shown on the button label, making one "ม.ค." indistinguishable
  from another. The current-year-only window (`range(today.month, 13)`,
  with a next-year fallback only when the current year has no valid
  month left) is what actually removes the ambiguity — don't collapse it
  back to either of the two earlier designs.
- Don't send the bot's description prompt (`_ask_description`) as an edit
  of the prior button screen on its first entry — see "Description
  prompt (bot)". It must be `new_message=True` (a distinct new Telegram
  message) so it's obvious a typed reply is expected; only validation
  re-prompts (too-short text) should edit in place.
- Don't show `ASSIGNED`/`CLAIMED`/`REASSIGNED` `TicketEvent` rows in the
  bot's `/status` → "ดูประวัติทั้งหมด" history view — see "Ticket history
  hides internal events". They're internal staffing housekeeping
  (auto-assign/round-robin, claim, reassign), not something the reporter
  needs, and their `note` text contains raw internal wording.
- The `TicketStatus.WORKING` display label is **"กำลังดำเนินการ"**, not
  "กำลังทำ" (the constant name and some code comments still say the old
  word — only the user-facing label changed). It's duplicated in 5 places
  with no shared constant to import from `models.py`: `web.py`'s
  `STATUS_LABELS` (in `ctx()`) and `_STATUS_CHIP_LABEL`, `assignment.py`'s
  inline `status_label` dict in `change_status()`, `telegram_bot.py`'s
  `STATUS_LABEL`, and `dashboard.html`'s hardcoded KPI card text. Renaming
  again (or fixing a typo) means touching all 5, or it drifts out of sync
  silently — nothing errors if only some are updated.
- Don't assume a "รับงาน" quick-claim button showing on a bell row is
  still valid without re-checking the ticket's live state — see
  "Notification model" → "Quick-claim (รับงาน) button on a bell row". A
  pool-broadcast notification goes to every admin identically; another
  admin may have claimed it since. `topbar["claimable"]` is computed
  fresh per request specifically to avoid stale claim buttons.
- Don't render `{{ ticket.priority }}` (or any `Priority` value) raw in a
  template — always `PRIORITY_LABELS.get(p, p)`, injected in `ctx()`.
- Don't render `TicketEvent.type` or `.from_status`/`.to_status` raw in a
  template either — see "UI critique fix pass (2026-09-25)". Use
  `EVENT_TYPE_LABELS.get(e.type, e.type)` and
  `STATUS_LABELS.get(e.from_status/.to_status, ...)`, same pattern as
  priority/status everywhere else. This was a real, confirmed leak in
  both `ticket_detail.html`'s "ประวัติ" timeline and `dashboard.html`'s
  "กิจกรรมล่าสุด" feed (literally showed "stalled → working" and
  "status_changed" as raw English text) — don't reintroduce it in any new
  place that renders a `TicketEvent`.
- Don't render `TicketTopic.category`/`TicketCategory` raw either — use
  `TICKET_CATEGORY_LABELS.get(c, c)` (`ctx()`, built from the same
  `_TICKET_CATEGORY_LABELS` dict the reports xlsx export already uses).
  This was a previously-known, explicitly-deferred gap in the topics
  table + both topic modals — now fixed; don't let a future topics-page
  change reintroduce a bare `{{ t.category }}`/`{{ c }}`.
- Don't embed a `[dedup:...]`-style marker inside a `Notification.body` /
  `NotificationOutbox` payload that's shown to the user — see "Warranty/AV
  notifications". Dedup for the warranty/AV checker is keyed on
  `(kind, link, title)`, not a string tag baked into visible text.
- Don't gate `enqueue_status_notification()` (ticket status → reporter)
  or `_enqueue_new_ticket_admin_pings()`'s own new-ticket
  `NotificationOutbox` add on `User.notify_telegram` — that flag only
  controls the generic bell mirror; normal ticket-flow Telegram pushes
  must keep firing unconditionally regardless of it.
- Don't add backwards-compat shims when refactoring.
- Don't add `try/except` blocks "just in case" — let exceptions
  propagate to the error handler in `main.py`.
- Don't write code comments that describe what the next line does.
- Don't introduce ORM relationships unless the access pattern needs
  them. Most code uses explicit queries.
- Don't expose internal field names / enums / status codes in
  user-facing text — see "UI text conventions" above.
- Don't commit `client/output/ITAssetSync.exe` — it's gitignored.
- Don't commit `.env` — never. Use `.env.example` for templates.
- Don't skip git hooks (`--no-verify`) without explicit user request.
- Don't embed `AppsScript.gs` back into the `.exe` — it caused ps2exe
  here-string parse failures at runtime (the code is unused anyway).
- Don't replace `Invoke-HttpUtf8` with `Invoke-RestMethod` — PS 5.1
  `Invoke-RestMethod` decodes Thai UTF-8 as Latin-1, garbling all text.
- Don't skip the `else { '' }` branch when auto-filling Email/Phone/Telegram
  ID from the selected employee in `cbUser.Add_SelectedIndexChanged` — a
  bare `if ($emp.field) { ... }` with no clearing branch leaves a stale
  value in the textbox from the previous employee or from `$script:Existing`
  (this machine's prior owner), which then gets submitted under the newly
  selected employee's name and cross-matches the wrong Employee row
  server-side (see "PowerShell quirks" above).
- Don't run `docker compose restart app` after Python code changes on
  TrueNAS — the image is baked, use `up -d --build app` instead.
- Don't shrink `assets.storage` or `assets.storage_capacity` below
  `VARCHAR(500)` — storage strings include drive serial numbers and can
  exceed 200 characters on multi-drive machines (caused a production 500
  until migrated with `ALTER TABLE … TYPE VARCHAR(500)`).
- Don't add a `downtime_minutes` form input — it is always auto-calculated
  by `ticket_resolve()`. Adding it back as a form field will override the
  computed value with garbage.
- Don't reintroduce a `due_date`-based branch in `ticket_resolve()`'s
  downtime calculation ("high priority + due_date → measure to the
  deadline instead of the real close time") — see "IATF 16949
  repair-ticket fields". It produced a ticket closed in minutes reporting
  tens of hours of "downtime" just because it had a future due date.
  `downtime_minutes` must always be the real elapsed time to actual close.
- Don't hardcode a check against `TicketResult.DUPLICATE` (or any other
  literal result string) anywhere new — see "Ticket result options
  (`TicketResultOption`)". Query the option's flags instead
  (`requires_root_cause`/`count_in_mttr`/`include_in_ai`/`allow_save`/
  `allow_save_and_close`), using `_mttr_excluded_result_values()`/
  `_root_cause_excluded_result_values()` (NOT-IN, not IN, so a legacy
  pre-table `Ticket.result` value still counts/requires by default) as
  the pattern for any new report/aggregate. This whole redesign exists so
  a newly-added custom option never needs another code change.
- Don't let the "บันทึก" (save, non-closing) action on
  `/tickets/{id}/resolve` ever require Root Cause/Preventive Action,
  regardless of the selected option's `requires_root_cause` flag — see
  "Two actions on one resolve form". That flag only gates the closing
  action; "บันทึก" exists specifically for recording progress before the
  real cause is known yet.
- **This one reversed again on 2026-09-17 — read the current text, not
  an old memory of this rule.** `allow_save_and_close` is back on
  `TicketResultOption` — see "Ticket result options" → "'บันทึกและปิดงาน'
  checkbox reintroduced (2026-09-17)". Don't remove the column again on
  the theory that the 2026-09-02 write-up settled this for good — the
  user explicitly asked for the checkbox back, specifically to stop a
  non-final result (e.g. "รออะไหล่") from being usable to close a ticket
  by accident. What must never change is the other half of that
  invariant: **the seeded `TicketResult.DONE` option's
  `allow_save_and_close` must always be force-`True`**
  (`options_ticket_result_edit()`'s `is_locked_done` check, and the
  matching `disabled` checkbox in its edit modal) — that's what still
  guarantees a ticket always has at least one real way to close it, the
  exact thing the 2026-09-02 removal was protecting. Don't add that same
  lock to the other two built-ins (`งานซ้ำ`/`รออะไหล่`) — only the DONE
  row needs it; an admin restricting either of the others (or a custom
  option) is the whole point of this reversal.
- Don't remove `require_supervisor()` from `options_ticket_result_new()`/
  `_edit()`/`_toggle()`, or drop the `{% if is_supervisor %}` wrap around
  the "ผลการดำเนินการ" card in `settings.html` — see "Ticket result option
  management is now Manager-only (2026-09-17)". The whole `/settings`
  prefix is already Manager-only at the middleware level
  (`AuthGuardMiddleware.SUPERVISOR_PREFIXES`), so these are defense-in-
  depth matching this file's own established convention (nearly every
  other `/settings/*` mutation route already does this), not something
  protecting a currently-reachable hole — but removing them would still
  be a real regression the moment that middleware entry ever changes.
- Don't fold the claim-time-by-staff KPI (Dashboard's 5th carousel slide,
  see "Claim-time KPI (2026-09-17)") into `count_in_mttr`/`downtime_minutes`
  or any other IATF-facing number — it's a deliberately separate, internal
  ops metric. Don't make it a pie/donut chart either — the user explicitly
  asked for a bar chart, since a per-staff ranking comparison is the whole
  point and a donut can't show that as legibly.
- Don't use `data-bs-toggle="tooltip"` (hover) for a new explanatory
  hint anywhere in the app — see "Explanation popovers (click, not
  hover)". Every existing hover-tooltip was converted to
  `data-bs-toggle="popover"` + `data-bs-trigger="focus"` +
  `data-bs-content` at the user's explicit request, since a hover
  tooltip's own mouse cursor sits on top of the text it explains on a
  small modal. Plain short `title="..."` labels on ordinary icon buttons
  are unaffected — only real multi-word explanations need to go through
  the click-popover pattern.
- Don't build a completion callback / continuation scriptblock's array of
  DOM-element variables (e.g. `[btnSave, btnClose].forEach(...)`) without
  re-checking that every named variable in that array is still declared
  after an edit — see the same real-bug write-up above. Removing one
  variable's declaration but leaving a reference to it elsewhere throws a
  `ReferenceError` that silently breaks the *entire* enclosing `<script>`
  block, including code before the error in a different function that
  hasn't run yet. Prefer `document.querySelectorAll('[data-foo]')` over a
  named-variable array when the set of matching elements can change.
- Don't let `/tickets/{id}/status` (the manual "เปลี่ยนสถานะ" dropdown)
  accept `TicketStatus.DONE` again — see "'เปลี่ยนสถานะ' no longer
  reaches DONE". That was a real bypass: an admin could close a ticket
  with just a free-text note, skipping the resolve form's Root Cause
  requirement entirely. DONE must only ever be reachable through
  `ticket_resolve()`'s "บันทึกและปิดงาน" action. Validate against
  `TicketStatus.OPEN_STATES`, not `TicketStatus.ALL`, on that route.
- Don't let a `TicketResultOption` row with `is_system=True` be disabled
  — see "Ticket result options" above. `options_ticket_result_toggle()`
  must keep rejecting that; disabling "เสร็จสิ้น ปิดงาน" would leave no
  normal way to close a ticket at all.
- Don't add a hard-delete route for `TicketResultOption` — Add/Edit/
  Toggle only, by design (same reasoning as `TicketTopic`'s own
  soft-delete-when-in-use). A `Ticket.result` value must never vanish out
  from under historical tickets that already reference it.
- Don't let users pick branch in the Telegram bot — branch comes from
  `emp.branch` automatically, same as department.
- Don't show disabled branches in employee/ticket dropdowns — always filter
  `Branch.enabled == True` (or use `active_branches` passed by the route).
- Don't add an employee dropdown to `asset_form.html` — the current employee
  is displayed read-only (with a hidden `employee_id` field to preserve the
  value on submit). Changing owner is done via Transfer/Release on the detail
  page, not via the edit form.
- Don't set `interval: false` on the dashboard carousel Bootstrap instance —
  it causes `cycle()` to fall back to Bootstrap's 5 s default instead of the
  configured value. The instance must be created with an explicit millisecond
  value: `{ ride: false, interval: 15000 }`.
- Don't make `isPaused()` in `dashboard.html` default to `true` — see
  "Dashboard chart carousel". The carousel must auto-advance by default on
  every fresh login; only an explicit pause click should stop it, and only
  for that login.
- Don't remove the `sessionStorage.removeItem('dashboardCarouselPaused')`
  line from `login.html` — without it, an admin who paused the carousel and
  then logged out and back in in the *same browser tab* would still see it
  paused, since `sessionStorage` alone only resets on tab close, not on
  logout/login. This is what makes "next login always starts rotating
  again" actually true instead of just usually true.
- Don't remove `report_tickets.html`'s "Export PDF" button when adding to
  or improving "Export Excel" — see "Excel export (tickets)" under
  "Report page". They serve different purposes (a written IATF-audit
  summary report vs. a filterable data table) and the Excel export was
  built additively, alongside the PDF one, not as its replacement.
- Don't duplicate `report_tickets()`'s period/branch-filter/ticket-query
  logic instead of calling `_report_tickets_query()` — see "Excel export
  (tickets)". Both the HTML detail table and the xlsx export must read
  from the one shared helper, or they can silently disagree about what
  "the current filter" means.
- Don't re-add a priority or branch breakdown table to
  `/reports/tickets`/`report_tickets.html` — see "Report page" →
  "Written-report redesign" and "Dashboard chart carousel" → "Branch
  slide added; priority chart considered and dropped...". Branch moved
  to the Dashboard carousel as a live (not period-filtered) chart at the
  user's explicit request; priority was tried the same way and then
  removed. Don't bring either back to the report page on the theory that
  a period-scoped version would also be useful without checking with the
  user first — this was a deliberate move, not an oversight.
- Don't re-add a "ตามความสำคัญ" (priority) donut chart to the Dashboard —
  see the same section. It was built, shown to the user, and explicitly
  removed: its main number (open + ด่วน count) already duplicates the
  `urgent_count` badge shown above the fold on the same page. If asked to
  revisit this, address the overlap with that badge first rather than
  reintroducing the same duplication.
- Don't add a consumables-usage chart back to the carousel as its own
  slide — see the same section. It was tried that way first, then merged
  into the pre-existing "วัสดุสิ้นเปลือง" sidebar card as a second
  ("ใช้มากสุด") tab at the user's request, specifically to avoid splitting
  consumables information across two separate places on the same page.
- Don't add a fetch-driven API route for the asset-type/branch
  drill-down modal — see "Click-a-bar drill-down by department". Both
  `asset_type_by_dept` and `branch_by_dept` are already embedded in the
  same `chart_data` JSON blob the dashboard already ships; a click just
  looks up the already-loaded data. Don't reintroduce a network round
  trip for something already sitting in `CHART`.
- Don't key `asset_type_by_dept`/`branch_by_dept` by anything other than
  the exact same display name the summary chart (`asset_type`/
  `by_branch`) already uses for that bar — see the same section. The
  click handler looks up the breakdown by the clicked bar's own label;
  a mismatched fallback string (e.g. "Unknown" vs "ไม่ระบุ") would make
  a real category's drill-down silently show as empty.
- Don't add a new carousel slide without also adding its
  `data-bs-slide-to` indicator button — see "Dashboard chart carousel".
  The indicator list is a fixed, hand-written sequence in the markup, not
  generated from a loop; a new slide with no matching indicator still
  shows up when cycled to, it just has no matching dot. The current count
  is 5 (`0`-`4`); update the count in this file's own carousel writeup
  too if it changes.
- Don't skip the empty-state fallback (`renderEmptyChart()` for a
  carousel chart, or a plain Jinja `{% else %}` message for a plain list
  like "ใช้มากสุด") when adding a new dashboard widget whose data can
  plausibly be zero for a small/new org — see "Dashboard chart carousel".
  An empty ApexCharts series renders as a blank or broken-looking chart,
  not as "no data yet."
- Don't re-add a 7th "ขาด Root Cause" KPI tile to the dashboard — see "UI
  critique fix pass (2026-09-25)". It duplicated the alert-strip chip
  right above it (same number, same meaning) and was removed on purpose;
  the alert-strip chip is now the one place that number lives. Don't
  bring back the `@keyframes kpi-rise` fade-in stagger animation either —
  removed for the same reason (a purely decorative entrance across
  several equal-weight tiles reading as an "animated stat wall," against
  this app's own "Quiet by default" principle).
- Don't shrink any of the typography-floor bumps in `app.css` back down
  (badges, `.status-toggle-btn`, `.days-badge`, table headers, dates/times,
  etc.) — see "UI critique fix pass (2026-09-25)". These were computed,
  real 14px-Thai-floor failures, not stylistic guesses; reverting reopens
  a confirmed legibility failure. `--muted`'s own *value* has since changed
  twice more (light-theme contrast fix, then the dark reskin) — see the
  next bullet — but the "don't shrink the floor" rule itself still holds
  regardless of which theme's value is currently in the token.
- **Don't silently revert the dark "futuristic" theme back to the original
  light theme** (or vice versa) — see "Dark 'futuristic' theme reskin
  (2026-09-25, later the same day)". This was a real, explicit,
  informed user decision (`AskUserQuestion`, after the tradeoff against
  this app's own 40+-audience/"Quiet by default" identity was raised
  directly) reached from a reference design (Lindgo) + real screenshots,
  not a default either direction was chosen on the user's behalf. If the
  look needs to change again, that's a new decision to make *with* the
  user, not a reversion to "restore the old design" — the old light-theme
  token values are still visible in git history if ever needed as a
  starting point, but don't assume the light theme was the "correct"
  baseline this was a detour from.
- Don't reintroduce the `.kpi`/`.inbox-banner` `border-left` "coded
  stripe" pattern — removed in the same dark-theme reskin, specifically
  because this session's own design-quality tooling flagged it repeatedly,
  across multiple edits, as the single most recognizable AI-generated-UI
  tell. The KPI tiles now carry their per-state color via a filled icon
  tile instead; don't add a side-stripe border back to either component,
  or to any new component, as a shortcut for "this card means X."
- Don't add a new ApexCharts instance to `dashboard.html` (or anywhere
  else) without `theme: { mode: 'dark' }` — see the dark-theme reskin
  section. Without it, ApexCharts' own tooltip/legend chrome renders with
  its light-theme defaults (a stray white popup against the rest of the
  now-dark page) since none of that chrome reads from this app's own CSS
  custom properties the way axis labels/gridlines do via the `TOK` object.
- **This one reversed on 2026-09-10 — read the current text, not an old
  memory of this rule**: "ผู้ตรวจสอบ" is no longer a free-typed field with
  a `localStorage`-backed autocomplete history at all — see "'ผู้ตรวจสอบ'
  — org-wide default + per-ticket override" under "Staff accounts:
  signatures". It's a locked, read-only display of the org-wide default
  (or this ticket's own Manager-set override) now, never editable and
  never touched by `ticket_resolve()` at all. Don't bring back an
  editable `<input name="verified_by">` or its `verified_by_history`
  `localStorage` datalist, and don't go back to stamping
  `verified_by_user_id` from the session inside `ticket_resolve()`
  either (a real, tried-and-reverted intermediate design, same session)
  — both are exactly the kind of design that let the printed name and
  the printed signature silently disagree (a real reported bug: the name
  showed the repairer, not the actual verifier, even though the
  signature was already correct).
- Don't remove `novalidate` from the resolve form in `ticket_detail.html` —
  it's intentional; validation is handled by the custom JS block (Bootstrap
  `is-invalid`) rather than the browser's native popup, which also supports
  the server-side `?highlight=` redirect pattern.
- Don't nest a `<form>` inside another `<form>` anywhere in this app,
  including inside `ticket_detail.html`'s `#resolveForm` — see "Manual-claim
  checkmark, 'บันทึกและปิดงาน' silent-no-op, and view-only mode (2026-09-16)".
  HTML5 silently drops the inner form's opening tag and closes the OUTER
  form at the inner `</form>`, orphaning everything physically after it
  from the real form in the DOM — this was a real, confirmed production
  bug (the resolve form's submit buttons silently did nothing). Use
  `formaction`/`formmethod` on a `<button>` to post one button to a
  different URL within the same form instead, and pair it with
  `data-skip-validation` + an `e.submitter` check in the form's own submit
  listener if that button must skip the form's required-field validation.
- Don't remove the `<fieldset {% if view_only %}disabled{% endif %}>`
  wraps from any form on `ticket_detail.html` — see the same section.
  `?view=1` (the tickets list's "ดู" eye icon) is a read-only peek mode;
  every form/control on the page must stay disabled in that mode. Any new
  form added to this page needs the same wrap, or it becomes editable
  even when viewed read-only.
- Don't lengthen the "เปลี่ยน" (verifier-change) button's label back to
  "ตั้งเป็นผู้ตรวจสอบ", and don't drop the verifier-name field's
  `text-truncate`/`title` tooltip — see the same section. The longer
  label squeezed the adjacent name field down to showing only the first
  word of a longer name with no way to see the rest; a real, reported
  readability bug, not a style preference.
- Don't move the "รับงาน" self-claim checkmark button back into
  `ticket_detail.html`'s "มอบหมาย" card — see the same section. It was
  built there first, then explicitly moved to `tickets_list.html`'s row
  action column (next to the eye/print buttons) at the user's own
  follow-up request: clicking the eye icon lands in the read-only
  `?view=1` mode (item 3), which can't claim anything, so a claim button
  living only inside the detail page meant "open it, discover you can't
  act, go back, open it again the interactive way" — moving the button
  onto the list row itself is what actually removes that extra
  round-trip. Don't add it back to the detail page on the theory that
  it "belongs near the assignee text" — that reasoning was already
  considered and rejected once.
- Don't hide `tickets_list.html`'s eye/"ดู" icon once a ticket is
  assigned, and don't show the new pencil "เข้าไปทำงาน" button before a
  ticket is assigned — see "A pencil 'เข้าไปทำงาน' button next to the
  eye, once claimed (2026-09-18)". The first attempt at this fix made
  the pencil *replace* the eye once claimed; the user explicitly asked
  to keep the eye unconditional instead (a supervisor may still want
  the plain read-only preview on an already-claimed ticket) — the
  pencil is additive, gated on `t.assigned_user_id`, never a swap.
- Don't remove the `while ($true)` loop around `Show-MainWindow` in the
  collector entry point — it's what makes logout + re-login work without
  restarting the `.exe`.
- Don't discard `Ensure-LoggedIn`'s return value (`Ensure-LoggedIn | Out-Null`)
  at either call site in the collector entry point — see "Login is
  mandatory". Login must gate entry to `Show-MainWindow`; silently
  falling through on a canceled/closed login dialog is the exact bug that
  let the collector be used with no login at all.
- Don't remove or block-on-error the single-instance `Global\
  ITAssetSync_SingleInstance` Mutex check in the collector entry point —
  see "Single-instance guard". It must stay wrapped in its own
  fail-open `try {} catch {}`; a permission quirk acquiring a `Global`
  mutex on some locked-down machine must never prevent the app from
  launching at all, it should just silently skip the duplicate-instance
  check that one time.
- Don't put `.table-wrap.scrollable`'s `max-height`/`overflow-y` on `.table-wrap`
  itself — it has to go on the nested `.table-responsive`, or the sticky
  `thead th` resolves against the wrong scroll ancestor and scrolls away with
  the body instead of staying pinned.
- Don't render the branch list as a checkbox-per-branch group on the printed
  F-IT-01 form (`ticket_print.html`) — print `ticket.branch` as plain text.
  A checkbox list doesn't scale past 3 branches and drifts from the live
  preview.
- Don't register a literal-path GET route (e.g. `/consumables/export.xlsx`)
  *after* a same-length `GET /consumables/{cid}` route — Starlette matches in
  registration order, so `{cid}: int` catches the literal path first and
  fails its int conversion with a 422. Register literal routes for a resource
  before its `{id}` route (see `/assets/export.xlsx` and
  `/consumables/export.xlsx` for the existing examples).
- Don't move consumable brand/model/name/unit autocomplete to `localStorage`
  — it must stay a live, server-side `GET /api/consumables/field-suggest`
  query (see "Consumables" above) so suggestions reflect the whole team's
  catalog, not one admin's browser. Also don't revert it back to a preloaded
  full-`SELECT DISTINCT` `<datalist>` either — that was the *original*
  pattern (through 2026-09-24) and was migrated away from specifically
  because it had no ranking/cap and would only get slower/noisier as the
  catalog grows; see `_CONSUMABLE_TEXT_SUGGEST_FIELDS`.
- Don't move the Root Cause / Preventive Action / Spare Parts suggestions
  to per-browser `localStorage` (like `verified_by`) — see "Ticket result
  types". They're server-ranked-by-frequency and shared team-wide on
  purpose, same reasoning as the consumables catalog autocomplete above.
  Also don't try to wire them up via native `<datalist>` — `root_cause`/
  `preventive_action` are `<textarea>`, which `<datalist>`'s `list`
  attribute doesn't support; use the existing custom `setupSuggest()`
  dropdown pattern instead.
- Don't revert `GET /api/tickets/field-suggest` back to a preloaded,
  capped top-30-by-frequency list filtered client-side — see "Ticket
  result options" → the 2026-09-04 rewrite. That was the *original*
  design and it had a real, reported gap: a less-common-but-real past
  phrasing (e.g. "ซื้อใบพัดลมใหม่" next to a more common "ใบพัดใหม่") fell
  out of the top-30 cap and became invisible to the suggest box exactly
  when surfacing it would have helped catch a near-duplicate. The live
  substring search against the full history is what actually fixed this;
  don't reintroduce the cap to "simplify" or "avoid a network call."
- Don't build `/api/tickets/field-suggest` as full-text/trigram search or
  an AI-embedding-based semantic match — see the same section. A plain
  `ILIKE`/`LIKE` substring scan is fast enough at this app's realistic
  data volume with no new index/extension; an embedding-based match would
  need a real external API call per keystroke (latency + cost, and only
  available when AI Mode happens to be configured), which fights the
  user's own explicit "must not be slow" requirement. Don't add this
  without the user asking for semantic (not just substring) matching.
- Don't let `/api/tickets/field-suggest`'s `field` query param select an
  arbitrary `Ticket` column — it must stay routed through the
  `_TICKET_TEXT_SUGGEST_FIELDS` allow-list dict (currently `root_cause`/
  `preventive_action`/`spare_parts` only), same boundary reasoning as
  `print_templates.FIELD_CATALOG`.
- Don't print `ticket.title` and `ticket.description` concatenated on the
  F-IT-01 PDF (`ticket_print.html`) — see "IATF 16949 repair-ticket
  fields". `title` is always derived from `description`'s first line at
  creation time, so printing both duplicates that line on every
  single-line-description ticket.
- Don't bring back a second "บันทึก + เปิดใบใหม่" submit button on the
  admin's `ticket_new.html` — see "Ticket creation form (web `/tickets/
  new`) — one save button". Removed both for UX simplicity and because
  two same-form submit buttons sharing `name="action"` is exactly the
  shape that's already bitten this app twice (see "Modal validation UX").
- Don't call `.submit()` on `assets_inbox.html`'s hidden row-action form
  — use `.requestSubmit()`. `.submit()` doesn't dispatch a real `submit`
  event, so `base.html`'s double-submit guard never sees it.
- Don't type a `/tickets` (or any auto-submitting-filter-form) query param as
  `int | None` if it's driven by a `<select>` with a blank "no selection"
  option. Every filter `<select>` on that page has `data-auto-submit` (JS
  submits the *whole* form on any one field's change), so the blank option
  sends `param=""` — FastAPI/Pydantic does not coerce `""` to `None` for an
  `int` param, it 422s the whole page. `assignee` hit this
  (`tickets_list()` in `web.py`); it's now `str | None` parsed manually with
  `int(assignee) if assignee else None`. `/assets` and `/consumables` are
  unaffected — all their filter params are already `str | None`.
- Don't give a "confirm anyway" submit button (e.g. the duplicate-employee
  warning banner) its own `name`/`value` pair — use
  `data-confirm-flag="x"` instead (see "Modal validation UX" above). A
  named submit button's value can get silently dropped from the request
  by the double-submit guard disabling that button mid-submit, which is
  exactly what happened in production: clicking "ยืนยันเพิ่ม" looked like
  it did nothing and re-showed the same warning forever. Same root cause
  hit `assets_inbox.html`'s bulk approve/stock/reject buttons too (they
  need N different values, not one flag — see the `data-action-value` +
  shared hidden `#inbox-action-input` fix in "Modal validation UX") —
  any new submit button whose value matters, anywhere in a form the
  double-submit guard touches, needs one of these two patterns, never a
  bare `name`/`value` on the button itself.
- Don't turn the full-name duplicate check back into a soft "confirm
  anyway" warning, and don't add `department` back into `_resolve_employee()`'s
  name-match tier — see "Employee linkage". Two real duplicates ("มนตรี
  ...", "วิรศรุต ...") were created in production and traced back to
  exactly this combination (soft check + department-qualified matching),
  and cleaning one of them up by hand risked (in one case, likely did)
  destroy a *different* employee's actual history along with it. First/last
  name alone can still repeat; the full name together may not.
- Don't reintroduce `flash(url, msg, "danger")` for a modal form's
  validation errors — every add/edit modal keeps itself open with inline
  `is-invalid` + `.invalid-feedback` instead (see "Modal validation UX").
  `flash()` is still correct for success messages, not-found edge cases
  with no modal to reopen, and destructive-action confirmations without a
  retriable field.
- Don't make `employees_delete()` soft-delete (keep the row) just because
  an employee has ticket history — PDPA requires erasing a departed
  employee's contact info once they no longer hold an asset. Only
  `emp.assets` non-empty should trigger the soft-close path; see
  "Employee deletion (PDPA erasure vs. soft-close)".
- Don't `db.delete()` a row without checking every FK that points at it
  first (`Ticket.asset_id`, `Ticket.employee_id`, `ConsumableIssue.asset_id`,
  etc.) — none of these have an `ON DELETE` clause in Postgres, so an
  unguarded delete on a referenced row 500s instead of failing cleanly.
  `asset_delete()` and `employees_delete()` both check first; copy that
  pattern for any new hard-delete route. Bulk deletes have the same
  requirement — `data_purge_execute()` clears `NotificationOutbox`,
  `TicketEvent`, and `TicketKnowledge.source_ticket_id` before deleting
  `Ticket` rows; forgetting any of the three 500s the whole purge (real
  production bug, 2026-09-03 — see "Data purge").
- Don't add a new FK pointing at `tickets.id` without updating **all
  three** ticket-deleting sites — `data_purge_execute()`,
  `settings_full_reset()`, and `_warranty_checker_loop()`'s daily
  auto-purge in `main.py` — see "Data purge" → "Real production bug
  (2026-09-03)". `TicketKnowledge.source_ticket_id` was missed from all
  three when that column was added, and stayed invisible for a long time
  because the SQLite dev DB never enforces FK constraints at all (only
  Postgres/MySQL, i.e. real production, do) — grep
  `ForeignKey("tickets.id")` in `models.py` before trusting any of these
  three routes is complete.
- Don't cascade-delete `TicketKnowledge` rows when their source ticket is
  purged — null out `source_ticket_id` instead (all three sites already
  do this). The whole point of that table's separation from `Ticket` is
  that AI Mode's similar-case corpus survives independently of any one
  ticket's lifecycle; deleting it alongside the ticket throws away real,
  reusable repair knowledge for no benefit.
- Don't remove the SQLite branch from `_elapsed_seconds_expr()` (added
  2026-09-03) — see "Report page" → "Written-report redesign". Without
  it, every MTTR-computing route (`/reports/tickets`, the dashboard)
  500s against the SQLite dev DB, which is why this route went untested
  end-to-end for so long. Production is unaffected either way (Postgres/
  MySQL both already had their own branch), but removing it silently
  reopens that dev-testability gap.
- Don't let the selective purge (`_selective_purge_plan()`) delete an
  asset or employee it hasn't confirmed is actually free to go — see
  "Data purge". An asset still referenced by a surviving ticket/
  consumable-issue, or an employee who still owns a surviving asset,
  must be skipped (and counted in `asset_skip`/`employee_skip`), never
  force-deleted. This is what makes "ลบพนักงานตามช่วงวันที่" safe to run
  without accidentally erasing someone who still has a laptop checked
  out to them.
- Don't leave a new irreversible, real-data-loss delete button on a bare
  `onsubmit="return confirm(...)"` — use the typed-`DELETE` modal pattern
  (see "Delete confirmation modals") like `asset_detail.html` /
  `employees.html` / `consumables.html` already do.
- Don't write a raw DB value straight into `ws.append([...])` on any xlsx
  export — wrap every value with `_xlsx_safe()` (see "Excel export").
  One asset with a stray control character in its (WMI-detected)
  `storage_capacity` string 500'd the *entire* export for *every* asset
  in production, not just that one row.
- Don't auto-generate/overwrite `Asset.device_code` on `/assets/{id}/transfer`
  when it's already set — see "Asset tag auto-generation". The tag
  identifies the physical machine, not its current owner; regenerating it
  on every reassignment would both create needless churn and break the
  "roughly how many seats does this department have" reading admins get
  from the sequence.
- Don't unlock the hardware fields on `/assets/{id}/edit` (existing-asset
  editing) — see "Admin-managed asset types + unlocked hardware fields on
  web creation + WMI auto-detect". This was an explicit, narrower-than-
  recommended user decision: unlock only at `/assets/new`
  (`mode == 'new'`), never on edit, regardless of the asset's sync
  history. Don't revert to the broader "unlock until first real collector
  sync (`last_sync IS NULL`)" option that was also offered and rejected.
- Don't preload `GET /api/assets/field-suggest`'s results from a capped,
  full-table `SELECT DISTINCT` — see the same section. It must stay a
  live, debounced, `ILIKE`-ranked-by-frequency query against
  `_ASSET_TEXT_SUGGEST_FIELDS`'s allow-listed columns, the same pattern
  `/api/tickets/field-suggest` already uses, specifically so it stays fast
  at scale and doesn't reintroduce the near-duplicate-spelling problem a
  capped preload can't catch (see "Ticket result options" → the
  2026-09-04 field-suggest rewrite for why that cap was already tried and
  rejected once).
- Don't let `legacy._submit()`'s new `AssetType` handling apply to an
  existing (non-`is_new`) asset, and don't trust the posted value without
  re-validating it against the live enabled `AssetTypeOption` list — see
  the same section. Either mistake would let a routine resync (the daily
  auto-sync, or a technician just reopening System Info) silently
  overwrite an admin's own correction on the web dashboard.
- Don't hide the "ประเภทอุปกรณ์" picker on `AssetSyncPage.tsx` for anything
  other than `!existingAsset` — see the same section. It must only ever
  show (and only ever matter) for a genuinely brand-new registration,
  matching the web-side "unlock only at creation" rule exactly.
- Don't post a *partial* asset form (e.g. just `antivirus_expiry`) to
  `/assets/{id}/edit` to implement a smaller/quicker action — see
  "Antivirus renewal". `_apply_asset_form()` sets every field in
  `_ASSET_TEXT_FIELDS`/`_ASSET_DATE_FIELDS` from `form.get(k)` with no
  keep-existing fallback, so any field missing from the posted form gets
  nulled out. A dedicated route that touches only the fields it needs
  (like `asset_renew_antivirus()`) is the correct pattern, not a smaller
  version of the general edit form.
- Don't bring back the hidden `antivirus_renewal_count` input + client-JS
  increment for the edit-mode "ต่ออายุ" button, or call
  `_override_renewal_count()` from `asset_edit_submit()` again — see
  "Antivirus renewal". That was two independent counters that could
  desync (a client-side bump with no corresponding `AssetHistory` row).
  `log_asset_changes()`'s own forward-date diff (general edit form) and
  `asset_renew_antivirus()` (the ต่ออายุ button) are now the only two
  places that ever increment it, and both always write a matching
  `AssetHistory` row in the same transaction. `_override_renewal_count()`
  staying on `asset_new_submit()` only is intentional, not an oversight.
- Don't let `asset_renew_antivirus()` accept a new expiry that's the same
  as or earlier than the current one **for an admin** — see "Antivirus
  renewal". Only a genuinely forward date is a real renewal for that
  role; anything else must flash a warning instead of silently
  incrementing the count. A supervisor is deliberately exempt from this
  (and from the button's date-proximity lock) — don't apply either
  restriction to a supervisor, and don't extend the exemption to admins.
- Don't let an admin submit an explicit `renewal_count` on
  `/assets/{id}/renew-antivirus` — see "Antivirus renewal". The free-form
  count override (up or down) is supervisor-only; `asset_renew_antivirus()`
  must keep re-deriving `is_supervisor` from the session itself rather
  than trusting that the form field was merely absent (the template hides
  the input for admins, but that's convenience, not the security
  boundary).
- Don't let `/settings/full-reset` touch `User`, `Setting`, `ApiToken`,
  `AuthAttempt`, or `PasswordResetToken` — see "Full system reset". A reset
  clears business data (employees/assets/tickets/consumables/notifications)
  so the system can be reused for a fresh rollout; it must never log the
  admin out or wipe runtime config (bot token, SMTP, assignment mode).
- Don't reorder the delete sequence in `settings_full_reset()` without
  re-checking every FK in `models.py` first — the current order
  (`NotificationOutbox → Notification → TicketEvent → Ticket →
  ConsumableIssue → Consumable → AssetHistory → Asset → Employee`) is the
  only one where every row is deleted before anything still points at it.
- Don't write dialect-specific SQL/ORM code without a branch for the
  other side — production is Postgres again (since 2026-08-18) but the
  MySQL code path is deliberately kept alive as the rollback (see
  "Database dialect support"), so both must keep working. In particular
  don't reach for SQLAlchemy's `nullslast()` (emits Postgres-only `NULLS
  LAST`, 500s on MySQL) — use the portable `_nulls_last()` helper
  (`col.is_(None)` ordering) already in `web.py` instead, on either
  dialect.
- Don't remove `default-mysql-client` OR `postgresql-client` from
  `platform/backend/Dockerfile`, and don't remove either `PyMySQL` or
  `psycopg2-binary` from `requirements.txt` — one pair backs the live
  Postgres production DB, the other backs the MySQL rollback path, and
  both must stay buildable without an image rebuild being the blocker if
  a rollback is ever needed. See "Database backup".
- AI Mode works identically on Postgres or MySQL (embeddings as JSON text
  + Python cosine, no pgvector, no DB-native vector type). It's only idle
  until a supervisor configures an active
  provider (Gemini/OpenAI key + model ids) and enables it in Settings. See
  "AI Mode knowledge base".
- Don't add an "Apply" button per item inside `Show-SystemSettingsDialog`
  (the Windows Config dialog) — see "Windows Config dialog". Every item
  ticked applies together from the one shared "ตกลง (Apply)" button; that's
  the point of the checkbox-per-section design, not a limitation to fix.
- Don't add a new admin-only item to `Show-SystemSettingsDialog` without
  also adding it to the top warning banner's item list — see "Windows
  Config dialog" for the item-6 bug this already caused (disabled but not
  mentioned, so non-admin users got no explanation).
- Don't remove item 7's account picker (e.g. hardcoding it to only ever
  touch `$env:USERNAME`) — it must keep listing every local account
  (`Get-LocalAccountsList`) so IT can target a disabled or non-current
  account on a shared/multi-account machine. Defaulting the combo's
  *initial selection* to `$env:USERNAME` (an explicit, deliberate
  refinement, not the same thing) is fine and expected — just don't let
  that collapse into removing the other rows or the ability to pick one.
- Don't reintroduce a call to `Set-DOConfig` anywhere — it is not a real
  cmdlet and never has been (confirmed by direct testing).
- Don't call `Set-DODownloadMode` directly on `Show-SystemSettingsDialog`'s
  own STA UI thread — see the `Set-DOConfig` bullet under "PowerShell
  quirks" for the full history. It hangs indefinitely (same
  apartment-conflict class as item 4's DISM/RPC_E_CHANGED_MODE) when
  called synchronously there. Item 2 is `Start-DOModeJob`, an async MTA
  Runspace job with a 10s hard timeout, same shape as
  `Start-LanguagePackJob` — don't collapse it back into a synchronous call
  on the main thread.
- Don't try to "fix" item 2 locking the real Windows Settings Delivery
  Optimization page as "managed by your organization" — this is a known,
  accepted tradeoff (explicit user decision), not a bug. `Set-DODownloadMode`
  writes via `AdminProvider`, which the `DeliveryOptimization` module has
  no documented way to clear/unset, and it isn't a plain registry key
  either (confirmed: wiping `dosvc`'s state `.dat` files and restarting the
  service did not clear it in the field). A read-only-status version that
  avoided this lock entirely was tried and deliberately reverted — don't
  re-revert to it without the user asking again.
- Only two Delivery Optimization options are offered on item 2 (ปิด/เปิด →
  `CdnOnly`/`Internet`) — don't add "LAN เท่านั้น" back as a third radio;
  it was dropped at the user's explicit request to keep this a simple
  on/off choice.
- Don't call any newer/optional-module cmdlet in the collector without
  first confirming with `Get-Command` that it's real, and without a
  fallback for when it isn't — same lesson as the `Set-DOConfig` bug.
- Don't loosen `Test-ValidComputerName` (item 1) back down to just
  "A-Z 0-9 - and ≤15 chars" — it must also reject an all-digit name and
  one starting/ending with a hyphen, matching what Windows itself
  enforces on a computer name.
- Don't bring back item 8's two standalone "ตรวจสอบอัปเดต"/"อัปเดตทั้งหมด"
  buttons — see "Windows Config dialog", item 8. They were removed at the
  user's explicit request after the hybrid checkbox+buttons version
  shipped and read as redundant ("having both a checkbox and separate
  buttons that do overlapping work"). `$cb8` + the shared "ตกลง (Apply)"
  button is now the only way to trigger a winget update from this dialog.
- Don't let any other control in `Show-SystemSettingsDialog` stay
  enabled, and don't let the dialog close, while an Apply-triggered
  winget job (item 8) is running — see "Windows Config dialog", item 8.
  `$script:ApplyBatchRunning` must stay `true` for the job's entire
  duration and `FormClosing` must `$_.Cancel = $true` and return
  immediately whenever it's true, with no cleanup call in that branch —
  the only way to abort during this window is ending the process itself
  (Task Manager), confirmed as the explicit intent, not something to
  soften into a graceful Cancel/close.
- Don't add `$gb8` (item 8's own group box) to the list of controls
  disabled while its job runs — see "Windows Config dialog", item 8. The
  user explicitly wants the status label and output box to stay visible
  and readable during the run; only `$cb8` itself (inside that box) gets
  disabled, everything else in the dialog does.
- Don't invoke a PowerShell scriptblock on a raw
  `[System.Threading.Thread]::new([System.Threading.ThreadStart]{...})`
  anywhere in the collector — see item 8 under "Windows Config dialog".
  Confirmed to crash the entire host process silently (no error dialog)
  some moments after being invoked, because a hand-created thread has no
  PowerShell `Runspace` of its own. Use
  `[runspacefactory]::CreateRunspace()` + `[powershell]::Create()` +
  `.BeginInvoke()` for real background execution instead.
- Don't use `Register-ObjectEvent` to stream winget's output in
  `Start-WingetJob` either — see item 8 under "Windows Config dialog". It
  doesn't crash, but its queued action only fires in one big burst around
  when the child process exits, not incrementally while
  `$form.ShowDialog()` is blocking the message pump (confirmed by
  tick-by-tick logging) — defeats "live output for a long-running
  command." Use the background-Runspace + `System.Windows.Forms.Timer` +
  `ConcurrentQueue` pattern already there instead.
- Don't read winget's stdout and stderr with a single reader in
  `Start-WingetJob` — see item 8 under "Windows Config dialog". If one
  stream's OS pipe buffer fills while that reader is blocked reading the
  other stream, the child process stalls and the read that's being waited
  on never completes either. Use two independent reader Runspaces.
- Don't drop `--include-unknown` from the winget upgrade commands in item
  8 — without it, winget silently skips any package whose installed
  version it can't determine, undercutting "update everything supported."
- Don't let `Show-SystemSettingsDialog` close without checking
  `$script:CurrentWingetJob` first — see item 8's job-handle bullet under
  "Windows Config dialog". Confirmed by testing: closing the dialog
  (Cancel, Apply, or the window's X) while a winget job is still running
  orphans both the `winget.exe` process and its reader Runspaces in the
  background, and can keep the whole `.exe` process from exiting. Any new
  long-running background job added to this dialog needs the same
  job-handle-plus-`FormClosing`-cleanup treatment, not just item 8.
- Don't reintroduce `Install-Language`/`Get-WindowsCapability` automation
  for item 4 (Display Language) — see "Item 4 (Display Language):
  auto-install replaced by an 'Add a language' button" above.
  `Start-LanguagePackJob`/`Test-LanguagePackInstalled`/
  `New-LangCompleteHandler`/the `rbDispAdd` radio are gone entirely, not
  just disabled — a real field report showed the whole dialog hanging
  even with the async Runspace/DispatcherTimer job already in place, and
  a Feature-on-Demand download interrupted mid-way has no guaranteed
  resume-and-finish on the next boot to poll back to anyway. Item 4 is
  now just a standalone "Add a language" button (opens
  `ms-settings:regionlanguage`) plus the two already-synchronous "set as
  display language" radios — don't add a job/Runspace/polling pattern
  back onto it.
- Don't lock the dialog only while item 8's job is running — see "the
  shared Apply flow" under "Windows Config dialog". `$script:ApplyBatchRunning`
  must be set `true` right after the confirmation prompt, before item 1
  even runs; the whole dialog needs to stay locked for the entire batch
  run, not just during item 8's own job.
- Don't remove the Yes/No confirmation at the very top of `$btnOK`'s
  handler — see "the shared Apply flow" under "Windows Config dialog".
  It must fire before *any* item runs, regardless of which ones are
  ticked, so a stray click never starts applying hard-to-reverse changes
  with no chance to back out.
- Don't set `$form.MinimizeBox = $false` on the Windows Config dialog —
  see "the shared Apply flow" under "Windows Config dialog". Unlike
  every other dialog in this file, this one needs to be minimizable
  since item 4/8 can lock it for minutes at a time.
- Don't read `$form`/`$dialogLock` via `$script:`-qualified variables from
  inside `$continueAfterItem4` or its chained completion callbacks in
  `Show-SystemSettingsDialog` — pass them in as explicit parameters
  (`$formRef`/`$lockRef`), same as `$applied`/`$errors`/`$needsRestart`.
  See "the shared Apply flow" under "Windows Config dialog": a
  `$script:`-qualified lookup from inside a `.GetNewClosure()`'d block
  resolves against that closure's own private scope, not the real
  script-file scope, so a `$script:` alias set outside the closure is
  invisible from inside it — confirmed by a real field report that still
  hit the "property 'Tag' cannot be found on this object" error after a
  first attempt tried exactly that alias. Don't remove the `try/catch`
  safety net around the finalization `.Tag`/`.Close()` calls either — a
  failure there must show an error and unlock the dialog, not freeze the
  whole app into an unhandled-exception dialog.
- Don't build `$continueAfterDO`/`$continueAfterItem4`/`$onDODone`/
  `$onLangDone` (or any future Tab 1/Tab 2 Apply continuation) inline
  directly inside `$t1.BtnApply.Add_Click`/`$t2.BtnApply.Add_Click`,
  reading outer controls (`$t1`/`$t2`, any `$cbN`/`$tbN`/`$rbN`, etc.) as
  ambient closure variables — see "2-tab redesign reintroduced this bug"
  under "Apply flow hardening". Confirmed by testing: `.GetNewClosure()`
  called *directly* inside an Add_Click delegate body captures **nothing**
  from the enclosing scope, not just `$script:`-qualified variables as the
  original finding above showed — every plain local reads back as `$null`
  too. Route new controls through `$tab1Ctx`/`$tab2Ctx` and build any new
  continuation via a factory function (`New-Tab2Continuation`-style: a
  normal function that takes the context object as a parameter and
  returns the `.GetNewClosure()`'d scriptblock from its own call frame) —
  that's the only construction proven safe.
- Don't pass `$tbPw1.Text` (or any plain string) directly to
  `Set-LocalAccountPassword -Password` — it's typed `[securestring]` and
  a plain string always throws a parameter-binding conversion error
  (silently caught and reported as a confusing "Cannot convert..." line
  in the Apply summary, meaning item 7 never actually changed anything).
  Convert with `ConvertTo-SecureString -String ... -AsPlainText -Force`
  first.
- Don't build a new WPF window via a raw `[Windows.Markup.XamlReader]::Parse(...)`
  call — see "UI redesign (collector .exe)". Always go through
  `New-DesignedWindow -WindowXaml $xaml` (with a literal
  `<!--DESIGN_SYSTEM-->` placeholder inside that window's own
  `<Window.Resources>`) so it picks up the shared palette/styles, and so
  `StaticResource` lookups resolve correctly at parse time.
- Don't add a new `Input.*`-style entry (or any code-behind-created
  `TextBlock`/text-producing control) to the design system without an
  explicit `Foreground` Setter — see "Design system" under "UI redesign".
  `Foreground` is inherited; leaving it unset resolves through the
  ambient/system theme, which is a light/white color on a Dark-mode
  Windows machine — invisible against these controls' hardcoded `White`
  backgrounds. This was a real reported production bug (Login/Server
  Setup fields unreadable while typing), not a hypothetical.
- Don't change `Input.TextBox`'s/`Input.PasswordBox`'s `MinHeight`
  Setter back to `Height` — see "Design system" under "UI redesign".
  `Height` + `Padding` Setters together, combined with the custom
  `Template` these two styles supply, is a real, reproducible WPF bug
  that renders real typed keystrokes at a tiny illegible scale (not a
  color/Foreground issue — a `.Foreground` property check or a `.Text =`
  assignment in a test script both pass fine even when this bug is
  present; only real `SendKeys`/UI-Automation-driven keystroke input
  reveals it). This was found *after* the Foreground fix above didn't
  fully resolve the user's bug report.
- Don't build a WPF completion callback (a background job's `-OnComplete`,
  matching `Start-DOModeJob`/`Start-LanguagePackJob`/`Start-WingetJob`)
  by calling `.GetNewClosure()` directly inside a WPF `Add_Click` body —
  see "The `.GetNewClosure()`-inside-a-delegate bug applies here too"
  under "UI redesign". This is a PowerShell scoping bug, not a WinForms
  one; it will silently null out every captured variable in a WPF button
  handler exactly like it did for `$t1`/`$t2` in `Show-SystemSettingsDialog`.
  Use the same factory-function pattern.
- Don't read a WPF `PasswordBox`'s value via `.Text` — it doesn't have
  that property. Use `.Password`.
- Don't add a UTF-8 BOM to the committed `client/ITAssetSync.ps1` to "fix"
  dev-mode dot-sourcing mojibake — see "Repo source stays BOM-less UTF-8"
  under "UI redesign". `build.ps1` already reads the BOM-less source
  correctly and writes the ps2exe-fed temp file with a BOM itself; any
  test harness that dot-sources the raw source directly must decode it
  explicitly as UTF-8 first instead.
- Don't write `--` (two hyphens) anywhere inside an XML `<!-- -->` comment
  in `$script:WpfDesignSystemXaml` or any window's own XAML string — the
  XML spec forbids `--` inside a comment's body (not just at the
  boundaries), and `[Windows.Markup.XamlReader]::Parse()` throws "An XML
  comment cannot contain '--'" for it. Confirmed hit while writing the
  Show-MainWindow design-system additions: several explanatory comments
  used `--` the same way the surrounding PowerShell `#` comments do (e.g.
  "rewrite -- WPF's native chrome..."), which is fine in a `#` comment but
  not inside `<!-- -->`. Use a period, semicolon, or em dash instead of
  `--` inside any XAML comment.
- Don't read a WPF `DatePicker.SelectedDate` (or any `Nullable<T>`
  property) via `.Value` in PowerShell. .NET boxes a `Nullable<T>` with
  `HasValue=true` as a plain boxed `T`, not a boxed `Nullable<T>` wrapper —
  so PowerShell sees a bare `[DateTime]` with no `.Value` member.
  `$dpExpire.SelectedDate.Value` silently reads back `$null` (a missing
  member GET returns null rather than throwing), and calling `.ToString(...)`
  on that `$null` throws "You cannot call a method on a null-valued
  expression" — confirmed by testing, this hit both `Update-Preview` and
  the submit payload builder in `Show-MainWindow`. Use
  `$dpExpire.SelectedDate.ToString(...)` directly, no `.Value`.
- Don't skip the verification step in `Set-WindowsUpdateEnabled` (item 9,
  "Windows Update") — see "Windows Config dialog". Each of its three layers
  (AU policy registry, `wuauserv` service, scheduled tasks) is individually
  best-effort and can silently no-op on some builds; `Get-WindowsUpdateStatus`
  must be re-checked against what was requested and the function must
  `throw` if it doesn't match, same principle as the language-pack fix above.
- Don't rely on disabling only the `wuauserv` service to turn off Windows
  Update in item 9 — it's well known to get silently reset by the Windows
  Update Medic Service. The AU policy registry keys and the scheduled
  tasks under `\Microsoft\Windows\WindowsUpdate\` must be set/disabled too.
- Don't require/verify `current_password` on the forced first-login
  password change — see "Web admin password change". Only a voluntary
  change (not `must_change_password`) should ask for it; the forced path
  already skips it by design, not by omission.
- Don't check "new password must differ from the old one" by comparing
  the new password string against a typed `current_password` string —
  see "Web admin password change". That breaks on the forced first-login
  path, which has no `current_password` field at all. Compare against
  `user.password_hash` via `verify_password()` instead, which works on
  both paths.
- Don't toggle a row's visibility with a plain `row.style.display = 'none'`
  if that row (or any ancestor) carries a Bootstrap `.d-flex`/`.d-block`/
  `.d-none`/etc. utility class — see "Settings option lists" search-input
  fix under the ticket UX/permission checkpoint. Those utilities compile to
  `!important`, which silently beats a *non-important* inline style
  regardless of the inline style's normal specificity edge — the JS runs
  fine, `el.style.display` reports the value you set, but the row never
  actually visually hides. Use `row.style.setProperty('display', 'none',
  'important')` to hide and `row.style.removeProperty('display')` to
  restore (falls back to whatever the row's own classes render, instead of
  guessing a value).
- Don't trust jsdom's `getComputedStyle()` to prove a visibility/CSS-toggle
  fix works — see the same fix. jsdom's CSS engine doesn't enforce the
  `!important`-cascade rule above the way a real browser does, so it
  reported this exact bug as "working" when every real browser (confirmed
  via a real user report + a Playwright/Chromium re-test) did not. Any
  finding that depends on what's actually rendered/visible needs a
  real-browser check, not a jsdom one.
- Don't switch login lockout from per-account to per-IP/per-machine — see
  "Login lockout: per-account, not per-IP/per-machine". This was
  explicitly evaluated and rejected: an attacker with more than one
  source IP (VPN, proxy, botnet) would get a fresh `lockout_attempts`
  allowance per source, making brute force effectively unlimited instead
  of stopped. If the "locks out the real admin" annoyance ever needs
  revisiting, the answer is better notification/faster manual unlock/2FA
  adoption (all already built), not a weaker lockout scope.
- Don't gate `_notify_account_locked()`'s Telegram push on
  `user.notify_telegram` — see "Login lockout" above. That toggle is a
  preference for routine bell-mirror notifications; a possible-brute-force
  alert must reach the account regardless, since the whole point is
  telling them while they're still locked out and can't see the bell.
- Don't let a wrong/reused TOTP recovery code become a separate,
  unlimited guessing surface — see "TOTP recovery codes". A non-match in
  `authenticate_recovery_code()` must return `None` and let the caller
  fall through to the normal `authenticate_totp()` call, which already
  counts it against the same `failed_attempts`/lockout a wrong live code
  uses. Don't add a second, separate rate limit for this.
- Don't make TOTP recovery codes hex/alphanumeric — see "TOTP recovery
  codes". They're numeric-only on purpose so `/totp-challenge`'s existing
  6-digit input (`inputmode="numeric"`) keeps working for both without a
  separate field or input-mode switch — only widen `maxlength`/`pattern`.
- Don't show TOTP recovery codes more than once, and don't render them
  via a redirect — see "TOTP recovery codes". Only the hash is ever
  persisted; `totp_setup_submit()` and the regenerate route both render
  `totp_setup.html` directly in the same response that generated them.
- Don't build a "download this generated value as a file" feature for
  recovery codes (or anything similar) using a base64 `data:` URI — see
  the Endpoint Smart Guard `.itkey` bug write-up elsewhere in this file.
  Use `new Blob([theString])` + `URL.createObjectURL()`, same as the
  recovery-codes download button already does.
- Don't build any client-side (or server-side) storage of the login
  password itself — see "จดจำ ID" under "Branding" above. The browser's
  own password manager already does this securely (OS-backed encryption);
  anything we store ourselves that JS can read is plaintext-equivalent to
  an attacker with dev tools or an XSS bug.
- Don't reintroduce a custom `localStorage`-backed username-remember
  dropdown (`remembered_usernames`, `#id-dropdown`, "จดจำชื่อผู้ใช้"
  checkbox) on `login.html` — see "จดจำ ID" under "Branding" above. It was
  deliberately removed (2026-08-01) in favor of relying solely on the
  browser's own native autofill; bringing it back reintroduces the exact
  "two competing dropdowns on one field" confusion the removal fixed.
- Don't reintroduce `autocomplete="off"`/`"new-password"` on
  `login.html`'s username/password fields — see "จดจำ ID" under "Branding"
  above. That trick stopped working once Chrome began ignoring
  `autocomplete="off"` on login forms, and now that the custom dropdown is
  gone too there's no reason to suppress the browser's own manager at
  all. Use the standard `"username"`/`"current-password"` values.
- Don't move the Bearer session cache back to `%LOCALAPPDATA%` as the
  primary location — see "Authentication model". It's deliberately next to
  the exe now so login follows the USB stick across machines;
  `%LOCALAPPDATA%` is only the fallback for a non-writable exe folder.
- Don't hardcode `https_only=True` (or any permanently-true value) on
  `SessionMiddleware` — see "Web session cookie security". It must keep
  deriving from `APP_URL` so local dev (plain `http://127.0.0.1:8765`, no
  TLS) and any LAN-only deployment with no reverse proxy in front keep
  working unchanged. A hardcoded `True` breaks login the instant the app
  isn't reached over real HTTPS.
- Don't set `APP_URL=https://...` in a real `.env` before HTTPS is actually
  confirmed working end-to-end — see "Web session cookie security". Same
  rollout-order hazard as the server-signing key pair: doing it backwards
  makes the browser refuse to store the session cookie at all, silently
  locking out every user until it's reverted.
- Don't add a new env var to `.env.example` without also adding it to
  `docker-compose.yml`'s `app:` service `environment:` block — compose
  does not auto-forward every host `.env` value into the container. This
  already bit `SERVER_SIGNING_PRIVATE_KEY_B64` once and would silently
  make `APP_URL` inert the same way.
- Don't reveal *why* `Test-ServerAuthentic` refused a connection anywhere
  in the collector UI — see "Server-authenticity signing". A signature
  failure must look identical to a plain network failure, or a fake
  server operator gets a signal telling them which check they failed.
- Don't import the server-authenticity public key via
  `RSA.ImportFromPem()` on the client — that method is .NET 5+/Core only
  and doesn't exist on the .NET Framework PowerShell 5.1 runs on. Use
  `RSA.Create()` + `.ImportParameters(RSAParameters)` with raw
  Modulus/Exponent bytes instead (see "Server-authenticity signing").
- Don't store the signing private key as raw PEM in `.env` — base64 it
  first (`SERVER_SIGNING_PRIVATE_KEY_B64`). A literal multi-line PEM block
  doesn't survive being pasted as a single env value reliably.
- Don't generate a new server-signing key pair and rebuild the `.exe`
  without deploying the matching private key to the real backend FIRST —
  see the rollout order in "Server-authenticity signing". Doing it
  backwards breaks every already-deployed `.exe`'s ability to connect at
  all, not just new ones.
- Don't add Claude or Kimi as AI Mode provider options — see "AI Mode
  knowledge base". Neither exposes an embedding API, and the feature is
  embedding-based similarity search; only Gemini/OpenAI are eligible.
- **This one reversed on 2026-09-04 — read the current text, not an old
  memory of this rule**: `TicketKnowledge.embedding` is now a real
  pgvector `vector(768)` column on Postgres (`models.py`'s
  `_EmbeddingType`), not a JSON-encoded `Text` column — see "AI Mode
  knowledge base"'s pgvector migration. Don't revert it back to `Text`/
  `json.dumps`/`json.loads` on the theory that "the whole point of the
  MySQL move was to drop pgvector" — that was true from 2026-07 through
  2026-09-03 and stopped being true once ranking in Python became the
  actual bottleneck; the MySQL rollback path stays fully intact via the
  `with_variant(Text(), "mysql")` fallback, it just means AI Mode itself
  is Postgres-only now, not that the whole app is.
- Don't write `TicketKnowledge.embedding` through the ORM (`row.embedding
  = [...]`) or with a raw JSON string — always through `knowledge
  ._write_embedding()`'s `CAST(:vec AS vector)` raw SQL with
  `_vector_literal()`'s plain-text format. The ORM's `Vector` bind
  processor only fires for values assigned through the ORM, and this
  module talks to the DB via `text()` everywhere else for consistency.
- Don't drop the `.with_variant(Text(), "mysql").with_variant(Text(),
  "sqlite")` fallback on `TicketKnowledge.embedding`'s column type —
  pgvector's `Vector.get_col_spec()` emits `VECTOR(768)` on every dialect
  generically (confirmed by reading the installed package's source), and
  that's not valid DDL on MySQL or SQLite; without the variant,
  `create_all()` fails creating this table outright on either.
- Don't remove the MySQL-rollback graceful-degrade dialect gate from
  `runtime_config.ai_config()` (`ai_dialect_supported()`) — without it, a
  stale `ai_mode_enabled=true` Setting row left over from before a MySQL
  rollback (or a fresh SQLite dev DB) would try to run pgvector's `<=>`
  operator against a dialect that doesn't have it, 500ing the first
  ticket-detail page load instead of AI Mode just quietly reading as
  unavailable.
- Don't add a new FK pointing at `tickets.id` (or `ticket_knowledge.id`)
  without updating **all three** ticket-deleting sites the same way
  `TicketKnowledgeFeedback.viewing_ticket_id` was — `data_purge_execute()`,
  `settings_full_reset()`, and `_warranty_checker_loop()`'s daily
  auto-purge in `main.py` — see "Data purge" → "Real production bug
  (2026-09-03)" for the exact bug class this prevents, and grep
  `ForeignKey("tickets.id")` in `models.py` before trusting any of the
  three is complete.
- Don't skip the `embedding_provider` filter in `knowledge.search_similar()`
  — vectors from different providers/models aren't comparable even at the
  same dimension. Rows embedded under a since-changed provider must stay
  excluded from search until "สร้าง embedding ใหม่ทั้งหมด" re-indexes them.
- Don't drop the `exclude_ticket_id` self-match exclusion from
  `knowledge.search_similar()`/`_fetch_candidates()` — see "Self-match
  exclusion (2026-09-04)" under "AI Mode knowledge base". Without it, a
  resolved ticket's own similar-cases panel suggests that same ticket to
  itself, a real reported bug. Keep the `k.source_ticket_id IS NULL`
  half of that clause too — dropping it would also exclude every
  Excel-imported legacy case (which has no source ticket at all) from
  every search, not just the one ticket actually being excluded.
- Don't expect (or try to force) a ticket's self-match to score a literal
  100% before this exclusion existed, and don't reintroduce that
  expectation elsewhere — see the same section. The auto-fetch query
  embeds `ticket.description` alone; the indexed row embeds `description
  + solution text`. They're different strings by design, so a self-match
  was never going to be an exact 1.0 similarity — that's expected
  embedding behavior, not evidence of a scoring bug.
- Don't remove `search_similar()`'s similarity floor(s), and don't drop
  them to "let more results through" — see "Relevance + scale overhaul
  (2026-09-03)" and "Per-tier similarity floor (2026-09-10)" under "AI
  Mode knowledge base". This is exactly what let a genuinely unrelated
  case ("64% similar") show up as if it meant something, in production,
  before either of these was added. If real usage shows a tier's floor
  is miscalibrated, adjust it with real evidence — don't remove it outright.
- Don't collapse `knowledge._MIN_SIMILARITY_BY_TIER` back into one flat
  `_MIN_SIMILARITY` value shared by every tier — see "Per-tier
  similarity floor (2026-09-10)" under "AI Mode knowledge base". A real
  production report showed exactly why a single floor isn't enough: tier
  "device" is scoped by a real `Asset.asset_type` equality match (always
  trustworthy), but tier "category"/"all" have no such guarantee — a
  ticket with no linked asset skips tier "device" entirely and can land
  totally unrelated equipment (a printer, a notebook) in the same
  "hardware" category bucket, at a similarity score high enough to clear
  a single lenient floor but not high enough to actually mean "the same
  case." Keep the wider tiers' floors stricter than tier "device"'s.
- Don't rank the whole `ticket_knowledge` corpus in one flat Python loop
  again — see the same section. `search_similar()`'s 3-tier SQL
  pre-filter (`asset_type` → `category` → whole corpus) exists precisely
  so ranking only ever runs over one tier's row count; removing the
  tiering to "simplify" reintroduces both the relevance bug (comparing a
  printer ticket against a notebook ticket) and the scale bottleneck it
  was built to fix.
- Don't populate `TicketKnowledge.asset_type` by parsing free-typed
  device text (e.g. the `[อุปกรณ์: ...]` prefix some ticket descriptions
  carry) — see the same section. It's only ever set from a real linked
  `Asset.asset_type` (a controlled vocabulary) so an equality match in
  the tier-1 SQL filter is always trustworthy; fuzzy-matching free text
  risks silently mis-tagging a row into the wrong device tier.
- Don't re-fetch/re-embed on every "ดูเพิ่มเติม" (load more) click in the
  similar-cases panel — see the same section. The panel already fetches
  up to 30 results in one call and reveals 10 more of the already-fetched
  array per click; wiring "load more" to a new network request would
  re-run a real, latency/cost-bearing embedding call for no reason.
- Don't scope the similar-cases panel's manual search box to the current
  ticket's `asset_type`/`category` — see the same section. It's a
  deliberately broader escape hatch (whole corpus, no `ticket_id` sent to
  the API) for exactly the case where the auto-scoped suggestions aren't
  what the admin needs; narrowing it the same way as the auto search
  defeats the point.
- Don't trust `ai_providers.guess_column_mapping()`'s output directly when
  committing an Excel import — the confirm page's dropdown selection is
  always the actual source of truth, never the raw AI guess.
- Don't build a "the AI writes a suggestion paragraph" step for the
  similar-cases panel (`ticket_detail.html`, moved there from
  `ticket_new.html` on 2026-09-02) — this was considered and deliberately
  cut; the panel shows retrieved past cases verbatim (with a copy button)
  instead. Re-adding it would also require re-adding Claude/Kimi as
  chat-only providers, which was cut for the same reason.
- Don't store uploaded signature images on the app container's disk — see
  "Staff accounts: signatures". There's no persistent volume for
  arbitrary uploads; anything written there is gone on the next
  `up -d --build app`. Keep them as `User.signature` bytes in Postgres.
- Don't convert `Ticket.verified_by` into a free-standing staff-picker
  **dropdown** on the resolve form — see "'ผู้ตรวจสอบ' — org-wide default
  + per-ticket override" under "Staff accounts: signatures". **Nuanced,
  not a flat "never change it" rule**: as of 2026-09-10 a Manager CAN
  change a specific ticket's verifier — but only via the dedicated
  "ตั้งเป็นผู้ตรวจสอบ" button (always sets it to *themselves*, immediately,
  logged as a `TicketEvent`), never via a `<select>` letting anyone pick
  an arbitrary target user. Don't add a picker/dropdown for this field on
  the resolve form itself.
- Don't stamp `Ticket.verified_by_user_id`/`.verified_by` from
  `request.session["user_id"]` inside `ticket_resolve()` again — this
  was tried as this redesign's *first* attempt (same session) and
  explicitly reversed: resolving a ticket must never touch the verifier
  at all. Only `POST /tickets/{id}/verifier` (Manager-only) is allowed
  to write these two fields.
- Don't bring back the standalone "ลายเซ็นผู้ตรวจสอบสำหรับใบพิมพ์" dropdown
  card on `/settings?tab=staff` — the per-user "ใช้ลายเซ็น ผู้ตรวจสอบ"
  switch (`KEY_VERIFIER_SIGNATURE_USER_ID`) is what replaced it, and it's
  the **org-wide default for every ticket** (not a legacy fallback) —
  see "'ผู้ตรวจสอบ' — org-wide default + per-ticket override". Don't show
  it for Admin-role users — the feature stays restricted to Manager/
  supervisor-role targets, same as the route's existing server-side guard.
- Don't revert `ticket_resolve()`'s "บันทึก" action back to setting
  `TicketStatus.STALLED` — see "'เปลี่ยนสถานะ' merged into the resolve
  form (2026-09-10)". Recording progress on a ticket you're actively
  handling is "in progress" (`WORKING`), not "back in the unclaimed
  pool" — `STALLED` is reached automatically now (an unclaimed new
  ticket), never as a manual resolve outcome. Don't reintroduce the
  standalone "เปลี่ยนสถานะ" dropdown card either — only a single
  "เปิดงานอีกครั้ง" (reopen) button, shown when the ticket is already
  `DONE`, remains in `ticket_detail.html`.
- Don't revert the staff-table column label "ใช้ลายเซ็น ผู้ตรวจสอบ" back to
  the shorter "ใช้ลายเซ็น" — renamed 2026-09-10 for clarity (explicit user
  request), see "'ผู้ตรวจสอบ' — org-wide default + per-ticket override".
- Don't read `Ticket.verified_by` (the text column) as the source of
  truth for a printed/exported "ผู้ตรวจสอบ" name anywhere — see the same
  section. `ticket_print.html`, `print_templates.py`'s
  `"result.verified_by"` resolver, `ticket_detail.html`'s "ผลการแก้ไข"
  card, and the tickets xlsx export all read the *live-resolved* `User`
  via `_resolve_ticket_verifier()` instead, specifically so the printed
  name can never drift out of sync with the printed signature if the
  org-wide toggle changes after a ticket's last write to that column.
- Don't move "ใช้งานบัญชี"/"ใช้ลายเซ็น" back into the per-user edit modal's
  สถานะการใช้งาน list, and don't move them into the modal a second time
  thinking the table placement was a mistake — see "Staff table สถานะ
  column" above. They live inline in the staff table's สถานะ column now,
  explicitly to shorten the modal and give that column real content
  instead of one lone badge on empty space.
- Don't convert "ใช้งานบัญชี"/"ใช้ลายเซ็น" back to the small icon-button
  toggle style (`bi-toggle-on`/`bi-toggle-off`) used elsewhere in this
  app, and don't convert any *other* toggle in this app to match these
  two's `.form-check.form-switch` style either — see "Staff table สถานะ
  column" above. This was a scoped, explicit request for these two
  specific controls, not a system-wide toggle-component redesign.
- Don't reintroduce a `.form-check.form-switch` input for ใช้งานบัญชี/
  ใช้ลายเซ็น/พร้อมรับงาน (a real switch was tried and replaced) — see
  "Staff table สถานะ column" above. A colored switch track read as
  ambiguous in practice, especially once dimmed by Bootstrap's
  disabled-state opacity; the explicit "On"/"Off" text pill
  (`.status-toggle-btn`) is the fix, not a styling tweak to the switch.
- Don't give `.status-toggle-btn`'s "Off" state (ใช้งานบัญชี/ใช้ลายเซ็น/
  พร้อมรับงาน) the same red treatment as `.switch-provider` (AI Mode) —
  see "Staff table สถานะ column" above. "Off" for these isn't a danger
  state, just the normal inactive state; use plain `.btn-secondary`
  (grey), matching this page's own `badge.bg-secondary` convention for
  "ปิดใช้งาน".
- Don't move the "ว่างรับงาน"/"พร้อมรับงาน" toggle out of the per-user edit
  modal into the staff table — see "โหมดรับงาน" above. Unlike ใช้งานบัญชี/
  ใช้ลายเซ็น, this one was explicitly kept in the modal; only its label
  and control shape changed.
- Don't relabel the per-person "พร้อมรับงาน" toggle back to "Auto Queue"
  — see "โหมดรับงาน" above (label history bullet). It was briefly called
  that, but a real user got genuinely confused seeing "Auto Queue" in two
  unrelated places (this per-person toggle and the org-wide assignment
  mode radio below) and asked to merge them; they can't be merged
  (`is_available` gates round-robin *and* self-pull pool notifications
  regardless of which org-wide mode is active), so the fix was giving
  them different names instead — don't undo that by reusing the same
  label again.
- **This one reversed again on 2026-09-25 — read the current text, not an
  old memory of this rule.** `/settings?tab=mode`'s radio labels are Thai
  again ("มอบหมายอัตโนมัติ"/"ดึงงานเอง") — see "โหมดรับงาน" above. They
  were briefly "Auto Queue"/"Manual Queue" (English, explicit decision at
  the time, to avoid colliding with the per-person "Auto Queue" toggle
  that existed back then) and reverted to Thai once that per-person
  toggle was itself renamed to "พร้อมรับงาน" — the collision these English
  labels existed to avoid no longer exists, and reverting was a fresh,
  explicit, re-confirmed user decision, not an accidental undo. The
  underlying `AssignmentMode.ROUND_ROBIN`/`SELF_PULL` values and all
  assignment logic are unchanged, only the on-screen text.
- Don't let the ตำแหน่ง `<select>` be editable, and don't let
  `users_set_basic()` accept anything but Manager, when the system has
  exactly one account total — see "A lone account in the system is
  always Manager" above. This check is independent of (and runs before)
  the pre-existing "last admin" guard; don't merge the two or assume one
  makes the other redundant, they protect against different scenarios
  (losing the last Admin-role user vs. a solo account of any role).
- Don't rename `UserRole`'s two role values (`supervisor`/`admin`) back to
  Thai labels ("หัวหน้า"/"แอดมิน") in any dropdown/badge/menu — the display
  labels are English ("Manager"/"Admin") now, sourced from the single
  `UserRole.LABELS` dict (injected as `ROLE_LABELS` in `ctx()`). This is
  scoped to labels/badges only, not prose — error messages, bot text, and
  flash messages that happen to contain the Thai words "แอดมิน"/"หัวหน้า"
  (e.g. "นี่คือแอดมินคนสุดท้าย") are unaffected and correctly stay Thai.
  Don't reintroduce a new inline `{% if role == 'supervisor' %}...{% endif %}`
  label at a render site — route it through `ROLE_LABELS.get(role, role)`
  instead, so the two labels can't drift out of sync across call sites
  again (this rename touched 7 previously-independent duplicates).
- **Role badges are color-coded, not grey**: Manager = `bg-primary`
  (blue), Admin = `bg-warning text-dark` (yellow) — explicit user
  decision, both plain Bootstrap classes already used elsewhere in this
  app (no new CSS/tokens). Applies to the staff table's ตำแหน่ง badge
  (`settings.html`) and the ticket comment-history "Manager" badge
  (`ticket_detail.html`, always supervisor there, so always `bg-primary`
  — no conditional needed at that one site). Don't revert either back to
  a flat `bg-secondary`, and don't invent a third color for either role
  without being asked.
- Don't add a new `flash()` call inside a per-user edit-modal route
  (`/users/{id}/...`) without `open_modal=f"editModal-{user_id}"` — see
  "Reopen-on-success too" under "Modal validation UX" above. Every action
  reachable from inside that modal must keep it open on both success and
  error; only an explicit ปิด/X click should close it. Exception:
  `users_toggle_active`/`settings_verifier_signature`, which live in the
  staff table now, not the modal — those correctly have no `open_modal`.
- Don't let a non-supervisor use `/tickets/{id}/assign` (the "มอบหมาย"
  picker) — it's supervisor-only now, unlike `/claim` which stays open to
  any admin. See "Manual ticket assignment (หัวหน้า only)".
- Don't let a QR "Smart Login" scan (`/login-qr`) log in a `User`
  (admin/supervisor) account — see "Employee self-service login (QR)".
  Only `Employee` chat_ids get a session this way; a matched `User`
  chat_id gets `{"status": "admin"}` and must still use password (+2FA).
  This was an explicit security tradeoff, not something to "simplify" by
  logging admins in the same lightweight way.
- Don't trust the submitted `reporter_name`/`reporter_employee_id`/
  `department`/`branch` fields in `ticket_new_submit()` when
  `session["employee_session"]` is set — always re-derive them from the
  session's `Employee` row instead. The visible reporter `<input>` being
  `disabled` client-side is cosmetic only; the server-side overwrite is
  the actual security boundary that stops one employee from filing a
  ticket under someone else's name.
- Don't add `/login-qr` / `/login-qr/status` / `/tickets/new` to
  `AuthGuardMiddleware.SUPERVISOR_PREFIXES` or otherwise gate them on
  `session["user"]` — an employee session never sets `user`, only
  `employee_session`/`employee_id`/`employee_name`, and checking for
  `user` there would lock every employee out of the page they're
  supposed to reach.
- Don't add `UserRole.STAFF` to `UserRole.ALL` — see "Staff role". `ALL`
  feeds every real-IT-staff query (round-robin eligibility, dashboard
  workload, `/tickets`'s assignee filter, the "มอบหมาย" picker); a Staff
  account must never show up as assignable or counted in a workload.
  Role-picker `<select>`s use the separate `UserRole.SELECTABLE` instead.
- Don't create or edit a `User` into `role="staff"` without a valid
  `employee_id` — see "Staff role". Both `users_new()` and
  `users_set_basic()` must keep rejecting the save in that case; a Staff
  account with no linked employee dead-ends at `/tickets/new` the moment
  it logs in (nothing to derive a reporter identity from).
- Don't honor the "บังคับให้เปลี่ยนรหัสผ่าน..." checkbox for a
  `role="staff"` account — see "Staff role". That flow redirects to
  `/change-password`, which isn't in the `employee_session` allow-list,
  so it would strand the account unable to log in at all.
- Don't read `request.session.get("login_via")` *after*
  `request.session.clear()` — see `_employee_login_path()`'s own doc
  comment under "Staff role". It has to be captured into a local
  variable first, or the QR-flow default is all you'll ever get.
- Don't reintroduce `autocomplete="off"`-suppression on `login.html`'s
  own fields because of the "เพิ่มเจ้าหน้าที่ดูแลระบบ" autofill fix — see
  "'เพิ่มเจ้าหน้าที่ดูแลระบบ' (add-user modal) — browser autofill fix".
  These are two different forms with opposite correct answers: the real
  login page must keep relying on the browser's native autocomplete
  (see "จดจำ ID" under "Branding"), only the *add-a-new-account* admin
  form should suppress it.
- Don't let a `PrintTemplateField.field_key` bind to anything outside
  `print_templates.FIELD_CATALOG` — see "Print Template Designer". This
  is the template-injection boundary; an admin-typed raw expression/Jinja
  snippet evaluated server-side would be a real RCE risk. Anything not in
  the catalog is `custom_static` (a fixed string typed once), never a new
  free-form dynamic source.
- Don't skip `erase_background` handling, and don't assume a marked box
  is safe to draw new content into without it — see "Print Template
  Designer". The system has no way to detect existing baked-in content
  (a sample logo/date/signature already printed on an uploaded *filled*
  form) at a marked position; new content will visually stack on top of
  whatever's already there unless that option is on.
- Don't duplicate the field-value-resolution loop instead of calling
  `print_templates.resolve_fields()` — see "Reposition an already-placed
  field + live-data preview merged into the editor". Both
  `_render_print_template()` (the real print/preview output) and
  `print_template_edit()` (the editor's inline live-data preview) must
  call the same function, or the two can silently drift and show
  different content for the same field.
- Don't drop the `pointer-events:none` on a coordinate-mode marker's
  inner live-value content wrapper in `print_template_editor.html` — see
  the same section. Without it, a drag started on top of a filled-in
  box's rendered text/image is swallowed by that content instead of
  moving the marker.
- Don't skip the `template_id` match check in
  `print_template_field_reposition()` — see the same section. It's a
  JSON endpoint driven by `fetch()`, not a validated `<form>`, so it must
  keep rejecting (returning `{"ok": false}`, not 500ing) a `field_id`
  that doesn't belong to the given template, and a non-numeric
  coordinate.
- Don't rasterize an Excel-sourced print template to an image — see
  "Print Template Designer". `fill_excel_template()` reopens the
  *original* workbook and writes values straight into the tagged cells so
  the org's own borders/merges/formatting survive exactly; converting to
  an image first would throw that away for no benefit (Excel cell-mode
  fields don't need coordinate-based rendering at all).
- Don't have `excel_sheet_grid()` load the workbook with `read_only=True`
  — see "Print Template Designer". `ReadOnlyWorksheet` has no
  `merged_cells` attribute, and the grid preview is capped at 60×30 cells
  anyway so loading it fully costs nothing meaningful.
- Don't have the print-time renderer re-derive `page_width_mm`/
  `page_height_mm` from the source file — see "Print Template Designer".
  Those two columns are resolved once at upload time (from a preset,
  custom input, or auto-detect) and are the only thing the renderer ever
  reads; re-deriving at render time would make an image-sourced
  template's imprecise auto-detect potentially disagree with itself
  between the tagging preview and the real print.
- Don't remove the Yes/No `MessageBox` confirmation from item 10's
  (SmartCleanAI) button — see "Windows Config dialog", item 10. Unlike
  item 8, this downloads and runs unpinned third-party code from the
  internet with full admin rights and its changes are generally not
  easily reversible; it's the one item in this dialog that doesn't get
  to skip confirmation entirely, even though it otherwise follows item
  8's "own immediate button, not part of Apply" shape.
- Don't add `-Verb RunAs` to item 10's `Start-Process powershell` call —
  see "Windows Config dialog", item 10. The button is only enabled when
  `$elevated` is already true, and a child process launched from an
  already-elevated parent inherits that elevation; requesting it again
  would just pop a second, redundant UAC prompt. **This rule is
  specific to the old PowerShell collector's `Show-SystemSettingsDialog`
  only — it does NOT apply to the Electron dashboard's "Windows Setting"
  tab** (`windowsSettingService.ts`'s `runSmartClean()`), which has no
  elevation gate anywhere and is normally not run elevated itself — see
  "SmartCleanAI required admin but never actually asked for it
  (2026-09-18)" under "Endpoint Smart Guard: single unified program".
  There, `-Verb RunAs` (via a hidden shim, since Node's `spawn()` has no
  native equivalent) is the fix, not a mistake to avoid.
- Don't add `detached: true` to `runSmartClean()`'s elevation-shim
  `spawn()` call — see "SmartCleanAI required admin but never actually
  asked for it" → its own follow-up under "Endpoint Smart Guard: single
  unified program". Confirmed by direct, repeated, isolated testing (5
  controlled variants, a marker-file write to prove actual execution,
  not just "didn't throw"): `detached: true` on this specific shim
  silently breaks its own nested `Start-Process -Verb RunAs` call —
  the shim exits cleanly with no error, but the elevated process it's
  supposed to launch simply never appears, no UAC prompt, nothing.
  `windowsHide` made no difference either way; `detached` alone was the
  one variable that mattered, confirmed with the process's own
  `windowsHide: true` left in place and `detached` toggled independently.
  The shim doesn't need `detached` to survive this app's own lifetime —
  it only ever runs `Start-Process` and returns immediately; the real
  elevated process it launches is already a separate process tree
  either way.
- Don't spawn `runSmartClean()`'s elevation shim (or the elevated
  `Start-Process` target inside it) via the bare name `powershell`/
  `powershell.exe` — use the `WINDOWS_POWERSHELL_EXE` constant (the full
  path under `System32\WindowsPowerShell\v1.0\`) for both. See
  "SmartCleanAI's console flashed and closed immediately, even with
  elevation now working" under "Endpoint Smart Guard: single unified
  program". `Win11Debloat.ps1` has its own hard `exit 1` if
  `$PSVersionTable.PSEdition -eq 'Core'` (PowerShell 7) — it depends on
  Windows-PowerShell-5.1-only modules and refuses to run under Core at
  all. A bare `powershell` reference is *usually* fine (App Paths
  normally resolves it to real Windows PowerShell regardless of what
  else is installed), but relying on that on every machine this app
  might run on is an avoidable risk for a real, confirmed user report
  matching this exact failure shape ("console flashes and closes
  immediately").
- Don't pass `runSmartClean()`'s elevated `Start-Process -ArgumentList` as
  an array (2026-10-08). Windows PowerShell joins array elements with plain
  spaces and does not quote them, so the installed path (`C:\Program Files\...`)
  splits at the space. The elevated console then errors and closes instantly,
  which was a real user report. Reproduced with a spaced test path: the array
  form never ran, while one pre-quoted string (`-File "<path>"`) did. Keep the
  single quoted string and its `-NoExit`, so any future script error stays
  readable.
- Don't call `disableAutoLaunchOnQuit()` (or any equivalent
  `setLoginItemSettings({ openAtLogin: false })` call) from
  `performCloseToTray()` or from the generic `app.on('before-quit', ...)`
  handler — see "Tray 'Quit' now stays quit until manually reopened"
  under "Endpoint Smart Guard: single unified program". Only the two
  password-confirmed "Quit" paths inside `requestQuit()`/`lock:confirm-exit`
  are a genuine, deliberate "stop running" decision — a plain
  minimize-to-tray, a crash, or an OS shutdown must never disable the
  login item, since none of those are the admin choosing to keep the
  app off.
- Don't lower `assetInfoService.ts`'s `ASSET_INFO_TIMEOUT_MS` back down
  to 15s/30s/60s (or hardcode a bare literal on the `execFile()` call
  again) — see "System Info's local WMI read timeout raised 15s → 15
  minutes". A real user report hit the old 15s ceiling on a genuinely
  slower machine even though every individual WMI call (and the full
  combined script) ran in a few seconds on a normal one — and the
  explicit follow-up ask was that this page must not give up early at
  all if it can be helped, since the read feeds asset *registration*.
  It's currently **15 minutes** (down from an initial 30, per the same
  day's immediate follow-up that 30 was too long a wait) — still a
  bounded ceiling, not unbounded, so a truly hung (not just slow) call
  still ends and reaches `fallbackInfoOnReadFailure()`'s manual-entry
  escape valve — but don't shrink it back toward seconds without a real
  reason to.
- Don't let `AssetSyncPage.tsx`'s `loading` screen go back to a plain
  static text line with no spinner — see the same section. With the
  wait now potentially up to 60s, a motionless screen reads as frozen;
  the `<RefreshCw className="animate-spin" />` icon (same pattern this
  page already uses for `serverLoading`/`syncing`) is what proves it's
  still working.

- Don't make item 7 (password) set `$needsRestart` or trigger
  `Show-RestartPrompt` — see "Item 7 (password) never restarts" under
  "Windows Config dialog". A local account password change is live
  immediately; Windows needs neither a restart nor a logout for it to
  take effect. `Show-LogoutPrompt` is an optional convenience, never a
  requirement.
- Don't show `Show-LogoutPrompt` for item 7 when the account whose
  password just changed isn't the account this tool is currently running
  as — see "Item 7 (password) never restarts". Compare `$uName` against
  `$env:USERNAME` before setting `$needsLogout`; logging out only makes
  sense when it's verifying the current, active session's own new
  password, not some other local account on a shared machine.
- Don't add a `/t` delay to `Show-LogoutPrompt`'s `shutdown.exe /l` call
  — unlike `/r`, `/l` has no documented grace-period switch. Only the
  popup's own decision countdown is delayed; the logoff itself is
  immediate once confirmed.
- Don't remove the try/catch around `$onDOComplete`/`$onLangComplete`'s
  continuation dispatch, or the top-level try/catch around `$btnOK`'s
  Click handler body — see "Apply flow hardening" under "Windows Config
  dialog". These fire from a Timer.Tick outside the button's own call
  stack; an uncaught exception there leaves `$batchState.Running` stuck
  `$true` forever, and `FormClosing` refuses to close the dialog
  unconditionally while that's true — the only way out becomes killing
  the process from Task Manager. Confirmed as a real field report.
- Don't forget to bump `$script:APP_VERSION` when shipping a real change
  to the collector — see "App version display". It's the fast way to
  tell a freshly-built `.exe` apart from a stale one during a bug report,
  and it's cheap to forget since nothing enforces it.
- Don't extend the `pc_name` "editable via pencil icon" treatment to any
  other collector-reported hardware field on `asset_form.html`
  (brand/model/cpu/ram/etc.) — see "Asset edit form: `pc_name` is the one
  collector-reported field that's web-editable". Those stay read-only by
  design; letting admins free-type over auto-detected hardware data would
  let the on-screen inventory silently drift from the physical machine.
- `client/installer.iss` is no longer the per-user/no-admin/USB-portable
  installer it used to be — see "Endpoint Control" Phase 5. It now bundles
  process-control-service + the dashboard (the collector was later
  dropped — see "Collector dropped from the bundle"), `PrivilegesRequired
  =admin`, `DefaultDirName={autopf}\ITAssetSync`. Don't revert it back to
  `PrivilegesRequired=lowest`/a `%LOCALAPPDATA%`
  `DefaultDirName`/`AllowRootDirectory=yes` on the theory that those were
  "the correct settings" — they were correct for the collector-only
  script this used to be, not for a script that also registers a Windows
  Service (which needs admin regardless of anything else). The `[Tasks]`
  desktop-icon checkbox is back too, for the same reason (a fixed
  Program-Files install has a normal desktop-shortcut story; a portable
  USB tool didn't) — don't remove it again citing the old "portable/USB
  installs" reasoning, that reasoning no longer applies to this script.
- Don't re-add the collector (`ITAssetSync.exe`) to this bundled
  installer's `[Files]`/`[Icons]`/`[Run]` — see "Collector dropped from
  the bundle". A real install on a real machine showed two separate
  "Launch X" checkboxes + two desktop icons once the collector and the
  dashboard were both installed as co-equal programs, which is exactly
  the confusing "not actually one program" experience this bundle exists
  to avoid now that the dashboard has full feature parity (System Info +
  Windows Setting). `MyCollectorExeName`/`MyCollectorMutex`/
  `IsCollectorRunning()`/the `[InstallDelete]` block must all stay,
  though — they're what cleans up a leftover collector from a machine
  that installed an *older* version of this same bundle, not remnants to
  tidy away as dead code.
- Don't remove the `runasoriginaluser` flag from either installer's
  post-install "Launch" `[Run]` line (`client\installer.iss` and
  `client\dashboard\installer\installer.iss`) — see "Real production bug
  (2026-08-31): elevated post-install launch broke reopening the
  dashboard". Both installers have `PrivilegesRequired=admin` (needed for
  the service registration), and without this flag the first post-install
  launch inherits that elevation while every later double-click runs
  unprivileged — Windows' UIPI then blocks the unprivileged relaunch from
  reaching the still-running elevated (hidden-to-tray) instance via
  Electron's single-instance-lock IPC, so reopening silently does nothing
  while the original process keeps running, exactly as a real user
  reported. Any *new* `[Run]` line in either script that launches the
  dashboard/collector post-install (not the `sc.exe` service-registration
  lines, which genuinely need elevation) needs this same flag.
- Don't re-add a portable-zip build step to `client/build.ps1` — still
  true after Phase 5: the raw `ITAssetSync.exe` (copied straight onto a
  USB stick) remains a fully valid, supported way to run the collector
  standalone for an org that has no interest in Endpoint Control.
  `build.ps1`'s own output must stay just the one `.exe`; the bundled
  `client/installer.iss` consumes that same output as one of its three
  inputs, it doesn't replace it.
- Don't add the daily asset auto-sync (`runDailyAssetSyncIfDue()`) to
  the legacy PowerShell collector (`ITAssetSync.ps1`) — see "Daily
  auto-sync (2026-09-07)". Explicit user decision: it lives in Endpoint
  Smart Guard only, since that app already runs continuously in the
  background and already has its own `/exec` asset-sync client; the
  collector is launched deliberately and rarely reopened, which is the
  actual reason a registered machine could go "stale" for months in the
  first place.
- Don't turn `runDailyAssetSyncIfDue()` into a background
  `setInterval`/poll loop — see the same section. It's checked exactly
  once, at app start, gated on a persisted last-success timestamp; the
  whole point is "no new continuous network activity," matching the
  same reasoning that put `EndpointBridge`'s connection in this app
  instead of a LocalSystem service polling on a schedule.
- Don't let the daily auto-sync silently register a never-seen-before
  asset or touch ownership fields — see the same section. It must keep
  bailing out unless `getAsset(serial)` already returns a non-empty
  `User` (a real owner on file); Department/Branch/Email/etc. always
  come from that existing record verbatim, never freshly guessed or
  left blank.
- Don't remove `app.setLoginItemSettings({ openAtLogin: true, args:
  ['--auto-launch'] })` from `main/index.ts`'s `whenReady()` — see "Daily
  auto-sync (2026-09-07)" → "auto-start at Windows login." Without it,
  a rebooted machine that nobody manually reopens silently stops running
  Process Control/USB Control enforcement *and* the daily asset sync,
  for as long as it stays unopened — confirmed as a real, previously
  unnoticed gap (this app had no auto-start mechanism at all before
  this).
- Don't drop the `app.isPackaged` guard around both `setLoginItemSettings()`
  calls in `main/index.ts` (2026-10-08). In dev, `process.execPath` is
  `node_modules\electron\dist\electron.exe`, so an unguarded call registers
  a Windows Startup entry (`electron.app.Electron`) that launches bare
  Electron's default welcome window at every login. A real user hit this
  after a reboot, following a dev-mode CDP test run. If a stale entry
  already exists, remove it from
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.
- Don't detect an auto-launched instance via Electron's own
  `app.getLoginItemSettings().wasOpenedAtLogin` — see the same section.
  It has real platform-specific quirks; the custom `--auto-launch` CLI
  flag (checked via `process.argv.includes(...)`, same convention as
  this file's existing `--is-another-instance-running`/
  `--check-uninstall-password-required` flags) is unambiguous and is
  what `createWindow()`'s `ready-to-show` handler actually keys off of
  to decide whether to show the window.
- Don't make an auto-launched instance appear by calling
  `performCloseToTray()` right after window creation instead of simply
  skipping the initial `.show()` call — see the same section.
  `performCloseToTray()` has its own side effects (arms the lock, can
  trigger the Process Control nag) that assume a real "user just closed
  this" moment, not "starting up already hidden."
- Don't write `EndpointLogExport.csv_data` (or any future export like it)
  to a file on the app container's disk — see "Endpoint Control". No
  persistent volume; it's gone on the next `up -d --build app`. DB blob +
  `expires_at` is the pattern, same as `User.signature`/`Branding.logo`.
- Don't let a new route under `/api/endpoint/*` return the `/exec`-style
  `{"ok": false}` + HTTP 200 on auth failure — see "Endpoint Control".
  That shape is a documented, `/exec`-only historical quirk (matching the
  old Apps Script contract); new endpoints must raise a real
  `HTTPException(401, ...)` instead.
- Don't default `endpoint_control`'s block-rule `enabled` to `True`, and
  don't fan `WebNotificationKind.ENDPOINT_BLOCKED` alerts out to every
  admin (`eligible_admins()`-style) instead of `UserRole.SUPERVISOR` only
  — see "Endpoint Control". Pilot-opt-in and Manager-only visibility were
  both explicit decisions, not defaults to relax later without being asked.
- Don't make a log-export pull incremental (tracking a "since last synced"
  cursor) — see "Endpoint Control". Every pull fetches the full requested
  date range fresh from the device; this was an explicit product decision,
  not a missing optimization.
- Don't move the device browser (`/endpoint-control`,
  `/endpoint-control/{asset_id}`) back into a Settings tab, and don't
  re-add the asset picker + export table to Settings' Endpoint Control
  tab — see "Endpoint Control". That was the first version of this
  feature; it was deliberately moved to its own page because a
  card-grid-with-drill-in-detail UI doesn't fit a Bootstrap tab pane.
  Settings keeps only org-wide config now (rules, notify toggle, TTL).
- Don't collapse `rules["enabled"]` (enforcement) and `rules["notifyEnabled"]`
  (alert on/off) into one flag — see "Endpoint Control". They're
  independent switches by design.
- Don't reintroduce `client/process-control-service/EndpointNetworkWorker.cs`
  or any fixed-interval HTTP poll loop in `process-control-service` — see
  "Endpoint Control" → "Phase 3, first attempt (superseded)". A
  LocalSystem service beaconing out on a schedule reads as malware C2
  traffic to AV/EDR heuristics regardless of payload; the persistent
  WebSocket lives in the dashboard (`client/dashboard/src/main/
  endpointBridge/`) instead, for real, shipped reasons (see the
  2026-08-29 checkpoint), not a stylistic preference.
- Don't carry a loaded ORM object (e.g. `Asset`) across multiple
  `SessionLocal()` blocks inside `routers/endpoint.py`'s websocket
  handler — see "Endpoint Control" → 2026-08-29 checkpoint. A relationship
  access (`asset.employee`) on a row loaded in an already-closed session
  raises `DetachedInstanceError`; carry the plain `asset_id` instead and
  re-query fresh inside whichever short-lived session block actually
  needs it. This was a real bug caught only by writing the end-to-end
  test, not by reading the code.
- Don't make `/settings/endpoint/request-export` (or any future
  device-reply-driven route) synchronously await the device's websocket
  reply — see "Endpoint Control" → 2026-08-29 checkpoint. That's what the
  originally-sketched `asyncio.Future`/`_pending_export_replies` design
  would have done, and it's self-defeating against the UI/UX requirement
  right next to it ("must not block navigation"): an `await` inside the
  HTTP handler still blocks that HTTP response either way. The route must
  return immediately after creating the row and pushing it if connected;
  `GET /settings/endpoint/export/{id}/status` is what the browser polls
  for completion instead.
- `GET /api/endpoint/rules` is gone (deleted in Phase 4, see "Endpoint
  Control" → 2026-08-29 checkpoints) — don't add it back as a poll route;
  `/ws`'s on-connect push fully replaced what it did. `/api/endpoint/alert`
  and `/api/endpoint/log-upload` are still there, deliberately — don't
  delete those two on the same "unused now" assumption; they're kept for
  a plausible future `Worker.cs` tier-2 real-time block alert, a
  genuinely different concern from `/ws`'s `install_activity` diff.
- Don't bring back `endpoint_control.get_rules()`/`set_rules()`/
  `DEFAULT_RULES`, the org-wide `enabled` (enforcement) toggle, or the
  `trustedFolders`/`blockedFilenames`/`commandPatterns` textareas on
  `/settings?tab=endpoint` — see "Endpoint Control" Phase 4. Confirmed by
  grep before removing them that nothing anywhere ever enforced against
  the central copy; block rules are local-primary (each device's own
  dashboard) since Phase 3. `notify_enabled(db)`/`set_notify_enabled()`
  (a plain `Setting` string, same style as `get_export_ttl_hours()`) are
  the only surviving org-wide Endpoint Control config, alongside the
  export TTL.
- Don't turn the per-device `process_control_enabled` status into a
  remote control (a way for a Manager to push enable/disable to a
  device) — confirmed explicitly with the user as read-only visibility
  only. The device's own local dashboard stays the sole place
  enforcement is actually turned on/off; the websocket `status` message
  only ever flows device → server, never the other way.
- Don't revert `client/installer.iss` back to `PrivilegesRequired=lowest`
  / a `{localappdata}` `DefaultDirName` / `AllowRootDirectory=yes`, and
  don't remove its `[Tasks] desktopicon` entry again — see "Endpoint
  Control" Phase 5 and "Common tasks" above. Those were correct for the
  collector-only script this used to be; they're wrong for a script that
  also registers a Windows Service, which needs admin regardless.
- Don't add a `POST /api/auth/login` screen (or any per-user backend
  credential) to the Endpoint Smart Guard dashboard as its entry gate —
  see "Endpoint Smart Guard: single unified program". This was explicitly
  proposed and explicitly rejected by the user; the app's entry gate
  stays its own local admin password (`LockScreen`/`LockManager`,
  unchanged). Asset-sync security comes from the shared static API token
  + the RSA server-authenticity check, not a human credential.
- Don't treat `serverAuth.ts`'s hardcoded Modulus/Exponent constants as a
  secret that needs to move to a gitignored file or runtime Settings
  field — see "Server-authenticity signing" and "Endpoint Smart Guard:
  single unified program". They're the *public* half of the RSA key
  pair, safe to commit in plain source; only the private key (which
  never leaves the real backend) is the actual secret. Making the public
  key runtime-editable would also defeat its purpose — a fake server
  could just tell a user to paste in a different key that matches its
  own private key.
- Don't reintroduce a manual Server URL / API token text-entry form
  anywhere in the Endpoint Smart Guard dashboard — see "Endpoint Smart
  Guard device enrollment: 'Generate Api Key'". The only way this app
  ever learns the server URL/token is importing the `.itkey` file a
  Manager downloads from the web Settings page; don't add `setConfig`/a
  free-typed input back for "convenience."
- Don't make the "Generate Api Key" web feature issue per-device or
  per-user tokens (e.g. by reusing the `ApiToken` Bearer-token table) —
  see the same section. Explicitly rejected by the user in favor of one
  shared value for the whole fleet that regenerating invalidates
  everywhere at once. `ApiToken` stays scoped to Phase B collector
  logins only, untouched by this feature.
- Don't let the Endpoint Smart Guard dashboard round-trip the real
  `apiToken` value back to the renderer for any reason, including to
  redisplay it — see the same section's write-up of the eye-button bug
  this replaced. `getStatus()`/`EndpointBridgeConfigView` must stay
  `{apiBaseUrl, hasApiToken}` only; only main-process code (`get()`)
  ever sees the real value.
- Don't build a "download this generated string as an obfuscated file"
  feature using a base64 `data:` URI (`data:...;base64,<encoded>` +
  `<a download>`) when the goal is a file whose saved bytes must
  literally *be* the base64 text — see "Real production bug (2026-08-29,
  later): downloaded `.itkey` file always failed to import" under
  "Endpoint Smart Guard device enrollment". A base64 `data:` URI tells
  the browser to *decode* the payload before saving it, which is correct
  for embedding pre-encoded binary content (an image/PDF) but silently
  produces a file containing the *decoded* plaintext instead of the
  base64 string — exactly the bug that made every "Generate Api Key"
  download unusable on the very first real attempt. Use
  `new Blob([theString])` + `URL.createObjectURL()` instead whenever the
  saved file's bytes must match a string exactly.
- Don't merge `assetSync/assetInfoService.ts`'s `getAssetSystemInfo()`
  into `systemInfo/systemInfoService.ts`'s `getHardwareInfo()` — see
  "Endpoint Smart Guard: single unified program". They serve different
  consumers with different schemas (the asset-sync form's PascalCase,
  legacy.py-`FIELD_MAP`-matching fields vs. the dashboard's own "device
  info" panel's simpler camelCase shape); merging would make
  `getHardwareInfo()`'s existing callers carry fields they never asked
  for.
- Don't remove `AssetSyncPage.tsx`'s existing-owner lock (a machine with
  a `User` already assigned renders a locked notice, no edit form at
  all) or the employee-select clear-on-switch behavior in
  `handleEmployeeBlur()` — see "Endpoint Smart Guard: single unified
  program". Both are deliberate ports of real, previously-shipped bug
  fixes/rules documented under "PowerShell quirks"; skipping either
  reintroduces bugs already fixed once in the WPF version.
- Don't re-merge `AssetSyncPage.tsx`'s local hardware-info fetch
  (`getSystemInfo()`) and its server-dependent fetch (`getOptions()`/
  `getAsset()`, via `loadServerData()`) back into one `Promise.all()`
  gated by a single `loading`/`loadError` pair — see "Real production
  bug (2026-08-31): a dead server connection blanked the whole System
  Info page". The hardware card is 100% local (WMI) and must always
  render once fetched, regardless of whether the Central server is
  reachable; only the owner-assignment section below it (`serverState`)
  should ever show a server connection error.
- Don't remove the retry button from `AssetSyncPage.tsx`'s `loadError`
  branch, and don't relabel it "Sync"/reuse the existing "Sync latest"
  button for it — see "Real production report (2026-09-18): 'Could not
  read this machine's serial number' was a dead end". The local WMI
  hardware read (`getAssetSystemInfo()`) and the server-side owner
  re-fetch (`handleSync()`) are two genuinely different operations; the
  retry button exists specifically because the `loadError` early-return
  used to render with zero recourse (no button at all) if the local
  read ever failed once, forcing a full app restart to try again.
- Don't have `getAssetSystemInfo()`'s user-facing caller (`AssetSyncPage.tsx`,
  via the `assetSync:get-system-info` IPC channel) collapse a failed WMI
  read back into a bare `null`/generic message with no reason — see
  "Follow-up (2026-09-18, same day)" under "Endpoint Smart Guard: single
  unified program". Use `getAssetSystemInfoDiagnostic()` (which always
  returns *why* — exec error/timeout, bad JSON, or a genuinely empty
  serial+UUID) for that call site; `getAssetSystemInfo()` itself stays a
  thin diagnostic-discarding wrapper only for callers with no UI to show
  the detail in (`dailyAssetSync.ts`). A real user report confirmed the
  old bare-`null` shape was a genuine dead end — a deterministically
  failing machine had zero way to tell "the script itself errored" apart
  from "this hardware genuinely has no serial," even after the retry
  button above was added.
- Don't gate `AssetSyncPage.tsx`'s whole hardware card on
  `info.SerialNumber` being non-empty — see "A blank Serial Number used
  to blank the whole hardware card (2026-09-18)". Only a null `info`
  (the WMI script itself failed) is a real dead end; a present `info`
  with just an empty serial still has every other field worth showing,
  each already falling back to "-" via `InfoRow`'s own convention. A
  missing serial should only disable the owner/registration section
  below it (`canSubmit` already requires `systemInfo?.SerialNumber`),
  never the whole page.
- Don't remove the manual-serial-entry fallback (the text input +
  "ใช้หมายเลขนี้" button inside the missing-serial notice) — see "Manual
  serial entry — a real escape valve for genuinely blank hardware
  (2026-09-18)". This is a real, requested requirement for old hardware
  at this org, not a nice-to-have. Don't confuse it with auto-fabricating
  a serial in `assetInfoService.ts` either (still explicitly rejected,
  unchanged) — the difference is *who* decides the value: software
  guessing one has no way to keep it unique across the fleet, a
  technician looking at the physical machine does.
- Don't thread a second "effective serial" value through `canSubmit`/
  `handleSubmit`/`handleSync` for the manual-entry case above —
  `handleConfirmManualSerial()` folds the typed value straight into
  `systemInfo.SerialNumber` itself, so every existing reader of that
  field keeps working unchanged. Introducing a parallel value would mean
  updating every one of those call sites to check both.
- Don't port Windows Config's registry/WMI-writing approach (elevation
  checks, restart tracking, the old 2-tab layout) into the new unified
  app — see "Endpoint Smart Guard: single unified program" → "Phase 2
  design — Windows Config, redesigned as deep-links" (now implemented,
  see the checkpoint above). Items 1–7 are plain "open the native
  Windows Settings/Control Panel page" buttons (no admin/elevation code
  in this app at all — `windowsSettingService.ts`), item 9 (Windows
  Update on/off) was dropped entirely, and only items 8/10 (winget,
  SmartCleanAI) actually run anything themselves. Don't reintroduce any
  registry/WMI/elevation-checking code into this new "Windows Setting"
  tab on the theory that the old dialog "must have needed it" — it
  didn't, once each item became a deep link into Windows' own UI.
- Don't use `rundll32.exe shell32.dll,Control_RunDLL input.dll` for item
  5's Input Hotkey deep link (Phase 2 design) — confirmed broken by
  actually running it on a real Windows 11 machine: the process launches
  but no window ever appears.
- **Don't use `ms-settings:typing-advanced` for item 5 either** — this
  file previously (wrongly) documented it as confirmed-working; a real
  user on a *different* real Windows 11 machine reported the item 5
  button doing nothing, and both `shell.openExternal()` in the app and a
  raw Win+R of the exact same URI fell back to the Settings Home page —
  not an Electron bug, the page ID itself isn't valid on that build. This
  is the same "verify by actually running it on a real machine, don't
  assume a remembered command/URI still works" lesson as the
  `Set-DOConfig` bug under "PowerShell quirks" — twice over now for this
  exact item, since the first fix attempt turned out to be version/
  build-dependent and wasn't actually universally verified the first
  time either. **`ms-settings:typing` (the fix this bullet originally
  described) is itself now superseded too** — see "Three Phase 2
  deep-link items replaced with direct classic-applet launches" above —
  it still only reached the general Typing page, one "Advanced keyboard
  settings" click away; item 5 now calls `openInputHotkeys()`
  (`control.exe input.dll,,{GUID}{HOTKEYS}`), which opens the real dialog
  directly, no `ms-settings:` URI involved at all anymore. Don't revert
  item 5 back to any `ms-settings:` deep link, and don't drop the
  `{GUID}{HOTKEYS}` CLSID argument from that call — `control.exe` alone
  with no argument just opens the generic Region/Language control panel
  index, not this specific applet.
- **Don't launch `netplwiz.exe`, `SystemPropertiesComputerName.exe`, or
  any other classic Control Panel applet via a plain `spawn()`/
  `execFile()` call (`launchDetached()`'s old design) — route every one
  of them through `launchViaShellExecute()`** — see "Three Phase 2
  deep-link items replaced..." above for the full chase. Confirmed via
  the real Win32 error code (740, `ERROR_ELEVATION_REQUIRED`, via .NET's
  `Process.Start(UseShellExecute:$false)`, the same `CreateProcess` path
  `spawn()`/`execFile()` use): both of these specific executables carry a
  manifest requiring administrator privileges just to *start*, which
  plain `CreateProcess` can never honor — only a real `ShellExecute`
  (what `Start-Process`, Explorer double-click, and Electron's own
  `shell.openExternal()`/`shell.openPath()` all use) can trigger or
  silently satisfy that requirement. This was a real, pre-existing bug
  in `openLocalAccountPassword()` (shipped from this feature's very
  first version), not something introduced by adding `openRenamePc()` —
  both were silently broken the same way the whole time.
- **Don't judge a `launchDetached()`/`launchViaShellExecute()`-style
  launcher's success by the launched GUI tool's own exit code** — see
  the same section. `control.exe`/`netplwiz.exe`/
  `SystemPropertiesComputerName.exe` all routinely exit non-zero even
  after opening a real window successfully (confirmed directly, both via
  Node and via a real user-facing false error), so an exit-code check
  reports a false failure on every single click regardless of whether
  the tool actually opened. Check the `spawn`/`error` *events* instead
  (did the OS even manage to create the process), and for anything that
  might carry an elevation-required manifest, go through
  `launchViaShellExecute()`'s hidden `Start-Process` shim rather than a
  direct `spawn()`/`execFile()` call in the first place — the event-based
  check alone fixes the false-error problem but not the elevation one.
- Don't bring the AI Mode "แผงเคสที่คล้ายกัน" panel back to `ticket_new.html`
  — see "Staff-note rename, AI panel relocation...". It lives on
  `ticket_detail.html` now (auto-fetches once from `ticket.description`
  on load, no debounce), since it's meant for a technician actively
  working an *existing* ticket, not someone still typing a brand-new one.
- Don't call `.strftime()` directly on a raw-SQL `case_date` value
  without going through `_format_knowledge_case_date()` — see the same
  section. Postgres/MySQL's DBAPI hands back a real `datetime` for a raw
  `text()` query's timestamp column, but SQLite's driver (dev only) hands
  back a plain ISO string instead; the naive call 500s against SQLite
  even though it works fine in production.
- Don't default `User.can_view_timeline` to `False` — see the same
  section. Every admin already sees the "ประวัติ" card today with zero
  restriction; a `False` default would silently hide it from every
  existing account the moment a migration runs. The checkbox is for a
  supervisor to *remove* it later, not to make everyone re-opt-in.
- Don't gate `ticket_assign()` back to a bare `require_supervisor()` — a
  supervisor can broaden it to a specific admin via
  `User.can_transfer_tickets`, checked through `_can_transfer_tickets(me)`
  instead. Self-claim (`/tickets/{id}/claim`) is unaffected either way.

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
