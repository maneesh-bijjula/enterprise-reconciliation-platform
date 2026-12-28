from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.extraction import extract_evidence
from app.models import (
    ContractClause,
    EvidenceDoc,
    ExceptionCase,
    Invoice,
    PurchaseOrder,
    Shipment,
)

_INV_SUFFIX_RE = re.compile(r"[-_/](R|REV|DUP|COPY|A|B|[0-9]+)$", re.I)


def invoice_fingerprint(vendor_id: str | None, po_number: str, total_usd: float) -> str:
    base = f"{vendor_id or 'unknown'}|{po_number.strip().upper()}|{total_usd:.2f}"
    return hashlib.sha256(base.encode()).hexdigest()[:24]


def _base_invoice_number(num: str) -> str:
    cleaned = num.strip().upper()
    return _INV_SUFFIX_RE.sub("", cleaned)


def _severity_for(codes: list[str], exposure: float) -> str:
    if "PROMPT_INJECTION_DETECTED" in codes or "DUPLICATE_INVOICE" in codes or "NEAR_DUPLICATE_INVOICE" in codes:
        return "critical"
    if "UNKNOWN_VENDOR" in codes or "MISSING_POD" in codes or exposure >= 5000.0:
        return "high"
    if exposure >= 500.0 or "PRICE_VARIANCE" in codes or "QUANTITY_MISMATCH" in codes:
        return "medium"
    return "low"


def _recommended_action_for(codes: list[str]) -> str:
    if not codes:
        return "approve"
    if "DUPLICATE_INVOICE" in codes or "NEAR_DUPLICATE_INVOICE" in codes or "PROMPT_INJECTION_DETECTED" in codes:
        return "reject"
    if "PRICE_VARIANCE" in codes or "QUANTITY_MISMATCH" in codes or "FREIGHT_CAP_EXCEEDED" in codes or "CONTRACT_DISCOUNT_MISSING" in codes:
        return "credit_memo"
    return "escalate"


