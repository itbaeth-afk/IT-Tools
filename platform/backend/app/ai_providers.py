"""AI Mode provider calls — Gemini and OpenAI only.

Claude and Kimi are deliberately not wired in here: neither exposes a
public embedding API, and AI Mode's similarity search is embedding-based,
so only providers that can embed text are useful as the "active provider".
The same active provider also handles the one chat-completion job AI Mode
needs (guessing an Excel import's column mapping) — both APIs support
plain chat completions too, so there's no need for a second provider slot.

Every call is synchronous (this app has no task queue; routes are plain
`def` and run in FastAPI's threadpool, same style as the rest of the
codebase) and wrapped in try/except at the call site in `knowledge.py` —
this module raises `AiProviderError` on any failure and never swallows
one itself, so callers can choose to ignore it (fire-and-forget indexing)
or surface it (interactive search, import).
"""
from __future__ import annotations

import json
import re

import httpx

EMBED_DIM = 768  # standardized across both providers so vectors are comparable

_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
_OPENAI_BASE = "https://api.openai.com/v1"


class AiProviderError(Exception):
    """Raised on any failure talking to an AI provider (bad key, timeout,
    unexpected response shape, wrong embedding dimensionality, ...)."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AiProviderError(message)


# === embeddings ==============================================================
def embed_texts(
    provider: str, api_key: str, model_id: str, texts: list[str],
    timeout: float = 8.0,
) -> list[list[float]]:
    """Returns one embedding vector per input text, in order. Every vector
    is validated to have exactly EMBED_DIM values before returning."""
    _require(bool(texts), "ไม่มีข้อความให้แปลงเป็น embedding")
    if provider == "gemini":
        vectors = _embed_gemini(api_key, model_id, texts, timeout)
    elif provider == "openai":
        vectors = _embed_openai(api_key, model_id, texts, timeout)
    else:
        raise AiProviderError(f"ไม่รู้จักผู้ให้บริการ AI: {provider}")
    for v in vectors:
        _require(len(v) == EMBED_DIM,
                 f"โมเดล embedding คืนค่ามิติ {len(v)} ตัว (ต้องการ {EMBED_DIM}) — "
                 f"ลองเปลี่ยนชื่อโมเดลใน Settings")
    return vectors


def _embed_gemini(api_key: str, model_id: str, texts: list[str], timeout: float) -> list[list[float]]:
    url = f"{_GEMINI_BASE}/models/{model_id}:batchEmbedContents?key={api_key}"
    body = {
        "requests": [
            {
                "model": f"models/{model_id}",
                "content": {"parts": [{"text": t}]},
                "outputDimensionality": EMBED_DIM,
            }
            for t in texts
        ]
    }
    try:
        resp = httpx.post(url, json=body, timeout=timeout)
    except httpx.HTTPError as e:
        raise AiProviderError(f"เชื่อมต่อ Gemini ไม่สำเร็จ: {e}") from e
    _require(resp.status_code == 200, f"Gemini ตอบกลับผิดพลาด ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    embeddings = data.get("embeddings")
    _require(isinstance(embeddings, list) and len(embeddings) == len(texts),
             "Gemini ตอบกลับรูปแบบไม่ถูกต้อง")
    return [e["values"] for e in embeddings]


def _embed_openai(api_key: str, model_id: str, texts: list[str], timeout: float) -> list[list[float]]:
    url = f"{_OPENAI_BASE}/embeddings"
    headers = {"Authorization": f"Bearer {api_key}"}
    body = {"model": model_id, "input": texts, "dimensions": EMBED_DIM}
    try:
        resp = httpx.post(url, json=body, headers=headers, timeout=timeout)
    except httpx.HTTPError as e:
        raise AiProviderError(f"เชื่อมต่อ OpenAI ไม่สำเร็จ: {e}") from e
    _require(resp.status_code == 200, f"OpenAI ตอบกลับผิดพลาด ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    rows = data.get("data")
    _require(isinstance(rows, list) and len(rows) == len(texts),
             "OpenAI ตอบกลับรูปแบบไม่ถูกต้อง")
    # OpenAI's `data` isn't guaranteed to preserve input order — sort by
    # the `index` field it returns alongside each embedding.
    rows = sorted(rows, key=lambda r: r.get("index", 0))
    return [r["embedding"] for r in rows]


# === list available models ==================================================
def list_models(provider: str, api_key: str, timeout: float = 10.0) -> dict[str, list[str]]:
    """Ask the provider which models the key can use, split into
    {"embed": [...], "chat": [...]}. Lets the Settings UI offer real model
    ids as a pick-list instead of a free-text field (no more typos), and
    doubles as an API-key check (a bad key fails here). Raises
    AiProviderError on any failure."""
    _require(bool(api_key), "ไม่มี API key")
    if provider == "gemini":
        return _list_models_gemini(api_key, timeout)
    if provider == "openai":
        return _list_models_openai(api_key, timeout)
    raise AiProviderError(f"ไม่รู้จักผู้ให้บริการ AI: {provider}")


def _list_models_gemini(api_key: str, timeout: float) -> dict[str, list[str]]:
    url = f"{_GEMINI_BASE}/models?key={api_key}&pageSize=1000"
    try:
        resp = httpx.get(url, timeout=timeout)
    except httpx.HTTPError as e:
        raise AiProviderError(f"เชื่อมต่อ Gemini ไม่สำเร็จ: {e}") from e
    _require(resp.status_code == 200, f"Gemini ตอบกลับผิดพลาด ({resp.status_code}): {resp.text[:300]}")
    embed, chat = [], []
    for m in resp.json().get("models", []):
        name = (m.get("name") or "").removeprefix("models/")
        methods = m.get("supportedGenerationMethods") or []
        if "embedContent" in methods or "batchEmbedContents" in methods:
            embed.append(name)
        if "generateContent" in methods:
            chat.append(name)
    # Gemini's list API has no creation date; reverse the name sort so higher
    # version numbers (e.g. gemini-2.5 before 1.5, embedding-004 before 003)
    # surface first — a best-effort "newest first".
    return {"embed": sorted(set(embed), reverse=True), "chat": sorted(set(chat), reverse=True)}


def _list_models_openai(api_key: str, timeout: float) -> dict[str, list[str]]:
    url = f"{_OPENAI_BASE}/models"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        resp = httpx.get(url, headers=headers, timeout=timeout)
    except httpx.HTTPError as e:
        raise AiProviderError(f"เชื่อมต่อ OpenAI ไม่สำเร็จ: {e}") from e
    _require(resp.status_code == 200, f"OpenAI ตอบกลับผิดพลาด ({resp.status_code}): {resp.text[:300]}")
    # Newest first: OpenAI returns a `created` unix timestamp per model.
    data = sorted(resp.json().get("data", []), key=lambda m: m.get("created", 0), reverse=True)
    ids = [m.get("id", "") for m in data]
    # /models isn't tagged by capability, so classify by id (order preserved).
    embed = [i for i in ids if "embedding" in i]
    chat = [i for i in ids if i.startswith(("gpt", "o1", "o3", "o4", "chatgpt"))]
    return {"embed": embed, "chat": chat}


# === chat completion (import column-mapping guess only) =====================
def chat_complete(
    provider: str, api_key: str, model_id: str, prompt: str,
    timeout: float = 20.0,
) -> str:
    if provider == "gemini":
        return _chat_gemini(api_key, model_id, prompt, timeout)
    if provider == "openai":
        return _chat_openai(api_key, model_id, prompt, timeout)
    raise AiProviderError(f"ไม่รู้จักผู้ให้บริการ AI: {provider}")


def _chat_gemini(api_key: str, model_id: str, prompt: str, timeout: float) -> str:
    url = f"{_GEMINI_BASE}/models/{model_id}:generateContent?key={api_key}"
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    try:
        resp = httpx.post(url, json=body, timeout=timeout)
    except httpx.HTTPError as e:
        raise AiProviderError(f"เชื่อมต่อ Gemini ไม่สำเร็จ: {e}") from e
    _require(resp.status_code == 200, f"Gemini ตอบกลับผิดพลาด ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as e:
        raise AiProviderError("Gemini ตอบกลับรูปแบบไม่ถูกต้อง") from e


def _chat_openai(api_key: str, model_id: str, prompt: str, timeout: float) -> str:
    url = f"{_OPENAI_BASE}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"}
    body = {"model": model_id, "messages": [{"role": "user", "content": prompt}]}
    try:
        resp = httpx.post(url, json=body, headers=headers, timeout=timeout)
    except httpx.HTTPError as e:
        raise AiProviderError(f"เชื่อมต่อ OpenAI ไม่สำเร็จ: {e}") from e
    _require(resp.status_code == 200, f"OpenAI ตอบกลับผิดพลาด ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as e:
        raise AiProviderError("OpenAI ตอบกลับรูปแบบไม่ถูกต้อง") from e


# === Excel import column-mapping guess =======================================
def guess_column_mapping(
    provider: str, api_key: str, model_id: str,
    headers: list[str], sample_rows: list[list],
) -> dict[str, int | None]:
    """Asks the active provider to guess which column index is the
    "problem" description and which is the "solution" — plus optional
    category/department/asset-type columns. Returns a dict of
    {"problem": idx|None, "solution": idx|None, "category": idx|None,
    "department": idx|None, "asset_type": idx|None} — any field the model
    isn't confident about is left None so the confirm-step dropdown starts
    unselected rather than silently guessing wrong. This guess is only
    ever a starting point: the admin's dropdown choice on the confirm
    page is the actual source of truth, never this function's return
    value directly."""
    numbered_headers = "\n".join(f"{i}: {h}" for i, h in enumerate(headers))
    sample_block = "\n".join(
        " | ".join(str(c) if c is not None else "" for c in row)
        for row in sample_rows[:5]
    )
    prompt = (
        "คุณกำลังช่วยวิเคราะห์ไฟล์ Excel ที่มีประวัติการซ่อม/แก้ปัญหาไอที "
        "เพื่อหาว่าคอลัมน์ไหนคือ 'อาการ/ปัญหาที่พบ' และคอลัมน์ไหนคือ 'วิธีที่แก้ไข' "
        "และถ้ามีคอลัมน์ระบุ 'ประเภทอุปกรณ์' (เช่น Printer, Notebook, PC, Monitor) ด้วย\n\n"
        f"หัวคอลัมน์ (index: ชื่อ):\n{numbered_headers}\n\n"
        f"ตัวอย่างข้อมูล:\n{sample_block}\n\n"
        "ตอบเป็น JSON เท่านั้น รูปแบบ: "
        '{"problem": <index หรือ null>, "solution": <index หรือ null>, '
        '"category": <index หรือ null>, "department": <index หรือ null>, '
        '"asset_type": <index หรือ null>}\n'
        "ใส่ null ถ้าไม่มั่นใจ ห้ามเดามั่วเด็ดขาด ห้ามใส่คำอธิบายอื่นนอกจาก JSON"
    )
    raw = chat_complete(provider, api_key, model_id, prompt, timeout=20.0)
    return _parse_mapping_json(raw, len(headers))


_MAPPING_FIELDS = ("problem", "solution", "category", "department", "asset_type")


def _parse_mapping_json(raw: str, n_headers: int) -> dict[str, int | None]:
    empty = {f: None for f in _MAPPING_FIELDS}
    text = raw.strip()
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        return empty
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        return empty
    result: dict[str, int | None] = {}
    for field in _MAPPING_FIELDS:
        idx = parsed.get(field)
        result[field] = idx if isinstance(idx, int) and 0 <= idx < n_headers else None
    return result
