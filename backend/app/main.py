from __future__ import annotations

import asyncio
import csv
import hmac
import io
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session

from app.actions import execute_case_action, rollback_action
from app.auth import issue_hs256_jwt
from app.config import Settings, load_settings
from app.db import Database
from app.eval_runner import run_eval_suite
from app.ingestion import (
    dismiss_quarantine_record,
    ingest_po_csv,
    ingest_single_invoice,
    replay_quarantine_record,
)
from app.models import (
    ActionLog,
    CaseApproval,
    ContractClause,
    EvalRun,
    EvidenceDoc,
    ExceptionCase,
    IngestionBatch,
    Invoice,
    OutboxEvent,
    PolicyVersion,
    PurchaseOrder,
    QuarantineRecord,
    Shipment,
    Vendor,
)
from app.observability import MetricsRegistry, log_access
from app.outbox import get_simulated_outage, process_outbox_once, retry_outbox_event, set_simulated_outage
from app.pdf_parser import MAX_PDF_BYTES, build_sample_invoice_pdf, parse_invoice_pdf
from app.policies import create_policy_draft, ensure_default_policy, promote_policy_version
from app.policy_sim import simulate_policy
from app.retrieval import search_knowledge
from app.schemas import (
    ActionRequest,
    InvoiceLineInput,
    OutboxFaultRequest,
    PolicySimulateRequest,
    PolicyVersionCreateRequest,
    QuarantineDismissRequest,
    QuarantineReplayRequest,
    RawInvoiceIngestRequest,
    RollbackRequest,
    SchemaDriftBatchRequest,
    TokenRequest,
)
from app.security import ActorContext, extract_actor, require_role
from app.seed import SAMPLE_DRIFT_CSV, seed_demo_data


def _csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection on untrusted string cells."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


def _serialize_case(
    session: Session,
    c: ExceptionCase,
    invoices_map: dict[str, Invoice] | None = None,
    vendors_map: dict[str, Vendor] | None = None,
    docs_map: dict[str, EvidenceDoc] | None = None,
    approvals_map: dict[str, list[CaseApproval]] | None = None,
) -> dict[str, Any]:
    inv = invoices_map.get(c.invoice_id) if invoices_map is not None else session.get(Invoice, c.invoice_id)
    vendor = (
        vendors_map.get(inv.vendor_id)
        if (inv and inv.vendor_id and vendors_map is not None)
        else (session.get(Vendor, inv.vendor_id) if (inv and inv.vendor_id) else None)
    )
    doc = (
        docs_map.get(inv.evidence_doc_id)
        if (inv and inv.evidence_doc_id and docs_map is not None)
        else (session.get(EvidenceDoc, inv.evidence_doc_id) if (inv and inv.evidence_doc_id) else None)
    )
    approvals = (
        approvals_map.get(c.id, [])
        if approvals_map is not None
        else list(session.execute(select(CaseApproval).where(CaseApproval.case_id == c.id)).scalars().all())
    )
    return {
        "id": c.id,
        "invoice_id": c.invoice_id,
        "invoice_number": inv.invoice_number if inv else "",
        "po_number": inv.po_number if inv else "",
        "raw_vendor_name": inv.raw_vendor_name if inv else "",
        "resolved_vendor_name": vendor.canonical_name if vendor else None,
        "entity_confidence": inv.entity_confidence if inv else 0.0,
        "invoice_total_usd": inv.total_usd if inv else 0.0,
        "invoice_date": inv.invoice_date if inv else "",
        "decision": c.decision,
        "status": c.status,
        "severity": c.severity,
        "exception_codes": c.exception_codes,
        "exposure_usd": c.exposure_usd,
        "confidence": c.confidence,
        "summary": c.summary,
        "evidence_diff": c.evidence_diff,
        "citations": c.citations,
        "recommended_action": c.recommended_action,
        "ai_provider": c.ai_provider,
        "extraction_latency_ms": c.extraction_latency_ms,
        "extraction_cost_usd": c.extraction_cost_usd,
        "prompt_injection_blocked": c.prompt_injection_blocked,
        "assigned_role": c.assigned_role,
        "evidence_doc": (
            {
                "id": doc.id,
                "title": doc.title,
                "sender": doc.sender,
                "body": doc.body,
                "injection_flagged": doc.injection_flagged,
                "injection_findings": doc.injection_findings,
            }
            if doc
            else None
        ),
        "lineage": inv.lineage if inv else {},
        "approvals": [
            {
                "actor": ap.actor,
                "actor_role": ap.actor_role,
                "decision": ap.decision,
                "note": ap.note,
                "created_at": ap.created_at.isoformat() if ap.created_at else "",
            }
            for ap in approvals
        ],
        "created_at": c.created_at.isoformat() if c.created_at else "",
    }


