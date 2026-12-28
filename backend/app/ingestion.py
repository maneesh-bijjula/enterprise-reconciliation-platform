from __future__ import annotations

import csv
import io
import math
import time
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.entity_resolution import resolve_vendor
from app.models import (
    ActionLog,
    EvidenceDoc,
    IngestionBatch,
    Invoice,
    InvoiceLine,
    POLine,
    PurchaseOrder,
    QuarantineRecord,
    Vendor,
)
from app.reconciler import reconcile_invoice
from app.schemas import RawInvoiceIngestRequest
from app.security import ActorContext, scan_prompt_injection

# Canonical column aliases simulating messy legacy ERP CSV exports & schema drift.
PO_COLUMN_ALIASES: dict[str, str] = {
    "po_number": "po_number",
    "po_no": "po_number",
    "po_id": "po_number",
    "purchase_order": "po_number",
    "vendor_name": "vendor_name",
    "vendor": "vendor_name",
    "vnd_nm": "vendor_name",
    "supplier": "vendor_name",
    "sku": "sku",
    "item_code": "sku",
    "part_no": "sku",
    "description": "description",
    "item_desc": "description",
    "quantity": "quantity",
    "qty": "quantity",
    "ord_qty": "quantity",
    "unit_price": "unit_price",
    "unit_cost": "unit_price",
    "price_usd": "unit_price",
    "issued_at": "issued_at",
    "po_date": "issued_at",
    "txn_dt": "issued_at",
}

REQUIRED_PO_FIELDS = {"po_number", "vendor_name", "sku", "quantity", "unit_price"}


def ingest_po_csv(
    session: Session,
    tenant_id: str,
    actor: ActorContext,
    csv_text: str,
    filename: str = "erp_po_export.csv",
) -> IngestionBatch:
    t0 = time.perf_counter()
    cleaned_csv = csv_text.lstrip("\ufeff").strip()
    reader = csv.DictReader(io.StringIO(cleaned_csv))
    raw_headers = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]

    mapped_headers: dict[str, str] = {}
    canonical_sources: dict[str, list[str]] = {}
    drifted_aliases: dict[str, str] = {}
    unknown_columns: list[str] = []
    for h in raw_headers:
        canonical = PO_COLUMN_ALIASES.get(h.lower())
        if canonical is None:
            unknown_columns.append(h)
        else:
            mapped_headers[h] = canonical
            canonical_sources.setdefault(canonical, []).append(h)
            if h.lower() != canonical:
                drifted_aliases[h] = canonical
    duplicate_aliases = {k: v for k, v in canonical_sources.items() if len(v) > 1}

    missing_required = sorted(REQUIRED_PO_FIELDS - set(mapped_headers.values()))
    batch = IngestionBatch(
        id=f"batch-{uuid.uuid4().hex[:10]}",
        tenant_id=tenant_id,
        connector="erp_po_csv",
        filename=filename,
        total_rows=0,
        ingested_rows=0,
        deduped_rows=0,
        quarantined_rows=0,
        schema_drift={
            "raw_columns": raw_headers,
            "remapped_aliases": drifted_aliases,
            "duplicate_aliases": duplicate_aliases,
            "unknown_columns": unknown_columns,
            "missing_required": missing_required,
            "drift_detected": bool(drifted_aliases or duplicate_aliases or unknown_columns or missing_required),
        },
    )
    session.add(batch)
    session.flush()

    if missing_required:
        batch.status = "quarantined_schema"
        session.add(
            QuarantineRecord(
                id=f"qr-{uuid.uuid4().hex[:10]}",
                tenant_id=tenant_id,
                batch_id=batch.id,
                connector="erp_po_csv",
                row_number=0,
                reason=f"Missing required column(s): {', '.join(missing_required)}",
                raw_payload={"headers": raw_headers},
            )
        )
        batch.quarantined_rows = 1
        batch.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        session.commit()
        return batch

    grouped_pos: dict[str, dict[str, Any]] = {}
    for row_num, raw_row in enumerate(reader, start=1):
        batch.total_rows += 1
        norm_row: dict[str, str] = {}
        for orig_col, canonical in mapped_headers.items():
            val = (raw_row.get(orig_col) or "").strip()
            if val or canonical not in norm_row:
                norm_row[canonical] = val

        po_num = norm_row.get("po_number", "")
        vendor_name = norm_row.get("vendor_name", "")
        sku = norm_row.get("sku", "")
        if not po_num or not vendor_name or not sku:
            batch.quarantined_rows += 1
            session.add(
                QuarantineRecord(
                    id=f"qr-{uuid.uuid4().hex[:10]}",
                    tenant_id=tenant_id,
                    batch_id=batch.id,
                    connector="erp_po_csv",
                    row_number=row_num,
                    reason="Missing required po_number, vendor_name, or sku",
                    raw_payload=dict(raw_row),
                )
            )
            continue

        try:
            qty = int(float(norm_row["quantity"]))
            price = float(norm_row["unit_price"].replace("$", "").replace(",", ""))
            if not math.isfinite(qty) or not math.isfinite(price) or qty <= 0 or price < 0:
                raise ValueError("quantity must be > 0 and unit_price must be finite and >= 0")
        except ValueError as exc:
            batch.quarantined_rows += 1
            session.add(
                QuarantineRecord(
                    id=f"qr-{uuid.uuid4().hex[:10]}",
                    tenant_id=tenant_id,
                    batch_id=batch.id,
                    connector="erp_po_csv",
                    row_number=row_num,
                    reason=f"Invalid numeric value: {exc}",
                    raw_payload=dict(raw_row),
                )
            )
            continue

        if po_num in grouped_pos and grouped_pos[po_num]["vendor_name"].lower() != vendor_name.lower():
            batch.quarantined_rows += 1
            session.add(
                QuarantineRecord(
                    id=f"qr-{uuid.uuid4().hex[:10]}",
                    tenant_id=tenant_id,
                    batch_id=batch.id,
                    connector="erp_po_csv",
                    row_number=row_num,
                    reason=f"Conflicting vendor '{vendor_name}' for PO {po_num} (expected '{grouped_pos[po_num]['vendor_name']}')",
                    raw_payload=dict(raw_row),
                )
            )
            continue

        entry = grouped_pos.setdefault(
            po_num,
            {
                "vendor_name": vendor_name,
                "issued_at": norm_row.get("issued_at") or "2026-12-27",
                "lines": [],
                "rows": [],
            },
        )
        entry["lines"].append(
            {
                "sku": sku,
                "description": norm_row.get("description", ""),
                "quantity": qty,
                "unit_price": price,
            }
        )
        entry["rows"].append(row_num)

    for po_num, data in grouped_pos.items():
        existing = session.execute(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.po_number == po_num,
            )
        ).scalar_one_or_none()
        if existing is not None:
            batch.deduped_rows += len(data["lines"])
            continue

        res = resolve_vendor(session, tenant_id, data["vendor_name"])
        if res.vendor is None:
            vendor = Vendor(
                id=f"vnd-{uuid.uuid4().hex[:8]}",
                tenant_id=tenant_id,
                canonical_name=data["vendor_name"],
                risk_tier="unverified",
            )
            session.add(vendor)
            session.flush()
        else:
            vendor = res.vendor

        total = round(sum(line["quantity"] * line["unit_price"] for line in data["lines"]), 2)
        po = PurchaseOrder(
            id=f"po-{uuid.uuid4().hex[:10]}",
            tenant_id=tenant_id,
            po_number=po_num,
            vendor_id=vendor.id,
            total_usd=total,
            issued_at=data["issued_at"],
            source_ref=filename,
            lineage={
                "batch_id": batch.id,
                "source_rows": data["rows"],
                "raw_vendor_name": data["vendor_name"],
                "entity_match": res.method,
                "entity_confidence": res.confidence,
                "remapped_aliases": drifted_aliases,
            },
        )
        session.add(po)
        session.flush()
        for line in data["lines"]:
            session.add(POLine(po_id=po.id, **line))
        batch.ingested_rows += len(data["lines"])

    batch.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    session.add(
        ActionLog(
            id=f"act-{uuid.uuid4().hex[:10]}",
            tenant_id=tenant_id,
            idempotency_key=f"ingest:{batch.id}",
            actor=actor.actor,
            actor_role=actor.role,
            action_type="ingest",
            new_status=batch.status,
            note=f"Ingested {batch.ingested_rows} PO lines ({batch.quarantined_rows} quarantined, drift={batch.schema_drift['drift_detected']}).",
            payload=batch.schema_drift,
        )
    )
    session.commit()
    return batch


