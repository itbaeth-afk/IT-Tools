"""AI Mode business logic — sits on top of `ai_providers.py` the same way
`assignment.py` sits on top of `telegram_bot.py`: this module owns "what we
do with the result in our DB", the provider module only owns "how to talk
to the external API".

The `ticket_knowledge.embedding` column is deliberately not part of the ORM
model (see `models.TicketKnowledge`'s docstring) — every read/write of it
goes through raw SQL here, which is also where the Postgres-only guard
lives (mirrors `/settings/backup-database`'s existing guard in web.py).
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import ai_providers, runtime_config
from .config import get_settings
from .models import KnowledgeImportBatch, KnowledgeSource, Ticket, TicketKnowledge, TicketResult

log = logging.getLogger("uvicorn.error")

_CHUNK_SIZE = 50


def is_postgres() -> bool:
    return get_settings().database_url.startswith("postgresql")


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


def _chunks(items: list, size: int) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]


# === indexing a resolved ticket ==============================================
def index_resolved_ticket(db: Session, ticket: Ticket) -> None:
    """Call after a ticket transitions to DONE with real IATF content.
    No-ops silently (not an error) whenever AI Mode is off/unconfigured or
    the DB isn't Postgres — that's the expected steady state for most
    installs. Duplicates are excluded: they have no independent root_cause/
    preventive_action (see TicketResult.DUPLICATE), so there's nothing
    useful to index. Upserts by source_ticket_id so re-resolving a ticket
    never accumulates duplicate knowledge rows."""
    if ticket.result == TicketResult.DUPLICATE:
        return
    if not is_postgres():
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
def search_similar(db: Session, query_text: str, limit: int = 5) -> list[dict]:
    """Returns [] (never raises) whenever AI Mode isn't usable — the caller
    (the ticket_new similar-cases panel) should treat an empty list as
    "nothing to show", not as an error state."""
    query_text = (query_text or "").strip()
    if not query_text or not is_postgres():
        return []
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        return []

    try:
        vector = ai_providers.embed_texts(
            provider_cfg["provider"], provider_cfg["key"], provider_cfg["embed_model"],
            [query_text], timeout=8.0,
        )[0]
    except ai_providers.AiProviderError:
        log.exception("ai similar-case search: embedding query failed")
        return []

    rows = db.execute(
        text(
            "SELECT k.id, k.source, k.source_ticket_id, t.code AS ticket_code, "
            "       k.problem_text, k.solution_text, "
            "       1 - (k.embedding <=> CAST(:qvec AS vector)) AS similarity "
            "FROM ticket_knowledge k "
            "LEFT JOIN tickets t ON t.id = k.source_ticket_id "
            "WHERE k.is_active AND k.embedding IS NOT NULL "
            "      AND k.embedding_provider = :provider "
            "ORDER BY k.embedding <=> CAST(:qvec AS vector) "
            "LIMIT :limit"
        ),
        {"qvec": _vector_literal(vector), "provider": provider_cfg["provider"], "limit": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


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
