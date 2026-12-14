# Things to NOT do (full list)

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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
- **Don't silently switch the theme again.** It was dark (2026-09-25), then
  reversed to the pastel-pink light theme (2026-10-23) — see "Pastel-pink
  light theme + stock module". Both were explicit user decisions; the rest of
  this bullet describes the earlier dark decision and is history. Any further
  change is a new decision to make with the user. Keep primary buttons
  non-pink (indigo `--action`) — the user asked for that specifically.
  Original note on the dark decision: This was a real, explicit,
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
- Don't add a new ApexCharts instance without a `theme.mode` matching the
  current theme (`'light'` since 2026-10-23). Historical note: this used to
  say never without `theme: { mode: 'dark' }` — see the dark-theme reskin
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
- Don't update stock quantities anywhere except through
  `stock_service.save_document()` / `revert_document()` — see "Pastel-pink
  light theme + stock module". Writing `Consumable.stock_qty` directly skips
  the document trail and breaks edit/delete reversal.
- Don't name a page query param `kind` — `flash()` already uses it.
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
- Don't make `RemoteSupportWorker` re-apply the RustDesk config on every service start or every
  same-version resend — setting the rendezvous server drops a live remote session. Re-apply only
  when rustdesk.exe's fingerprint changed (see remote-support.md "Re-apply after a RustDesk
  update"), and never apply a lower version.
- Don't loosen the ACL of `RemoteSupport\applied\` or move its file under `inbox\` — it holds the
  permanent password; it must stay SYSTEM + Administrators only, and is re-verified on load.
- Don't make the dashboard's RustDesk update check poll GitHub on a timer — at most once a day per
  machine (60 unauthenticated requests/hour per office IP).
- Don't `Start-Process -Wait` an installer that launches its app (RustDesk) — PS 5.1 waits for every
  descendant, so the script hangs until the user quits the app. Use `-PassThru` + `WaitForExit()`.
