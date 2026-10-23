# Repair tickets

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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
