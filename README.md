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
    Guard -- Exception / Risk --> HITL["HITL Workbench · Role-Gated Actions & Rollback"]
    Auto --> Audit["Immutable Audit Ledger · CSV Export"]
    HITL --> Audit
    Ontology --> Eval["Adversarial Eval Suite · Precision / Recall / ROI"]
```

## Key Engineering Highlights

- **Messy Multi-Source Ingestion & Schema-Drift Handling (`backend/app/ingestion.py`):** Remaps cryptic legacy column aliases (`PO_NO`, `VND_NM`, `ITEM_CODE`, `ORD_QTY`, `UNIT_COST`, `TXN_DT`), flags unmapped or missing columns, performs idempotent upserts, preserves row-level lineage, and routes malformed rows to a dead-letter quarantine table without halting batches.
- **Canonical Entity Resolution (`backend/app/entity_resolution.py`):** Strips legal suffixes and punctuation, checks exact alias links first, and resolves fuzzy variants (`"Apex Logistics LLC"`, `"APEX LOGISTICS INC."`, `"N-Star Semi Co."`) with composite SequenceMatcher + token-Jaccard scoring, persisting high-confidence aliases for deterministic reuse.
- **3-Way Match & Contract Enforcement (`backend/app/reconciler.py`):** Detects `DUPLICATE_INVOICE`, disguised `NEAR_DUPLICATE_INVOICE`, `PRICE_VARIANCE`, `QUANTITY_MISMATCH` (accounting for damaged dock units), `FREIGHT_CAP_EXCEEDED`, `CONTRACT_DISCOUNT_MISSING`, `MISSING_POD`, `MISSING_PO`, `UNKNOWN_VENDOR`, `TOTAL_MISMATCH`, `HIGH_VALUE_THRESHOLD`, and `PROMPT_INJECTION_DETECTED`.
- **Grounded AI Extraction & Injection Defense (`backend/app/extraction.py`, `security.py`):** Supports any OpenAI-compatible endpoint (including [`llm-gateway-and-eval-proxy`](https://github.com/maneesh-bijjula/llm-gateway-and-eval-proxy)) via `LLM_BASE_URL`, with deterministic grounded fallback, strict JSON validation, verbatim source-quote verification, role-tag sanitization, and automatic HITL escalation on indirect prompt injections embedded inside vendor documents.
- **RBAC, Idempotent Write-Backs & Rollback (`backend/app/actions.py`):** Enforces `operator` (escalate), `approver` (approve/reject/credit memo/rollback), and `admin` (override security-flagged injections). Every action carries an idempotency key to prevent double ERP write-backs, writes an immutable `ActionLog` entry with `external_ref`, and supports one-click status rollback. Tenant isolation via `X-Tenant-Id` and optional `ADMIN_API_KEY`.
- **Operator Workbench (`web/`):** 6-tab React console covering Exception Queue (side-by-side line diff, verified citations, live role switcher), Overview & ROI, Data Intake & Drift (live CSV + invoice/injection testing), Ontology Graph, Adversarial Eval, and Audit Log with CSV export.
- **Customer Rollout Runbook:** See [docs/DEPLOYMENT_PLAYBOOK.md](docs/DEPLOYMENT_PLAYBOOK.md) for the discovery, ontology mapping, tolerance calibration, shadow-mode rollout, and rollback process.

## Measured Benchmarks & Evaluation

Verified locally (Python 3.14, SQLite WAL, 18 labeled enterprise cases + 500-row drifted ERP CSV batch):

| Metric | Result |
| --- | ---: |
| Exception Precision / Recall / F1 | **`100.0%` / `100.0%` / `100.0%`** |
| False-Approval Rate | **`0.0%`** |
| Exception Code Exact Match | **`100.0%`** |
| Citation Grounding Rate | **`100.0%`** |
| Indirect Prompt-Injection Block Rate | **`100.0%`** |
| Seed + Entity Resolution + 3-Way Match (`18` invoices) | **`53.52 ms`** |
| Drifted Legacy CSV Ingestion (`500` rows) | **`2,802 rows/s`** (`178.45 ms`) |
| Discrepancies Flagged on Seeded Batch | **`$15,280.80`** (`2.80` manual hrs saved) |

## Run with Docker Compose (PostgreSQL 16 + pgvector)

```bash
git clone https://github.com/maneesh-bijjula/enterprise-reconciliation-platform.git
cd enterprise-reconciliation-platform
docker compose up --build
```

Open http://localhost:8000 for the operator workbench. Optionally set `LLM_BASE_URL` and `LLM_API_KEY` in `.env` to route document extraction through an OpenAI-compatible model or [`llm-gateway-and-eval-proxy`](https://github.com/maneesh-bijjula/llm-gateway-and-eval-proxy).

## Verification

```bash
cd backend && ruff check app tests && pytest -v
cd web && npm ci && npm run typecheck && npm run build
```

## License

MIT — see [LICENSE](LICENSE).
