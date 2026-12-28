from __future__ import annotations

import os
import subprocess
import sys
import uuid

from fastapi.testclient import TestClient

from app.auth import issue_hs256_jwt
from app.config import Settings
from app.main import create_app


def make_client(tmp_path, **overrides) -> TestClient:
    db_path = tmp_path / f"v3_{uuid.uuid4().hex[:6]}.db"
    cfg = Settings(database_url=f"sqlite:///{db_path}", **overrides)
    return TestClient(create_app(cfg, auto_seed=True))


def test_transactional_outbox_retries_dead_letter_and_recovery(tmp_path):
    client = make_client(tmp_path)
    cases = client.get("/api/cases?status=open").json()["items"]
    target = next(c for c in cases if not c["prompt_injection_blocked"] and c["invoice_total_usd"] < 15000)

    # Arm 3 consecutive simulated ERP outages.
    f = client.post("/api/outbox/fault", headers={"X-Actor-Role": "operator"}, json={"fail_next_deliveries": 3})
    assert f.status_code == 200

    # Rejecting atomically enqueues an HMAC-signed outbox event.
    act = client.post(
        f"/api/cases/{target['id']}/actions",
        headers={"X-Actor-Role": "approver"},
        json={"action": "reject", "idempotency_key": "idem-obx-1"},
    )
    assert act.status_code == 200

    obx = client.get("/api/outbox").json()["items"]
    assert len(obx) == 1
    ev = obx[0]
    assert ev["status"] == "pending"
    assert ev["signature_sha256"].startswith("sha256=")

    # Attempt 1 -> retry, Attempt 2 -> retry, Attempt 3 -> dead_letter.
    d1 = client.post("/api/outbox/dispatch?force_due=true", headers={"X-Actor-Role": "operator"}).json()
    assert d1["retried"] == 1
    d2 = client.post("/api/outbox/dispatch?force_due=true", headers={"X-Actor-Role": "operator"}).json()
    assert d2["retried"] == 1
    d3 = client.post("/api/outbox/dispatch?force_due=true", headers={"X-Actor-Role": "operator"}).json()
    assert d3["dead_lettered"] == 1

    ev_dl = client.get("/api/outbox").json()["items"][0]
    assert ev_dl["status"] == "dead_letter"
    assert ev_dl["attempts"] == 3

    # Retry dead-letter now that outage counter drained -> delivered.
    r_re = client.post(f"/api/outbox/{ev['id']}/retry", headers={"X-Actor-Role": "approver"})
    assert r_re.status_code == 200
    d4 = client.post("/api/outbox/dispatch?force_due=true", headers={"X-Actor-Role": "operator"}).json()
    assert d4["delivered"] == 1
    assert client.get("/api/outbox").json()["items"][0]["status"] == "delivered"


def test_policy_versions_and_maker_checker_separation_of_duties(tmp_path):
    client = make_client(tmp_path)

    # Approver creates draft v2, cannot promote to active.
    draft = client.post(
        "/api/policies",
        headers={"X-Actor-Role": "approver", "X-Actor-Name": "alice.chen@acme-ops.com"},
        json={
            "name": "Q1 Tight Controls",
            "price_tolerance_pct": 1.5,
            "qty_tolerance_units": 0,
            "auto_approve_max_usd": 8000.0,
            "maker_checker_threshold_usd": 15000.0,
            "min_auto_confidence": 0.90,
            "enforce_contract_caps": True,
        },
    )
    assert draft.status_code == 200
    pol_id = draft.json()["id"]
    assert draft.json()["version"] == 2
    assert draft.json()["status"] == "draft"

    denied = client.post(f"/api/policies/{pol_id}/promote", headers={"X-Actor-Role": "approver"})
    assert denied.status_code == 403

    promoted = client.post(f"/api/policies/{pol_id}/promote", headers={"X-Actor-Role": "admin"})
    assert promoted.status_code == 200
    assert promoted.json()["status"] == "active"

    # INV-4009 ($18,500) requires 2 distinct approvers under $15,000 Maker-Checker threshold.
    cases = client.get("/api/cases?status=open").json()["items"]
    hv = next(c for c in cases if c["invoice_number"] == "INV-4009")

    a1 = client.post(
        f"/api/cases/{hv['id']}/actions",
        headers={"X-Actor-Role": "approver", "X-Actor-Name": "alice.chen@acme-ops.com"},
        json={"action": "approve", "idempotency_key": "idem-mc-1"},
    )
    assert a1.status_code == 200
    assert a1.json()["case"]["status"] == "pending_second_approval"
    assert len(a1.json()["case"]["approvals"]) == 1
    assert client.get("/api/outbox").json()["items"] == []

    # Same actor cannot provide the second approval.
    same = client.post(
        f"/api/cases/{hv['id']}/actions",
        headers={"X-Actor-Role": "approver", "X-Actor-Name": "alice.chen@acme-ops.com"},
        json={"action": "approve", "idempotency_key": "idem-mc-dup-actor"},
    )
    assert same.status_code == 409

    # Second distinct actor completes approval and enqueues outbox event.
    a2 = client.post(
        f"/api/cases/{hv['id']}/actions",
        headers={"X-Actor-Role": "approver", "X-Actor-Name": "bob.patel@acme-ops.com"},
        json={"action": "approve", "idempotency_key": "idem-mc-2"},
    )
    assert a2.status_code == 200
    assert a2.json()["case"]["status"] == "approved"
    assert len(a2.json()["case"]["approvals"]) == 2
    assert len(client.get("/api/outbox").json()["items"]) == 1


