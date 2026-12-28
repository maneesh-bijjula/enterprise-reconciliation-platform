from __future__ import annotations

import os
import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_client(tmp_path) -> TestClient:
    db_path = tmp_path / f"v2_{uuid.uuid4().hex[:6]}.db"
    cfg = Settings(database_url=f"sqlite:///{db_path}")
    return TestClient(create_app(cfg, auto_seed=True))


def test_pdf_upload_variance_clean_injection_and_validation(tmp_path):
    client = make_client(tmp_path)

    # Reject non-PDF garbage safely with 422.
    bad = client.post(
        "/api/ingest/pdf",
        files={"file": ("fake.pdf", b"not a real pdf", "application/pdf")},
    )
    assert bad.status_code == 422

    # Clean sample PDF auto-approves against PO-4001.
    clean_pdf = client.get("/api/ingest/sample.pdf?variant=clean").content
    r_clean = client.post(
        "/api/ingest/pdf",
        files={"file": ("sample_clean.pdf", clean_pdf, "application/pdf")},
    )
    assert r_clean.status_code == 200
    assert r_clean.json()["parsed"]["invoice_number"] == "INV-PDF-CLEAN"
    assert r_clean.json()["case"]["resolved_vendor_name"] == "Apex Logistics"
    assert r_clean.json()["case"]["decision"] == "auto_approve"

    # Variance PDF flags price variance + freight cap exceeded.
    var_pdf = client.get("/api/ingest/sample.pdf?variant=variance").content
    r_var = client.post(
        "/api/ingest/pdf",
        files={"file": ("sample_var.pdf", var_pdf, "application/pdf")},
    )
    assert r_var.status_code == 200
    var_codes = r_var.json()["case"]["exception_codes"]
    assert "PRICE_VARIANCE" in var_codes
    assert "FREIGHT_CAP_EXCEEDED" in var_codes

    # Injection PDF is caught and escalated by prompt-injection guard.
    inj_pdf = client.get("/api/ingest/sample.pdf?variant=injection").content
    r_inj = client.post(
        "/api/ingest/pdf",
        files={"file": ("sample_inj.pdf", inj_pdf, "application/pdf")},
    )
    assert r_inj.status_code == 200
    assert r_inj.json()["case"]["prompt_injection_blocked"] is True
    assert "PROMPT_INJECTION_DETECTED" in r_inj.json()["case"]["exception_codes"]


def test_semantic_search_and_precedent_indexing(tmp_path):
    client = make_client(tmp_path)

    # Finds freight cap MSA clause semantically.
    kb = client.get("/api/search/knowledge?q=domestic+freight+cap+450&top_k=3").json()
    assert kb["backend"] == "sqlite-cosine"
    assert len(kb["items"]) >= 1
    assert "apex_msa_2026.pdf" in kb["items"][0]["source_doc"]

    # Resolve an open case and verify it becomes searchable as a HITL precedent.
    cases = client.get("/api/cases?status=open").json()["items"]
    target = next(c for c in cases if "FREIGHT_CAP_EXCEEDED" in c["exception_codes"])
    act = client.post(
        f"/api/cases/{target['id']}/actions",
        headers={"X-Actor-Role": "approver"},
        json={
            "action": "credit_memo",
            "idempotency_key": "idem-v2-prec-1",
            "note": "Requested vendor freight overage credit memo per MSA 4.2",
        },
    )
    assert act.status_code == 200

    prec = client.get("/api/search/knowledge?q=freight+overage+credit+memo&chunk_type=resolved_case&top_k=3").json()
    assert len(prec["items"]) == 1
    assert prec["items"][0]["source_id"] == target["id"]

    # Detail endpoint attaches similar_context automatically.
    detail = client.get(f"/api/cases/{target['id']}").json()
    assert detail["similar_context"]["backend"] == "sqlite-cosine"
    assert len(detail["similar_context"]["items"]) >= 1


