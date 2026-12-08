"""Testes de integracao da API: auth, replay, dedupe, rate limit e conciliacao."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from idempotent_webhooks.config import Settings
from idempotent_webhooks.domain.models import EventType, PaymentEvent
from idempotent_webhooks.infrastructure.sandbox_gateway import SandboxPaymentGateway
from idempotent_webhooks.infrastructure.sqlite_store import SQLiteEventStore
from idempotent_webhooks.interfaces.api import create_app

from ..conftest import (
    ADMIN_KEY,
    FIXED_NOW,
    FakeClock,
    make_event,
    payload_bytes,
    signed_headers,
)

pytestmark = pytest.mark.integration


def post_event(
    client: TestClient,
    event: PaymentEvent,
    clock: FakeClock,
    *,
    headers: dict[str, str] | None = None,
) -> Any:
    body = payload_bytes(event)
    return client.post(
        "/webhooks/payments",
        content=body,
        headers=headers if headers is not None else signed_headers(body, clock=clock),
    )


def test_valid_webhook_is_processed(client: TestClient, clock: FakeClock) -> None:
    response = post_event(client, make_event(EventType.CAPTURED), clock)

    assert response.status_code == 200
    assert response.json() == {
        "outcome": "processed",
        "event_id": "evt_001",
        "transaction_id": "tx_001",
        "status": "captured",
        "charged": True,
    }


def test_invalid_signature_returns_401(client: TestClient, clock: FakeClock) -> None:
    body = payload_bytes(make_event(EventType.CAPTURED))
    headers = signed_headers(body, clock=clock)
    headers["X-Loja01-Signature"] = "0" * 64

    response = client.post("/webhooks/payments", content=body, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "assinatura invalida"}
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_missing_headers_return_401(client: TestClient) -> None:
    body = payload_bytes(make_event(EventType.CAPTURED))
    response = client.post("/webhooks/payments", content=body)
    assert response.status_code == 401
    assert response.json() == {"detail": "assinatura ausente"}


def test_tampered_body_returns_401(client: TestClient, clock: FakeClock) -> None:
    body = payload_bytes(make_event(EventType.CAPTURED))
    headers = signed_headers(body, clock=clock)
    tampered = body.replace(b"15000", b"99000")
    response = client.post("/webhooks/payments", content=tampered, headers=headers)
    assert response.status_code == 401


def test_old_timestamp_returns_401(client: TestClient, clock: FakeClock) -> None:
    body = payload_bytes(make_event(EventType.CAPTURED))
    old_epoch = str(clock.epoch() - 301)
    response = client.post(
        "/webhooks/payments",
        content=body,
        headers=signed_headers(body, timestamp=old_epoch, clock=clock),
    )
    assert response.status_code == 401


def test_future_timestamp_returns_401(client: TestClient, clock: FakeClock) -> None:
    body = payload_bytes(make_event(EventType.CAPTURED))
    future_epoch = str(clock.epoch() + 301)
    response = client.post(
        "/webhooks/payments",
        content=body,
        headers=signed_headers(body, timestamp=future_epoch, clock=clock),
    )
    assert response.status_code == 401


def test_malformed_timestamp_returns_401(client: TestClient, clock: FakeClock) -> None:
    body = payload_bytes(make_event(EventType.CAPTURED))
    headers = signed_headers(body, timestamp="not-a-number", clock=clock)
    response = client.post("/webhooks/payments", content=body, headers=headers)
    assert response.status_code == 401


def test_replay_is_idempotent_and_charges_once(
    client: TestClient,
    clock: FakeClock,
    gateway: SandboxPaymentGateway,
) -> None:
    event = make_event(EventType.CAPTURED)
    first = post_event(client, event, clock)
    replay = post_event(client, event, clock)

    assert first.status_code == 200
    assert first.json()["outcome"] == "processed"
    assert first.json()["charged"] is True
    assert replay.status_code == 200
    assert replay.json()["outcome"] == "duplicate"
    assert replay.json()["charged"] is False
    assert gateway.charge_count() == 1


def test_out_of_order_over_http_keeps_newest_state(
    client: TestClient, clock: FakeClock
) -> None:
    capture = make_event(EventType.CAPTURED, event_id="evt_cap", version=2)
    auth = make_event(EventType.AUTHORIZED, event_id="evt_auth", version=1)

    assert post_event(client, capture, clock).json()["outcome"] == "processed"
    stale = post_event(client, auth, clock)
    assert stale.json()["outcome"] == "stale"
    assert stale.json()["status"] == "captured"


def test_malformed_json_with_valid_signature_returns_400(
    client: TestClient, clock: FakeClock
) -> None:
    body = b"{not-json"
    response = client.post(
        "/webhooks/payments", content=body, headers=signed_headers(body, clock=clock)
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "payload invalido"}


def test_extra_field_is_rejected_by_schema(client: TestClient, clock: FakeClock) -> None:
    body = b'{"event_id":"evt_1","event_type":"payment.captured","transaction_id":"tx_1",' \
        b'"amount_cents":100,"occurred_at":"2026-01-15T12:00:00+00:00","version":1,"cpf":"123"}'
    response = client.post(
        "/webhooks/payments", content=body, headers=signed_headers(body, clock=clock)
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount_cents", -1),
        ("version", 0),
        ("transaction_id", ""),
        ("occurred_at", "2026-01-15T12:00:00"),
        ("event_id", "invalido com espaco"),
    ],
)
def test_invalid_schema_returns_422(
    client: TestClient, clock: FakeClock, field: str, value: object
) -> None:
    valid: dict[str, object] = {
        "event_id": "evt_1",
        "event_type": "payment.captured",
        "transaction_id": "tx_1",
        "amount_cents": 100,
        "occurred_at": "2026-01-15T12:00:00+00:00",
        "version": 1,
    }
    valid[field] = value
    body = json.dumps(valid).encode()
    response = client.post(
        "/webhooks/payments", content=body, headers=signed_headers(body, clock=clock)
    )
    assert response.status_code == 422


def test_payload_above_limit_returns_413(client: TestClient) -> None:
    response = client.post("/health/live", content=b"x" * 70_000)
    assert response.status_code == 413


def test_health_endpoints(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok"}


def test_readiness_failure_returns_503(
    settings: Settings, gateway: SandboxPaymentGateway, clock: FakeClock
) -> None:
    class BrokenStore(SQLiteEventStore):
        def processed_event_count(self) -> int:
            raise RuntimeError("banco fora")

    store = BrokenStore(":memory:")
    app = create_app(settings=settings, store=store, gateway=gateway, clock=clock)
    with TestClient(app) as broken_client:
        response = broken_client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"detail": "dependencia indisponivel"}


def test_security_headers_and_request_id(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": "req-12345678"})
    assert response.headers["X-Request-ID"] == "req-12345678"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["Strict-Transport-Security"].startswith("max-age=31536000")
    assert response.headers["Cache-Control"] == "no-store"


def test_invalid_request_id_is_replaced(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": "<script>"})
    assert response.headers["X-Request-ID"] != "<script>"
    assert len(response.headers["X-Request-ID"]) == 32


def test_rate_limit_returns_429(
    settings: Settings,
    store: SQLiteEventStore,
    gateway: SandboxPaymentGateway,
    clock: FakeClock,
) -> None:
    limited = settings.model_copy(update={"rate_limit_per_minute": 2})
    app = create_app(settings=limited, store=store, gateway=gateway, clock=clock)
    with TestClient(app) as limited_client:
        assert limited_client.get("/health/live").status_code == 200
        assert limited_client.get("/health/live").status_code == 200
        response = limited_client.get("/health/live")
    assert response.status_code == 429
    assert response.json() == {"detail": "muitas requisicoes"}


def test_admin_requires_api_key(client: TestClient) -> None:
    assert client.post("/admin/reconcile").status_code == 401
    assert client.post("/admin/reconcile", headers={"X-API-Key": "errada"}).status_code == 403


def test_admin_reconciliation_balanced(client: TestClient, clock: FakeClock) -> None:
    post_event(client, make_event(EventType.CAPTURED), clock)
    response = client.post("/admin/reconcile", headers={"X-API-Key": ADMIN_KEY})
    assert response.status_code == 200
    payload = response.json()
    assert payload["is_balanced"] is True
    assert payload["local_count"] == 1
    assert payload["provider_count"] == 1


def test_admin_reconciliation_reports_divergence(
    client: TestClient, gateway: SandboxPaymentGateway
) -> None:
    from idempotent_webhooks.domain.models import PaymentStatus, StatementEntry

    gateway.upsert_statement_entry(
        StatementEntry(
            transaction_id="tx_ghost",
            amount_cents=9_900,
            status=PaymentStatus.CAPTURED,
            occurred_at=FIXED_NOW,
        )
    )
    response = client.post("/admin/reconcile", headers={"X-API-Key": ADMIN_KEY})
    assert response.status_code == 200
    payload = response.json()
    assert payload["is_balanced"] is False
    assert payload["divergences"][0]["kind"] == "missing_local"
    assert payload["divergences"][0]["transaction_id"] == "tx_ghost"


def test_admin_reconciliation_period_validation(client: TestClient) -> None:
    headers = {"X-API-Key": ADMIN_KEY}
    inverted = client.post(
        "/admin/reconcile",
        params={
            "period_start": "2026-01-16T00:00:00+00:00",
            "period_end": "2026-01-15T00:00:00+00:00",
        },
        headers=headers,
    )
    assert inverted.status_code == 422

    invalid = client.post(
        "/admin/reconcile", params={"period_start": "ontem"}, headers=headers
    )
    assert invalid.status_code == 422

    naive = client.post(
        "/admin/reconcile",
        params={"period_start": "2026-01-15T00:00:00"},
        headers=headers,
    )
    assert naive.status_code == 422

    custom = client.post(
        "/admin/reconcile",
        params={
            "period_start": (FIXED_NOW - timedelta(hours=2)).isoformat(),
            "period_end": (FIXED_NOW + timedelta(hours=1)).isoformat(),
        },
        headers=headers,
    )
    assert custom.status_code == 200


def test_admin_transaction_lookup(client: TestClient, clock: FakeClock) -> None:
    assert client.get("/admin/transactions/tx_001").status_code == 401
    assert (
        client.get("/admin/transactions/tx_001", headers={"X-API-Key": "errada"}).status_code
        == 403
    )
    missing = client.get("/admin/transactions/tx_001", headers={"X-API-Key": ADMIN_KEY})
    assert missing.status_code == 404

    post_event(client, make_event(EventType.CAPTURED), clock)
    found = client.get("/admin/transactions/tx_001", headers={"X-API-Key": ADMIN_KEY})
    assert found.status_code == 200
    body = found.json()
    assert body["status"] == "captured"
    assert body["amount_cents"] == 15_000
    assert datetime.fromisoformat(body["occurred_at"]) == FIXED_NOW
