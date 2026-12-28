# Customer Deployment Playbook (FDE Runbook)

A repeatable playbook for taking the **Enterprise Reconciliation Platform** from initial customer discovery to shadow-mode validation and production AP rollout.

## Phase 1 — Discovery & Data Audit (Week 1)
1. **Inventory source systems:** ERP purchase orders (NetSuite / SAP / CSV drop), warehouse proof-of-delivery webhooks (WMS), vendor invoice PDFs/emails, and executed MSA/rider contracts.
2. **Baseline manual KPIs:** measure current invoice volume/month, manual triage minutes per exception, duplicate/overbilling leakage, and existing approval authority matrix.
3. **Sample messy edge cases:** collect 50–100 historical cases covering clean matches, partial shipments, damaged goods, freight surcharges, volume discounts, resubmitted invoices, and OCR/typo errors.

## Phase 2 — Ontology & Policy Configuration (Week 2)
1. Load canonical `Vendor` master records, tax IDs, and known `VendorAlias` variations; tune `auto_link_threshold` (default `0.84`).
2. Codify contract clauses (`price_cap`, `freight_cap`, `volume_discount`) into `contract_clauses` with exact `source_doc` citations.
3. Agree on deterministic policy thresholds with Finance:
   - `PRICE_TOLERANCE_PCT` (default `2.0%`)
   - `QTY_TOLERANCE_UNITS` (default `0`)
   - `AUTO_APPROVE_MAX_USD` (default `$10,000`)
   - `MIN_AUTO_CONFIDENCE` (default `0.88`)
4. Configure RBAC (`operator` escalate-only, `approver` approve/reject/credit memo, `admin` override on security-flagged cases).

## Phase 3 — Connectors & Schema-Drift Hardening (Week 2–3)
1. Map legacy column aliases into `PO_COLUMN_ALIASES` (e.g., `PO_NO`, `VND_NM`, `UNIT_COST`, `TXN_DT`).
2. Verify malformed rows and missing required columns route cleanly to `quarantine_records` instead of silently dropping or halting the batch.
3. Enable idempotent upserts keyed by `(tenant_id, po_number)` and `(tenant_id, invoice_key)` so retried syncs never create duplicates.

## Phase 4 — Adversarial Eval Gate (Go / No-Go)
Before enabling production write-backs, run `/api/evals/run` against the customer's labeled golden dataset. Required launch gates:
- **`false_approval_rate == 0.0%`** (never auto-approve a known exception)
- **`exception_recall >= 98%`**
- **`citation_grounding_rate >= 95%`** (quotes verified verbatim in source records)
- **`injection_block_rate == 100%`** (indirect prompt injections always route to human/admin review)

## Phase 5 — Shadow Mode → Controlled Rollout & Rollback
1. **Shadow mode (1–2 weeks):** run alongside AP team with write-backs disabled; compare platform decisions against human dispositions and tune tolerance edges.
2. **Canary cutover:** enable auto-approval only for low-risk Tier-1 vendors under `$2,500`, expanding toward full `AUTO_APPROVE_MAX_USD` once precision stays `>= 98%`.
3. **Rollback plan:** every ERP write-back carries an idempotency key and `external_ref`. Use `POST /api/actions/{id}/rollback` for single-case reversal, or set `AUTO_APPROVE_MAX_USD=0` to immediately force all traffic into HITL review with zero downtime.