def _serialize_policy(p: PolicyVersion) -> dict[str, Any]:
    return {
        "id": p.id,
        "version": p.version,
        "name": p.name,
        "status": p.status,
        "price_tolerance_pct": p.price_tolerance_pct,
        "qty_tolerance_units": p.qty_tolerance_units,
        "auto_approve_max_usd": p.auto_approve_max_usd,
        "maker_checker_threshold_usd": p.maker_checker_threshold_usd,
        "min_auto_confidence": p.min_auto_confidence,
        "enforce_contract_caps": p.enforce_contract_caps,
        "notes": p.notes,
        "created_by": p.created_by,
        "promoted_by": p.promoted_by,
        "created_at": p.created_at.isoformat() if p.created_at else "",
        "promoted_at": p.promoted_at.isoformat() if p.promoted_at else "",
    }


def _serialize_outbox(e: OutboxEvent) -> dict[str, Any]:
    return {
        "id": e.id,
        "event_type": e.event_type,
        "aggregate_id": e.aggregate_id,
        "idempotency_key": e.idempotency_key,
        "target_url": e.target_url,
        "signature_sha256": e.signature_sha256,
        "status": e.status,
        "attempts": e.attempts,
        "max_attempts": e.max_attempts,
        "last_error": e.last_error,
        "next_attempt_at": e.next_attempt_at.isoformat() if e.next_attempt_at else "",
        "delivered_at": e.delivered_at.isoformat() if e.delivered_at else "",
        "created_at": e.created_at.isoformat() if e.created_at else "",
    }


