from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models.base import Base

PAYMENT_METHODS = ("upi", "card", "netbanking", "cod")
PAYMENT_STATUSES = ("PENDING", "SUCCEEDED", "FAILED", "CANCELLED")


class DemoPayment(Base):
    """Simulated demo payment record linked to a server-verified order confirmation.

    NEVER stores real card numbers, CVVs, banking credentials, or UPI PINs.
    Amount is always derived strictly from the locked `OrderConfirmation` row.
    """

    __tablename__ = "demo_payments"
    __table_args__ = (
        CheckConstraint(
            "method IN ('upi', 'card', 'netbanking', 'cod')",
            name="method_valid",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="status_valid",
        ),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        Index("ix_demo_payments_user_created", "user_id", "created_at"),
        Index("ix_demo_payments_confirmation_status", "confirmation_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    transaction_ref: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    confirmation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("order_confirmations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Linked strictly 1:1 to a confirmed Order once order placement succeeds.
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL"),
        unique=True,
        nullable=True,
    )
    method: Mapped[str] = mapped_column(Text, nullable=False)
    provider_label: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(
        Text, nullable=False, default="INR", server_default="INR"
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    high_value_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
