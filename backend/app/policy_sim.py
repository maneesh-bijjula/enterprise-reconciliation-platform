from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.eval_runner import MANUAL_MINUTES_PER_CASE
from app.models import ContractClause, ExceptionCase, Invoice

_STRUCTURAL_CODES = {
    "PROMPT_INJECTION_DETECTED",
    "DUPLICATE_INVOICE",
    "NEAR_DUPLICATE_INVOICE",
    "UNKNOWN_VENDOR",
    "MISSING_PO",
    "MISSING_POD",
    "FREIGHT_CAP_EXCEEDED",
    "CONTRACT_DISCOUNT_MISSING",
    "TOTAL_MISMATCH",
}


def simulate_policy(
    session: Session,
    tenant_id: str,
    price_tolerance_pct: float,
    qty_tolerance_units: int,
    auto_approve_max_usd: float,
    min_auto_confidence: float,
    enforce_contract_caps: bool = True,
) -> dict[str, Any]:
    """Non-destructively replay current tenant invoices against hypothetical policy thresholds."""
    cases = list(
        session.execute(select(ExceptionCase).where(ExceptionCase.tenant_id == tenant_id)).scalars().all()
    )
    inv_map = {
        inv.id: inv
        for inv in session.execute(select(Invoice).where(Invoice.tenant_id == tenant_id)).scalars().all()
    }
    clauses_by_vendor: dict[str, list[ContractClause]] = {}
    for cl in session.execute(select(ContractClause).where(ContractClause.tenant_id == tenant_id)).scalars().all():
        clauses_by_vendor.setdefault(cl.vendor_id, []).append(cl)

    def _metrics(decisions: list[tuple[ExceptionCase, bool, list[str], float]]) -> dict[str, Any]:
        auto_n = sum(1 for _, is_exc, _, _ in decisions if not is_exc)
        exc_n = len(decisions) - auto_n
        tp = fp = fn = tn = 0
        leaked_usd = 0.0
        for c, pred_exc, _, exp in decisions:
            if c.ground_truth_label is None:
                continue
            gt_exc = c.ground_truth_label == "hitl_review"
            if gt_exc and pred_exc:
                tp += 1
            elif not gt_exc and pred_exc:
                fp += 1
            elif gt_exc and not pred_exc:
                fn += 1
                leaked_usd += exp
            else:
                tn += 1
        prec = tp / (tp + fp) if (tp + fp) > 0 else 1.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 1.0
        f1 = (2 * prec * rec) / (prec + rec) if (prec + rec) > 0 else 0.0
        actual_exc = tp + fn
        fa = fn / actual_exc if actual_exc > 0 else 0.0
        hours_saved = ((auto_n * MANUAL_MINUTES_PER_CASE) + (exc_n * MANUAL_MINUTES_PER_CASE * 0.6)) / 60.0
        return {
            "total_cases": len(decisions),
            "auto_approved": auto_n,
            "hitl_review": exc_n,
            "auto_resolution_rate": round(auto_n / len(decisions), 4) if decisions else 0.0,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "false_approval_rate": round(fa, 4),
            "dollars_at_risk_leaked": round(leaked_usd, 2),
            "estimated_hours_saved": round(hours_saved, 2),
        }

    baseline_rows: list[tuple[ExceptionCase, bool, list[str], float]] = []
    sim_rows: list[tuple[ExceptionCase, bool, list[str], float]] = []
    deltas: list[dict[str, Any]] = []

    for c in cases:
        inv = inv_map.get(c.invoice_id)
        base_exc = c.decision == "hitl_review"
        baseline_rows.append((c, base_exc, list(c.exception_codes or []), c.exposure_usd))

        diff = c.evidence_diff or {}
        sim_codes = [code for code in (c.exception_codes or []) if code in _STRUCTURAL_CODES]
        if not enforce_contract_caps:
            sim_codes = [code for code in sim_codes if code not in ("FREIGHT_CAP_EXCEEDED", "CONTRACT_DISCOUNT_MISSING")]

        vendor_clauses = clauses_by_vendor.get(inv.vendor_id, []) if (inv and inv.vendor_id) else []
        for ln in diff.get("lines", []):
            po_p = ln.get("po_unit_price")
            inv_p = float(ln.get("invoiced_unit_price") or 0.0)
            po_q = ln.get("po_qty")
            recv_q = ln.get("received_qty")
            inv_q = int(ln.get("invoiced_qty") or 0)
            sku = str(ln.get("sku") or "").strip().upper()
            if po_p and po_p > 0:
                pct_diff = ((inv_p - po_p) / po_p) * 100.0
                if pct_diff > price_tolerance_pct and "PRICE_VARIANCE" not in sim_codes:
                    sim_codes.append("PRICE_VARIANCE")
            elif diff.get("po_total_usd") is not None and po_q is None:
                if "QUANTITY_MISMATCH" not in sim_codes:
                    sim_codes.append("QUANTITY_MISMATCH")
            if diff.get("delivered") and recv_q is not None and inv_q > recv_q + qty_tolerance_units:
                if "QUANTITY_MISMATCH" not in sim_codes:
                    sim_codes.append("QUANTITY_MISMATCH")
            if enforce_contract_caps:
                for cl in vendor_clauses:
                    if cl.clause_type == "price_cap" and cl.sku and cl.sku.strip().upper() == sku and cl.max_unit_price is not None:
                        if inv_p > cl.max_unit_price + 0.005 and "PRICE_VARIANCE" not in sim_codes:
                            sim_codes.append("PRICE_VARIANCE")

        inv_total = float(diff.get("invoice_total_usd") or (inv.total_usd if inv else 0.0))
        if not sim_codes and inv_total > auto_approve_max_usd:
            sim_codes.append("HIGH_VALUE_THRESHOLD")

        sim_exc = bool(sim_codes) or c.confidence < min_auto_confidence
        sim_rows.append((c, sim_exc, sim_codes, c.exposure_usd))

        if base_exc != sim_exc:
            gt_exc = c.ground_truth_label == "hitl_review"
            change_type = "leaked_exception" if (not sim_exc and gt_exc) else ("newly_auto_approved" if not sim_exc else "newly_flagged")
            deltas.append(
                {
                    "case_id": c.id,
                    "invoice_number": inv.invoice_number if inv else c.invoice_id,
                    "baseline_decision": "hitl_review" if base_exc else "auto_approve",
                    "simulated_decision": "hitl_review" if sim_exc else "auto_approve",
                    "change_type": change_type,
                    "exposure_usd": c.exposure_usd,
                    "invoice_total_usd": inv_total,
                    "baseline_codes": list(c.exception_codes or []),
                    "simulated_codes": sim_codes,
                }
            )

    deltas.sort(key=lambda d: (0 if d["change_type"] == "leaked_exception" else 1, -d["exposure_usd"]))
    return {
        "thresholds": {
            "price_tolerance_pct": price_tolerance_pct,
            "qty_tolerance_units": qty_tolerance_units,
            "auto_approve_max_usd": auto_approve_max_usd,
            "min_auto_confidence": min_auto_confidence,
            "enforce_contract_caps": enforce_contract_caps,
        },
        "baseline": _metrics(baseline_rows),
        "simulated": _metrics(sim_rows),
        "deltas": deltas,
    }