def create_app(settings: Settings | None = None, auto_seed: bool = True) -> FastAPI:
    cfg = settings or load_settings()
    database = Database(cfg.database_url)
    database.init()
    if auto_seed:
        with database.session() as sess:
            seed_demo_data(sess, cfg)
            ensure_default_policy(sess, cfg, "acme-ops")
            sess.commit()

    metrics = MetricsRegistry()

    async def _outbox_loop() -> None:
        while True:
            await asyncio.sleep(3.0)
            with suppress(Exception), database.session() as sess:
                process_outbox_once(sess, cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task: asyncio.Task[None] | None = None
        if cfg.outbox_worker_enabled:
            task = asyncio.create_task(_outbox_loop())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Enterprise Reconciliation Platform", version="3.0.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = database
    app.state.metrics = metrics

    if cfg.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.allowed_origins,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "Authorization", "X-Admin-Key", "X-Actor-Role", "X-Actor-Name", "X-Tenant-Id"],
        )

    def get_session():
        yield from database.dependency()

    def get_actor(request: Request) -> ActorContext:
        return extract_actor(request, cfg.admin_api_key, auth_mode=cfg.auth_mode, jwt_secret=cfg.jwt_secret)

    @app.middleware("http")
    async def security_headers_and_observability(request: Request, call_next):
        req_id = (request.headers.get("X-Request-Id") or "").strip()[:64] or uuid.uuid4().hex[:16]
        t0 = time.perf_counter()
        response = await call_next(request)
        elapsed_s = time.perf_counter() - t0
        response.headers.setdefault("X-Request-Id", req_id)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        path = request.url.path
        metrics.observe_request(request.method, path, response.status_code, elapsed_s)
        if not path.startswith("/assets/") and path != "/metrics":
            log_access(
                request_id=req_id,
                method=request.method,
                path=path,
                status=response.status_code,
                duration_ms=elapsed_s * 1000.0,
                tenant_id=request.headers.get("X-Tenant-Id", ""),
                actor_role=request.headers.get("X-Actor-Role", ""),
            )
        return response

    @app.get("/metrics")
    def prometheus_metrics(session: Session = Depends(get_session)):
        body = metrics.render_prometheus(session)
        return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.post("/api/auth/token")
    def issue_token(body: TokenRequest, request: Request) -> dict[str, Any]:
        if cfg.auth_mode == "jwt":
            presented = request.headers.get("X-Admin-Key", "").strip()
            if not cfg.admin_api_key or not presented or not hmac.compare_digest(presented, cfg.admin_api_key):
                raise HTTPException(
                    status_code=401,
                    detail="Valid X-Admin-Key required to mint JWT tokens in AUTH_MODE=jwt.",
                )
        token = issue_hs256_jwt(
            secret=cfg.jwt_secret,
            subject=body.actor.strip(),
            role=body.role,
            tenant_id=body.tenant_id.strip(),
            ttl_seconds=cfg.jwt_ttl_seconds,
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": cfg.jwt_ttl_seconds,
            "auth_mode": cfg.auth_mode,
        }

    @app.get("/healthz")
    def healthz():
        try:
            with database.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as exc:
            return JSONResponse(status_code=503, content={"status": "unhealthy", "error": str(exc)[:120]})
        return {
            "status": "ok",
            "version": "3.0.0",
            "database_dialect": database.engine.dialect.name,
            "retrieval_backend": "pgvector-hnsw" if database.engine.dialect.name == "postgresql" else "sqlite-cosine",
            "auth_mode": cfg.auth_mode,
            "llm_mode": f"openai-compatible:{cfg.llm_model}" if cfg.llm_base_url else "deterministic-grounded",
        }

    @app.get("/api/stats")
    def stats(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        cases = list(session.execute(select(ExceptionCase).where(ExceptionCase.tenant_id == actor.tenant_id)).scalars().all())
        quarantined = list(session.execute(select(QuarantineRecord).where(QuarantineRecord.tenant_id == actor.tenant_id)).scalars().all())

        auto_approved = sum(1 for c in cases if c.decision == "auto_approve")
        open_exc = sum(1 for c in cases if c.status in ("open", "escalated", "pending_second_approval"))
        resolved_human = sum(1 for c in cases if c.status in ("approved", "rejected", "credit_requested"))
        total_exposure = round(sum(c.exposure_usd for c in cases if c.status in ("open", "escalated", "pending_second_approval")), 2)
        protected = round(sum(c.exposure_usd for c in cases if c.decision == "hitl_review"), 2)
        injections = sum(1 for c in cases if c.prompt_injection_blocked)

        breakdown: dict[str, int] = {}
        for c in cases:
            for code in c.exception_codes or []:
                breakdown[code] = breakdown.get(code, 0) + 1

        total = len(cases)
        return {
            "total_invoices": total,
            "auto_approved": auto_approved,
            "open_exceptions": open_exc,
            "resolved_by_human": resolved_human,
            "quarantined_records": sum(1 for q in quarantined if not q.resolved),
            "total_exposure_usd": total_exposure,
            "dollars_protected_usd": protected,
            "auto_resolution_rate": round(auto_approved / total, 4) if total else 0.0,
            "estimated_hours_saved": round(((auto_approved * 12.0) + ((total - auto_approved) * 7.2)) / 60.0, 2),
            "prompt_injections_blocked": injections,
            "exception_breakdown": dict(sorted(breakdown.items(), key=lambda kv: -kv[1])),
            "llm_mode": f"openai-compatible:{cfg.llm_model}" if cfg.llm_base_url else "deterministic-grounded",
            "database_dialect": database.engine.dialect.name,
        }

    @app.get("/api/cases")
    def list_cases(
        status: str | None = Query(None),
        severity: str | None = Query(None),
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        stmt = select(ExceptionCase).where(ExceptionCase.tenant_id == actor.tenant_id).order_by(desc(ExceptionCase.exposure_usd), desc(ExceptionCase.created_at))
        if status and status != "all":
            stmt = stmt.where(ExceptionCase.status == status)
        if severity and severity != "all":
            stmt = stmt.where(ExceptionCase.severity == severity)
        cases = list(session.execute(stmt).scalars().all())
        inv_ids = {c.invoice_id for c in cases}
        invoices_map = (
            {
                inv.id: inv
                for inv in session.execute(select(Invoice).where(Invoice.id.in_(inv_ids))).scalars().all()
            }
            if inv_ids
            else {}
        )
        vendor_ids = {inv.vendor_id for inv in invoices_map.values() if inv.vendor_id}
        vendors_map = (
            {
                v.id: v
                for v in session.execute(select(Vendor).where(Vendor.id.in_(vendor_ids))).scalars().all()
            }
            if vendor_ids
            else {}
        )
        doc_ids = {inv.evidence_doc_id for inv in invoices_map.values() if inv.evidence_doc_id}
        docs_map = (
            {
                d.id: d
                for d in session.execute(select(EvidenceDoc).where(EvidenceDoc.id.in_(doc_ids))).scalars().all()
            }
            if doc_ids
            else {}
        )
        case_ids = {c.id for c in cases}
        approvals_map: dict[str, list[CaseApproval]] = {}
        if case_ids:
            for ap in session.execute(select(CaseApproval).where(CaseApproval.case_id.in_(case_ids))).scalars().all():
                approvals_map.setdefault(ap.case_id, []).append(ap)
        return {"items": [_serialize_case(session, c, invoices_map, vendors_map, docs_map, approvals_map) for c in cases]}

    @app.get("/api/cases/{case_id}")
    def get_case(case_id: str, actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        case = session.execute(
            select(ExceptionCase).where(ExceptionCase.id == case_id, ExceptionCase.tenant_id == actor.tenant_id)
        ).scalar_one_or_none()
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        payload = _serialize_case(session, case)
        inv = session.get(Invoice, case.invoice_id)
        query_text = " ".join(
            [
                " ".join(case.exception_codes or []),
                case.summary,
                " ".join(ln.get("sku", "") for ln in (case.evidence_diff or {}).get("lines", [])),
            ]
        )
        payload["similar_context"] = search_knowledge(
            session,
            cfg,
            tenant_id=actor.tenant_id,
            query=query_text,
            vendor_id=inv.vendor_id if inv else None,
            top_k=4,
            exclude_source_id=case.id,
        )
        return payload

    @app.post("/api/cases/{case_id}/actions")
    def act_on_case(
        case_id: str,
        body: ActionRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        case, log, replayed = execute_case_action(
            session, actor, case_id, body.action, body.idempotency_key, body.note, settings=cfg
        )
        return {
            "replayed_idempotent": replayed,
            "case": _serialize_case(session, case),
            "action": {
                "id": log.id,
                "action_type": log.action_type,
                "actor": log.actor,
                "actor_role": log.actor_role,
                "external_ref": log.external_ref,
                "previous_status": log.previous_status,
                "new_status": log.new_status,
            },
        }

    @app.post("/api/actions/{action_id}/rollback")
    def rollback(
        action_id: str,
        body: RollbackRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        case, rb_log = rollback_action(session, actor, action_id, body.note, settings=cfg)
        return {
            "case": _serialize_case(session, case),
            "rollback_action": {
                "id": rb_log.id,
                "external_ref": rb_log.external_ref,
                "new_status": rb_log.new_status,
            },
        }

    @app.get("/api/ingest/batches")
    def list_batches(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        batches = list(
            session.execute(
                select(IngestionBatch).where(IngestionBatch.tenant_id == actor.tenant_id).order_by(desc(IngestionBatch.created_at))
            ).scalars().all()
        )
        quarantined = list(
            session.execute(
                select(QuarantineRecord).where(QuarantineRecord.tenant_id == actor.tenant_id).order_by(desc(QuarantineRecord.created_at))
            ).scalars().all()
        )
        return {
            "batches": [
                {
                    "id": b.id,
                    "connector": b.connector,
                    "filename": b.filename,
                    "status": b.status,
                    "total_rows": b.total_rows,
                    "ingested_rows": b.ingested_rows,
                    "deduped_rows": b.deduped_rows,
                    "quarantined_rows": b.quarantined_rows,
                    "schema_drift": b.schema_drift,
                    "duration_ms": b.duration_ms,
                    "created_at": b.created_at.isoformat() if b.created_at else "",
                }
                for b in batches
            ],
            "quarantined": [
                {
                    "id": q.id,
                    "batch_id": q.batch_id,
                    "connector": q.connector,
                    "row_number": q.row_number,
                    "reason": q.reason,
                    "raw_payload": q.raw_payload,
                    "resolved": q.resolved,
                    "resolution_note": q.resolution_note,
                    "resolved_by": q.resolved_by,
                    "created_at": q.created_at.isoformat() if q.created_at else "",
                }
                for q in quarantined
            ],
            "sample_drift_csv": SAMPLE_DRIFT_CSV,
        }

    @app.post("/api/ingest/quarantine/{record_id}/replay")
    def replay_quarantine(
        record_id: str,
        body: QuarantineReplayRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        qr, po = replay_quarantine_record(session, actor, record_id, body.payload, body.note)
        return {
            "quarantine_id": qr.id,
            "resolved": qr.resolved,
            "po_number": po.po_number,
            "po_total_usd": po.total_usd,
            "resolution_note": qr.resolution_note,
        }

    @app.post("/api/ingest/quarantine/{record_id}/dismiss")
    def dismiss_quarantine(
        record_id: str,
        body: QuarantineDismissRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        qr = dismiss_quarantine_record(session, actor, record_id, body.note)
        return {
            "quarantine_id": qr.id,
            "resolved": qr.resolved,
            "resolution_note": qr.resolution_note,
        }

    @app.get("/api/ingest/sample.pdf")
    def download_sample_pdf(variant: str = Query("variance")):
        filename, pdf_bytes = build_sample_invoice_pdf(variant)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    @app.post("/api/ingest/pdf")
    async def upload_pdf_invoice(
        file: UploadFile = File(...),
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        raw = await file.read(MAX_PDF_BYTES + 1)
        filename = (file.filename or "uploaded_invoice.pdf")[:200]
        try:
            parsed = parse_invoice_pdf(raw, fallback_filename=filename)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        req = RawInvoiceIngestRequest(
            filename=filename,
            invoice_number=parsed.invoice_number,
            po_number=parsed.po_number,
            vendor_name=parsed.vendor_name,
            invoice_date=parsed.invoice_date,
            subtotal_usd=parsed.subtotal_usd,
            tax_usd=parsed.tax_usd,
            freight_usd=parsed.freight_usd,
            total_usd=parsed.total_usd,
            lines=[
                InvoiceLineInput(
                    sku=ln["sku"],
                    description=ln["description"],
                    quantity=ln["quantity"],
                    unit_price=ln["unit_price"],
                )
                for ln in parsed.lines
            ],
            evidence_text=parsed.raw_text,
            evidence_title=f"PDF Text — {filename}",
        )
        inv, case = ingest_single_invoice(session, cfg, actor, req)
        return {
            "invoice_id": inv.id,
            "parsed": {
                "filename": filename,
                "page_count": parsed.page_count,
                "invoice_number": parsed.invoice_number,
                "po_number": parsed.po_number,
                "vendor_name": parsed.vendor_name,
                "line_count": len(parsed.lines),
                "total_usd": parsed.total_usd,
            },
            "case": _serialize_case(session, case),
        }

    @app.get("/api/search/knowledge")
    def search_kb(
        q: str = Query(..., min_length=1, max_length=500),
        vendor_id: str | None = Query(None),
        chunk_type: str | None = Query(None),
        top_k: int = Query(5, ge=1, le=20),
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        return search_knowledge(
            session,
            cfg,
            tenant_id=actor.tenant_id,
            query=q,
            vendor_id=vendor_id or None,
            chunk_type=chunk_type or None,
            top_k=top_k,
        )

    @app.post("/api/policy/simulate")
    def policy_simulate(
        body: PolicySimulateRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        return simulate_policy(
            session,
            tenant_id=actor.tenant_id,
            price_tolerance_pct=body.price_tolerance_pct,
            qty_tolerance_units=body.qty_tolerance_units,
            auto_approve_max_usd=body.auto_approve_max_usd,
            min_auto_confidence=body.min_auto_confidence,
            enforce_contract_caps=body.enforce_contract_caps,
        )

    @app.get("/api/policies")
    def list_policies(
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        ensure_default_policy(session, cfg, actor.tenant_id)
        session.commit()
        rows = list(
            session.execute(
                select(PolicyVersion)
                .where(PolicyVersion.tenant_id == actor.tenant_id)
                .order_by(desc(PolicyVersion.version))
            ).scalars().all()
        )
        return {"items": [_serialize_policy(p) for p in rows]}

    @app.post("/api/policies")
    def save_policy_draft(
        body: PolicyVersionCreateRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        pol = create_policy_draft(
            session,
            actor,
            name=body.name,
            price_tolerance_pct=body.price_tolerance_pct,
            qty_tolerance_units=body.qty_tolerance_units,
            auto_approve_max_usd=body.auto_approve_max_usd,
            maker_checker_threshold_usd=body.maker_checker_threshold_usd,
            min_auto_confidence=body.min_auto_confidence,
            enforce_contract_caps=body.enforce_contract_caps,
            notes=body.notes,
        )
        return _serialize_policy(pol)

    @app.post("/api/policies/{policy_id}/promote")
    def promote_policy(
        policy_id: str,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        pol = promote_policy_version(session, actor, policy_id)
        return _serialize_policy(pol)

    @app.get("/api/outbox")
    def list_outbox(
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        rows = list(
            session.execute(
                select(OutboxEvent)
                .where(OutboxEvent.tenant_id == actor.tenant_id)
                .order_by(desc(OutboxEvent.created_at))
                .limit(100)
            ).scalars().all()
        )
        return {
            "simulated_failures_remaining": get_simulated_outage(actor.tenant_id),
            "target_url": cfg.erp_webhook_url or "internal://erp-sandbox-webhook",
            "items": [_serialize_outbox(e) for e in rows],
        }

    @app.post("/api/outbox/dispatch")
    def dispatch_outbox(
        force_due: bool = Query(True),
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        return process_outbox_once(session, cfg, tenant_id=actor.tenant_id, force_due=force_due)

    @app.post("/api/outbox/{event_id}/retry")
    def retry_outbox(
        event_id: str,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "approver")
        ev = retry_outbox_event(session, actor.tenant_id, event_id)
        return _serialize_outbox(ev)

    @app.post("/api/outbox/fault")
    def set_outbox_fault(
        body: OutboxFaultRequest,
        actor: ActorContext = Depends(get_actor),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        remaining = set_simulated_outage(actor.tenant_id, body.fail_next_deliveries)
        return {"simulated_failures_remaining": remaining}

    @app.get("/api/integrations/gateway-status")
    def gateway_status() -> dict[str, Any]:
        base = cfg.llm_base_url
        retrieval_backend = "pgvector-hnsw" if database.engine.dialect.name == "postgresql" else "sqlite-cosine"
        if not base:
            return {
                "gateway_configured": False,
                "gateway_url": "",
                "reachable": False,
                "llm_model": "deterministic-grounded",
                "embedding_model": "hash-trigram-128d",
                "retrieval_backend": retrieval_backend,
            }
        root = base[:-3] if base.endswith("/v1") else base
        reachable = False
        try:
            with httpx.Client(timeout=3.0) as client:
                r = client.get(f"{root}/healthz")
                reachable = r.status_code == 200
        except Exception:
            reachable = False
        return {
            "gateway_configured": True,
            "gateway_url": base,
            "reachable": reachable,
            "llm_model": cfg.llm_model,
            "embedding_model": cfg.llm_embedding_model or "hash-trigram-128d",
            "retrieval_backend": retrieval_backend,
        }

    @app.post("/api/ingest/csv")
    def upload_csv(
        body: SchemaDriftBatchRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        batch = ingest_po_csv(session, actor.tenant_id, actor, body.csv_text, body.filename)
        return {
            "id": batch.id,
            "status": batch.status,
            "total_rows": batch.total_rows,
            "ingested_rows": batch.ingested_rows,
            "deduped_rows": batch.deduped_rows,
            "quarantined_rows": batch.quarantined_rows,
            "schema_drift": batch.schema_drift,
            "duration_ms": batch.duration_ms,
        }

    @app.post("/api/ingest/invoice")
    def submit_invoice(
        body: RawInvoiceIngestRequest,
        actor: ActorContext = Depends(get_actor),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        require_role(actor, "operator")
        inv, case = ingest_single_invoice(session, cfg, actor, body)
        return {"invoice_id": inv.id, "case": _serialize_case(session, case)}

    @app.get("/api/ontology")
    def ontology(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        vendors = list(session.execute(select(Vendor).where(Vendor.tenant_id == actor.tenant_id)).scalars().all())
        clauses = list(session.execute(select(ContractClause).where(ContractClause.tenant_id == actor.tenant_id)).scalars().all())
        pos = list(session.execute(select(PurchaseOrder).where(PurchaseOrder.tenant_id == actor.tenant_id)).scalars().all())
        shipments = list(session.execute(select(Shipment).where(Shipment.tenant_id == actor.tenant_id)).scalars().all())

        clauses_by_v: dict[str, list[dict[str, Any]]] = {}
        for cl in clauses:
            clauses_by_v.setdefault(cl.vendor_id, []).append(
                {
                    "id": cl.id,
                    "clause_type": cl.clause_type,
                    "sku": cl.sku,
                    "max_unit_price": cl.max_unit_price,
                    "discount_pct": cl.discount_pct,
                    "freight_cap_usd": cl.freight_cap_usd,
                    "text_excerpt": cl.text_excerpt,
                    "source_doc": cl.source_doc,
                }
            )

        return {
            "vendors": [
                {
                    "id": v.id,
                    "canonical_name": v.canonical_name,
                    "tax_id": v.tax_id,
                    "payment_terms_days": v.payment_terms_days,
                    "risk_tier": v.risk_tier,
                    "aliases": [
                        {
                            "raw_name": a.raw_name,
                            "source": a.source,
                            "confidence": a.confidence,
                        }
                        for a in v.aliases
                    ],
                    "clauses": clauses_by_v.get(v.id, []),
                }
                for v in vendors
            ],
            "purchase_orders": [
                {
                    "po_number": p.po_number,
                    "vendor_id": p.vendor_id,
                    "total_usd": p.total_usd,
                    "issued_at": p.issued_at,
                    "source_ref": p.source_ref,
                    "lineage": p.lineage,
                    "lines": [
                        {"sku": ln.sku, "description": ln.description, "quantity": ln.quantity, "unit_price": ln.unit_price}
                        for ln in p.lines
                    ],
                }
                for p in pos
            ],
            "shipments": [
                {
                    "shipment_number": s.shipment_number,
                    "po_number": s.po_number,
                    "carrier": s.carrier,
                    "delivered": s.delivered,
                    "pod_signed_by": s.pod_signed_by,
                    "delivered_at": s.delivered_at,
                }
                for s in shipments
            ],
        }

    @app.get("/api/evals")
    def list_evals(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        runs = list(
            session.execute(
                select(EvalRun).where(EvalRun.tenant_id == actor.tenant_id).order_by(desc(EvalRun.created_at))
            ).scalars().all()
        )
        return {
            "runs": [
                {
                    "id": r.id,
                    "mode": r.mode,
                    "total_cases": r.total_cases,
                    "exception_precision": r.exception_precision,
                    "exception_recall": r.exception_recall,
                    "exception_f1": r.exception_f1,
                    "false_approval_rate": r.false_approval_rate,
                    "code_exact_match_rate": r.code_exact_match_rate,
                    "citation_grounding_rate": r.citation_grounding_rate,
                    "injection_block_rate": r.injection_block_rate,
                    "avg_latency_ms": r.avg_latency_ms,
                    "avg_cost_usd": r.avg_cost_usd,
                    "estimated_hours_saved": r.estimated_hours_saved,
                    "dollars_protected": r.dollars_protected,
                    "case_results": r.case_results,
                    "created_at": r.created_at.isoformat() if r.created_at else "",
                }
                for r in runs
            ]
        }

    @app.post("/api/evals/run")
    def trigger_eval(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        mode = f"llm:{cfg.llm_model}" if cfg.llm_base_url else "deterministic-grounded"
        r = run_eval_suite(session, actor.tenant_id, mode=mode)
        return {
            "id": r.id,
            "mode": r.mode,
            "total_cases": r.total_cases,
            "exception_precision": r.exception_precision,
            "exception_recall": r.exception_recall,
            "exception_f1": r.exception_f1,
            "false_approval_rate": r.false_approval_rate,
            "code_exact_match_rate": r.code_exact_match_rate,
            "citation_grounding_rate": r.citation_grounding_rate,
            "injection_block_rate": r.injection_block_rate,
            "avg_latency_ms": r.avg_latency_ms,
            "avg_cost_usd": r.avg_cost_usd,
            "estimated_hours_saved": r.estimated_hours_saved,
            "dollars_protected": r.dollars_protected,
            "case_results": r.case_results,
            "created_at": r.created_at.isoformat() if r.created_at else "",
        }

    @app.get("/api/audit")
    def audit_log(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)) -> dict[str, Any]:
        logs = list(
            session.execute(
                select(ActionLog).where(ActionLog.tenant_id == actor.tenant_id).order_by(desc(ActionLog.created_at)).limit(100)
            ).scalars().all()
        )
        return {
            "items": [
                {
                    "id": lg.id,
                    "case_id": lg.case_id,
                    "actor": lg.actor,
                    "actor_role": lg.actor_role,
                    "action_type": lg.action_type,
                    "previous_status": lg.previous_status,
                    "new_status": lg.new_status,
                    "note": lg.note,
                    "external_ref": lg.external_ref,
                    "idempotency_key": lg.idempotency_key,
                    "rolled_back": lg.rolled_back,
                    "created_at": lg.created_at.isoformat() if lg.created_at else "",
                }
                for lg in logs
            ]
        }

    @app.get("/api/export/audit.csv")
    def export_audit_csv(actor: ActorContext = Depends(get_actor), session: Session = Depends(get_session)):
        logs = list(
            session.execute(
                select(ActionLog).where(ActionLog.tenant_id == actor.tenant_id).order_by(desc(ActionLog.created_at))
            ).scalars().all()
        )
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "created_at", "actor", "role", "action_type", "case_id", "previous_status", "new_status", "external_ref", "rolled_back", "note"])
        for lg in logs:
            writer.writerow([
                _csv_cell(lg.id),
                _csv_cell(lg.created_at.isoformat() if lg.created_at else ""),
                _csv_cell(lg.actor),
                _csv_cell(lg.actor_role),
                _csv_cell(lg.action_type),
                _csv_cell(lg.case_id or ""),
                _csv_cell(lg.previous_status),
                _csv_cell(lg.new_status),
                _csv_cell(lg.external_ref),
                lg.rolled_back,
                _csv_cell(lg.note),
            ])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=reconciliation_audit.csv"},
        )

    # Serve compiled React workbench SPA if present.
    web_dist = Path("web/dist")
    if not web_dist.is_dir():
        alt = Path(__file__).resolve().parents[2] / "web" / "dist"
        if alt.is_dir():
            web_dist = alt

    if web_dist.is_dir():
        assets_dir = web_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str):
            if full_path.startswith("api/") or full_path == "healthz":
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (web_dist / full_path).resolve()
            if full_path and candidate.is_file() and web_dist.resolve() in candidate.parents:
                return FileResponse(str(candidate))
            return FileResponse(str(web_dist / "index.html"))

    return app


app = create_app()
