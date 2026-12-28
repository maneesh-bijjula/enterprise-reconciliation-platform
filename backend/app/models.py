from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Vendor(Base):
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("tenant_id", "canonical_name", name="uq_vendor_tenant_name"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    canonical_name: Mapped[str] = mapped_column(String(200), index=True)
    tax_id: Mapped[str] = mapped_column(String(64), default="")
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30)
    risk_tier: Mapped[str] = mapped_column(String(32), default="standard")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    aliases: Mapped[list[VendorAlias]] = relationship(back_populates="vendor", cascade="all, delete-orphan")


class VendorAlias(Base):
    __tablename__ = "vendor_aliases"
    __table_args__ = (UniqueConstraint("tenant_id", "normalized_alias", name="uq_alias_tenant_norm"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    raw_name: Mapped[str] = mapped_column(String(255))
    normalized_alias: Mapped[str] = mapped_column(String(255), index=True)
    source: Mapped[str] = mapped_column(String(64), default="seed")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)

    vendor: Mapped[Vendor] = relationship(back_populates="aliases")


class ContractClause(Base):
    __tablename__ = "contract_clauses"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    clause_type: Mapped[str] = mapped_column(String(64))  # price_cap, volume_discount, freight_cap, sla_penalty
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    max_unit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_pct: Mapped[float] = mapped_column(Float, default=0.0)
    freight_cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    text_excerpt: Mapped[str] = mapped_column(Text, default="")
    source_doc: Mapped[str] = mapped_column(String(128), default="msa.pdf")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "po_number", name="uq_po_tenant_num"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    po_number: Mapped[str] = mapped_column(String(64), index=True)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id"), index=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    total_usd: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(32), default="open")
    issued_at: Mapped[str] = mapped_column(String(32), default="")
    source_ref: Mapped[str] = mapped_column(String(128), default="erp_csv")
    lineage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    lines: Mapped[list[POLine]] = relationship(back_populates="po", cascade="all, delete-orphan")


class POLine(Base):
    __tablename__ = "po_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id", ondelete="CASCADE"), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(255), default="")
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[float] = mapped_column(Float)

    po: Mapped[PurchaseOrder] = relationship(back_populates="lines")


