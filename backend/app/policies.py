from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ActionLog, PolicyVersion
from app.security import ActorContext, require_role


def get_active_policy(session: Session, settings: Settings, tenant_id: str) -> PolicyVersion | None:
    return session.execute(
        select(PolicyVersion)
        .where(PolicyVersion.tenant_id == tenant_id, PolicyVersion.status == "active")
        .order_by(desc(PolicyVersion.version))
    ).scalars().first()


def ensure_default_policy(session: Session, settings: Settings, tenant_id: str) -> PolicyVersion:
    existing = get_active_policy(session, settings, tenant_id)
    if existing is not None:
        return existing
    policy = PolicyVersion(
        id=f"pol-{uuid.uuid4().hex[:10]}",
        tenant_id=tenant_id,
        version=1,
        name="Production Baseline v1",
        status="active",
        price_tolerance_pct=settings.price_tolerance_pct,
        qty_tolerance_units=settings.qty_tolerance_units,
        auto_approve_max_usd=settings.auto_approve_max_usd,
        maker_checker_threshold_usd=settings.maker_checker_threshold_usd,
        min_auto_confidence=settings.min_auto_confidence,
        enforce_contract_caps=True,
        notes="Initial baseline thresholds from customer discovery.",
        created_by="platform-bootstrap",
        promoted_by="platform-bootstrap",
        promoted_at=datetime.now(UTC),
    )
    session.add(policy)
    session.flush()
    return policy


def create_policy_draft(
    session: Session,
    actor: ActorContext,
    name: str,
    price_tolerance_pct: float,
    qty_tolerance_units: int,
    auto_approve_max_usd: float,
    maker_checker_threshold_usd: float,
    min_auto_confidence: float,
    enforce_contract_caps: bool,
    notes: str = "",
) -> PolicyVersion:
    require_role(actor, "approver")
    max_ver = session.execute(
        select(func.coalesce(func.max(PolicyVersion.version), 0)).where(PolicyVersion.tenant_id == actor.tenant_id)
    ).scalar_one()
    pol = PolicyVersion(
        id=f"pol-{uuid.uuid4().hex[:10]}",
        tenant_id=actor.tenant_id,
        version=int(max_ver) + 1,
        name=name.strip()[:120] or f"Policy v{int(max_ver) + 1}",
        status="draft",
        price_tolerance_pct=price_tolerance_pct,
        qty_tolerance_units=qty_tolerance_units,
        auto_approve_max_usd=auto_approve_max_usd,
        maker_checker_threshold_usd=maker_checker_threshold_usd,
        min_auto_confidence=min_auto_confidence,
        enforce_contract_caps=enforce_contract_caps,
        notes=notes.strip()[:500],
        created_by=actor.actor,
    )
    session.add(pol)
    session.add(
        ActionLog(
            id=f"act-{uuid.uuid4().hex[:10]}",
            tenant_id=actor.tenant_id,
            idempotency_key=f"policy_draft:{pol.id}",
            actor=actor.actor,
            actor_role=actor.role,
            action_type="policy_draft",
            new_status="draft",
            note=f"Saved policy draft v{pol.version} ({pol.name}).",
            external_ref=f"POL-V{pol.version}",
        )
    )
    session.commit()
    session.refresh(pol)
    return pol


def promote_policy_version(session: Session, actor: ActorContext, policy_id: str) -> PolicyVersion:
    require_role(actor, "admin")
    target = session.execute(
        select(PolicyVersion).where(PolicyVersion.id == policy_id, PolicyVersion.tenant_id == actor.tenant_id)
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Policy version not found")
    if target.status == "active":
        return target

    prior_active = list(
        session.execute(
            select(PolicyVersion).where(PolicyVersion.tenant_id == actor.tenant_id, PolicyVersion.status == "active")
        ).scalars().all()
    )
    prev_ver = prior_active[0].version if prior_active else None
    for old in prior_active:
        old.status = "archived"

    prev_status = target.status
    target.status = "active"
    target.promoted_by = actor.actor
    target.promoted_at = datetime.now(UTC)

    session.add(
        ActionLog(
            id=f"act-{uuid.uuid4().hex[:10]}",
            tenant_id=actor.tenant_id,
            idempotency_key=f"policy_promote:{target.id}:{uuid.uuid4().hex[:6]}",
            actor=actor.actor,
            actor_role=actor.role,
            action_type="policy_promote",
            previous_status=f"v{prev_ver}" if prev_ver else prev_status,
            new_status=f"v{target.version}",
            note=f"Promoted policy v{target.version} ({target.name}) to active.",
            external_ref=f"POL-V{target.version}",
        )
    )
    session.commit()
    session.refresh(target)
    return target
