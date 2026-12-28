"""Add v3 transactional outbox, versioned policy-as-code, and maker-checker approvals.

Revision ID: 0002_v3_outbox_policies_auth
Revises: 0001_initial_ontology
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0002_v3_outbox_policies_auth"
down_revision: str | None = "0001_initial_ontology"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("event_type", sa.String(64), nullable=False, index=True),
        sa.Column("aggregate_id", sa.String(64), nullable=False, index=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, index=True),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("target_url", sa.String(255), nullable=False, server_default=""),
        sa.Column("signature_sha256", sa.String(128), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, index=True, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_outbox_tenant_idem"),
    )

    op.create_table(
        "policy_versions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, index=True, server_default="draft"),
        sa.Column("price_tolerance_pct", sa.Float(), nullable=False, server_default="2.0"),
        sa.Column("qty_tolerance_units", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("auto_approve_max_usd", sa.Float(), nullable=False, server_default="10000.0"),
        sa.Column("maker_checker_threshold_usd", sa.Float(), nullable=False, server_default="15000.0"),
        sa.Column("min_auto_confidence", sa.Float(), nullable=False, server_default="0.88"),
        sa.Column("enforce_contract_caps", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(128), nullable=False, server_default="system"),
        sa.Column("promoted_by", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "version", name="uq_policy_tenant_ver"),
    )

    op.create_table(
        "case_approvals",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("case_id", sa.String(64), sa.ForeignKey("exception_cases.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("actor_role", sa.String(32), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False, server_default="approve"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("case_id", "actor", name="uq_case_approval_actor"),
    )


def downgrade() -> None:
    op.drop_table("case_approvals")
    op.drop_table("policy_versions")
    op.drop_table("outbox_events")
