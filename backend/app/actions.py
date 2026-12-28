from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ActionLog, CaseApproval, ExceptionCase, Invoice
from app.outbox import enqueue_outbox_event
from app.policies import get_active_policy
from app.retrieval import index_resolved_case_precedent
from app.security import ActorContext, require_role

_ACTION_TO_STATUS = {
    "approve": ("approved", "approved"),
    "reject": ("rejected", "rejected"),
    "credit_memo": ("credit_requested", "credit_requested"),
    "escalate": ("escalated", "in_review"),
}

_ACTION_MIN_ROLE = {
    "escalate": "operator",
    "approve": "approver",
    "reject": "approver",
    "credit_memo": "approver",
}


def execute_case_action(
    session: Session,
    actor: ActorContext,
    case_id: str,
    action: str,
    idempotency_key: str,
    note: str = "",
    settings: Settings | None = None,
) -> tuple[ExceptionCase, ActionLog, bool]:
    """Execute an idempotent, RBAC-gated HITL action with optional Maker-Checker and atomic outbox.

    Returns (case, action_log, replayed_from_idempotency).
    """
    if action not in _ACTION_TO_STATUS:
        raise HTTPException(status_code=400, detail=f"Unsupported action '{action}'")

    require_role(actor, _ACTION_MIN_ROLE[action])

    # Idempotency check: duplicate submissions return the original committed record cleanly.
    existing_log = session.execute(
        select(ActionLog).where(
            ActionLog.tenant_id == actor.tenant_id,
            ActionLog.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if existing_log is not None:
        if existing_log.case_id != case_id or existing_log.action_type != action:
            raise HTTPException(
                status_code=409,
                detail="Idempotency key was already used for a different case or action.",
            )
        case = session.get(ExceptionCase, existing_log.case_id) if existing_log.case_id else None
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        return case, existing_log, True

    case = session.execute(
        select(ExceptionCase).where(
            ExceptionCase.id == case_id,
            ExceptionCase.tenant_id == actor.tenant_id,
        )
    ).scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=404, detail="Exception case not found")

    invoice = session.get(Invoice, case.invoice_id)
    prev_status = case.status
    new_case_status, new_inv_status = _ACTION_TO_STATUS[action]

    # Prompt-injection cases require admin sign-off to approve (prevents social engineering).
    if action == "approve" and case.prompt_injection_blocked:
        require_role(actor, "admin")

    # 2-person Maker-Checker separation of duties for high-value approvals.
    mc_threshold = settings.maker_checker_threshold_usd if settings else 15000.0
    if settings is not None:
        active_pol = get_active_policy(session, settings, actor.tenant_id)
        if active_pol is not None:
            mc_threshold = active_pol.maker_checker_threshold_usd

    awaiting_second = False
    if action == "approve" and invoice is not None and invoice.total_usd >= mc_threshold:
        prior_approvals = list(
            session.execute(
                select(CaseApproval).where(
                    CaseApproval.case_id == case.id,
                    CaseApproval.decision == "approve",
                )
            ).scalars().all()
        )
        if any(ap.actor == actor.actor for ap in prior_approvals):
            raise HTTPException(
                status_code=409,
                detail="Maker-checker separation of duties requires a second distinct approver.",
            )
        session.add(
            CaseApproval(
                id=f"apr-{uuid.uuid4().hex[:10]}",
                tenant_id=actor.tenant_id,
                case_id=case.id,
                actor=actor.actor,
                actor_role=actor.role,
                decision="approve",
                note=note.strip(),
            )
        )
        session.flush()
        if len(prior_approvals) + 1 < 2:
            awaiting_second = True
            new_case_status = "pending_second_approval"
            new_inv_status = "in_review"

    case.status = new_case_status
    if invoice is not None:
        invoice.status = new_inv_status

    ext_ref = (
        f"MC-HOLD-{uuid.uuid4().hex[:6].upper()}"
        if awaiting_second
        else f"ERP-{action.upper()[:4]}-{uuid.uuid4().hex[:8].upper()}"
    )
    log_note = (
        note.strip()
        or (
            f"Approval 1/2 recorded (${invoice.total_usd:,.2f} >= maker-checker threshold ${mc_threshold:,.2f}); awaiting distinct second approver."
            if (awaiting_second and invoice is not None)
            else f"Action '{action}' executed via HITL workbench."
        )
    )
    log = ActionLog(
        id=f"act-{uuid.uuid4().hex[:10]}",
        tenant_id=actor.tenant_id,
        case_id=case.id,
        idempotency_key=idempotency_key,
        actor=actor.actor,
        actor_role=actor.role,
        action_type=action,
        previous_status=prev_status,
        new_status=new_case_status,
        note=log_note,
        external_ref=ext_ref,
        payload={
            "invoice_id": case.invoice_id,
            "exposure_usd": case.exposure_usd,
            "write_back_status": "awaiting_second_approval" if awaiting_second else "queued_outbox",
            "maker_checker_pending": awaiting_second,
        },
    )
    session.add(log)

    # Atomically enqueue ERP webhook inside the SAME DB transaction (Transactional Outbox pattern).
    if settings is not None and not awaiting_second and action in ("approve", "reject", "credit_memo"):
        enqueue_outbox_event(
            session,
            settings,
            tenant_id=actor.tenant_id,
            event_type=f"erp.invoice.{action}",
            aggregate_id=case.id,
            idempotency_key=idempotency_key,
            payload={
                "event_type": f"erp.invoice.{action}",
                "case_id": case.id,
                "invoice_id": case.invoice_id,
                "invoice_number": invoice.invoice_number if invoice else "",
                "total_usd": invoice.total_usd if invoice else 0.0,
                "external_ref": ext_ref,
                "actor": actor.actor,
                "actor_role": actor.role,
                "note": log_note,
            },
        )

    if settings is not None and not awaiting_second:
        index_resolved_case_precedent(session, settings, case, action, log.note)
    session.commit()
    session.refresh(case)
    session.refresh(log)
    return case, log, False


def rollback_action(
    session: Session,
    actor: ActorContext,
    action_id: str,
    note: str = "",
    settings: Settings | None = None,
) -> tuple[ExceptionCase, ActionLog]:
    require_role(actor, "approver")

    target = session.execute(
        select(ActionLog).where(
            ActionLog.id == action_id,
            ActionLog.tenant_id == actor.tenant_id,
        )
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Action log not found")
    if target.rolled_back:
        raise HTTPException(status_code=409, detail="Action has already been rolled back")
    if target.case_id is None or target.action_type not in _ACTION_TO_STATUS:
        raise HTTPException(status_code=400, detail="This event cannot be rolled back")

    case = session.get(ExceptionCase, target.case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Associated case not found")
    # Prevent approvers from reverting admin governance decisions on injection-flagged cases.
    if case.prompt_injection_blocked:
        require_role(actor, "admin")
    invoice = session.get(Invoice, case.invoice_id)

    prev_status = case.status
    target.rolled_back = True
    case.status = target.previous_status or "open"
    if case.status == "open":
        session.execute(delete(CaseApproval).where(CaseApproval.case_id == case.id))
    if invoice is not None:
        if case.status in {"auto_approved", "approved", "rejected", "credit_requested"}:
            invoice.status = case.status
        else:
            invoice.status = "in_review"

    rev_ref = f"ERP-REV-{uuid.uuid4().hex[:8].upper()}"
    rb_log = ActionLog(
        id=f"act-{uuid.uuid4().hex[:10]}",
        tenant_id=actor.tenant_id,
        case_id=case.id,
        idempotency_key=f"rollback:{target.id}",
        actor=actor.actor,
        actor_role=actor.role,
        action_type="rollback",
        previous_status=prev_status,
        new_status=case.status,
        note=note.strip() or f"Rolled back action {target.id} ({target.action_type}).",
        external_ref=rev_ref,
        payload={"reverted_action_id": target.id},
    )
    session.add(rb_log)

    if settings is not None:
        enqueue_outbox_event(
            session,
            settings,
            tenant_id=actor.tenant_id,
            event_type="erp.action.rolled_back",
            aggregate_id=case.id,
            idempotency_key=f"rollback:{target.id}",
            payload={
                "event_type": "erp.action.rolled_back",
                "case_id": case.id,
                "reverted_action_id": target.id,
                "new_status": case.status,
                "external_ref": rev_ref,
                "actor": actor.actor,
            },
        )
    session.commit()
    session.refresh(case)
    session.refresh(rb_log)
    return case, rb_log
