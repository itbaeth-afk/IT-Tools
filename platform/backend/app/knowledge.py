"""AI Mode business logic — sits on top of `ai_providers.py` the same way
`assignment.py` sits on top of `telegram_bot.py`: this module owns "what we
do with the result in our DB", the provider module only owns "how to talk
to the external API".

`ticket_knowledge.embedding` is a real pgvector column (Postgres only --
see CLAUDE.md "Database dialect support" and "AI Mode knowledge base" for
why AI Mode is gated off entirely on the MySQL rollback path and the
SQLite dev DB, both of which fall back to a plain `Text` column that
nothing in this module ever reads/writes in practice). Similar-case
search pre-filters candidates in SQL (by asset type, then category, then
the whole corpus -- see `search_similar()`) and ranks each tier's rows in
the SQL itself via pgvector's `<=>` cosine-distance operator, so ranking
never pulls a tier's full candidate set into Python at all -- matters
once the corpus grows past a handful of rows, not just the "small demo
dataset" case.
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import ai_providers, runtime_config
from .models import KnowledgeImportBatch, KnowledgeSource, Ticket, TicketKnowledge, TicketResultOption

log = logging.getLogger("uvicorn.error")

_CHUNK_SIZE = 50


def _vector_literal(vector: list[float]) -> str:
    """pgvector's plain-text input format -- `[0.1,0.2,-0.3]`, no
    whitespace. Used to bind a query/embedding vector into raw SQL via
    `CAST(:vec AS vector)`, since this module talks to the DB through
    `text()` rather than the ORM (the ORM's own `Vector` bind processor
    only kicks in for values assigned through the ORM, never for a raw
    SQL bind parameter)."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def _chunks(items: list, size: int) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]


# === indexing a resolved ticket ==============================================
def index_resolved_ticket(db: Session, ticket: Ticket) -> None:
    """Call after a ticket transitions to DONE with real IATF content.
    No-ops silently (not an error) whenever AI Mode is off/unconfigured —
    that's the expected steady state for most installs. Excluded whenever
    the ticket's own TicketResultOption row has `include_in_ai=False`
    (built-in default: "งานซ้ำ" — no independent root_cause/preventive_action,
    so there's nothing useful to index; admin-configurable per option
    otherwise). A `Ticket.result` with no matching option row at all (a
    legacy pre-table value) defaults to included, same as before this
    table existed. Upserts by source_ticket_id so re-resolving a ticket
    never accumulates duplicate knowledge rows."""
    option = db.query(TicketResultOption).filter(TicketResultOption.value == ticket.result).first()
    if option and not option.include_in_ai:
        return
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        return

    problem_text = (ticket.description or "").strip()
    solution_parts = [p for p in (ticket.root_cause, ticket.preventive_action, ticket.resolution) if p]
    solution_text = "\n".join(solution_parts).strip()
    if not problem_text or not solution_text:
        return

    db.query(TicketKnowledge).filter(
        TicketKnowledge.source == KnowledgeSource.TICKET,
        TicketKnowledge.source_ticket_id == ticket.id,
    ).delete(synchronize_session=False)

    row = TicketKnowledge(
        source=KnowledgeSource.TICKET,
        source_ticket_id=ticket.id,
        problem_text=problem_text,
        solution_text=solution_text,
        category=ticket.category,
        department=ticket.department,
        asset_type=ticket.asset.asset_type if ticket.asset else None,
    )
    db.add(row)
    db.flush()  # need row.id before writing the embedding

    vector = ai_providers.embed_texts(
        provider_cfg["provider"], provider_cfg["key"], provider_cfg["embed_model"],
        [f"{problem_text}\n{solution_text}"], timeout=15.0,
    )[0]
    _write_embedding(db, row.id, vector, provider_cfg["provider"], provider_cfg["embed_model"])
    db.commit()


def _write_embedding(db: Session, knowledge_id: int, vector: list[float],
                     provider: str, model: str) -> None:
    db.execute(
        text(
            "UPDATE ticket_knowledge SET embedding = CAST(:vec AS vector), "
            "embedding_provider = :provider, embedding_model = :model, "
            "embedding_dim = :dim WHERE id = :id"
        ),
        {"vec": _vector_literal(vector), "provider": provider, "model": model,
         "dim": len(vector), "id": knowledge_id},
    )


