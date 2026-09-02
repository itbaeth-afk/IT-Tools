"""AI Mode business logic — sits on top of `ai_providers.py` the same way
`assignment.py` sits on top of `telegram_bot.py`: this module owns "what we
do with the result in our DB", the provider module only owns "how to talk
to the external API".

Embeddings are stored as JSON text in `ticket_knowledge.embedding` and
similar-case search ranks candidates by cosine similarity computed in
Python — MySQL 8.4 has no native vector type, and the corpus here is small
(dozens–hundreds of rows), so an in-process scan is more than fast enough
and keeps the feature engine-agnostic.
"""
from __future__ import annotations

import json
import logging
import math

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import ai_providers, runtime_config
from .models import KnowledgeImportBatch, KnowledgeSource, Ticket, TicketKnowledge, TicketResultOption

log = logging.getLogger("uvicorn.error")

_CHUNK_SIZE = 50


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity of two equal-length vectors. Returns 0.0 for a
    zero/empty vector or a length mismatch (never raises)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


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
def search_similar(db: Session, query_text: str, limit: int = 5) -> list[dict]:
    """Returns [] (never raises) whenever AI Mode isn't usable — the caller
    (the ticket_new similar-cases panel) should treat an empty list as
    "nothing to show", not as an error state.

    Loads every active knowledge row embedded by the currently-active
    provider, then ranks them by cosine similarity to the query vector in
    Python (MySQL has no vector operator to do this in SQL)."""
    query_text = (query_text or "").strip()
    if not query_text:
        return []
    provider_cfg = runtime_config.ai_active_provider_config(db)
    if not provider_cfg:
        return []

    try:
        qvec = ai_providers.embed_texts(
            provider_cfg["provider"], provider_cfg["key"], provider_cfg["embed_model"],
            [query_text], timeout=8.0,
        )[0]
    except ai_providers.AiProviderError:
        log.exception("ai similar-case search: embedding query failed")
        return []

    rows = db.execute(
        text(
            "SELECT k.id, k.source, k.source_ticket_id, t.code AS ticket_code, "
            "       COALESCE(t.resolved_at, t.created_at) AS case_date, "
            "       k.problem_text, k.solution_text, k.embedding "
            "FROM ticket_knowledge k "
            "LEFT JOIN tickets t ON t.id = k.source_ticket_id "
            "WHERE k.is_active = true AND k.embedding IS NOT NULL "
            "      AND k.embedding_provider = :provider"
        ),
        {"provider": provider_cfg["provider"]},
    ).mappings().all()

    scored = []
    for r in rows:
        try:
            emb = json.loads(r["embedding"])
        except (TypeError, ValueError):
            continue
        scored.append((_cosine(qvec, emb), r))
    scored.sort(key=lambda pair: pair[0], reverse=True)

    out = []
    for similarity, r in scored[:limit]:
        d = dict(r)
        d.pop("embedding", None)
        d["similarity"] = similarity
        out.append(d)
    return out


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
