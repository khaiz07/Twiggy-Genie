"""Add demo_payments table for simulated payment gateway

Revision ID: 0003_demo_payments
Revises: 0002_password_reset_tokens
Create Date: 2026-12-25
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_demo_payments"
down_revision: str | None = "0002_password_reset_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "demo_payments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transaction_ref", sa.Text(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("confirmation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("provider_label", sa.Text(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("currency", sa.Text(), server_default="INR", nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "high_value_confirmed",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "method IN ('upi', 'card', 'netbanking')",
            name=op.f("ck_demo_payments_method_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name=op.f("ck_demo_payments_status_valid"),
        ),
        sa.CheckConstraint(
            "amount >= 0",
            name=op.f("ck_demo_payments_amount_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["confirmation_id"],
            ["order_confirmations.id"],
            name=op.f("fk_demo_payments_confirmation_id_order_confirmations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_demo_payments_order_id_orders"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_demo_payments_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demo_payments")),
        sa.UniqueConstraint(
            "order_id",
            name=op.f("uq_demo_payments_order_id"),
        ),
        sa.UniqueConstraint(
            "transaction_ref",
            name=op.f("uq_demo_payments_transaction_ref"),
        ),
    )
    op.create_index(
        "ix_demo_payments_user_created",
        "demo_payments",
        ["user_id", "created_at"],
    )
    op.create_index(
        "ix_demo_payments_confirmation_status",
        "demo_payments",
        ["confirmation_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_demo_payments_confirmation_status",
        table_name="demo_payments",
    )
    op.drop_index(
        "ix_demo_payments_user_created",
        table_name="demo_payments",
    )
    op.drop_table("demo_payments")
