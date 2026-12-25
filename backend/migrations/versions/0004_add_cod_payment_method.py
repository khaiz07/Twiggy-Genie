"""Allow Cash on Delivery (cod) payment method in demo_payments

Revision ID: 0004_add_cod_payment_method
Revises: 0003_demo_payments
Create Date: 2026-12-25
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_add_cod_payment_method"
down_revision: str | None = "0003_demo_payments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_demo_payments_method_valid"),
        "demo_payments",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_demo_payments_method_valid"),
        "demo_payments",
        "method IN ('upi', 'card', 'netbanking', 'cod')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_demo_payments_method_valid"),
        "demo_payments",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_demo_payments_method_valid"),
        "demo_payments",
        "method IN ('upi', 'card', 'netbanking')",
    )