def test_strict_jwt_auth_mode_blocks_header_spoofing(tmp_path):
    secret = "unit-test-jwt-secret-key"
    client = make_client(tmp_path, auth_mode="jwt", jwt_secret=secret, admin_api_key="mint-secret")

    # Rejects missing JWT even with spoofed X-Actor-Role: admin header.
    assert client.get("/api/stats", headers={"X-Actor-Role": "admin"}).status_code == 401

    # Rejects unauthenticated token minting in jwt mode.
    assert (
        client.post(
            "/api/auth/token",
            json={"actor": "hacker@evil.com", "role": "admin", "tenant_id": "acme-ops"},
        ).status_code
        == 401
    )

    # Valid operator JWT cannot escalate to admin by spoofing X-Actor-Role header.
    tok_resp = client.post(
        "/api/auth/token",
        headers={"X-Admin-Key": "mint-secret"},
        json={"actor": "op@acme-ops.com", "role": "operator", "tenant_id": "acme-ops"},
    )
    assert tok_resp.status_code == 200
    op_jwt = tok_resp.json()["access_token"]

    assert (
        client.get("/api/stats", headers={"Authorization": f"Bearer {op_jwt}"}).status_code == 200
    )
    cases = client.get("/api/cases?status=open", headers={"Authorization": f"Bearer {op_jwt}"}).json()["items"]
    target = cases[0]
    spoof = client.post(
        f"/api/cases/{target['id']}/actions",
        headers={"Authorization": f"Bearer {op_jwt}", "X-Actor-Role": "admin"},
        json={"action": "approve", "idempotency_key": "idem-spoof-1"},
    )
    assert spoof.status_code == 403

    # Tampered signature fails with 401.
    assert (
        client.get("/api/stats", headers={"Authorization": f"Bearer {op_jwt}tampered"}).status_code == 401
    )

    # Token signed with wrong secret fails with 401.
    wrong = issue_hs256_jwt("wrong-secret", "evil", "admin", "acme-ops")
    assert client.get("/api/stats", headers={"Authorization": f"Bearer {wrong}"}).status_code == 401


def test_prometheus_metrics_and_request_id(tmp_path):
    client = make_client(tmp_path)
    h = client.get("/healthz", headers={"X-Request-Id": "req-trace-123"})
    assert h.status_code == 200
    assert h.json()["version"] == "3.0.0"
    assert h.headers["x-request-id"] == "req-trace-123"

    m = client.get("/metrics")
    assert m.status_code == 200
    assert "text/plain" in m.headers["content-type"]
    text = m.text
    assert "reconcile_http_requests_total" in text
    assert "reconcile_http_request_duration_seconds_bucket" in text
    assert "reconcile_cases_total" in text
    assert "reconcile_prompt_injections_blocked_total" in text
    assert "reconcile_quarantine_open" in text


def test_alembic_upgrade_downgrade_cycle(tmp_path):
    db_path = tmp_path / "alembic_test.db"
    env = dict(os.environ)
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")

    for cmd in [
        [alembic_bin, "upgrade", "head"],
        [alembic_bin, "downgrade", "0001_initial_ontology"],
        [alembic_bin, "upgrade", "head"],
    ]:
        res = subprocess.run(cmd, cwd=backend_dir, env=env, capture_output=True, text=True)
        assert res.returncode == 0, f"{cmd} failed: {res.stderr}\n{res.stdout}"
