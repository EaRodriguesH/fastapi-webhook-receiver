from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from webhook_receiver.models import WebhookDeliveryAttempt, WebhookEvent

EventHandler = Callable[[WebhookEvent, dict[str, Any]], None]


def default_event_handler(event: WebhookEvent, payload: dict[str, Any]) -> None:
    """Default handler: validates payload structure and accepts the event."""
    if not isinstance(payload, dict):
        raise TypeError("Webhook payload must be a JSON object.")


def _utc_now(now_fn: Callable[[], datetime] | None = None) -> datetime:
    return now_fn() if now_fn is not None else datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class WebhookProcessor:
    def __init__(
        self,
        *,
        handler: EventHandler = default_event_handler,
        retry_base_delay_seconds: int = 30,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._handler = handler
        self._retry_base_delay_seconds = retry_base_delay_seconds
        self._now_fn = now_fn

    def process_event(self, session: Session, event: WebhookEvent) -> WebhookEvent:
        started = time.perf_counter()
        attempt_number = event.attempts + 1
        now = _utc_now(self._now_fn)

        try:
            payload = json.loads(event.payload_json)
            self._handler(event, payload)
        except Exception as exc:  # noqa: BLE001
            duration_ms = max(0, int((time.perf_counter() - started) * 1000))
            error_msg = str(exc) or exc.__class__.__name__
            event.attempts = attempt_number
            event.last_error = error_msg

            if event.attempts >= event.max_attempts:
                event.status = "dead_letter"
                event.next_retry_at = None
            else:
                backoff_seconds = self._retry_base_delay_seconds * (2 ** (event.attempts - 1))
                event.status = "retry_scheduled"
                event.next_retry_at = _iso(now + timedelta(seconds=backoff_seconds))

            session.add(
                WebhookDeliveryAttempt(
                    webhook_event_id=event.id,
                    attempt_number=attempt_number,
                    status="failed",
                    error_message=error_msg,
                    duration_ms=duration_ms,
                    attempted_at=_iso(now),
                )
            )
            session.commit()
            session.refresh(event)
            return event

        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        event.attempts = attempt_number
        event.status = "processed"
        event.last_error = None
        event.processed_at = _iso(now)
        event.next_retry_at = None
        session.add(
            WebhookDeliveryAttempt(
                webhook_event_id=event.id,
                attempt_number=attempt_number,
                status="succeeded",
                error_message=None,
                duration_ms=duration_ms,
                attempted_at=_iso(now),
            )
        )
        session.commit()
        session.refresh(event)
        return event

    def run_due_retries(self, session: Session, limit: int = 50) -> list[WebhookEvent]:
        now_iso = _iso(_utc_now(self._now_fn))
        stmt = (
            select(WebhookEvent)
            .where(
                WebhookEvent.status == "retry_scheduled",
                WebhookEvent.next_retry_at.is_not(None),
                WebhookEvent.next_retry_at <= now_iso,
            )
            .order_by(WebhookEvent.next_retry_at.asc())
            .limit(limit)
        )
        due_events = list(session.scalars(stmt).all())
        processed: list[WebhookEvent] = []
        for event in due_events:
            processed.append(self.process_event(session, event))
        return processed

    def requeue_event(self, session: Session, event: WebhookEvent) -> WebhookEvent:
        now = _utc_now(self._now_fn)
        if event.status == "processed":
            raise ValueError("Cannot requeue an already processed event.")
        event.status = "retry_scheduled"
        event.max_attempts = max(event.max_attempts, event.attempts + 1)
        event.next_retry_at = _iso(now)
        session.commit()
        session.refresh(event)
        return event
