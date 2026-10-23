# Print Template Designer

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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
