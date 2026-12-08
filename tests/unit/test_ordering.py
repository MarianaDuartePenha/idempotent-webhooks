"""Testes das regras de ordenacao de eventos."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from idempotent_webhooks.domain.models import (
    EventType,
    PaymentEvent,
    PaymentStatus,
    PaymentTransaction,
)
from idempotent_webhooks.domain.ordering import is_newer_than, is_stale

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def event(version: int, occurred_at: datetime, event_id: str = "evt_next") -> PaymentEvent:
    return PaymentEvent(
        event_id=event_id,
        event_type=EventType.CAPTURED,
        transaction_id="tx_1",
        amount_cents=100,
        occurred_at=occurred_at,
        version=version,
    )


def current(version: int = 2, occurred_at: datetime = NOW) -> PaymentTransaction:
    return PaymentTransaction(
        transaction_id="tx_1",
        status=PaymentStatus.CAPTURED,
        amount_cents=100,
        version=version,
        occurred_at=occurred_at,
        updated_at=NOW,
        event_id="evt_current",
    )


def test_event_is_newer_without_current_state() -> None:
    assert is_newer_than(event(1, NOW), None) is True


def test_higher_version_wins() -> None:
    assert is_newer_than(event(3, NOW), current(2)) is True
    assert is_stale(event(3, NOW), current(2)) is False


def test_lower_version_loses() -> None:
    assert is_newer_than(event(1, NOW), current(2)) is False
    assert is_stale(event(1, NOW), current(2)) is True


def test_equal_version_uses_occurred_at() -> None:
    assert is_newer_than(event(2, NOW + timedelta(seconds=1)), current(2)) is True
    assert is_newer_than(event(2, NOW - timedelta(seconds=1)), current(2)) is False


def test_full_tie_uses_event_id_for_determinism() -> None:
    assert is_newer_than(event(2, NOW, "evt_z"), current(2)) is True
    assert is_newer_than(event(2, NOW, "evt_a"), current(2)) is False