# === similar-case search ======================================================
# Below this cosine score, a "match" is noise, not a real similar case --
# found in production: with a thin corpus, the code used to always show
# the best-of-what-exists even when nothing was actually related (a WiFi
# ticket "matching" a dead-notebook ticket at 64%). Cosine similarity for
# genuinely related short Thai IT-ticket text pairs from either supported
# provider's embedding model runs well above this in practice; unrelated
# pairs commonly land in the 0.3-0.6 band. A starting heuristic, not a
# provider-calibrated constant -- revisit if real usage shows it's off.
#
# Per-tier, not one global floor (real production report, 2026-09-10): a
# ticket with no linked Asset (its `asset_type` is unknown -- common for a
# bot-created ticket whose device is only a free-typed string in the
# description, never parsed into a structured field, see TicketKnowledge
# .asset_type's own docstring) skips tier "device" entirely and lands
# straight in tier "category" -- and "category" is coarse enough (only
# hardware/software/network/other) that a notebook-won't-power-on ticket
# and a printer-low-ink ticket both count as "hardware" and get ranked
# against each other by raw text similarity alone, with nothing else
# distinguishing "different equipment entirely" from "the same case". A
# real instance scored 64% -- comfortably above the flat 0.55 floor below
# -- despite the two tickets having nothing to do with each other. Tier
# "device" is a genuinely trustworthy scope (an equality match on a real
# `Asset.asset_type` never lies), so it keeps the original, more lenient
# floor; the wider, structurally-unscoped tiers demand a noticeably
# closer semantic match before a result is allowed through at all.
_MIN_SIMILARITY = 0.55
_MIN_SIMILARITY_BY_TIER = {
    "device": _MIN_SIMILARITY,
    "category": 0.70,
    "all": 0.75,
}
# If the tightest tier (same asset_type) doesn't turn up at least this many
# candidate rows, widen to the next tier -- see the 3-tier design note on
# search_similar() below.
_MIN_TIER_CANDIDATES = 5

_CANDIDATE_SQL = (
    "SELECT k.id, k.source, k.source_ticket_id, t.code AS ticket_code, "
    "       COALESCE(t.resolved_at, t.created_at) AS case_date, "
    "       k.problem_text, k.solution_text, "
    "       1 - (k.embedding <=> CAST(:qvec AS vector)) AS similarity "
    "FROM ticket_knowledge k "
    "LEFT JOIN tickets t ON t.id = k.source_ticket_id "
    "WHERE k.is_active = true AND k.embedding IS NOT NULL "
    "      AND k.embedding_provider = :provider"
)


def _fetch_candidates(db: Session, provider: str, qvec_literal: str, fetch_n: int,
                       extra_where: str, params: dict, exclude_ticket_id: int | None = None) -> list:
    """Ranks in SQL (`ORDER BY ... <=> ...`) and returns only the top
    `fetch_n` rows for this tier -- `fetch_n` is always >=
    `_MIN_TIER_CANDIDATES`, so the returned row count still correctly
    reflects "does this tier have enough candidates to stop widening"
    (see `search_similar()`'s tier-widening comment) without ever pulling
    a tier's full row count into Python.

    `exclude_ticket_id` drops the ticket currently being viewed out of
    its own candidate set -- see `search_similar()`'s own docstring for
    why a resolved ticket's similar-cases panel must never suggest
    itself. `k.source_ticket_id IS NULL` is kept true (never excluded) so
    this can't accidentally drop an Excel-imported legacy case, which has
    no source ticket to compare against at all."""
    sql = _CANDIDATE_SQL + (f" AND {extra_where}" if extra_where else "")
    if exclude_ticket_id is not None:
        sql += " AND (k.source_ticket_id IS NULL OR k.source_ticket_id != :exclude_ticket_id)"
        params = {**params, "exclude_ticket_id": exclude_ticket_id}
    sql += " ORDER BY k.embedding <=> CAST(:qvec AS vector) LIMIT :fetch_n"
    return db.execute(
        text(sql), {"provider": provider, "qvec": qvec_literal, "fetch_n": fetch_n, **params}
    ).mappings().all()


