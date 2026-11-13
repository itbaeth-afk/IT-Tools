# Web UI: theme, conventions & patterns

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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

> **Superseded 2026-10-23** — reversed to the pastel-pink light theme at the
> user's explicit request (see the section right above). Kept as history.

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

## Neutrals dimmed to soft grey-pink (2026-11-12)

User report: the pastel-pink light theme was "bright enough to sting the eyes". User picked
"เทาอมชมพูนุ่ม" (over "same pink, dimmer" and "add a dark mode"). Only the neutral tokens in
`app.css :root` changed -- identity colors (indigo `--action`, plum hero gradient, icon tiles,
state colors) are untouched.

| Token | Before | After |
|---|---|---|
| `--content-bg` | `#f8eef3` | `#e6e0e3` |
| `--surface` | `#fffbfd` | `#f1edef` |
| `--surface-hover` | `#fbedf3` | `#e8e1e5` |
| `--surface-soft` | `#fcf3f7` | `#eae4e7` |
| `--hairline` | `#eedbe5` | `#d8cdd3` |
| `--sidebar-bg` / `-deep` | `#fffbfd` / `#fdf4f8` | `#eee9ec` / `#e8e2e5` |
| `--pink-50` / `--pink-100` | `#fdf2f7` / `#fae3ee` | `#efe5ea` / `#e8d6df` |
| new `--field-bg` / `--field-border` | (inputs hard-coded `#fffdfe` / `#ead3df`) | `#f6f3f5` / `#d3c6cd` |

Page luminance 0.876 → 0.757, cards 0.973 → 0.855. Inputs, checkboxes, filter-row inputs and the
hero/page-header light buttons now read the tokens instead of hard-coded near-white. Placeholder
darkened `#8f7f94` → `#6f6274`. Contrast checked: every text token ≥ 4.5:1 on every background it
is used on (muted on the sidebar active tint is the lowest, 4.5). The stock dashboard donut's
segment border matches `--surface`. Left white on purpose: signature pad, TOTP QR, logo preview,
image previews, print styles.

## Numbered pager on every list (2026-11-12)

User request: replace "‹ หน้า 2 ›" with « ‹ 1 … 4 5 6 … 20 › » everywhere. `paginate()` now
also runs a COUNT and returns `total` / `total_pages` (page is clamped into range). The links
live in one macro, `templates/_pager_links.html`, used by `_pagination.html` (assets, tickets,
notifications, consumables report, Remote Support, Endpoint Control) and by the stock module's
`_stock_ui.html` pager (items, document history). 44px buttons. Fixed on the way: stock page
links dropped `per_page`, so with "10/หน้า" the next page silently went back to 25 per page.

## Key/credential status badges on Settings (2026-11-13)

User request: show online/offline next to every key or API field, where it can really be checked.
`app/key_status.py` + `GET /settings/key-status?name=...` (supervisor only, JSON). The page
renders empty slots (`data-key-status`) and fetches each after load, so a slow provider never
delays Settings. Results are cached 5 minutes (re-check button bypasses it; saving that setting
drops it). Details never contain the secret.

| Slot | Check |
|---|---|
| telegram | Telegram `getMe` with the saved token |
| smtp | connect + STARTTLS/SSL + login, no mail sent |
| gemini / openai | `ai_providers.list_models()` with the saved key |
| ~~rustdesk~~ | **Removed 2026-11-13** at the user's request: production's web host can't route to the RustDesk server, so every variant below read offline. Not to be re-added without asking. History: online = the saved key is a well-formed base64 32-byte public key **and** one TCP connect to the saved host (port 21116 unless the host gives one) succeeds. No detail text, just ออนไลน์/ออฟไลน์. Host is never hardcoded -- it comes from Settings, since the server IP differs per site. **Superseded (2026-11-13, same day):** a version that asked hbbs to compare the key (punch-hole request with `licence_key`, hbbs replies `LICENSE_MISMATCH` for a wrong key) worked against the real server, but production's web host can't route to the RustDesk host, so it could only ever say "couldn't check"; the user chose format + reachability instead. The key is *not* proven to belong to that server |

"Not configured" shows no badge (every card already has its own "ยังไม่ตั้งค่า"). The Endpoint
API key has no badge: the system generates it, there is nothing external to verify. Every check runs
from the IT-Tools container, not the viewer's browser -- the reason the RustDesk badge was dropped
(PCs on WireGuard reach the RustDesk server, the web host doesn't).

Also 2026-11-13: the RustDesk Key popover and its validation message no longer name the server's
key file -- user asked not to point at it in the UI.
