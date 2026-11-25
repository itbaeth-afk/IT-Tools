# Assets, employees, branches & exports

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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

## Battery health (2026-11-25)

`Asset.battery_health` (Integer, nullable; added to existing DBs by `main._ensure_columns()`, which
now covers `Asset`). Value = sum(FullChargeCapacity) / sum(DesignCapacity) * 100 from
`powercfg /batteryreport /xml`, rounded, capped at 100 (user's choice: new batteries often report
>100%). NULL = desktop or never reported.

- Reported by both clients as `BatteryHealth` (string, '' when unknown) in the `/exec` submit.
  Handled **outside FIELD_MAP** in `legacy._submit()` (same reason as `RemoteID`): '' / missing /
  garbage never wipes the last good value; numbers are clamped 0-100. `getAsset` returns it as a
  string like every other field.
- Shown on the asset detail page (สเปก card, popover explains it), the asset list (`แบตเตอรี่`
  column, `d-lg` and up) and as the last Excel export column `Battery Health (%)`. Not on the manual
  edit form: it is measured, never typed.
- Reading it needs no admin rights. The report goes to a unique `%TEMP%` file that is always
  deleted; never run powercfg without `/output` (it drops battery-report.html in the cwd).
