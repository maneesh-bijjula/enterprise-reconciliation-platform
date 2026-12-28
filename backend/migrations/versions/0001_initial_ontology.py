"""Initial v1+v2 ontology and pgvector knowledge_chunks schema.

Revision ID: 0001_initial_ontology
Revises:
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_ontology"
down_revision: str | None = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "vendors",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("canonical_name", sa.String(200), nullable=False, index=True),
        sa.Column("tax_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("payment_terms_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("risk_tier", sa.String(32), nullable=False, server_default="standard"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "canonical_name", name="uq_vendor_tenant_name"),
    )

    op.create_table(
        "vendor_aliases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("vendor_id", sa.String(64), sa.ForeignKey("vendors.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("raw_name", sa.String(255), nullable=False),
        sa.Column("normalized_alias", sa.String(255), nullable=False, index=True),
        sa.Column("source", sa.String(64), nullable=False, server_default="seed"),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.UniqueConstraint("tenant_id", "normalized_alias", name="uq_alias_tenant_norm"),
    )

    op.create_table(
        "contract_clauses",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("vendor_id", sa.String(64), sa.ForeignKey("vendors.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("clause_type", sa.String(64), nullable=False),
        sa.Column("sku", sa.String(64), nullable=True),
        sa.Column("max_unit_price", sa.Float(), nullable=True),
        sa.Column("discount_pct", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("freight_cap_usd", sa.Float(), nullable=True),
        sa.Column("text_excerpt", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_doc", sa.String(128), nullable=False, server_default="msa.pdf"),
    )

    op.create_table(
        "purchase_orders",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("po_number", sa.String(64), nullable=False, index=True),
        sa.Column("vendor_id", sa.String(64), sa.ForeignKey("vendors.id"), nullable=False, index=True),
        sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
        sa.Column("total_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("status", sa.String(32), nullable=False, server_default="open"),
        sa.Column("issued_at", sa.String(32), nullable=False, server_default=""),
        sa.Column("source_ref", sa.String(128), nullable=False, server_default="erp_csv"),
        sa.Column("lineage", sa.JSON(), nullable=False),
        sa.UniqueConstraint("tenant_id", "po_number", name="uq_po_tenant_num"),
    )

    op.create_table(
        "po_lines",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("po_id", sa.String(64), sa.ForeignKey("purchase_orders.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("description", sa.String(255), nullable=False, server_default=""),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Float(), nullable=False),
    )

    op.create_table(
        "shipments",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("shipment_number", sa.String(64), nullable=False, index=True),
        sa.Column("po_number", sa.String(64), nullable=False, index=True),
        sa.Column("vendor_id", sa.String(64), sa.ForeignKey("vendors.id"), nullable=True),
        sa.Column("carrier", sa.String(64), nullable=False, server_default=""),
        sa.Column("delivered", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("pod_signed_by", sa.String(128), nullable=False, server_default=""),
        sa.Column("delivered_at", sa.String(32), nullable=False, server_default=""),
        sa.Column("source_ref", sa.String(128), nullable=False, server_default="wms_webhook"),
        sa.Column("lineage", sa.JSON(), nullable=False),
        sa.UniqueConstraint("tenant_id", "shipment_number", name="uq_ship_tenant_num"),
    )

    op.create_table(
        "shipment_lines",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("shipment_id", sa.String(64), sa.ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("received_qty", sa.Integer(), nullable=False),
        sa.Column("damaged_qty", sa.Integer(), nullable=False, server_default="0"),
    )

    op.create_table(
        "evidence_docs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("doc_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("sender", sa.String(128), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("injection_flagged", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("injection_findings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "invoices",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("invoice_key", sa.String(128), nullable=False, index=True),
        sa.Column("invoice_number", sa.String(64), nullable=False, index=True),
        sa.Column("po_number", sa.String(64), nullable=False, index=True, server_default=""),
        sa.Column("raw_vendor_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("vendor_id", sa.String(64), sa.ForeignKey("vendors.id"), nullable=True, index=True),
        sa.Column("entity_confidence", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("subtotal_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("tax_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("freight_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("total_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
        sa.Column("invoice_date", sa.String(32), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("evidence_doc_id", sa.String(64), sa.ForeignKey("evidence_docs.id"), nullable=True),
        sa.Column("extraction_json", sa.JSON(), nullable=False),
        sa.Column("source_ref", sa.String(128), nullable=False, server_default="ap_email"),
        sa.Column("lineage", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(128), nullable=False, index=True, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "invoice_key", name="uq_inv_tenant_key"),
    )

    op.create_table(
        "invoice_lines",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("invoice_id", sa.String(64), sa.ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("description", sa.String(255), nullable=False, server_default=""),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Float(), nullable=False),
    )

    op.create_table(
        "ingestion_batches",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("connector", sa.String(64), nullable=False),
        sa.Column("filename", sa.String(200), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default="completed"),
        sa.Column("total_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ingested_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deduped_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("quarantined_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("schema_drift", sa.JSON(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "quarantine_records",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("batch_id", sa.String(64), sa.ForeignKey("ingestion_batches.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("connector", sa.String(64), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("resolution_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("resolved_by", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "exception_cases",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("invoice_id", sa.String(64), sa.ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, unique=True, index=True),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="open"),
        sa.Column("severity", sa.String(16), nullable=False, server_default="low"),
        sa.Column("exception_codes", sa.JSON(), nullable=False),
        sa.Column("exposure_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("evidence_diff", sa.JSON(), nullable=False),
        sa.Column("citations", sa.JSON(), nullable=False),
        sa.Column("recommended_action", sa.String(64), nullable=False, server_default="approve"),
        sa.Column("ai_provider", sa.String(64), nullable=False, server_default="deterministic-grounded"),
        sa.Column("extraction_latency_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("extraction_cost_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("prompt_injection_blocked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("assigned_role", sa.String(32), nullable=False, server_default="operator"),
        sa.Column("ground_truth_label", sa.String(64), nullable=True),
        sa.Column("ground_truth_codes", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "action_logs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("case_id", sa.String(64), sa.ForeignKey("exception_cases.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, index=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("actor_role", sa.String(32), nullable=False),
        sa.Column("action_type", sa.String(64), nullable=False),
        sa.Column("previous_status", sa.String(32), nullable=False, server_default=""),
        sa.Column("new_status", sa.String(32), nullable=False, server_default=""),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("external_ref", sa.String(128), nullable=False, server_default=""),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("rolled_back", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_action_tenant_idem"),
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("mode", sa.String(64), nullable=False, server_default="deterministic-grounded"),
        sa.Column("total_cases", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("exception_precision", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("exception_recall", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("exception_f1", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("false_approval_rate", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("code_exact_match_rate", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("citation_grounding_rate", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("injection_block_rate", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("avg_latency_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("avg_cost_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("estimated_hours_saved", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("dollars_protected", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("case_results", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("chunk_type", sa.String(32), nullable=False, index=True),
        sa.Column("source_id", sa.String(64), nullable=False, index=True),
        sa.Column("vendor_id", sa.String(64), nullable=True, index=True),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_doc", sa.String(200), nullable=False, server_default=""),
        sa.Column("embedding_json", sa.JSON(), nullable=False),
        sa.Column("embedding_model", sa.String(64), nullable=False, server_default="hash-trigram-128d"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "chunk_type", "source_id", name="uq_kc_tenant_type_src"),
    )

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector(128)")
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_vec_hnsw "
            "ON knowledge_chunks USING hnsw (embedding_vec vector_cosine_ops)"
        )


def downgrade() -> None:
    for table in [
        "knowledge_chunks",
        "eval_runs",
        "action_logs",
        "exception_cases",
        "quarantine_records",
        "ingestion_batches",
        "invoice_lines",
        "invoices",
        "evidence_docs",
        "shipment_lines",
        "shipments",
        "po_lines",
        "purchase_orders",
        "contract_clauses",
        "vendor_aliases",
        "vendors",
    ]:
        op.drop_table(table)
