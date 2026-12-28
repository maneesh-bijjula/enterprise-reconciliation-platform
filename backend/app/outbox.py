from __future__ import annotations

import hashlib
import hmac
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import OutboxEvent

# Per-tenant fault-injection switch for demonstrating outbox retries -> dead-letter -> recovery live.
_FAULT_LOCK = threading.Lock()
_SIMULATED_FAILURES: dict[str, int] = {}


def set_simulated_outage(tenant_id: str, fail_count: int) -> int:
    with _FAULT_LOCK:
        _SIMULATED_FAILURES[tenant_id] = max(0, int(fail_count))
        return _SIMULATED_FAILURES[tenant_id]


def get_simulated_outage(tenant_id: str) -> int:
    with _FAULT_LOCK:
        return _SIMULATED_FAILURES.get(tenant_id, 0)


def _consume_simulated_failure(tenant_id: str) -> bool:
    with _FAULT_LOCK:
        remaining = _SIMULATED_FAILURES.get(tenant_id, 0)
        if remaining > 0:
            _SIMULATED_FAILURES[tenant_id] = remaining - 1
            return True
        return False


def sign_webhook_payload(secret: str, timestamp: str, body: str) -> str:
    msg = f"{timestamp}.{body}".encode()
    digest = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def enqueue_outbox_event(
    session: Session,
    settings: Settings,
    tenant_id: str,
    event_type: str,
    aggregate_id: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> OutboxEvent:
    """Enqueue an outbox row atomically inside the caller's active database transaction."""
    ts = str(int(datetime.now(UTC).timestamp()))
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    sig = sign_webhook_payload(settings.erp_webhook_secret, ts, body)
    ev = OutboxEvent(
        id=f"obx-{uuid.uuid4().hex[:10]}",
        tenant_id=tenant_id,
        event_type=event_type,
        aggregate_id=aggregate_id,
        idempotency_key=idempotency_key,
        payload_json=payload,
        target_url=settings.erp_webhook_url or "internal://erp-sandbox-webhook",
        signature_sha256=sig,
        status="pending",
        attempts=0,
        max_attempts=3,
        next_attempt_at=datetime.now(UTC),
        last_error="",
    )
    session.add(ev)
    return ev


def _deliver_event(ev: OutboxEvent, settings: Settings) -> tuple[bool, str]:
    ts = str(int(datetime.now(UTC).timestamp()))
    body = json.dumps(ev.payload_json, separators=(",", ":"), sort_keys=True)
    sig = sign_webhook_payload(settings.erp_webhook_secret, ts, body)
    ev.signature_sha256 = sig

    if settings.erp_webhook_url:
        try:
            with httpx.Client(timeout=5.0) as client:
                resp = client.post(
                    settings.erp_webhook_url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-Reconcile-Signature": sig,
                        "X-Reconcile-Timestamp": ts,
                        "X-Idempotency-Key": ev.idempotency_key,
                        "X-Event-Type": ev.event_type,
                    },
                )
            if 200 <= resp.status_code < 300:
                return True, ""
            return False, f"ERP webhook returned HTTP {resp.status_code}"
        except Exception as exc:
            return False, str(exc)[:240]

    # Sandbox receiver: respects simulated outage counter so retries & dead-letter are demoable.
    if _consume_simulated_failure(ev.tenant_id):
        return False, "503 Service Unavailable (simulated downstream ERP outage)"
    return True, ""


def _ensure_aware(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def process_outbox_once(
    session: Session,
    settings: Settings,
    tenant_id: str | None = None,
    force_due: bool = False,
    limit: int = 25,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    stmt = select(OutboxEvent).where(OutboxEvent.status.in_(["pending", "retry"])).order_by(OutboxEvent.created_at)
    if tenant_id:
        stmt = stmt.where(OutboxEvent.tenant_id == tenant_id)
    events = list(session.execute(stmt.limit(limit)).scalars().all())

    delivered = retried = dead_lettered = skipped = 0
    for ev in events:
        if not force_due and _ensure_aware(ev.next_attempt_at) > now:
            skipped += 1
            continue
        ev.attempts += 1
        ok, err = _deliver_event(ev, settings)
        if ok:
            ev.status = "delivered"
            ev.last_error = ""
            ev.delivered_at = datetime.now(UTC)
            delivered += 1
        else:
            ev.last_error = err
            if ev.attempts >= ev.max_attempts:
                ev.status = "dead_letter"
                dead_lettered += 1
            else:
                backoff_s = min(60, 2 ** ev.attempts)
                ev.status = "retry"
                ev.next_attempt_at = datetime.now(UTC) + timedelta(seconds=backoff_s)
                retried += 1
    session.commit()
    return {
        "processed": delivered + retried + dead_lettered,
        "delivered": delivered,
        "retried": retried,
        "dead_lettered": dead_lettered,
        "skipped": skipped,
    }


def retry_outbox_event(session: Session, tenant_id: str, event_id: str) -> OutboxEvent:
    ev = session.execute(
        select(OutboxEvent).where(OutboxEvent.id == event_id, OutboxEvent.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if ev is None:
        raise HTTPException(status_code=404, detail="Outbox event not found")
    if ev.status == "delivered":
        raise HTTPException(status_code=409, detail="Outbox event is already delivered")
    ev.status = "pending"
    ev.attempts = 0
    ev.last_error = ""
    ev.next_attempt_at = datetime.now(UTC)
    session.commit()
    session.refresh(ev)
    return ev