def search_similar(db: Session, query_text: str, limit: int = 30,
                    asset_type: str | None = None, category: str | None = None,
                    exclude_ticket_id: int | None = None) -> dict:
    """Returns `{"results": [], "tier": None}` (never raises) whenever AI
    Mode isn't usable or nothing clears that tier's floor in
    `_MIN_SIMILARITY_BY_TIER` -- the caller should treat an empty `results`
    list as "nothing to show", not an error state.

    Ranks by cosine similarity to the query vector via pgvector's `<=>`
    operator, computed in SQL (not Python) -- but only across a
    **pre-filtered SQL candidate set**, not the whole corpus, via 3
    progressively wider tiers (skipped when `asset_type`/`category` are
    None, e.g. a manually-typed search with no ticket context to scope
    from):
      1. same `asset_type` (e.g. "Printer") -- the tightest, most
         relevant tier, since two tickets about different equipment are
         essentially never "the same case" no matter how similar their
         wording reads. Only reachable when the caller actually has an
         `asset_type` to scope by -- a ticket with no linked `Asset` (a
         bot-created ticket whose device is only free-typed text) has
         none, and skips straight to tier 2.
      2. same `category` (e.g. "hardware") -- falls back here whenever
         tier 1 didn't reach `_MIN_TIER_CANDIDATES` rows, *or* wasn't
         attempted at all (no `asset_type` given). Coarse: "hardware"
         covers every kind of equipment, so this tier alone cannot tell a
         notebook ticket apart from a printer ticket -- only the stricter
         floor in `_MIN_SIMILARITY_BY_TIER` keeps an unrelated case out.
      3. the whole corpus (for this embedding provider) -- last resort,
         no scoping signal at all, strictest floor of the three.
    This keeps the DB fast at real scale (only ever ranks+returns one
    tier's top rows via `ORDER BY ... LIMIT`, not every row ever indexed)
    and, via the per-tier floor, keeps a tier's inherent looseness from
    turning into a shown-as-if-relevant false positive (real production
    report, 2026-09-10: a printer "หมึกใกล้จะหมด" case scored 64% against
    a notebook "เปิดไม่ติด" ticket that had no linked asset -- both landed
    in tier "category" together with nothing else to tell them apart).

    `exclude_ticket_id`, when given, drops that ticket's own indexed
    knowledge row from every tier -- without this, a technician viewing
    an already-resolved ticket's own detail page would see that same
    ticket listed as a "similar case" to itself (real production report:
    the panel auto-fetches using the ticket's own `description`, which
    is always going to rank as one of the closest matches to its own
    indexed row). Note this indexed row was embedded from
    `description + "\n" + solution text` (see `index_resolved_ticket()`),
    not `description` alone -- so even before this exclusion, a
    self-match could never have scored a literal 100%, since the query
    and the indexed vector were never embedding the exact same text to
    begin with. That's expected embedding behavior, not a bug; excluding
    the self-match entirely is the actual fix."""
    query_text = (query_text or "").strip()
    if not query_text:
        return {"results": [], "tier": None}
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        return {"results": [], "tier": None}

    try:
        qvec = ai_providers.embed_texts(
            provider_cfg["provider"], provider_cfg["key"], provider_cfg["embed_model"],
            [query_text], timeout=8.0,
        )[0]
    except ai_providers.AiProviderError:
        log.exception("ai similar-case search: embedding query failed")
        return {"results": [], "tier": None}

    provider = provider_cfg["provider"]
    qvec_literal = _vector_literal(qvec)
    fetch_n = max(limit, _MIN_TIER_CANDIDATES)
    rows: list = []
    tier: str | None = None
    if asset_type:
        rows = _fetch_candidates(db, provider, qvec_literal, fetch_n,
                                  "k.asset_type = :asset_type", {"asset_type": asset_type},
                                  exclude_ticket_id)
        tier = "device"
    if len(rows) < _MIN_TIER_CANDIDATES and category:
        rows = _fetch_candidates(db, provider, qvec_literal, fetch_n,
                                  "k.category = :category", {"category": category},
                                  exclude_ticket_id)
        tier = "category"
    if len(rows) < _MIN_TIER_CANDIDATES:
        rows = _fetch_candidates(db, provider, qvec_literal, fetch_n, "", {}, exclude_ticket_id)
        tier = "all"

    # The floor depends on which tier actually supplied these rows -- a
    # "device" match is already scoped by a real Asset.asset_type equality
    # check, so it keeps the original, more lenient floor; "category"/"all"
    # have no such structural guarantee (unrelated equipment can share a
    # category, or share nothing at all), so they demand a closer match
    # before a result is shown at all. See _MIN_SIMILARITY_BY_TIER above.
    min_similarity = _MIN_SIMILARITY_BY_TIER.get(tier, _MIN_SIMILARITY_BY_TIER["all"])
    out = []
    for r in rows:
        similarity = float(r["similarity"])
        if similarity < min_similarity:
            break  # rows are already ordered by distance ascending (= similarity descending)
        if len(out) >= limit:
            break
        d = dict(r)
        d["similarity"] = similarity
        out.append(d)
    return {"results": out, "tier": tier if out else None}


