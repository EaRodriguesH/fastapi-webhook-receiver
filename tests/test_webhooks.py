from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from webhook_receiver.app import create_app
from webhook_receiver.config import Settings
from webhook_receiver.models import WebhookEvent
from webhook_receiver.security import compute_signature

TEST_SECRET = "unit-test-webhook-secret"


class MutableClock:
    def __init__(self, initial: datetime) -> None:
        self.current = initial

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current = self.current + timedelta(seconds=seconds)


def _signed_headers(
    body: bytes,
    *,
    secret: str = TEST_SECRET,
    timestamp: int,
    event_id: str | None = None,
) -> dict[str, str]:
    ts_str = str(timestamp)
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": ts_str,
        "X-Webhook-Signature": compute_signature(secret, ts_str, body),
    }
    if event_id is not None:
        headers["X-Event-Id"] = event_id
    return headers


def test_from_env_requires_non_empty_webhook_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    with pytest.raises(ValueError, match="WEBHOOK_SECRET"):
        Settings.from_env()

    monkeypatch.setenv("WEBHOOK_SECRET", "   ")
    with pytest.raises(ValueError, match="WEBHOOK_SECRET"):
        Settings.from_env()

    monkeypatch.setenv("WEBHOOK_SECRET", "configured-secret")
    cfg = Settings.from_env()
    assert cfg.webhook_secret == "configured-secret"


def test_rejects_missing_invalid_and_expired_signatures(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC))
    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'sec.db'}",
            webhook_secret=TEST_SECRET,
            signature_tolerance_seconds=60,
        ),
        now_fn=clock,
    )
    client = TestClient(app)
    body = json.dumps({"event_id": "evt-sec-1", "event_type": "order.paid", "data": {}}).encode()

    # Missing headers
    assert client.post("/webhooks/store", content=body).status_code == 401

    # Wrong signature
    bad_headers = _signed_headers(body, secret="wrong-secret", timestamp=int(clock().timestamp()))
    assert client.post("/webhooks/store", content=body, headers=bad_headers).status_code == 401

    # Expired timestamp (> 60s old)
    old_ts = int((clock() - timedelta(seconds=120)).timestamp())
    expired_headers = _signed_headers(body, timestamp=old_ts)
    assert client.post("/webhooks/store", content=body, headers=expired_headers).status_code == 401


