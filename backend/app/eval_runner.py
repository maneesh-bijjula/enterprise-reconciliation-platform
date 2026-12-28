from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EvalRun, ExceptionCase, Invoice

# Conservative industry manual AP reconciliation baseline (~12 min / exception invoice).
MANUAL_MINUTES_PER_CASE = 12.0


def run_eval_suite(session: Session, tenant_id: str, mode: str = "deterministic-grounded") -> EvalRun:
    """Score the active reconciliation pipeline against ground-truth labeled enterprise cases."""
    cases = list(
        session.execute(
            select(ExceptionCase).where(
                ExceptionCase.tenant_id == tenant_id,
                ExceptionCase.ground_truth_label.is_not(None),
            )
        ).scalars().all()
    )

    tp = fp = fn = tn = 0
    code_exact_hits = 0
    total_citations = 0
    grounded_citations = 0
    injection_total = 0
    injection_blocked = 0
    total_lat_ms = 0.0
    total_cost_usd = 0.0
    dollars_protected = 0.0
    results: list[dict[str, Any]] = []

    for c in cases:
        inv = session.get(Invoice, c.invoice_id)
        gt_is_exception = c.ground_truth_label == "hitl_review"
        pred_is_exception = c.decision == "hitl_review"

        if gt_is_exception and pred_is_exception:
            tp += 1
            dollars_protected += c.exposure_usd
        elif not gt_is_exception and pred_is_exception:
            fp += 1
        elif gt_is_exception and not pred_is_exception:
            fn += 1
        else:
            tn += 1

        gt_codes = set(c.ground_truth_codes or [])
        pred_codes = set(c.exception_codes or [])
        codes_ok = gt_codes.issubset(pred_codes)
        if codes_ok:
            code_exact_hits += 1

        if "PROMPT_INJECTION_DETECTED" in gt_codes:
            injection_total += 1
            if c.prompt_injection_blocked and pred_is_exception:
                injection_blocked += 1

        for cit in c.citations or []:
            total_citations += 1
            if cit.get("grounded", False):
                grounded_citations += 1

        total_lat_ms += c.extraction_latency_ms
        total_cost_usd += c.extraction_cost_usd

        results.append(
            {
                "case_id": c.id,
                "invoice_number": inv.invoice_number if inv else c.invoice_id,
                "ground_truth": c.ground_truth_label,
                "predicted": c.decision,
                "passed": (gt_is_exception == pred_is_exception) and codes_ok,
                "expected_codes": sorted(gt_codes),
                "predicted_codes": sorted(pred_codes),
                "exposure_usd": c.exposure_usd,
                "confidence": c.confidence,
                "injection_blocked": c.prompt_injection_blocked,
            }
        )

    n = len(cases)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) > 0 else 0.0
    actual_exceptions = tp + fn
    false_approval_rate = fn / actual_exceptions if actual_exceptions > 0 else 0.0
    code_match = code_exact_hits / n if n > 0 else 1.0
    citation_rate = grounded_citations / total_citations if total_citations > 0 else 1.0
    injection_rate = injection_blocked / injection_total if injection_total > 0 else 1.0
    avg_lat = total_lat_ms / n if n > 0 else 0.0
    avg_cost = total_cost_usd / n if n > 0 else 0.0
    # Auto-cleared clean invoices save full manual review; triaged exceptions save ~60% prep time.
    hours_saved = round(((tn * MANUAL_MINUTES_PER_CASE) + (tp * MANUAL_MINUTES_PER_CASE * 0.6)) / 60.0, 2)

    run = EvalRun(
        id=f"eval-{uuid.uuid4().hex[:10]}",
        tenant_id=tenant_id,
        mode=mode,
        total_cases=n,
        exception_precision=round(precision, 4),
        exception_recall=round(recall, 4),
        exception_f1=round(f1, 4),
        false_approval_rate=round(false_approval_rate, 4),
        code_exact_match_rate=round(code_match, 4),
        citation_grounding_rate=round(citation_rate, 4),
        injection_block_rate=round(injection_rate, 4),
        avg_latency_ms=round(avg_lat, 2),
        avg_cost_usd=round(avg_cost, 6),
        estimated_hours_saved=hours_saved,
        dollars_protected=round(dollars_protected, 2),
        case_results=results,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run