def ingest_single_invoice(
    session: Session,
    settings: Settings,
    actor: ActorContext,
    req: RawInvoiceIngestRequest,
) -> tuple[Invoice, Any]:
    res = resolve_vendor(session, actor.tenant_id, req.vendor_name)
    doc_id: str | None = None
    if req.evidence_text.strip():
        flagged, findings = scan_prompt_injection(req.evidence_text)
        doc = EvidenceDoc(
            id=f"doc-{uuid.uuid4().hex[:10]}",
            tenant_id=actor.tenant_id,
            doc_type="email",
            title=req.evidence_title,
            sender=req.vendor_name,
            body=req.evidence_text,
            injection_flagged=flagged,
            injection_findings=findings,
        )
        session.add(doc)
        session.flush()
        doc_id = doc.id

    unique_key = f"{req.invoice_number.strip().upper()}::{uuid.uuid4().hex[:6]}"
    subtotal = req.subtotal_usd or round(sum(li.quantity * li.unit_price for li in req.lines), 2)
    inv = Invoice(
        id=f"inv-{uuid.uuid4().hex[:10]}",
        tenant_id=actor.tenant_id,
        invoice_key=unique_key,
        invoice_number=req.invoice_number.strip(),
        po_number=req.po_number.strip(),
        raw_vendor_name=req.vendor_name.strip(),
        vendor_id=res.vendor.id if res.vendor else None,
        entity_confidence=res.confidence,
        subtotal_usd=subtotal,
        tax_usd=req.tax_usd,
        freight_usd=req.freight_usd,
        total_usd=req.total_usd,
        invoice_date=req.invoice_date,
        evidence_doc_id=doc_id,
        source_ref=req.filename,
        lineage={
            "entity_match": res.method,
            "entity_confidence": res.confidence,
            "raw_vendor_name": req.vendor_name,
            "source_file": req.filename,
        },
    )
    session.add(inv)
    session.flush()
    for li in req.lines:
        session.add(
            InvoiceLine(
                invoice_id=inv.id,
                sku=li.sku.strip(),
                description=li.description.strip(),
                quantity=li.quantity,
                unit_price=li.unit_price,
            )
        )
    session.flush()

    case = reconcile_invoice(session, settings, inv)
    session.add(
        ActionLog(
            id=f"act-{uuid.uuid4().hex[:10]}",
            tenant_id=actor.tenant_id,
            case_id=case.id,
            idempotency_key=f"reconcile:{inv.id}",
            actor="reconciliation-engine",
            actor_role="system",
            action_type="auto_approve" if case.decision == "auto_approve" else "flag_exception",
            previous_status="pending",
            new_status=case.status,
            note=case.summary,
        )
    )
    session.commit()
    return inv, case