# === Excel import ==============================================================
def commit_import(
    db: Session, filename: str, imported_by: str,
    mapping: dict[str, int | None], rows: list[list],
) -> dict:
    """Embeds and inserts every row in one all-or-nothing pass: if any
    batch's embedding call fails, nothing is written (no partial import).
    `mapping` values are column indices into each row in `rows`, already
    confirmed by the admin on the preview page — never the AI's raw guess
    directly."""
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        raise ai_providers.AiProviderError("ยังไม่ได้ตั้งค่า AI Mode หรือยังไม่ได้เปิดใช้งาน")

    problem_idx = mapping.get("problem")
    solution_idx = mapping.get("solution")
    category_idx = mapping.get("category")
    department_idx = mapping.get("department")
    asset_type_idx = mapping.get("asset_type")
    if problem_idx is None or solution_idx is None:
        raise ai_providers.AiProviderError("กรุณาเลือกคอลัมน์ 'ปัญหา' และ 'วิธีแก้' ให้ครบ")

    def cell(row, idx):
        if idx is None or idx >= len(row) or row[idx] is None:
            return ""
        return str(row[idx]).strip()

    parsed = []
    skipped = 0
    for row in rows:
        problem = cell(row, problem_idx)
        solution = cell(row, solution_idx)
        if not problem or not solution:
            skipped += 1
            continue
        parsed.append({
            "problem": problem, "solution": solution,
            "category": cell(row, category_idx) or None,
            "department": cell(row, department_idx) or None,
            # Free text as typed in the source file, same as category/
            # department above -- no enforced AssetType vocabulary, so an
            # org whose sheet doesn't spell it exactly like a linked
            # Asset.asset_type (e.g. "เครื่องพิมพ์" vs "Printer") just
            # won't equality-match the tight device-type search tier;
            # falls through to the category/full-corpus tiers instead,
            # same as any other row with no asset_type at all.
            "asset_type": cell(row, asset_type_idx) or None,
        })
    if not parsed:
        raise ai_providers.AiProviderError("ไม่พบแถวที่มีทั้งข้อมูลปัญหาและวิธีแก้")

    combined_texts = [f"{p['problem']}\n{p['solution']}" for p in parsed]
    vectors: list[list[float]] = []
    for chunk in _chunks(combined_texts, _CHUNK_SIZE):
        vectors.extend(ai_providers.embed_texts(
            provider_cfg["provider"], provider_cfg["key"], provider_cfg["embed_model"],
            chunk, timeout=60.0,
        ))

    batch = KnowledgeImportBatch(
        filename=filename, imported_by=imported_by, row_count=len(parsed),
        column_mapping=str(mapping),
    )
    db.add(batch)
    db.flush()

    knowledge_rows = [
        TicketKnowledge(
            source=KnowledgeSource.IMPORT, import_batch_id=batch.id,
            problem_text=p["problem"], solution_text=p["solution"],
            category=p["category"], department=p["department"],
            asset_type=p["asset_type"],
        )
        for p in parsed
    ]
    db.add_all(knowledge_rows)
    db.flush()

    for row, vector in zip(knowledge_rows, vectors):
        _write_embedding(db, row.id, vector, provider_cfg["provider"], provider_cfg["embed_model"])

    db.commit()
    return {"created": len(parsed), "skipped": skipped, "batch_id": batch.id}


# === reindex (after switching provider, or backfilling rows with no vector) ===
def reindex_all(db: Session) -> dict:
    """Recomputes embeddings for every active knowledge row using whichever
    provider is currently configured. Needed after switching the active
    provider — vectors from different providers/models aren't comparable
    even at the same dimension, and `search_similar()` already filters by
    `embedding_provider` to avoid mixing them, so rows embedded under a
    stale provider are silently excluded from search until re-indexed."""
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        raise ai_providers.AiProviderError("ยังไม่ได้ตั้งค่า AI Mode หรือยังไม่ได้เปิดใช้งาน")

    rows = db.query(TicketKnowledge).filter(TicketKnowledge.is_active == True).all()  # noqa: E712
    if not rows:
        return {"count": 0}

    texts_by_id = {r.id: f"{r.problem_text}\n{r.solution_text}" for r in rows}
    ids = list(texts_by_id.keys())
    texts = [texts_by_id[i] for i in ids]

    done = 0
    for id_chunk, text_chunk in zip(_chunks(ids, _CHUNK_SIZE), _chunks(texts, _CHUNK_SIZE)):
        vectors = ai_providers.embed_texts(
            provider_cfg["provider"], provider_cfg["key"], provider_cfg["embed_model"],
            text_chunk, timeout=60.0,
        )
        for row_id, vector in zip(id_chunk, vectors):
            _write_embedding(db, row_id, vector, provider_cfg["provider"], provider_cfg["embed_model"])
        done += len(id_chunk)
    db.commit()
    return {"count": done}
