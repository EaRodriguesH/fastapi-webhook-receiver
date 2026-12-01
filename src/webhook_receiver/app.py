from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from webhook_receiver.config import Settings
from webhook_receiver.database import build_engine, init_db
from webhook_receiver.models import WebhookEvent
from webhook_receiver.processor import EventHandler, WebhookProcessor, default_event_handler
from webhook_receiver.security import SignatureValidationError, verify_signature


class IncomingWebhookPayload(BaseModel):
    event_id: str | None = Field(default=None, min_length=1, max_length=128)
    event_type: str = Field(..., min_length=1, max_length=128)
    data: dict[str, Any] = Field(default_factory=dict)


class DeliveryAttemptOut(BaseModel):
    attempt_number: int
    status: str
    error_message: str | None
    duration_ms: int
    attempted_at: str


class WebhookEventOut(BaseModel):
    event_id: str
    source: str
    event_type: str
    status: str
    attempts: int
    max_attempts: int
    last_error: str | None
    received_at: str
    processed_at: str | None
    next_retry_at: str | None
    delivery_attempts: list[DeliveryAttemptOut] = Field(default_factory=list)


def _to_event_out(event: WebhookEvent) -> WebhookEventOut:
    return WebhookEventOut(
        event_id=event.event_id,
        source=event.source,
        event_type=event.event_type,
        status=event.status,
        attempts=event.attempts,
        max_attempts=event.max_attempts,
        last_error=event.last_error,
        received_at=event.received_at,
        processed_at=event.processed_at,
        next_retry_at=event.next_retry_at,
        delivery_attempts=[
            DeliveryAttemptOut(
                attempt_number=a.attempt_number,
                status=a.status,
                error_message=a.error_message,
                duration_ms=a.duration_ms,
                attempted_at=a.attempted_at,
            )
            for a in event.delivery_attempts
        ],
    )


def create_app(
    settings: Settings | None = None,
    *,
    handler: EventHandler = default_event_handler,
    now_fn: Callable[[], datetime] | None = None,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    engine = build_engine(cfg.database_url)
    session_factory = init_db(engine)
    processor = WebhookProcessor(
        handler=handler,
        retry_base_delay_seconds=cfg.retry_base_delay_seconds,
        now_fn=now_fn,
    )

    app = FastAPI(title="FastAPI Webhook Receiver", version="0.1.0")
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.processor = processor

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/webhooks/{source}")
    async def receive_webhook(
        request: Request,
        source: str = Path(..., min_length=1, max_length=64),
        x_webhook_signature: str | None = Header(default=None),
        x_webhook_timestamp: str | None = Header(default=None),
        x_event_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        now_dt = now_fn() if now_fn is not None else datetime.now(UTC)

        try:
            verify_signature(
                secret=cfg.webhook_secret,
                signature_header=x_webhook_signature,
                timestamp_header=x_webhook_timestamp,
                raw_body=raw_body,
                tolerance_seconds=cfg.signature_tolerance_seconds,
                now_epoch=now_dt.timestamp(),
            )
        except SignatureValidationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        try:
            parsed_json = json.loads(raw_body.decode("utf-8"))
            payload = IncomingWebhookPayload.model_validate(parsed_json)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid webhook payload: {exc}") from exc

        resolved_event_id = (x_event_id or payload.event_id or "").strip()
        if not resolved_event_id:
            raise HTTPException(
                status_code=422,
                detail="Missing event identifier (provide X-Event-Id header or event_id field).",
            )

        now_iso = now_dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with session_factory() as session:
            existing = session.scalar(
                select(WebhookEvent).where(WebhookEvent.event_id == resolved_event_id)
            )
            if existing is not None:
                return {
                    "event_id": existing.event_id,
                    "status": "duplicate",
                    "current_event_status": existing.status,
                }

            event = WebhookEvent(
                event_id=resolved_event_id,
                source=source,
                event_type=payload.event_type,
                payload_json=raw_body.decode("utf-8"),
                signature_valid=1,
                status="received",
                attempts=0,
                max_attempts=cfg.default_max_attempts,
                received_at=now_iso,
            )
            session.add(event)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                duplicate = session.scalar(
                    select(WebhookEvent).where(WebhookEvent.event_id == resolved_event_id)
                )
                return {
                    "event_id": resolved_event_id,
                    "status": "duplicate",
                    "current_event_status": duplicate.status if duplicate else "received",
                }

            session.refresh(event)
            processed = processor.process_event(session, event)
            return {
                "event_id": processed.event_id,
                "status": processed.status,
                "attempts": processed.attempts,
                "next_retry_at": processed.next_retry_at,
            }

    @app.get("/webhooks/events", response_model=list[WebhookEventOut])
    def list_events(
        status: str | None = Query(default=None),
        source: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[WebhookEventOut]:
        with session_factory() as session:
            stmt = (
                select(WebhookEvent)
                .options(selectinload(WebhookEvent.delivery_attempts))
                .order_by(WebhookEvent.id.desc())
                .limit(limit)
            )
            if status:
                stmt = stmt.where(WebhookEvent.status == status)
            if source:
                stmt = stmt.where(WebhookEvent.source == source)
            events = list(session.scalars(stmt).all())
            return [_to_event_out(e) for e in events]

    @app.get("/webhooks/events/{event_id}", response_model=WebhookEventOut)
    def get_event(event_id: str) -> WebhookEventOut:
        with session_factory() as session:
            stmt = (
                select(WebhookEvent)
                .options(selectinload(WebhookEvent.delivery_attempts))
                .where(WebhookEvent.event_id == event_id)
            )
            event = session.scalar(stmt)
            if event is None:
                raise HTTPException(status_code=404, detail="Webhook event not found.")
            return _to_event_out(event)

    @app.post("/webhooks/events/{event_id}/requeue")
    def requeue_event(event_id: str) -> dict[str, Any]:
        with session_factory() as session:
            event = session.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event_id))
            if event is None:
                raise HTTPException(status_code=404, detail="Webhook event not found.")
            try:
                updated = processor.requeue_event(session, event)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {
                "event_id": updated.event_id,
                "status": updated.status,
                "max_attempts": updated.max_attempts,
                "next_retry_at": updated.next_retry_at,
            }

    @app.post("/webhooks/retries/run")
    def run_retries(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        with session_factory() as session:
            results = processor.run_due_retries(session, limit=limit)
            return {
                "processed_count": len(results),
                "events": [
                    {"event_id": e.event_id, "status": e.status, "attempts": e.attempts}
                    for e in results
                ],
            }

    @app.get("/webhooks/stats")
    def get_stats() -> dict[str, Any]:
        with session_factory() as session:
            rows = session.execute(
                select(WebhookEvent.status, func.count(WebhookEvent.id)).group_by(
                    WebhookEvent.status
                )
            ).all()
            by_status = {status: count for status, count in rows}
            total = sum(by_status.values())
            return {"total_events": total, "by_status": by_status}

    return app

