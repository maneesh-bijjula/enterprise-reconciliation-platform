from __future__ import annotations

import hashlib
import math
import re
import uuid
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ContractClause, ExceptionCase, Invoice, KnowledgeChunk, Vendor

EMBEDDING_DIM = 128
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 1e-12:
        return vec
    return [round(x / norm, 6) for x in vec]


def _hash_embed(content: str) -> list[float]:
    """Deterministic L2-normalized 128-dim signed feature-hash embedding (tokens + char trigrams)."""
    vec = [0.0] * EMBEDDING_DIM
    tokens = _TOKEN_RE.findall(content.lower())
    if not tokens:
        return vec

    features: list[tuple[str, float]] = []
    for tok in tokens:
        features.append((f"w:{tok}", 2.0))
        if len(tok) >= 3:
            for i in range(len(tok) - 2):
                features.append((f"g:{tok[i : i + 3]}", 0.5))
    for i in range(len(tokens) - 1):
        features.append((f"b:{tokens[i]}_{tokens[i + 1]}", 1.2))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight
    return _l2_normalize(vec)


def _project_dim(raw_vec: list[float]) -> list[float]:
    if len(raw_vec) == EMBEDDING_DIM:
        return _l2_normalize([float(x) for x in raw_vec])
    out = [0.0] * EMBEDDING_DIM
    for i, val in enumerate(raw_vec):
        out[i % EMBEDDING_DIM] += float(val)
    return _l2_normalize(out)


def compute_embedding(settings: Settings, content: str) -> tuple[list[float], str]:
    """Compute an embedding via OpenAI-compatible /embeddings when configured, else deterministic hash-vector."""
    if settings.llm_base_url and settings.llm_embedding_model:
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.post(
                    f"{settings.llm_base_url}/embeddings",
                    headers=headers,
                    json={"model": settings.llm_embedding_model, "input": content[:2000]},
                )
                resp.raise_for_status()
                raw = resp.json()["data"][0]["embedding"]
                if isinstance(raw, list) and raw:
                    return _project_dim(raw), f"openai:{settings.llm_embedding_model}"
        except Exception:
            pass
    return _hash_embed(content), "hash-trigram-128d"


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def upsert_knowledge_chunk(
    session: Session,
    settings: Settings,
    tenant_id: str,
    chunk_type: str,
    source_id: str,
    title: str,
    content: str,
    source_doc: str,
    vendor_id: str | None = None,
) -> KnowledgeChunk:
    vec, model = compute_embedding(settings, f"{title}\n{content}")
    existing = session.execute(
        select(KnowledgeChunk).where(
            KnowledgeChunk.tenant_id == tenant_id,
            KnowledgeChunk.chunk_type == chunk_type,
            KnowledgeChunk.source_id == source_id,
        )
    ).scalar_one_or_none()

    if existing is None:
        chunk = KnowledgeChunk(
            id=f"kc-{uuid.uuid4().hex[:10]}",
            tenant_id=tenant_id,
            chunk_type=chunk_type,
            source_id=source_id,
            vendor_id=vendor_id,
            title=title[:200],
            content=content[:4000],
            source_doc=source_doc[:200],
            embedding_json=vec,
            embedding_model=model,
        )
        session.add(chunk)
        session.flush()
    else:
        chunk = existing
        chunk.vendor_id = vendor_id
        chunk.title = title[:200]
        chunk.content = content[:4000]
        chunk.source_doc = source_doc[:200]
        chunk.embedding_json = vec
        chunk.embedding_model = model
        session.flush()

    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(
            text("UPDATE knowledge_chunks SET embedding_vec = CAST(:vec AS vector) WHERE id = :id"),
            {"vec": _vector_literal(vec), "id": chunk.id},
        )
    return chunk


def index_contract_clauses(session: Session, settings: Settings, tenant_id: str) -> int:
    clauses = list(
        session.execute(select(ContractClause).where(ContractClause.tenant_id == tenant_id)).scalars().all()
    )
    vendors = {
        v.id: v.canonical_name
        for v in session.execute(select(Vendor).where(Vendor.tenant_id == tenant_id)).scalars().all()
    }
    for cl in clauses:
        vname = vendors.get(cl.vendor_id, "")
        title = f"{vname} — {cl.clause_type}" + (f" ({cl.sku})" if cl.sku else "")
        upsert_knowledge_chunk(
            session,
            settings,
            tenant_id=tenant_id,
            chunk_type="contract_clause",
            source_id=cl.id,
            vendor_id=cl.vendor_id,
            title=title,
            content=cl.text_excerpt,
            source_doc=cl.source_doc,
        )
    return len(clauses)


