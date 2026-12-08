"""Testes do caso de uso de processamento: dedupe, ordem e retry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from idempotent_webhooks.application.dto import ProcessOutcome
from idempotent_webhooks.application.process_webhook import ProcessPaymentWebhook
from idempotent_webhooks.domain.models import (
    EventType,
    PaymentEvent,
    PaymentStatus,
    PaymentTransaction,
    StatementEntry,
)
from idempotent_webhooks.infrastructure.sandbox_gateway import SandboxPaymentGateway
from idempotent_webhooks.infrastructure.sqlite_store import SQLiteEventStore

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    def now(self) -> datetime:
        return NOW

    def epoch(self) -> int:
        return int(NOW.timestamp())


class FailingGateway:
    def __init__(self) -> None:
        self.calls = 0

    def charge(self, *, idempotency_key: str, transaction_id: str, amount_cents: int) -> None:
        self.calls += 1
        raise RuntimeError("gateway indisponivel")

    def fetch_statement(
        self, *, period_start: datetime, period_end: datetime
    ) -> list[StatementEntry]:
        return []

    def charge_count(self) -> int:
        return 0


def make_event(
    event_type: EventType,
    *,
    event_id: str = "evt_1",
    version: int = 1,
    amount_cents: int = 15_000,
    transaction_id: str = "tx_1",
    occurred_at: datetime = NOW,
) -> PaymentEvent:
    return PaymentEvent(
        event_id=event_id,
        event_type=event_type,
        transaction_id=transaction_id,
        amount_cents=amount_cents,
        occurred_at=occurred_at,
        version=version,
    )


@pytest.fixture
def store() -> SQLiteEventStore:
    return SQLiteEventStore(":memory:")


@pytest.fixture
def gateway() -> SandboxPaymentGateway:
    return SandboxPaymentGateway(clock=FakeClock())


@pytest.fixture
def use_case(
    store: SQLiteEventStore, gateway: SandboxPaymentGateway
) -> ProcessPaymentWebhook:
    return ProcessPaymentWebhook(store=store, gateway=gateway, clock=FakeClock())


def test_capture_is_applied_and_charged_once(
    use_case: ProcessPaymentWebhook, store: SQLiteEventStore, gateway: SandboxPaymentGateway
) -> None:
    result = use_case.execute(make_event(EventType.CAPTURED))
    assert result.outcome is ProcessOutcome.PROCESSED
    assert result.status == "captured"
    assert result.charged is True
    assert gateway.charge_count() == 1
    assert store.processed_event_count() == 1


def test_duplicate_event_does_not_charge_twice(
    use_case: ProcessPaymentWebhook, store: SQLiteEventStore, gateway: SandboxPaymentGateway
) -> None:
    event = make_event(EventType.CAPTURED)
    first = use_case.execute(event)
    second = use_case.execute(event)

    assert first.outcome is ProcessOutcome.PROCESSED
    assert second.outcome is ProcessOutcome.DUPLICATE
    assert second.charged is False
    assert second.status == "captured"
    assert gateway.charge_count() == 1
    assert store.processed_event_count() == 1


def test_out_of_order_capture_arriving_first_is_tolerated(
    use_case: ProcessPaymentWebhook, store: SQLiteEventStore, gateway: SandboxPaymentGateway
) -> None:
    capture_v2 = make_event(EventType.CAPTURED, event_id="evt_cap", version=2)
    auth_v1 = make_event(EventType.AUTHORIZED, event_id="evt_auth", version=1)

    captured = use_case.execute(capture_v2)
    stale = use_case.execute(auth_v1)

    assert captured.outcome is ProcessOutcome.PROCESSED
    assert stale.outcome is ProcessOutcome.STALE
    transaction = store.get_transaction("tx_1")
    assert transaction is not None
    assert transaction.version == 2
    assert transaction.status.value == "captured"
    assert gateway.charge_count() == 1


def test_old_event_does_not_overwrite_newer_state(
    use_case: ProcessPaymentWebhook, store: SQLiteEventStore
) -> None:
    use_case.execute(make_event(EventType.AUTHORIZED, event_id="evt_auth", version=1))
    use_case.execute(make_event(EventType.CAPTURED, event_id="evt_cap", version=3))
    result = use_case.execute(make_event(EventType.FAILED, event_id="evt_old", version=2))

    assert result.outcome is ProcessOutcome.STALE
    transaction = store.get_transaction("tx_1")
    assert transaction is not None
    assert transaction.status.value == "captured"
    assert transaction.version == 3


def test_invalid_transition_is_ignored_without_side_effects(
    use_case: ProcessPaymentWebhook, store: SQLiteEventStore, gateway: SandboxPaymentGateway
) -> None:
    use_case.execute(make_event(EventType.AUTHORIZED, event_id="evt_auth", version=1))
    result = use_case.execute(make_event(EventType.REFUNDED, event_id="evt_ref", version=2))

    assert result.outcome is ProcessOutcome.INVALID_TRANSITION
    transaction = store.get_transaction("tx_1")
    assert transaction is not None
    assert transaction.status.value == "authorized"
    assert store.is_processed("evt_ref") is True
    assert gateway.charge_count() == 0


def test_gateway_failure_releases_claim_and_allows_retry(store: SQLiteEventStore) -> None:
    failing = FailingGateway()
    use_case = ProcessPaymentWebhook(store=store, gateway=failing, clock=FakeClock())
    event = make_event(EventType.CAPTURED)

    with pytest.raises(RuntimeError):
        use_case.execute(event)

    assert failing.calls == 1
    assert store.is_processed(event.event_id) is False

    recovered = SandboxPaymentGateway(clock=FakeClock())
    retry = ProcessPaymentWebhook(store=store, gateway=recovered, clock=FakeClock())
    result = retry.execute(event)
    assert result.outcome is ProcessOutcome.PROCESSED
    assert recovered.charge_count() == 1


def test_duplicate_check_returns_status_without_transaction() -> None:
    class ProcessedOnlyStore(SQLiteEventStore):
        def is_processed(self, event_id: str) -> bool:
            return True

        def get_transaction(self, transaction_id: str) -> PaymentTransaction | None:
            return None

    store = ProcessedOnlyStore(":memory:")
    try:
        gateway = SandboxPaymentGateway(clock=FakeClock())
        use_case = ProcessPaymentWebhook(store=store, gateway=gateway, clock=FakeClock())
        result = use_case.execute(make_event(EventType.CAPTURED))
        assert result.outcome is ProcessOutcome.DUPLICATE
        assert result.status is None
    finally:
        store.close()


def test_claim_race_is_treated_as_duplicate(
    store: SQLiteEventStore, gateway: SandboxPaymentGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_case = ProcessPaymentWebhook(store=store, gateway=gateway, clock=FakeClock())
    event = make_event(EventType.CAPTURED)
    monkeypatch.setattr(store, "is_processed", lambda event_id: False)
    monkeypatch.setattr(store, "claim_event", lambda event_id, processed_at: False)

    result = use_case.execute(event)
    assert result.outcome is ProcessOutcome.DUPLICATE
    assert gateway.charge_count() == 0


def test_store_only_accepts_newer_transaction_versions(store: SQLiteEventStore) -> None:
    newer = PaymentTransaction(
        transaction_id="tx_1",
        status=PaymentStatus.CAPTURED,
        amount_cents=100,
        version=5,
        occurred_at=NOW,
        updated_at=NOW,
        event_id="evt_5",
    )
    older = PaymentTransaction(
        transaction_id="tx_1",
        status=newer.status,
        amount_cents=999,
        version=4,
        occurred_at=NOW - timedelta(seconds=1),
        updated_at=NOW,
        event_id="evt_4",
    )
    store.save_transaction(newer)
    store.save_transaction(older)
    saved = store.get_transaction("tx_1")
    assert saved is not None
    assert saved.version == 5
    assert saved.amount_cents == 100


def test_sandbox_gateway_rejects_negative_amount() -> None:
    gateway = SandboxPaymentGateway()
    with pytest.raises(ValueError):
        gateway.charge(idempotency_key="k", transaction_id="t", amount_cents=-1)