def test_valid_webhook_and_idempotency(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC))
    handled: list[str] = []

    def handler(event: WebhookEvent, _payload: dict[str, Any]) -> None:
        handled.append(event.event_id)

    app = create_app(
        Settings(database_url=f"sqlite:///{tmp_path / 'idem.db'}", webhook_secret=TEST_SECRET),
        handler=handler,
        now_fn=clock,
    )
    client = TestClient(app)
    body = json.dumps(
        {"event_type": "invoice.paid", "data": {"invoice_id": "inv-100", "amount_cents": 4990}}
    ).encode()
    headers = _signed_headers(body, timestamp=int(clock().timestamp()), event_id="evt-idem-1")

    first = client.post("/webhooks/billing", content=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["status"] == "processed"
    assert first.json()["attempts"] == 1

    # Duplicate delivery returns 200 without invoking handler again
    second = client.post("/webhooks/billing", content=body, headers=headers)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert second.json()["current_event_status"] == "processed"
    assert handled == ["evt-idem-1"]

    detail = client.get("/webhooks/events/evt-idem-1")
    assert detail.status_code == 200
    assert len(detail.json()["delivery_attempts"]) == 1


def test_retry_backoff_then_succeeds(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC))
    call_count = 0

    def flaky_handler(_event: WebhookEvent, _payload: dict[str, Any]) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("temporary downstream 503")

    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'retry.db'}",
            webhook_secret=TEST_SECRET,
            default_max_attempts=3,
            retry_base_delay_seconds=30,
        ),
        handler=flaky_handler,
        now_fn=clock,
    )
    client = TestClient(app)
    body = json.dumps({"event_id": "evt-retry-1", "event_type": "order.created", "data": {}}).encode()
    headers = _signed_headers(body, timestamp=int(clock().timestamp()))

    resp = client.post("/webhooks/store", content=body, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "retry_scheduled"
    assert resp.json()["attempts"] == 1

    # Too early for retry (only 10s elapsed, backoff is 30s)
    clock.advance(10)
    early = client.post("/webhooks/retries/run")
    assert early.json()["processed_count"] == 0

    # After 30s total, retry runs and succeeds
    clock.advance(25)
    due = client.post("/webhooks/retries/run")
    assert due.json()["processed_count"] == 1
    assert due.json()["events"][0]["status"] == "processed"

    detail = client.get("/webhooks/events/evt-retry-1").json()
    assert detail["status"] == "processed"
    assert [a["status"] for a in detail["delivery_attempts"]] == ["failed", "succeeded"]


def test_dead_letter_and_manual_requeue(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC))
    should_fail = True

    def controllable_handler(_event: WebhookEvent, _payload: dict[str, Any]) -> None:
        if should_fail:
            raise RuntimeError("persistent error")

    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'dlq.db'}",
            webhook_secret=TEST_SECRET,
            default_max_attempts=2,
            retry_base_delay_seconds=10,
        ),
        handler=controllable_handler,
        now_fn=clock,
    )
    client = TestClient(app)
    body = json.dumps({"event_id": "evt-dlq-1", "event_type": "charge.failed", "data": {}}).encode()
    headers = _signed_headers(body, timestamp=int(clock().timestamp()))

    # Attempt 1 fails -> retry_scheduled
    assert client.post("/webhooks/billing", content=body, headers=headers).json()["status"] == "retry_scheduled"

    # Attempt 2 fails -> dead_letter
    clock.advance(15)
    retry_resp = client.post("/webhooks/retries/run").json()
    assert retry_resp["events"][0]["status"] == "dead_letter"

    # Fix downstream, requeue manually, and run retries
    should_fail = False
    requeue_resp = client.post("/webhooks/events/evt-dlq-1/requeue")
    assert requeue_resp.status_code == 200
    assert requeue_resp.json()["max_attempts"] == 3

    final_run = client.post("/webhooks/retries/run").json()
    assert final_run["events"][0]["status"] == "processed"
    assert final_run["events"][0]["attempts"] == 3


def test_invalid_payload_returns_422_and_stats_endpoint(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC))
    db_file = tmp_path / "stats.db"
    app = create_app(
        Settings(database_url=f"sqlite:///{db_file}", webhook_secret=TEST_SECRET),
        now_fn=clock,
    )
    client = TestClient(app)

    # Missing event_type
    bad_body = json.dumps({"event_id": "evt-bad"}).encode()
    bad_headers = _signed_headers(bad_body, timestamp=int(clock().timestamp()))
    assert client.post("/webhooks/store", content=bad_body, headers=bad_headers).status_code == 422

    # Valid event
    good_body = json.dumps({"event_id": "evt-ok-1", "event_type": "order.created", "data": {}}).encode()
    good_headers = _signed_headers(good_body, timestamp=int(clock().timestamp()))
    assert client.post("/webhooks/store", content=good_body, headers=good_headers).status_code == 200

    stats = client.get("/webhooks/stats").json()
    assert stats == {"total_events": 1, "by_status": {"processed": 1}}

    # Verify SQL schema compatibility with sql-webhook-analytics
    conn = sqlite3.connect(db_file)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(webhook_events)").fetchall()}
        assert {
            "event_id",
            "source",
            "event_type",
            "payload_json",
            "signature_valid",
            "status",
            "attempts",
            "max_attempts",
            "last_error",
            "received_at",
            "processed_at",
            "next_retry_at",
        }.issubset(cols)
    finally:
        conn.close()