def index_resolved_case_precedent(
    session: Session,
    settings: Settings,
    case: ExceptionCase,
    action: str,
    note: str,
) -> KnowledgeChunk:
    inv = session.get(Invoice, case.invoice_id)
    vendor = session.get(Vendor, inv.vendor_id) if (inv and inv.vendor_id) else None
    vname = vendor.canonical_name if vendor else (inv.raw_vendor_name if inv else "Unknown vendor")
    codes_str = ", ".join(case.exception_codes) or "clean_match"
    title = f"Precedent {inv.invoice_number if inv else case.id} ({action})"
    content = (
        f"Vendor {vname}. Exceptions: {codes_str}. Exposure ${case.exposure_usd:,.2f}. "
        f"Resolution action: {action}. Rationale: {note or 'Resolved via HITL workbench.'}"
    )
    return upsert_knowledge_chunk(
        session,
        settings,
        tenant_id=case.tenant_id,
        chunk_type="resolved_case",
        source_id=case.id,
        vendor_id=inv.vendor_id if inv else None,
        title=title,
        content=content,
        source_doc=f"audit:{case.id}",
    )


def search_knowledge(
    session: Session,
    settings: Settings,
    tenant_id: str,
    query: str,
    vendor_id: str | None = None,
    chunk_type: str | None = None,
    top_k: int = 5,
    exclude_source_id: str | None = None,
) -> dict[str, Any]:
    q = query.strip()
    if not q:
        return {"backend": "none", "embedding_model": "hash-trigram-128d", "items": []}

    q_vec, q_model = compute_embedding(settings, q)
    limit = max(1, min(top_k, 20))

    if session.bind is not None and session.bind.dialect.name == "postgresql":
        clauses = ["tenant_id = :tenant_id", "embedding_vec IS NOT NULL"]
        params: dict[str, Any] = {
            "tenant_id": tenant_id,
            "vec": _vector_literal(q_vec),
            "limit": limit,
        }
        if vendor_id:
            clauses.append("(vendor_id = :vendor_id OR vendor_id IS NULL)")
            params["vendor_id"] = vendor_id
        if chunk_type:
            clauses.append("chunk_type = :chunk_type")
            params["chunk_type"] = chunk_type
        if exclude_source_id:
            clauses.append("source_id <> :exclude_id")
            params["exclude_id"] = exclude_source_id
        where_sql = " AND ".join(clauses)
        rows = session.execute(
            text(
                f"SELECT id, chunk_type, source_id, vendor_id, title, content, source_doc, embedding_model, "
                f"1 - (embedding_vec <=> CAST(:vec AS vector)) AS score "
                f"FROM knowledge_chunks WHERE {where_sql} "
                f"ORDER BY embedding_vec <=> CAST(:vec AS vector) LIMIT :limit"
            ),
            params,
        ).mappings().all()
        return {
            "backend": "pgvector-hnsw",
            "embedding_model": q_model,
            "items": [
                {
                    "id": r["id"],
                    "chunk_type": r["chunk_type"],
                    "source_id": r["source_id"],
                    "vendor_id": r["vendor_id"],
                    "title": r["title"],
                    "content": r["content"],
                    "source_doc": r["source_doc"],
                    "embedding_model": r["embedding_model"],
                    "similarity": round(float(r["score"] or 0.0), 4),
                }
                for r in rows
            ],
        }

    # SQLite fallback: exact cosine similarity over L2-normalized JSON vectors.
    stmt = select(KnowledgeChunk).where(KnowledgeChunk.tenant_id == tenant_id)
    if chunk_type:
        stmt = stmt.where(KnowledgeChunk.chunk_type == chunk_type)
    chunks = list(session.execute(stmt).scalars().all())
    scored: list[tuple[float, KnowledgeChunk]] = []
    for ch in chunks:
        if exclude_source_id and ch.source_id == exclude_source_id:
            continue
        if vendor_id and ch.vendor_id not in (None, vendor_id):
            continue
        score = _cosine(q_vec, ch.embedding_json or [])
        scored.append((score, ch))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "backend": "sqlite-cosine",
        "embedding_model": q_model,
        "items": [
            {
                "id": ch.id,
                "chunk_type": ch.chunk_type,
                "source_id": ch.source_id,
                "vendor_id": ch.vendor_id,
                "title": ch.title,
                "content": ch.content,
                "source_doc": ch.source_doc,
                "embedding_model": ch.embedding_model,
                "similarity": round(score, 4),
            }
            for score, ch in scored[:limit]
        ],
    }
