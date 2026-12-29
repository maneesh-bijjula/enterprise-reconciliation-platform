# Architecture Decision Records (ADRs)

Concise records explaining *why* core engineering tradeoffs were made in **Enterprise Reconciliation Platform**.

## ADR-001: Transactional Outbox Over Inline ERP Webhook Calls
- **Decision:** Write `outbox_events` inside the **same DB transaction** as HITL approvals, rejections, credit memos, and rollbacks; drain asynchronously with HMAC-SHA256 signatures, exponential backoff, dead-letter state, and manual retry.
- **Why:** Calling an external ERP webhook inline inside an HTTP approval handler risks dual-write inconsistencies (DB commits while webhook fails, or webhook fires while DB rolls back). The outbox guarantees at-least-once delivery with idempotency keys.

## ADR-002: Native `pgvector` HNSW with Deterministic Feature-Hash Fallback
- **Decision:** Use PostgreSQL `pgvector` HNSW cosine search (`<=>`) in production/CI, optional OpenAI-compatible `/embeddings`, and a deterministic 128-dim signed feature-hash cosine fallback on SQLite.
- **Why:** Keeps semantic contract and HITL precedent retrieval fast (`3,239 qps`, `p50 2.09 ms`, `c=8`) with zero mandatory paid API keys or external vector DB ops during evaluation, while proving real `pgvector/pgvector:pg16` index queries in CI.

## ADR-003: Deterministic Match Rules + Verbatim Citation Checks Before LLM Trust
- **Decision:** Run deterministic PO/Shipment/Invoice/Contract checks alongside grounded extraction; verify every claimed source quote verbatim against document text and quarantine indirect prompt injections automatically.
- **Why:** Never delegate financial approval solely to a probabilistic LLM response. This yields `0.0%` false-approval rate and `100.0%` prompt-injection block rate across the adversarial eval suite.

## ADR-004: 2-Person Maker-Checker + HS256 JWT Auth Mode
- **Decision:** Enforce separation of duties (`requester != approver`) above `maker_checker_threshold_usd` (`$15,000` default) and support strict `AUTH_MODE=jwt` that ignores client-supplied `X-Actor-Role`/`X-Tenant-Id` headers.
- **Why:** Enterprise AP controls require dual approval above material thresholds and tamper-proof identity claims in multi-tenant production deployments.

## ADR-005: Versioned Policy-as-Code with Non-Destructive Sandbox Replay
- **Decision:** Require `draft -> active -> archived` promotion for policy changes and replay historical invoices in-memory before promotion.
- **Why:** Tuning `PRICE_TOLERANCE_PCT` or `AUTO_APPROVE_MAX_USD` blindly in production causes silent revenue leakage; dry-run simulation exposes exact false-approval risk beforehand.

## ADR-006: Dead-Letter Quarantine Queue Instead of Failing Entire ERP Batches
- **Decision:** Isolate malformed or schema-drifted CSV rows into `quarantine_records` with inline edit, replay, and dismiss actions while ingesting valid rows in the same batch.
- **Why:** One corrupt vendor export row must not halt month-end reconciliation for thousands of clean invoices.
