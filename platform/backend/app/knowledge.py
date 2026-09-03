"""AI Mode business logic — sits on top of `ai_providers.py` the same way
`assignment.py` sits on top of `telegram_bot.py`: this module owns "what we
do with the result in our DB", the provider module only owns "how to talk
to the external API".

Embeddings are stored as JSON text in `ticket_knowledge.embedding` --
MySQL 8.4 has no native vector type, so this stays engine-agnostic rather
than reaching for pgvector (which would also break the documented MySQL
rollback path -- see CLAUDE.md "Database dialect support"). Similar-case
search pre-filters candidates in SQL (by asset type, then category, then
the whole corpus -- see `search_similar()`) and only ranks that one
tier's rows by cosine similarity, vectorized with numpy rather than a
per-row Python loop -- both matter once the corpus grows past a handful
of rows, not just the "small demo dataset" case.
"""
from __future__ import annotations

import json
import logging

import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import ai_providers, runtime_config
from .models import KnowledgeImportBatch, KnowledgeSource, Ticket, TicketKnowledge, TicketResultOption

log = logging.getLogger("uvicorn.error")

_CHUNK_SIZE = 50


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
            "UPDATE ticket_knowledge SET embedding = :vec, "
            "embedding_provider = :provider, embedding_model = :model, "
            "embedding_dim = :dim WHERE id = :id"
        ),
        {"vec": json.dumps(vector), "provider": provider, "model": model,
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
_MIN_SIMILARITY = 0.55
# If the tightest tier (same asset_type) doesn't turn up at least this many
# candidate rows, widen to the next tier -- see the 3-tier design note on
# search_similar() below.
_MIN_TIER_CANDIDATES = 5

_CANDIDATE_SQL = (
    "SELECT k.id, k.source, k.source_ticket_id, t.code AS ticket_code, "
    "       COALESCE(t.resolved_at, t.created_at) AS case_date, "
    "       k.problem_text, k.solution_text, k.embedding "
    "FROM ticket_knowledge k "
    "LEFT JOIN tickets t ON t.id = k.source_ticket_id "
    "WHERE k.is_active = true AND k.embedding IS NOT NULL "
    "      AND k.embedding_provider = :provider"
)


def _fetch_candidates(db: Session, provider: str, extra_where: str, params: dict) -> list:
    sql = _CANDIDATE_SQL + (f" AND {extra_where}" if extra_where else "")
    return db.execute(text(sql), {"provider": provider, **params}).mappings().all()


def search_similar(db: Session, query_text: str, limit: int = 30,
                    asset_type: str | None = None, category: str | None = None) -> dict:
    """Returns `{"results": [], "tier": None}` (never raises) whenever AI
    Mode isn't usable or nothing clears `_MIN_SIMILARITY` -- the caller
    should treat an empty `results` list as "nothing to show", not an
    error state.

    Ranks by cosine similarity to the query vector, computed in Python
    with numpy (MySQL has no vector operator to do this in SQL) -- but
    only across a **pre-filtered SQL candidate set**, not the whole
    corpus, via 3 progressively wider tiers (skipped when `asset_type`/
    `category` are None, e.g. a manually-typed search with no ticket
    context to scope from):
      1. same `asset_type` (e.g. "Printer") -- the tightest, most
         relevant tier, since two tickets about different equipment are
         essentially never "the same case" no matter how similar their
         wording reads.
      2. same `category` (e.g. "hardware") -- falls back here only if
         tier 1 didn't reach `_MIN_TIER_CANDIDATES` rows.
      3. the whole corpus (for this embedding provider) -- last resort.
    This both fixes relevance (never compares a printer ticket against a
    notebook ticket when enough printer cases exist) and keeps this fast
    at real scale (ranking only ever runs over one tier's row count, not
    every row ever indexed)."""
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
    rows: list = []
    tier: str | None = None
    if asset_type:
        rows = _fetch_candidates(db, provider, "k.asset_type = :asset_type", {"asset_type": asset_type})
        tier = "device"
    if len(rows) < _MIN_TIER_CANDIDATES and category:
        rows = _fetch_candidates(db, provider, "k.category = :category", {"category": category})
        tier = "category"
    if len(rows) < _MIN_TIER_CANDIDATES:
        rows = _fetch_candidates(db, provider, "", {})
        tier = "all"

    scored = _rank_by_similarity(qvec, rows)
    out = []
    for similarity, r in scored:
        if similarity < _MIN_SIMILARITY:
            break  # scored is sorted descending -- everything after this is worse
        if len(out) >= limit:
            break
        d = dict(r)
        d.pop("embedding", None)
        d["similarity"] = similarity
        out.append(d)
    return {"results": out, "tier": tier if out else None}


def _rank_by_similarity(qvec: list[float], rows: list) -> list[tuple[float, dict]]:
    """Cosine-ranks `rows` against `qvec`, descending. Vectorized with
    numpy (one matrix multiply against every candidate at once) instead of
    a per-row Python loop -- matters once a tier's candidate set reaches
    into the thousands; a plain Python loop over that many ~768-dim
    vectors is the actual bottleneck at real scale, not the SQL query
    that gathered them."""
    parsed: list[tuple[dict, list[float]]] = []
    for r in rows:
        try:
            emb = json.loads(r["embedding"])
        except (TypeError, ValueError):
            continue
        if emb:
            parsed.append((r, emb))
    if not parsed:
        return []

    q = np.array(qvec, dtype=np.float64)
    q_norm = np.linalg.norm(q)
    if q_norm == 0.0:
        return []
    matrix = np.array([emb for _r, emb in parsed], dtype=np.float64)
    row_norms = np.linalg.norm(matrix, axis=1)
    # Rows with a mismatched embedding length (shouldn't happen within one
    # provider/model, but never trust stored data blindly) would break the
    # matrix multiply -- guarded upstream by only ever comparing same-
    # dimension vectors from the same provider (`embedding_provider`
    # filter in `_CANDIDATE_SQL`), so every row here is already uniform.
    with np.errstate(invalid="ignore", divide="ignore"):
        sims = (matrix @ q) / (row_norms * q_norm)
    sims = np.nan_to_num(sims, nan=0.0)

    scored = [(float(sims[i]), parsed[i][0]) for i in range(len(parsed))]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored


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
