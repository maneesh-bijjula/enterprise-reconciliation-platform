from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class InvoiceLineInput(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    description: str = Field(default="", max_length=255)
    quantity: int = Field(..., gt=0)
    unit_price: float = Field(..., ge=0, allow_inf_nan=False)

    @field_validator("sku")
    @classmethod
    def _strip_sku(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("sku must not be blank")
        return s


class ActionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|reject|credit_memo|escalate)$")
    note: str = Field(default="", max_length=1000)
    idempotency_key: str = Field(..., min_length=4, max_length=128)


class RollbackRequest(BaseModel):
    note: str = Field(default="Rolled back by reviewer", max_length=1000)


class RawInvoiceIngestRequest(BaseModel):
    filename: str = Field(default="manual_invoice.json", max_length=200)
    invoice_number: str = Field(..., min_length=1, max_length=64)
    po_number: str = Field(default="", max_length=64)
    vendor_name: str = Field(..., min_length=1, max_length=255)
    invoice_date: str = Field(default="2026-12-27", max_length=32)
    subtotal_usd: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    tax_usd: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    freight_usd: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    total_usd: float = Field(..., ge=0, allow_inf_nan=False)
    lines: list[InvoiceLineInput] = Field(default_factory=list, max_length=500)
    evidence_text: str = Field(default="", max_length=20000)
    evidence_title: str = Field(default="Vendor Email Attachment", max_length=200)

    @field_validator("invoice_number", "vendor_name")
    @classmethod
    def _strip_non_empty(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("field must not be blank")
        return s


class SchemaDriftBatchRequest(BaseModel):
    connector: str = Field(default="erp_po_csv", max_length=64)
    filename: str = Field(default="erp_export_drifted.csv", max_length=200)
    csv_text: str = Field(..., max_length=500000)


class QuarantineReplayRequest(BaseModel):
    payload: dict[str, Any]
    note: str = Field(default="Corrected and replayed from quarantine queue", max_length=500)


class QuarantineDismissRequest(BaseModel):
    note: str = Field(default="Dismissed as invalid source record", max_length=500)


class PolicySimulateRequest(BaseModel):
    price_tolerance_pct: float = Field(default=2.0, ge=0.0, le=50.0, allow_inf_nan=False)
    qty_tolerance_units: int = Field(default=0, ge=0, le=100)
    auto_approve_max_usd: float = Field(default=10000.0, ge=0.0, le=1000000.0, allow_inf_nan=False)
    min_auto_confidence: float = Field(default=0.88, ge=0.0, le=1.0, allow_inf_nan=False)
    enforce_contract_caps: bool = True


class PolicyVersionCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    price_tolerance_pct: float = Field(default=2.0, ge=0.0, le=50.0, allow_inf_nan=False)
    qty_tolerance_units: int = Field(default=0, ge=0, le=100)
    auto_approve_max_usd: float = Field(default=10000.0, ge=0.0, le=1000000.0, allow_inf_nan=False)
    maker_checker_threshold_usd: float = Field(default=15000.0, ge=0.0, le=1000000.0, allow_inf_nan=False)
    min_auto_confidence: float = Field(default=0.88, ge=0.0, le=1.0, allow_inf_nan=False)
    enforce_contract_caps: bool = True
    notes: str = Field(default="", max_length=500)


class TokenRequest(BaseModel):
    actor: str = Field(..., min_length=1, max_length=120)
    role: str = Field(..., pattern="^(operator|approver|admin)$")
    tenant_id: str = Field(default="acme-ops", min_length=1, max_length=64)


class OutboxFaultRequest(BaseModel):
    fail_next_deliveries: int = Field(..., ge=0, le=20)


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
