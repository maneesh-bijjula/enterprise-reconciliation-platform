# Enterprise Reconciliation Platform

An end-to-end operational platform for **Forward Deployed Engineering** workflows: unifying messy multi-source enterprise data into a typed ontology, executing **Purchase Order ↔ Shipment ↔ Invoice ↔ Contract** 3-way reconciliation with grounded AI extraction and indirect prompt-injection defense, routing high-risk exceptions through a role-gated **Human-in-the-Loop (HITL)** approval workbench with idempotent write-backs and rollback, and scoring the pipeline with an adversarial ground-truth evaluation suite.

Built with **Python (FastAPI, SQLAlchemy 2.0, Pydantic v2)**, **PostgreSQL 16 + pgvector** (with SQLite WAL fallback for single-container runs), **React 19 / TypeScript / Tailwind CSS**, and **Docker Compose**.

**[Open Live Demo →](https://enterprise-reconciliation-platform.onrender.com)**

![Enterprise Reconciliation Platform HITL Workbench showing 3-way match diff, verified citations, RBAC controls, and exception triage queue](docs/screenshots/workbench.png)

## Architecture

```mermaid
flowchart TD
    Sources["Messy ERP CSVs · WMS PoDs · PDF/Email Docs · MSA Contracts"] --> Ingest["Ingestion Pipeline · Schema Drift · Entity Resolution · Quarantine"]
    Ingest --> Ontology["Typed Ontology · PostgreSQL + pgvector"]
    Ontology --> Match["3-Way Match Engine · Deterministic Rules + Grounded Extraction"]
    Match --> Guard["Prompt-Injection Guard · Citation Verification · Policy Gates"]
    Guard -- Clean & Under Cap --> Auto["Auto-Approve + Idempotent ERP Sync"]
    Guard -- Exception / Risk --> HITL["HITL Workbench · RBAC, Maker-Checker & Rollback"]
    Auto --> Outbox["Transactional Outbox · HMAC-SHA256 Webhooks & Retries"]
    HITL --> Outbox
    Outbox --> Audit["Immutable Audit Ledger · CSV Export & /metrics"]
    Ontology --> Eval["Adversarial Eval & Versioned Policy-as-Code"]
    Ontology --> Vector["Semantic Index · pgvector HNSW / Cosine Retrieval"]
    Vector --> HITL
```

## Key Engineering Highlights

- **Messy Multi-Source Ingestion & Schema-Drift Handling (`backend/app/ingestion.py`):** Remaps cryptic legacy column aliases (`PO_NO`, `VND_NM`, `ITEM_CODE`, `ORD_QTY`, `UNIT_COST`, `TXN_DT`), strips UTF-8 BOMs, flags alias collisions, performs idempotent upserts, preserves row-level lineage, and routes malformed rows to a dead-letter quarantine queue with **inline edit, replay, and dismiss remediation** without halting batches.
- **Binary PDF Invoice Parsing (`backend/app/pdf_parser.py`):** Validates `%PDF-` headers and size/page limits, extracts structured fields and line items via `pypdf`, preserves raw text for verbatim citation checks and indirect prompt-injection scanning, and serves generated sample clean/variance/injection PDFs for immediate testing.
- **Semantic Contract & Precedent Retrieval (`backend/app/retrieval.py`):** Indexes contract clauses and resolved HITL exception precedents into `knowledge_chunks` using native **PostgreSQL `pgvector` HNSW cosine search** (`<=>`, verified in CI on `pgvector/pgvector:pg16`), with optional OpenAI-compatible `/embeddings` and deterministic 128-dim signed feature-hash cosine fallback on SQLite.
- **Canonical Entity Resolution (`backend/app/entity_resolution.py`):** Strips legal suffixes and punctuation, checks exact alias links first, and resolves fuzzy variants (`"Apex Logistics LLC"`, `"APEX LOGISTICS INC."`, `"N-Star Semi Co."`) with composite SequenceMatcher + token-Jaccard scoring, persisting high-confidence aliases for deterministic reuse.
- **3-Way Match & Contract Enforcement (`backend/app/reconciler.py`):** Detects `DUPLICATE_INVOICE`, disguised `NEAR_DUPLICATE_INVOICE`, `PRICE_VARIANCE`, `QUANTITY_MISMATCH` (accounting for damaged dock units), `FREIGHT_CAP_EXCEEDED`, `CONTRACT_DISCOUNT_MISSING`, `MISSING_POD`, `MISSING_PO`, `UNKNOWN_VENDOR`, `TOTAL_MISMATCH`, `HIGH_VALUE_THRESHOLD`, and `PROMPT_INJECTION_DETECTED`.
- **Grounded AI Extraction & Injection Defense (`backend/app/extraction.py`, `security.py`):** Supports any OpenAI-compatible endpoint (including [`llm-gateway-and-eval-proxy`](https://github.com/maneesh-bijjula/llm-gateway-and-eval-proxy)) via `LLM_BASE_URL` with live health check (`/api/integrations/gateway-status`), deterministic grounded fallback, strict JSON validation, verbatim source-quote verification, role-tag sanitization, and automatic HITL escalation on indirect prompt injections embedded inside vendor documents.
- **Interactive Policy Tuning Sandbox (`backend/app/policy_sim.py`):** Replays historical invoices non-destructively across custom `PRICE_TOLERANCE_PCT`, `QTY_TOLERANCE_UNITS`, `AUTO_APPROVE_MAX_USD`, `MIN_AUTO_CONFIDENCE`, and contract-cap guardrails, quantifying auto-clear gains against false-approval risk and leaked exposure.
- **Transactional Outbox & Signed Webhooks (`backend/app/outbox.py`):** Atomically enqueues `outbox_events` in the same DB transaction as HITL approvals, rejections, credit memos, and rollbacks, draining them via a background relay worker with HMAC-SHA256 signatures, exponential backoff, dead-letter state, manual retry, and a live ERP outage simulator.
- **Database Migrations (`backend/migrations/`):** Multi-revision **Alembic** schema history (`0001_initial_ontology` → `0002_v3_outbox_policies_auth`), exercised with `upgrade head → downgrade 0001 → upgrade head` in CI on both SQLite and PostgreSQL 16 + `pgvector`.
- **Versioned Policy-as-Code & Maker-Checker (`backend/app/policies.py`, `actions.py`):** Stores versioned tenant policies (`draft → active → archived`, with `approver` draft creation and `admin` promotion/rollback) and enforces **2-person separation of duties** for approvals at or above `maker_checker_threshold_usd` (`$15,000` default).
- **HS256 JWT Auth Mode (`backend/app/auth.py`, `security.py`):** Supports strict `AUTH_MODE=jwt` verifying stdlib HMAC-SHA256 Bearer JWTs (`sub`, `role`, `tenant_id`, `exp`) and ignoring client `X-Actor-Role`/`X-Tenant-Id` headers, with `X-Admin-Key`-gated token minting.
- **Observability (`backend/app/observability.py`):** Exposes Prometheus metrics at `GET /metrics` (HTTP request counters, latency histogram, case decisions, injection blocks, quarantine gauge, outbox states), structured JSON access logs, and `X-Request-Id` propagation.
- **Operator Workbench (`web/`):** 7-tab React console covering Exception Queue (side-by-side line diff, semantic contract/precedent matches, verified citations, Maker-Checker reviewer switcher), Overview & ROI, Data Intake & Drift (binary PDF upload, drifted CSV, live invoice/injection testing, quarantine replay), Ontology Graph (semantic search), Policy Sandbox (simulation + version promotion), Adversarial Eval, and Audit Log (Transactional Outbox panel + authenticated CSV export).
- **Customer Rollout Runbook:** See [docs/DEPLOYMENT_PLAYBOOK.md](docs/DEPLOYMENT_PLAYBOOK.md) for the discovery, ontology mapping, tolerance calibration, shadow-mode rollout, and rollback process.

## Workbench Walkthrough

| Data Intake, PDF Parser & Quarantine | Policy Sandbox & Maker-Checker Thresholds |
| :---: | :---: |
| ![Binary PDF upload, schema-drifted CSV ingestion, live invoice submission, and dead-letter quarantine](docs/screenshots/intake.png) | ![Interactive policy variance tuning sliders, baseline vs simulated risk replay, and Policy-as-Code drafts](docs/screenshots/policy.png) |

| Transactional Outbox & Immutable Audit Ledger |
| :---: |
| ![Transactional outbox HMAC-SHA256 webhook relay with ERP outage simulation and immutable audit ledger](docs/screenshots/outbox.png) |

## Measured HTTP Concurrency (`backend/scripts/loadtest_http.py`)

Measured locally against a live **`uvicorn`** server (SQLite WAL, `12` concurrent workers, `240` requests/endpoint):

| Endpoint (`c=12`, `n=240`) | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Errors |
| --- | ---: | ---: | ---: | ---: | ---: |
| `GET /healthz` | **`1,846`** | `5.90` | `9.14` | `10.42` | **`0`** |
| `GET /api/stats` | **`459`** | `26.05` | `34.93` | `38.95` | **`0`** |
| `GET /api/cases` | **`210`** | `55.67` | `78.63` | `89.23` | **`0`** |
| `GET /api/search/knowledge?q=freight+cap+discount` | **`1,125`** | `8.97` | `18.45` | `20.82` | **`0`** |
| `GET /metrics` | **`1,305`** | `7.46` | `18.65` | `27.97` | **`0`** |

## Measured Benchmarks & Evaluation

Verified locally (Python 3.14, SQLite WAL, 18 labeled enterprise cases + `backend/scripts/benchmark.py` 1,000-invoice load suite):

| Metric | Result |
| --- | ---: |
| Exception Precision / Recall / F1 | **`100.0%` / `100.0%` / `100.0%`** |
| False-Approval Rate | **`0.0%`** |
| Exception Code Exact Match | **`100.0%`** |
| Citation Grounding Rate | **`100.0%`** |
| Indirect Prompt-Injection Block Rate | **`100.0%`** |
| Drifted Legacy CSV Ingestion (`1,000` rows) | **`2,749 rows/s`** (`363.73 ms`) |
| 3-Way Match Reconciliation (`1,000` invoices) | **`192 inv/s`** (`p50 4.42 ms` · `p95 7.60 ms` · `p99 22.63 ms`) |
| Policy Sandbox Replay (`50` runs × `1,018` invoices) | **`p50 19.98 ms`** · **`p95 40.18 ms`** |
| Concurrent Semantic Search (`200` queries, `c=8`) | **`3,239 qps`** (`p50 2.09 ms` · `p95 5.16 ms`) |
| Discrepancies Flagged on Seeded Batch | **`$15,280.80`** (`2.80` manual hrs saved) |

## Production Artifacts & Engineering Decisions

- **Architecture Decision Records:** [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) (6 ADRs covering Transactional Outbox, `pgvector` HNSW + fallback, deterministic + citation grounding, Maker-Checker + HS256 JWT, non-destructive policy replay, and dead-letter quarantine).
- **Customer Rollout Playbook:** [docs/DEPLOYMENT_PLAYBOOK.md](docs/DEPLOYMENT_PLAYBOOK.md).
- **OpenAPI 3.1 Spec:** [api/openapi.json](api/openapi.json) (`30` endpoints exported directly from FastAPI `app.openapi()`).
- **Observability:** Importable [Grafana dashboard](deploy/observability/grafana-dashboard.json) and [Prometheus alert rules](deploy/observability/prometheus-alerts.yml) (outbox dead-letters, quarantine backlog, prompt-injection spikes, p95 latency, 5xx rate).
- **CI Security & Container Delivery:** GitHub Actions runs `ruff check app tests scripts`, `pytest`, `pip-audit` vulnerability scanning, Alembic `upgrade → downgrade → upgrade` on real `pgvector/pgvector:pg16`, frontend typecheck/build, and **GHCR** multi-tag image publishing on `main` and `v*` releases.

## Run with Docker Compose (PostgreSQL 16 + pgvector)

```bash
git clone https://github.com/maneesh-bijjula/enterprise-reconciliation-platform.git
cd enterprise-reconciliation-platform
docker compose up --build
```

Open http://localhost:8000 for the operator workbench. Optionally set `LLM_BASE_URL` and `LLM_API_KEY` in `.env` to route document extraction through an OpenAI-compatible model or [`llm-gateway-and-eval-proxy`](https://github.com/maneesh-bijjula/llm-gateway-and-eval-proxy).

## Verification

```bash
cd backend && ruff check app tests scripts && pytest -v
cd backend && alembic upgrade head && alembic downgrade 0001_initial_ontology && alembic upgrade head
cd backend && python scripts/benchmark.py
cd backend && python scripts/loadtest_http.py
cd web && npm ci && npm run typecheck && npm run build
```

## License

MIT — see [LICENSE](LICENSE).
