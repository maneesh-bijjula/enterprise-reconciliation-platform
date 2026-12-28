from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ActionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|reject|credit_memo|escalate)$")
    note: str = ""
    idempotency_key: str = Field(..., min_length=4, max_length=128)


class RollbackRequest(BaseModel):
    note: str = "Rolled back by reviewer"


class RawInvoiceIngestRequest(BaseModel):
    filename: str = "manual_invoice.json"
    invoice_number: str
    po_number: str = ""
    vendor_name: str
    invoice_date: str = "2026-12-27"
    subtotal_usd: float = 0.0
    tax_usd: float = 0.0
    freight_usd: float = 0.0
    total_usd: float
    lines: list[dict[str, Any]] = Field(default_factory=list)
    evidence_text: str = ""
    evidence_title: str = "Vendor Email Attachment"


class SchemaDriftBatchRequest(BaseModel):
    connector: str = "erp_po_csv"
    filename: str = "erp_export_drifted.csv"
    csv_text: str


class StatsResponse(BaseModel):
    total_invoices: int
    auto_approved: int
    open_exceptions: int
    resolved_by_human: int
    quarantined_records: int
    total_exposure_usd: float
    dollars_protected_usd: float
    auto_resolution_rate: float
    estimated_hours_saved: float
    prompt_injections_blocked: int
    exception_breakdown: dict[str, int]
    llm_mode: str
    database_dialect: str
