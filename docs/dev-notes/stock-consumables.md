# Stock, issuing & consumables

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

## Consumables (วัสดุสิ้นเปลือง)

> **Superseded 2026-10-23 by the full stock module** — see "Pastel-pink light
> theme + stock module" further down. The `/consumables` routes moved out of
> `web.py` into `routers/stock.py`; the old restock/issue/new routes and the
> hardcoded `ConsumableCategory` enum are gone. Points below that still hold:
> Excel import/export, the export-before-`{cid}` route-order rule, asset-linked
> issuing (`ConsumableIssue.asset_id`), and `/reports/consumables` (now OUT
> movements only). Treat anything else here as history.

`Consumable` (catalog row, one per product type) + `ConsumableIssue` (append-only
"เบิก" log) in `models.py`.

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

## Pastel-pink light theme + stock module (2026-10-23) — supersedes the dark reskin

**Real user request, with 16 reference screenshots** of a "Stock และการเบิกจ่าย"
app (gradient banners, colored sidebar icon tiles, KPI cards, Chart.js
dashboard, A4 print forms). Confirmed via `AskUserQuestion`: (1) do both —
reskin the whole app to that look **and** grow consumables into a full stock
system; (2) **light theme, with a softer off-white and pastel pink, and buttons
in a non-pink color so they don't blend into the page**; (3) new tables inside
the existing DB, not a separate app. This is a fresh, explicit decision that
**reverses the dark "futuristic" reskin below** — that section is kept as
history only.

### Theme

- `base.html` no longer sets `data-bs-theme="dark"`. `app.css` `:root` tokens
  are light again: page `--content-bg` `#f8eef3` (pastel pink, not glaring
  white), cards `#fffbfd`, pink ramp `--pink-50..700`, `--plum-700`, and
  `--hero-grad` (plum to rose) for banners.
- **Primary buttons are indigo (`--action` `#4338ca`), never pink** — the user
  asked for buttons that contrast with the pink page.
- `.page-header` is restyled globally as the gradient banner, so every existing
  page picked up the new look without template edits. New pages use
  `.page-hero` (`hero-teal`/`hero-sky`/`hero-plum` variants) for the same look.
- Sidebar: light, grouped (`.nav-group` labels), each item a `navlink()` macro
  call with a colored `.nav-ico.ico-<tone>` tile. Active item = pink-100
  background + inset pink stripe (an inset shadow, not a `border-left`).
- ApexCharts on `dashboard.html` use `theme: { mode: 'light' }`.
- Mobile: inside the `max-width: 767.98px` block, `.sidebar.offcanvas-md` must
  be `position: fixed` (full height, z-index 1045). Without it the desktop
  sticky-sidebar rule wins and every page renders blank on a phone.

### Data model (all in the existing DB)

- `Consumable` gained `control_code`, `section`, `part_no`, `spare_part`,
  `tool_life`, `image`/`image_mime` (`_BigBinary`, max 1MB), `is_active`;
  `category` widened to `VARCHAR(100)` and now holds a Thai master value.
- `StockMaster` (`kind` + `name`, unique together; `sort_order`, `enabled`) —
  the admin-editable pick lists: category / section / spare_part / unit /
  tool_life (`StockMasterKind`). Managed at `/stock/master` (add, rename,
  enable/disable, drag-reorder; renaming can also update items using the old
  value; deleting an in-use value disables it instead).
- `StockDocument` (`doc_no` unique, `doc_type` in/out/return, `doc_date`,
  department, person, note, created_by) — one header per receive / issue /
  return. Numbers are `IN0001` / `IS0001` / `RC0001` (`StockDocType.PREFIX`).
- `ConsumableIssue` is now the movement line for all three: `document_id`,
  `movement` (in/out/return), `unit`, `is_borrow`, `returned_qty`,
  `return_of_id` (a return line points at the borrow line it settles).
- **Schema migration is automatic**: `main.py`'s `_ensure_columns()` runs after
  `create_all()` at every boot and `ALTER TABLE ... ADD COLUMN`s any declared
  column missing from an existing table (and widens `category` on pg/mysql).
  No manual SQL needed. Still requires `docker compose up -d --build app`.
- First boot seeds default masters (Setting flag `stock_masters_seeded`) and
  maps old category keys (`it_supplies` etc.) to their Thai labels.

### Stock logic — `app/stock_service.py` (single source of truth)

- `save_document()` creates or edits a document. On edit it reverts the old
  lines' stock effect first, then applies the new lines. OUT subtracts, IN and
  RETURN add; a RETURN also bumps the borrow line's `returned_qty`.
- Raises `StockError` (shown as a flash/inline error, never a 500) on stock
  going negative or returning more than was borrowed.
- Deleting an OUT document that already has returns is blocked; bulk delete
  removes return documents first, then the rest, inside one transaction.