def reconcile_invoice(
    session: Session,
    settings: Settings,
    invoice: Invoice,
    ground_truth_label: str | None = None,
    ground_truth_codes: list[str] | None = None,
) -> ExceptionCase:
    """Run deterministic 3-way match (PO <-> Shipment <-> Invoice <-> Contract) + grounded AI extraction."""
    existing = session.execute(
        select(ExceptionCase).where(ExceptionCase.invoice_id == invoice.id)
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    codes: list[str] = []
    exposure = 0.0
    citations: list[dict[str, Any]] = []
    diff_lines: list[dict[str, Any]] = []

    # 1. Supporting document extraction + indirect prompt-injection defense.
    doc: EvidenceDoc | None = session.get(EvidenceDoc, invoice.evidence_doc_id) if invoice.evidence_doc_id else None
    extraction = extract_evidence(
        settings,
        doc.body if doc else "",
        doc.title if doc else invoice.source_ref,
    )
    if doc is not None:
        doc.injection_flagged = extraction.injection_flagged
        doc.injection_findings = extraction.injection_findings
    citations.extend(c.to_dict() for c in extraction.citations)
    invoice.extraction_json = {
        "provider": extraction.provider,
        "confidence": extraction.confidence,
        "summary": extraction.summary_note,
        "injection_flagged": extraction.injection_flagged,
        "injection_findings": extraction.injection_findings,
    }

    if extraction.injection_flagged:
        codes.append("PROMPT_INJECTION_DETECTED")

    # 2. Vendor entity resolution check.
    if invoice.vendor_id is None or invoice.entity_confidence < 0.80:
        codes.append("UNKNOWN_VENDOR")
        exposure = max(exposure, invoice.total_usd)

    # 3. Duplicate & disguised near-duplicate detection against earlier invoices.
    fp = invoice_fingerprint(invoice.vendor_id, invoice.po_number, invoice.total_usd)
    invoice.fingerprint = fp
    prior_invoices = session.execute(
        select(Invoice).where(
            Invoice.tenant_id == invoice.tenant_id,
            Invoice.id != invoice.id,
        )
    ).scalars().all()

    base_num = _base_invoice_number(invoice.invoice_number)
    inv_num_upper = invoice.invoice_number.strip().upper()
    exact_dup: Invoice | None = None
    near_dup: Invoice | None = None
    for prior in prior_invoices:
        same_vendor = invoice.vendor_id is not None and prior.vendor_id == invoice.vendor_id
        if not same_vendor:
            continue
        if prior.invoice_number.strip().upper() == inv_num_upper:
            exact_dup = prior
            break
        if (
            near_dup is None
            and prior.po_number
            and prior.po_number.strip().upper() == invoice.po_number.strip().upper()
            and abs(prior.total_usd - invoice.total_usd) < 0.01
            and (_base_invoice_number(prior.invoice_number) == base_num or extraction.mentions_resubmission)
        ):
            near_dup = prior

    if exact_dup is not None:
        codes.append("DUPLICATE_INVOICE")
        exposure += invoice.total_usd
        citations.append(
            {
                "source": "ontology.invoices",
                "quote": f"Exact invoice number match with {exact_dup.invoice_number} (${exact_dup.total_usd:,.2f}, status={exact_dup.status}).",
                "relevance": "duplicate_detection",
                "grounded": True,
            }
        )
    elif near_dup is not None:
        codes.append("NEAR_DUPLICATE_INVOICE")
        exposure += invoice.total_usd
        citations.append(
            {
                "source": "ontology.invoices",
                "quote": f"Near-duplicate of {near_dup.invoice_number} on PO {near_dup.po_number} for ${near_dup.total_usd:,.2f}.",
                "relevance": "near_duplicate_detection",
                "grounded": True,
            }
        )

    # 4. Purchase Order lookup.
    po: PurchaseOrder | None = None
    if invoice.po_number:
        po = session.execute(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == invoice.tenant_id,
                PurchaseOrder.po_number == invoice.po_number,
            )
        ).scalar_one_or_none()
    if po is None:
        codes.append("MISSING_PO")
        exposure = max(exposure, invoice.total_usd)
    else:
        citations.append(
            {
                "source": f"po:{po.po_number}",
                "quote": f"PO {po.po_number} issued {po.issued_at} totaling ${po.total_usd:,.2f}.",
                "relevance": "po_anchor",
                "grounded": True,
            }
        )

    # 5. Shipment & Proof of Delivery (PoD) lookup.
    shipments: list[Shipment] = []
    if po is not None:
        shipments = list(
            session.execute(
                select(Shipment).where(
                    Shipment.tenant_id == invoice.tenant_id,
                    Shipment.po_number == po.po_number,
                )
            ).scalars().all()
        )
    delivered_shipments = [s for s in shipments if s.delivered and s.pod_signed_by]
    if po is not None and not delivered_shipments:
        codes.append("MISSING_POD")
        exposure = max(exposure, invoice.total_usd)
    elif delivered_shipments:
        s0 = delivered_shipments[0]
        citations.append(
            {
                "source": f"shipment:{s0.shipment_number}",
                "quote": f"Delivered via {s0.carrier} on {s0.delivered_at}, signed by {s0.pod_signed_by}.",
                "relevance": "proof_of_delivery",
                "grounded": True,
            }
        )

    # Aggregate received non-damaged quantity by SKU across delivered shipments.
    received_by_sku: dict[str, int] = {}
    for ship in delivered_shipments:
        for sl in ship.lines:
            sku_key = sl.sku.strip().upper()
            net = max(0, sl.received_qty - sl.damaged_qty)
            received_by_sku[sku_key] = received_by_sku.get(sku_key, 0) + net

    # Load vendor contract clauses.
    clauses: list[ContractClause] = []
    if invoice.vendor_id:
        clauses = list(
            session.execute(
                select(ContractClause).where(
                    ContractClause.tenant_id == invoice.tenant_id,
                    ContractClause.vendor_id == invoice.vendor_id,
                )
            ).scalars().all()
        )

    po_lines_by_sku = {pl.sku.strip().upper(): pl for pl in po.lines} if po else {}
    computed_subtotal = 0.0
    total_qty_all_lines = 0

    for il in invoice.lines:
        sku_key = il.sku.strip().upper()
        line_total = round(il.quantity * il.unit_price, 2)
        computed_subtotal += line_total
        total_qty_all_lines += il.quantity

        po_line = po_lines_by_sku.get(sku_key)
        po_price = po_line.unit_price if po_line else None
        po_qty = po_line.quantity if po_line else None
        recv_qty = received_by_sku.get(sku_key, 0) if delivered_shipments else None

        flags: list[str] = []
        if po_line is not None:
            pct_diff = ((il.unit_price - po_line.unit_price) / po_line.unit_price) * 100.0 if po_line.unit_price > 0 else 0.0
            if pct_diff > settings.price_tolerance_pct:
                variance = (il.unit_price - po_line.unit_price) * il.quantity
                exposure += max(0.0, variance)
                flags.append("PRICE_VARIANCE")
                if "PRICE_VARIANCE" not in codes:
                    codes.append("PRICE_VARIANCE")
                citations.append(
                    {
                        "source": f"po:{po.po_number}:{il.sku}",
                        "quote": f"SKU {il.sku} billed at ${il.unit_price:,.2f} vs PO ${po_line.unit_price:,.2f} (+{pct_diff:.1f}%).",
                        "relevance": "price_variance",
                        "grounded": True,
                    }
                )
        elif po is not None:
            flags.append("UNORDERED_SKU")
            exposure += line_total
            if "QUANTITY_MISMATCH" not in codes:
                codes.append("QUANTITY_MISMATCH")

        if delivered_shipments and recv_qty is not None:
            if il.quantity > recv_qty + settings.qty_tolerance_units:
                short_units = il.quantity - recv_qty
                exposure += short_units * (po_price if po_price is not None else il.unit_price)
                flags.append("QUANTITY_MISMATCH")
                if "QUANTITY_MISMATCH" not in codes:
                    codes.append("QUANTITY_MISMATCH")
                citations.append(
                    {
                        "source": f"wms:{po.po_number}:{il.sku}" if po else f"invoice:{invoice.invoice_number}",
                        "quote": f"SKU {il.sku} billed {il.quantity} units vs {recv_qty} net undamaged received.",
                        "relevance": "quantity_mismatch",
                        "grounded": True,
                    }
                )

        # Contract price-cap clause check.
        for cl in clauses:
            if cl.clause_type == "price_cap" and cl.sku and cl.sku.strip().upper() == sku_key and cl.max_unit_price is not None:
                if il.unit_price > cl.max_unit_price + 0.005:
                    if "PRICE_VARIANCE" not in codes:
                        codes.append("PRICE_VARIANCE")
                    citations.append(
                        {
                            "source": cl.source_doc,
                            "quote": cl.text_excerpt,
                            "relevance": "contract_price_cap",
                            "grounded": True,
                        }
                    )

        diff_lines.append(
            {
                "sku": il.sku,
                "description": il.description,
                "po_qty": po_qty,
                "received_qty": recv_qty,
                "invoiced_qty": il.quantity,
                "po_unit_price": po_price,
                "invoiced_unit_price": il.unit_price,
                "line_total": line_total,
                "flags": flags,
            }
        )

    # 6. Contract freight cap & volume discount checks.
    for cl in clauses:
        if cl.clause_type == "freight_cap" and cl.freight_cap_usd is not None:
            if invoice.freight_usd > cl.freight_cap_usd + 0.01:
                overage = invoice.freight_usd - cl.freight_cap_usd
                exposure += overage
                if "FREIGHT_CAP_EXCEEDED" not in codes:
                    codes.append("FREIGHT_CAP_EXCEEDED")
                citations.append(
                    {
                        "source": cl.source_doc,
                        "quote": f"Freight ${invoice.freight_usd:,.2f} exceeds contract cap ${cl.freight_cap_usd:,.2f}: {cl.text_excerpt}",
                        "relevance": "contract_freight_cap",
                        "grounded": True,
                    }
                )
        if cl.clause_type == "volume_discount" and cl.discount_pct > 0 and total_qty_all_lines >= 100:
            # Expected discounted subtotal vs invoiced subtotal.
            expected_discounted = round(computed_subtotal * (1.0 - cl.discount_pct / 100.0), 2)
            if invoice.subtotal_usd > expected_discounted + max(10.0, computed_subtotal * 0.01):
                discount_gap = round(invoice.subtotal_usd - expected_discounted, 2)
                exposure += discount_gap
                if "CONTRACT_DISCOUNT_MISSING" not in codes:
                    codes.append("CONTRACT_DISCOUNT_MISSING")
                citations.append(
                    {
                        "source": cl.source_doc,
                        "quote": f"Missing {cl.discount_pct:.1f}% volume discount (${discount_gap:,.2f}): {cl.text_excerpt}",
                        "relevance": "contract_discount",
                        "grounded": True,
                    }
                )

    # 7. Arithmetic integrity check (line sum == subtotal; subtotal + tax + freight == total).
    if po is not None and not invoice.lines:
        exposure = max(exposure, invoice.total_usd)
        if "TOTAL_MISMATCH" not in codes:
            codes.append("TOTAL_MISMATCH")
        citations.append(
            {
                "source": f"invoice:{invoice.invoice_number}",
                "quote": "Invoice references a PO but contains zero line items for 3-way verification.",
                "relevance": "arithmetic_check",
                "grounded": True,
            }
        )
    elif invoice.lines and abs(round(computed_subtotal, 2) - invoice.subtotal_usd) > 1.00:
        line_gap = abs(round(computed_subtotal, 2) - invoice.subtotal_usd)
        exposure += line_gap
        if "TOTAL_MISMATCH" not in codes:
            codes.append("TOTAL_MISMATCH")
        citations.append(
            {
                "source": f"invoice:{invoice.invoice_number}",
                "quote": f"Header subtotal ${invoice.subtotal_usd:,.2f} != sum of line items (${computed_subtotal:,.2f}).",
                "relevance": "arithmetic_check",
                "grounded": True,
            }
        )

    expected_total = round(invoice.subtotal_usd + invoice.tax_usd + invoice.freight_usd, 2)
    if abs(expected_total - invoice.total_usd) > 1.00:
        exposure += abs(expected_total - invoice.total_usd)
        if "TOTAL_MISMATCH" not in codes:
            codes.append("TOTAL_MISMATCH")
        citations.append(
            {
                "source": f"invoice:{invoice.invoice_number}",
                "quote": f"Billed total ${invoice.total_usd:,.2f} != subtotal+tax+freight (${expected_total:,.2f}).",
                "relevance": "arithmetic_check",
                "grounded": True,
            }
        )

    exposure = max(0.0, exposure)

    # 8. High-value policy gate (clean matches above threshold still require human Approver sign-off).
    if not codes and invoice.total_usd > settings.auto_approve_max_usd:
        codes.append("HIGH_VALUE_THRESHOLD")

    # Determine confidence & routing decision.
    entity_conf = invoice.entity_confidence if invoice.vendor_id else 0.30
    confidence = round(min(extraction.confidence, entity_conf), 3)
    if not codes and confidence >= settings.min_auto_confidence:
        decision = "auto_approve"
        case_status = "auto_approved"
        invoice.status = "auto_approved"
        summary = f"Clean 3-way match verified against PO {invoice.po_number} and PoD; auto-approved under policy."
    else:
        decision = "hitl_review"
        case_status = "open"
        invoice.status = "in_review"
        summary = (
            f"Routed for HITL review ({', '.join(codes)})."
            if codes
            else f"Low confidence ({confidence:.2f} < {settings.min_auto_confidence:.2f}); routed for review."
        )
        if extraction.summary_note and extraction.summary_note != "No conflicting clauses found in supporting document.":
            summary = f"{summary} Evidence: {extraction.summary_note}"

    assigned_role = "admin" if "PROMPT_INJECTION_DETECTED" in codes else ("approver" if exposure >= 1000 or "HIGH_VALUE_THRESHOLD" in codes else "operator")

    case = ExceptionCase(
        id=f"case-{uuid.uuid4().hex[:10]}",
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        decision=decision,
        status=case_status,
        severity=_severity_for(codes, exposure),
        exception_codes=codes,
        exposure_usd=round(exposure, 2),
        confidence=confidence,
        summary=summary,
        evidence_diff={
            "po_number": invoice.po_number,
            "po_total_usd": po.total_usd if po else None,
            "invoice_number": invoice.invoice_number,
            "invoice_total_usd": invoice.total_usd,
            "subtotal_usd": invoice.subtotal_usd,
            "tax_usd": invoice.tax_usd,
            "freight_usd": invoice.freight_usd,
            "delivered": bool(delivered_shipments),
            "pod_signed_by": delivered_shipments[0].pod_signed_by if delivered_shipments else None,
            "lines": diff_lines,
        },
        citations=citations,
        recommended_action=_recommended_action_for(codes),
        ai_provider=extraction.provider,
        extraction_latency_ms=extraction.latency_ms,
        extraction_cost_usd=extraction.cost_usd,
        prompt_injection_blocked=extraction.injection_flagged,
        assigned_role=assigned_role,
        ground_truth_label=ground_truth_label,
        ground_truth_codes=ground_truth_codes or [],
    )
    session.add(case)
    session.flush()
    return case
