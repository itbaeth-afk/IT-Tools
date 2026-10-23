# AI Mode knowledge base

> Split out of `CLAUDE.md` on 2026-10-23, content unchanged. A quoted
> section name like "see X" refers to a `## X` heading in one of the
> files in this folder; find it with `grep -rn "## X" docs/dev-notes`.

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