class Shipment(Base):
    __tablename__ = "shipments"
    __table_args__ = (UniqueConstraint("tenant_id", "shipment_number", name="uq_ship_tenant_num"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    shipment_number: Mapped[str] = mapped_column(String(64), index=True)
    po_number: Mapped[str] = mapped_column(String(64), index=True)
    vendor_id: Mapped[str | None] = mapped_column(ForeignKey("vendors.id"), nullable=True)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    delivered: Mapped[bool] = mapped_column(Boolean, default=True)
    pod_signed_by: Mapped[str] = mapped_column(String(128), default="")
    delivered_at: Mapped[str] = mapped_column(String(32), default="")
    source_ref: Mapped[str] = mapped_column(String(128), default="wms_webhook")
    lineage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    lines: Mapped[list[ShipmentLine]] = relationship(back_populates="shipment", cascade="all, delete-orphan")


class ShipmentLine(Base):
    __tablename__ = "shipment_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id", ondelete="CASCADE"), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    received_qty: Mapped[int] = mapped_column(Integer)
    damaged_qty: Mapped[int] = mapped_column(Integer, default=0)

    shipment: Mapped[Shipment] = relationship(back_populates="lines")


class EvidenceDoc(Base):
    __tablename__ = "evidence_docs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    doc_type: Mapped[str] = mapped_column(String(32))  # email, invoice_pdf_text, contract_rider, pod_note
    title: Mapped[str] = mapped_column(String(200))
    sender: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text)
    injection_flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    injection_findings: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (UniqueConstraint("tenant_id", "invoice_key", name="uq_inv_tenant_key"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    invoice_key: Mapped[str] = mapped_column(String(128), index=True)  # idempotency key from source
    invoice_number: Mapped[str] = mapped_column(String(64), index=True)
    po_number: Mapped[str] = mapped_column(String(64), index=True, default="")
    raw_vendor_name: Mapped[str] = mapped_column(String(255), default="")
    vendor_id: Mapped[str | None] = mapped_column(ForeignKey("vendors.id"), nullable=True, index=True)
    entity_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    subtotal_usd: Mapped[float] = mapped_column(Float, default=0.0)
    tax_usd: Mapped[float] = mapped_column(Float, default=0.0)
    freight_usd: Mapped[float] = mapped_column(Float, default=0.0)
    total_usd: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    invoice_date: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending, auto_approved, in_review, approved, rejected, disputed, credit_requested
    evidence_doc_id: Mapped[str | None] = mapped_column(ForeignKey("evidence_docs.id"), nullable=True)
    extraction_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source_ref: Mapped[str] = mapped_column(String(128), default="ap_email")
    lineage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    fingerprint: Mapped[str] = mapped_column(String(128), index=True, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    lines: Mapped[list[InvoiceLine]] = relationship(back_populates="invoice", cascade="all, delete-orphan")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(255), default="")
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[float] = mapped_column(Float)

    invoice: Mapped[Invoice] = relationship(back_populates="lines")


class IngestionBatch(Base):
    __tablename__ = "ingestion_batches"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    connector: Mapped[str] = mapped_column(String(64))  # erp_po_csv, wms_shipment_json, ap_invoice_batch
    filename: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(32), default="completed")
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    ingested_rows: Mapped[int] = mapped_column(Integer, default=0)
    deduped_rows: Mapped[int] = mapped_column(Integer, default=0)
    quarantined_rows: Mapped[int] = mapped_column(Integer, default=0)
    schema_drift: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class QuarantineRecord(Base):
    __tablename__ = "quarantine_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    batch_id: Mapped[str] = mapped_column(ForeignKey("ingestion_batches.id", ondelete="CASCADE"), index=True)
    connector: Mapped[str] = mapped_column(String(64))
    row_number: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(Text)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    resolution_note: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExceptionCase(Base):
    __tablename__ = "exception_cases"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), unique=True, index=True)
    decision: Mapped[str] = mapped_column(String(32))  # auto_approve, hitl_review
    status: Mapped[str] = mapped_column(String(32), default="open")  # auto_approved, open, approved, rejected, credit_requested, escalated
    severity: Mapped[str] = mapped_column(String(16), default="low")  # low, medium, high, critical
    exception_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    exposure_usd: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    summary: Mapped[str] = mapped_column(Text, default="")
    evidence_diff: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    recommended_action: Mapped[str] = mapped_column(String(64), default="approve")
    ai_provider: Mapped[str] = mapped_column(String(64), default="deterministic-grounded")
    extraction_latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    extraction_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    prompt_injection_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    assigned_role: Mapped[str] = mapped_column(String(32), default="operator")
    ground_truth_label: Mapped[str | None] = mapped_column(String(64), nullable=True)  # for seeded eval benchmarks only
    ground_truth_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ActionLog(Base):
    __tablename__ = "action_logs"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_action_tenant_idem"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    case_id: Mapped[str | None] = mapped_column(ForeignKey("exception_cases.id", ondelete="SET NULL"), nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), index=True)
    actor: Mapped[str] = mapped_column(String(128))
    actor_role: Mapped[str] = mapped_column(String(32))
    action_type: Mapped[str] = mapped_column(String(64))  # ingest, auto_approve, approve, reject, credit_memo, escalate, rollback
    previous_status: Mapped[str] = mapped_column(String(32), default="")
    new_status: Mapped[str] = mapped_column(String(32), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    external_ref: Mapped[str] = mapped_column(String(128), default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    rolled_back: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    mode: Mapped[str] = mapped_column(String(64), default="deterministic-grounded")
    total_cases: Mapped[int] = mapped_column(Integer, default=0)
    exception_precision: Mapped[float] = mapped_column(Float, default=0.0)
    exception_recall: Mapped[float] = mapped_column(Float, default=0.0)
    exception_f1: Mapped[float] = mapped_column(Float, default=0.0)
    false_approval_rate: Mapped[float] = mapped_column(Float, default=0.0)
    code_exact_match_rate: Mapped[float] = mapped_column(Float, default=0.0)
    citation_grounding_rate: Mapped[float] = mapped_column(Float, default=0.0)
    injection_block_rate: Mapped[float] = mapped_column(Float, default=0.0)
    avg_latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    avg_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    estimated_hours_saved: Mapped[float] = mapped_column(Float, default=0.0)
    dollars_protected: Mapped[float] = mapped_column(Float, default=0.0)
    case_results: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (UniqueConstraint("tenant_id", "chunk_type", "source_id", name="uq_kc_tenant_type_src"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    chunk_type: Mapped[str] = mapped_column(String(32), index=True)  # contract_clause, resolved_case
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    vendor_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    source_doc: Mapped[str] = mapped_column(String(200), default="")
    embedding_json: Mapped[list[float]] = mapped_column(JSON, default=list)
    embedding_model: Mapped[str] = mapped_column(String(64), default="hash-trigram-128d")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_outbox_tenant_idem"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    aggregate_id: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), index=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    target_url: Mapped[str] = mapped_column(String(255), default="")
    signature_sha256: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(32), index=True, default="pending")  # pending, retry, delivered, dead_letter
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error: Mapped[str] = mapped_column(Text, default="")
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = (UniqueConstraint("tenant_id", "version", name="uq_policy_tenant_ver"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(120), default="Policy Draft")
    status: Mapped[str] = mapped_column(String(32), index=True, default="draft")  # draft, active, archived
    price_tolerance_pct: Mapped[float] = mapped_column(Float, default=2.0)
    qty_tolerance_units: Mapped[int] = mapped_column(Integer, default=0)
    auto_approve_max_usd: Mapped[float] = mapped_column(Float, default=10000.0)
    maker_checker_threshold_usd: Mapped[float] = mapped_column(Float, default=15000.0)
    min_auto_confidence: Mapped[float] = mapped_column(Float, default=0.88)
    enforce_contract_caps: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(128), default="system")
    promoted_by: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CaseApproval(Base):
    __tablename__ = "case_approvals"
    __table_args__ = (UniqueConstraint("case_id", "actor", name="uq_case_approval_actor"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="acme-ops")
    case_id: Mapped[str] = mapped_column(ForeignKey("exception_cases.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(128))
    actor_role: Mapped[str] = mapped_column(String(32))
    decision: Mapped[str] = mapped_column(String(32), default="approve")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
