"""Fixtures compartilhadas: clock fake, app e helpers de assinatura."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from idempotent_webhooks.application.ports import EventStore, PaymentGateway
from idempotent_webhooks.config import Settings
from idempotent_webhooks.domain.models import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    EventType,
    PaymentEvent,
)
from idempotent_webhooks.domain.signatures import compute_signature
from idempotent_webhooks.infrastructure.sandbox_gateway import SandboxPaymentGateway
from idempotent_webhooks.infrastructure.sqlite_store import SQLiteEventStore
from idempotent_webhooks.interfaces.api import create_app

SECRET = "test-secret-0123456789-abcdef"
ADMIN_KEY = "test-admin-key-0123456789"

FIXED_NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    """Relogio controlavel, sem depender do tempo real."""

    def __init__(self, now: datetime = FIXED_NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def epoch(self) -> int:
        return int(self._now.timestamp())

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        webhook_secret=SECRET,
        admin_api_key=ADMIN_KEY,
        database_path=":memory:",
        rate_limit_per_minute=1_000,
    )


@pytest.fixture
def store() -> Iterator[SQLiteEventStore]:
    instance = SQLiteEventStore(":memory:")
    yield instance
    instance.close()


@pytest.fixture
def gateway(clock: FakeClock) -> SandboxPaymentGateway:
    return SandboxPaymentGateway(clock=clock)


@pytest.fixture
def app(
    settings: Settings,
    store: EventStore,
    gateway: PaymentGateway,
    clock: FakeClock,
) -> object:
    return create_app(settings=settings, store=store, gateway=gateway, clock=clock)


@pytest.fixture
def client(app: object) -> Iterator[TestClient]:
    with TestClient(app) as test_client:  # type: ignore[arg-type]
        yield test_client


def make_event(
    event_type: EventType = EventType.CAPTURED,
    *,
    event_id: str = "evt_001",
    transaction_id: str = "tx_001",
    amount_cents: int = 15_000,
    version: int = 2,
    occurred_at: datetime | None = None,
) -> PaymentEvent:
    return PaymentEvent(
        event_id=event_id,
        event_type=event_type,
        transaction_id=transaction_id,
        amount_cents=amount_cents,
        occurred_at=occurred_at or FIXED_NOW,
        version=version,
    )


def payload_bytes(event: PaymentEvent) -> bytes:
    return json.dumps(
        {
            "event_id": event.event_id,
            "event_type": event.event_type.value,
            "transaction_id": event.transaction_id,
            "amount_cents": event.amount_cents,
            "occurred_at": event.occurred_at.isoformat(),
            "version": event.version,
        },
        separators=(",", ":"),
    ).encode("utf-8")


def signed_headers(
    body: bytes,
    *,
    timestamp: str | None = None,
    secret: str = SECRET,
    clock: FakeClock | None = None,
) -> dict[str, str]:
    ts = timestamp if timestamp is not None else str((clock or FakeClock()).epoch())
    return {
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: compute_signature(secret, ts, body),
        "Content-Type": "application/json",
    }
