# Reports & dashboard

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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