- Status: **วิกฤต** if stock is 0 or below `stock_critical_percent`% (default 50)
  of Safety Stock; **น้อย** if at or below Safety Stock; otherwise **ปกติ**. The
  percentage and the company name printed on forms (`stock_company_name`) are
  set on `/stock/master`.
- The asset-detail "เบิกวัสดุให้เครื่องนี้" action now goes through
  `save_document()` too (an OUT document noted "เบิกให้เครื่อง ...").

### Pages (`app/routers/stock.py`, registered before `web.router`)

`/stock` dashboard (6 stat cards, Chart.js: status donut, transactions/day,
stock vs Safety, by Spare Part; reorder list; latest documents; mobile quick
menu; print summary) · `/consumables` items (filters, status chips, bulk
delete, image, Excel import/export) · `/consumables/{id}` movement history ·
`/stock/receive`, `/stock/issue` (borrow checkbox per line) · `/stock/return`
(pick a person, see their outstanding borrows) · `/stock/documents` (filter,
edit, print, delete, bulk delete) · `/stock/documents/{id}/print` (A4 form, at
least 12 rows, 3 signature blocks; an issue form auto-opens print after saving)
· `/stock/reports/stock` and `/stock/reports/spare-part` (with images) — both
print via `window.print()` with a green-header table · `/stock/master`.

Printing uses `.print-only` / `.screen-only` in `app.css` plus a standalone
`static/stock_print.css` for the document forms. Thai dates come from the
`thdate` Jinja filter (Buddhist year).

### Gotchas

- `flash()` appends `kind=` to the redirect URL — a page query param must never
  be named `kind` (that's why `/stock/master` uses `?tab=`).
- `{% set %}` inside `{% block content %}` is not visible in `{% block scripts %}`;
  read `form_values` directly there.
- Dashboard usage and `/reports/consumables` count `movement == 'out'` only —
  receives and returns are not "usage".

**Tested**: end-to-end `TestClient` run against a temp SQLite DB (items CRUD +
image + duplicate code, receive, issue with borrow, insufficient-stock
rejection, return + over-return rejection, editing documents re-applies stock,
blocked delete of an issue with returns, bulk delete restoring stock, master
rename/disable, company name on print, every pre-existing page still 200) —
0 failures. Desktop, print, and 390px mobile screenshots checked in headless
Chrome against a seeded demo DB. **Not tested**: a real Postgres/MySQL boot of
`_ensure_columns()` against the production schema — confirm on deploy.

## Narrowed to IT-equipment issue / loan / return (2026-10-23) — supersedes parts of the section above

Explicit user decision, after seeing the factory-style build above: the stock
module is only for staff taking IT equipment (mice, keyboards) and borrowing
equipment that comes back (monitors). Everything factory-oriented from the
reference screenshots was removed, not hidden:

- **Columns removed from `Consumable`**: `section`, `part_no`, `spare_part`,
  `tool_life` (and their forms, filters, table columns, Excel headers, print
  columns). Existing DBs keep the columns; the model just stops using them.
- **`StockMasterKind` is now only `category` + `unit`.** Section / Spare Part /
  Tool Life master rows left in an existing DB are ignored. Default categories
  dropped "อะไหล่เครื่องจักร" and added "จอมอนิเตอร์".
- **`/stock/reports/spare-part` is deleted** (404). The dashboard's
  "by Spare Part" chart became "คงเหลือแยกตามหมวดหมู่".
- **Borrow vs issue is set on the item, not per line**: new
  `Consumable.requires_return` ("ต้องคืน (ยืม-คืน)" switch on the item form,
  `requires_return` column in Excel). `stock_service._build_lines()` sets
  `ConsumableIssue.is_borrow = item.requires_return` for OUT documents; the
  per-line "ยืม" checkbox on `/stock/issue` is gone (the form shows a
  read-only "ยืม-คืน / เบิกใช้" note instead). Old lines keep whatever
  `is_borrow` they were saved with.
- **Wording**: "สินค้า" → "อุปกรณ์ / อุปกรณ์ไอที" everywhere;
  "รายงาน Stock สินค้า" → **"Stock คงคลัง"** (`/stock/reports/stock`, now with
  an "อยู่ระหว่างยืม" column); "ค้างคืน" → **"อยู่ระหว่างยืม"**; Control Code /
  Part Name / Safety Stock / ACTIVE → รหัส / ชื่ออุปกรณ์ / จำนวนขั้นต่ำ /
  ใช้งานอยู่. Sidebar group "งานสต็อก" → "เบิก-ยืมอุปกรณ์ไอที".
- The person field stays pick-from-list **or** free text (user's choice).
- **Tested**: the E2E TestClient run (updated for these fields, including the
  borrow flag following `requires_return`, the deleted report returning 404,
  and no "สินค้า"/"Spare Part"/"ค้างคืน" text on the pages) — 0 failures;
  screenshots of items, issue form, Stock คงคลัง and dashboard checked.
