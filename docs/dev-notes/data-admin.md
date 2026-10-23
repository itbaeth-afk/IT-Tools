# Data purge, backup & full reset

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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
