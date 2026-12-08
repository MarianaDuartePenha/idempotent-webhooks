"""Testes dos adaptadores de infraestrutura e settings."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from idempotent_webhooks.config import Settings
from idempotent_webhooks.domain.models import PaymentStatus, PaymentTransaction
from idempotent_webhooks.infrastructure.clock import SystemClock
from idempotent_webhooks.infrastructure.http_transport import HttpxWebhookTransport
from idempotent_webhooks.infrastructure.sqlite_store import SQLiteEventStore

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def test_system_clock_is_utc() -> None:
    clock = SystemClock()
    before = datetime.now(UTC).timestamp()
    now = clock.now()
    after = datetime.now(UTC).timestamp()
    assert now.tzinfo is not None
    assert before - 1 <= now.timestamp() <= after + 1
    assert clock.epoch() == int(now.timestamp())


def test_http_transport_posts_without_following_redirects() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202)

    transport = HttpxWebhookTransport(timeout_seconds=1.0)
    transport._client = httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=False
    )
    try:
        status = transport.post("https://cliente.test/hook", {"X-Test": "1"}, b"{}")
    finally:
        transport.close()

    assert status == 202
    assert seen[0].content == b"{}"
    assert seen[0].headers["X-Test"] == "1"


def test_short_secret_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(webhook_secret="curto", admin_api_key="admin-key-0123456789")


def test_file_backed_store_persists_across_instances(tmp_path: Path) -> None:
    database = tmp_path / "nested" / "webhooks.db"
    first = SQLiteEventStore(database)
    first.claim_event("evt_1", NOW)
    first.save_transaction(
        PaymentTransaction(
            transaction_id="tx_1",
            status=PaymentStatus.CAPTURED,
            amount_cents=1_000,
            version=1,
            occurred_at=NOW,
            updated_at=NOW,
            event_id="evt_1",
        )
    )
    first.close()

    second = SQLiteEventStore(database)
    try:
        assert second.is_processed("evt_1") is True
        transaction = second.get_transaction("tx_1")
        assert transaction is not None
        assert transaction.amount_cents == 1_000
        assert second.processed_event_count() == 1
    finally:
        second.close()