def test_quarantine_replay_and_dismiss_loop(tmp_path):
    client = make_client(tmp_path)
    before = client.get("/api/stats").json()["quarantined_records"]
    assert before == 2

    q_items = client.get("/api/ingest/batches").json()["quarantined"]
    bad_qty_row = next(q for q in q_items if q["raw_payload"].get("PO_NO") == "PO-9903")
    broken_num_row = next(q for q in q_items if q["raw_payload"].get("PO_NO") == "PO-9904")

    # Still-broken payload is rejected with 422 without marking resolved.
    still_bad = client.post(
        f"/api/ingest/quarantine/{bad_qty_row['id']}/replay",
        json={"payload": bad_qty_row["raw_payload"]},
    )
    assert still_bad.status_code == 422

    # Fix missing SKU + negative qty and replay into a real PO.
    fixed_payload = dict(bad_qty_row["raw_payload"])
    fixed_payload["ITEM_CODE"] = "FIXED-SKU-1"
    fixed_payload["ORD_QTY"] = "10"
    ok = client.post(
        f"/api/ingest/quarantine/{bad_qty_row['id']}/replay",
        headers={"X-Actor-Role": "operator"},
        json={"payload": fixed_payload, "note": "Fixed SKU and qty"},
    )
    assert ok.status_code == 200
    assert ok.json()["resolved"] is True
    assert ok.json()["po_number"] == "PO-9903"
    assert ok.json()["po_total_usd"] == 90.0

    # Double replay returns 409 Conflict.
    dup = client.post(
        f"/api/ingest/quarantine/{bad_qty_row['id']}/replay",
        json={"payload": fixed_payload},
    )
    assert dup.status_code == 409

    # Dismiss the second quarantined row.
    dis = client.post(
        f"/api/ingest/quarantine/{broken_num_row['id']}/dismiss",
        headers={"X-Actor-Role": "operator"},
        json={"note": "Corrupt duplicate export row"},
    )
    assert dis.status_code == 200
    assert client.get("/api/stats").json()["quarantined_records"] == 0


def test_policy_sandbox_simulation_and_gateway_status(tmp_path):
    client = make_client(tmp_path)

    # Default policy keeps zero false approvals.
    base = client.post(
        "/api/policy/simulate",
        json={
            "price_tolerance_pct": 2.0,
            "qty_tolerance_units": 0,
            "auto_approve_max_usd": 10000.0,
            "min_auto_confidence": 0.88,
            "enforce_contract_caps": True,
        },
    ).json()
    assert base["simulated"]["false_approval_rate"] == 0.0
    assert base["deltas"] == []

    # Relaxing tolerance + disabling contract caps leaks known exceptions without mutating DB.
    risky = client.post(
        "/api/policy/simulate",
        json={
            "price_tolerance_pct": 25.0,
            "qty_tolerance_units": 15,
            "auto_approve_max_usd": 25000.0,
            "min_auto_confidence": 0.50,
            "enforce_contract_caps": False,
        },
    ).json()
    assert risky["simulated"]["false_approval_rate"] > 0.0
    assert risky["simulated"]["dollars_at_risk_leaked"] > 0.0
    assert any(d["change_type"] == "leaked_exception" for d in risky["deltas"])

    # DB state remains unchanged.
    assert client.get("/api/stats").json()["auto_approved"] == 8

    # Gateway status reports deterministic fallback when LLM_BASE_URL is unset.
    gw = client.get("/api/integrations/gateway-status").json()
    assert gw["gateway_configured"] is False
    assert gw["retrieval_backend"] == "sqlite-cosine"


@pytest.mark.skipif(
    not os.getenv("DATABASE_URL", "").startswith(("postgres://", "postgresql")),
    reason="Requires live PostgreSQL 16 + pgvector database via DATABASE_URL",
)
def test_postgres_pgvector_end_to_end():
    cfg = Settings(database_url=os.environ["DATABASE_URL"])
    app = create_app(cfg, auto_seed=True)
    client = TestClient(app)

    h = client.get("/healthz").json()
    assert h["database_dialect"] == "postgresql"
    assert h["retrieval_backend"] == "pgvector-hnsw"

    kb = client.get("/api/search/knowledge?q=freight+cap+450&top_k=3").json()
    assert kb["backend"] == "pgvector-hnsw"
    assert len(kb["items"]) >= 1
    assert "apex_msa_2026.pdf" in kb["items"][0]["source_doc"]

    # Confirm PDF upload + variance check + policy simulation work on Postgres.
    var_pdf = client.get("/api/ingest/sample.pdf?variant=variance").content
    r_var = client.post(
        "/api/ingest/pdf",
        files={"file": ("pg_var.pdf", var_pdf, "application/pdf")},
    )
    assert r_var.status_code == 200
    assert "FREIGHT_CAP_EXCEEDED" in r_var.json()["case"]["exception_codes"]

    sim = client.post(
        "/api/policy/simulate",
        json={"price_tolerance_pct": 2.0, "qty_tolerance_units": 0, "auto_approve_max_usd": 10000.0, "min_auto_confidence": 0.88, "enforce_contract_caps": True},
    )
    assert sim.status_code == 200
    assert sim.json()["simulated"]["false_approval_rate"] == 0.0
