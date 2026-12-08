"""Testes do modelo de pagamento e das transicoes."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from idempotent_webhooks.domain.errors import InvalidEventError, InvalidTransitionError
from idempotent_webhooks.domain.models import (
    ALLOWED_TRANSITIONS,
    EventType,
    PaymentEvent,
    PaymentStatus,
    PaymentTransaction,
)

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def event(
    event_type: EventType,
    *,
    version: int = 1,
    amount_cents: int = 10_000,
    event_id: str = "evt_1",
    transaction_id: str = "tx_1",
) -> PaymentEvent:
    return PaymentEvent(
        event_id=event_id,
        event_type=event_type,
        transaction_id=transaction_id,
        amount_cents=amount_cents,
        occurred_at=NOW,
        version=version,
    )


def test_allowed_transitions_cover_every_status() -> None:
    assert set(ALLOWED_TRANSITIONS) == {
        None,
        PaymentStatus.PENDING,
        PaymentStatus.AUTHORIZED,
        PaymentStatus.CAPTURED,
        PaymentStatus.FAILED,
        PaymentStatus.REFUNDED,
    }


@pytest.mark.parametrize(
    ("current", "event_type"),
    [
        (PaymentStatus.AUTHORIZED, EventType.CAPTURED),
        (PaymentStatus.AUTHORIZED, EventType.FAILED),
        (PaymentStatus.CAPTURED, EventType.REFUNDED),
    ],
)
def test_allowed_event_transitions(current: PaymentStatus, event_type: EventType) -> None:
    tx = PaymentTransaction(
        transaction_id="tx_1",
        status=current,
        amount_cents=10_000,
        version=1,
        occurred_at=NOW,
        updated_at=NOW,
        event_id="evt_0",
    )
    updated = tx.with_event(event(event_type, version=2), NOW)
    assert updated.status is event(event_type).target_status
    assert updated.version == 2


@pytest.mark.parametrize(
    ("current", "event_type"),
    [
        (PaymentStatus.AUTHORIZED, EventType.REFUNDED),
        (PaymentStatus.CAPTURED, EventType.AUTHORIZED),
        (PaymentStatus.FAILED, EventType.AUTHORIZED),
        (PaymentStatus.REFUNDED, EventType.CAPTURED),
        (PaymentStatus.PENDING, EventType.CAPTURED),
    ],
)
def test_forbidden_transitions_raise(current: PaymentStatus, event_type: EventType) -> None:
    tx = PaymentTransaction(
        transaction_id="tx_1",
        status=current,
        amount_cents=10_000,
        version=1,
        occurred_at=NOW,
        updated_at=NOW,
        event_id="evt_0",
    )
    with pytest.raises(InvalidTransitionError) as excinfo:
        tx.with_event(event(event_type, version=2), NOW)
    assert current.value in str(excinfo.value)
    assert event_type.value.split(".")[1] in str(excinfo.value)


@pytest.mark.parametrize("event_type", list(EventType))
def test_creation_accepts_any_event_for_out_of_order_delivery(event_type: EventType) -> None:
    created = PaymentTransaction.from_event(event(event_type), NOW)
    assert created.status is event(event_type).target_status


def test_created_transaction_keeps_event_metadata() -> None:
    created = PaymentTransaction.from_event(event(EventType.AUTHORIZED, amount_cents=4_200), NOW)
    assert created.transaction_id == "tx_1"
    assert created.amount_cents == 4_200
    assert created.updated_at == NOW
    assert created.event_id == "evt_1"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"event_id": ""},
        {"transaction_id": ""},
        {"amount_cents": -1},
        {"version": 0},
    ],
)
def test_invalid_events_are_rejected(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {
        "event_id": "evt_1",
        "event_type": EventType.AUTHORIZED,
        "transaction_id": "tx_1",
        "amount_cents": 100,
        "occurred_at": NOW,
        "version": 1,
    }
    base.update(kwargs)
    with pytest.raises(InvalidEventError):
        PaymentEvent(**base)  # type: ignore[arg-type]


def test_event_id_length_limit() -> None:
    with pytest.raises(InvalidEventError):
        PaymentEvent(
            event_id="x" * 81,
            event_type=EventType.AUTHORIZED,
            transaction_id="tx_1",
            amount_cents=100,
            occurred_at=NOW,
            version=1,
        )
