from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class WebhookEvent(Base):
    """Schema aligned with sql-webhook-analytics (001_initial_schema.sql)."""

    __tablename__ = "webhook_events"
    __table_args__ = (
        CheckConstraint("signature_valid IN (0, 1)", name="ck_webhook_signature_valid"),
        CheckConstraint(
            "status IN ('received', 'processed', 'retry_scheduled', 'dead_letter')",
            name="ck_webhook_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_webhook_attempts_non_negative"),
        CheckConstraint("max_attempts >= 1", name="ck_webhook_max_attempts_positive"),
        Index("idx_webhook_events_status_retry", "status", "next_retry_at"),
        Index("idx_webhook_events_source_received", "source", "received_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    signature_valid: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="received")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[str] = mapped_column(String(64), nullable=False)
    processed_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_retry_at: Mapped[str | None] = mapped_column(String(64), nullable=True)

    delivery_attempts: Mapped[list[WebhookDeliveryAttempt]] = relationship(
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="WebhookDeliveryAttempt.attempt_number",
    )


class WebhookDeliveryAttempt(Base):
    __tablename__ = "webhook_delivery_attempts"
    __table_args__ = (
        CheckConstraint("attempt_number >= 1", name="ck_attempt_number_positive"),
        CheckConstraint("status IN ('succeeded', 'failed')", name="ck_attempt_status"),
        CheckConstraint("duration_ms >= 0", name="ck_attempt_duration_non_negative"),
        UniqueConstraint("webhook_event_id", "attempt_number", name="uq_event_attempt_number"),
        Index("idx_delivery_attempts_event_id", "webhook_event_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    webhook_event_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("webhook_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempted_at: Mapped[str] = mapped_column(String(64), nullable=False)

    event: Mapped[WebhookEvent] = relationship(back_populates="delivery_attempts")
