"""Testes da conciliacao com divergencias."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from idempotent_webhooks.application.reconcile import ReconcilePayments, entry_from_transaction
from idempotent_webhooks.domain.models import (
    DivergenceKind,
    PaymentStatus,
    PaymentTransaction,
    StatementEntry,
)
from idempotent_webhooks.infrastructure.sandbox_gateway import SandboxPaymentGateway
from idempotent_webhooks.infrastructure.sqlite_store import SQLiteEventStore

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
START = NOW - timedelta(hours=1)
END = NOW + timedelta(hours=1)


def save(store: SQLiteEventStore, transaction_id: str, amount_cents: int) -> None:
    store.save_transaction(
        PaymentTransaction(
            transaction_id=transaction_id,
            status=PaymentStatus.CAPTURED,
            amount_cents=amount_cents,
            version=1,
            occurred_at=NOW,
            updated_at=NOW,
            event_id=f"evt_{transaction_id}",
        )
    )


def gateway_with(
    entries: list[StatementEntry], clock: object | None = None
) -> SandboxPaymentGateway:
    gateway = SandboxPaymentGateway(clock=clock)  # type: ignore[arg-type]
    for entry in entries:
        gateway.upsert_statement_entry(entry)
    return gateway


def test_balanced_reconciliation() -> None:
    store = SQLiteEventStore(":memory:")
    save(store, "tx_1", 10_000)
    gateway = gateway_with([entry_from_transaction("tx_1", 10_000, NOW)])

    report = ReconcilePayments(store, gateway).execute(period_start=START, period_end=END)

    assert report.is_balanced is True
    assert report.divergence_count == 0
    assert report.local_count == 1
    assert report.provider_count == 1


def test_missing_local_transaction() -> None:
    store = SQLiteEventStore(":memory:")
    gateway = gateway_with([entry_from_transaction("tx_ghost", 7_500, NOW)])

    report = ReconcilePayments(store, gateway).execute(period_start=START, period_end=END)

    assert report.divergence_count == 1
    divergence = report.divergences[0]
    assert divergence.kind is DivergenceKind.MISSING_LOCAL
    assert divergence.local_amount_cents is None
    assert divergence.provider_amount_cents == 7_500


def test_missing_provider_transaction() -> None:
    store = SQLiteEventStore(":memory:")
    save(store, "tx_1", 10_000)
    gateway = gateway_with([])

    report = ReconcilePayments(store, gateway).execute(period_start=START, period_end=END)

    assert report.divergence_count == 1
    assert report.divergences[0].kind is DivergenceKind.MISSING_PROVIDER
    assert report.divergences[0].provider_amount_cents is None


def test_amount_mismatch() -> None:
    store = SQLiteEventStore(":memory:")
    save(store, "tx_1", 10_000)
    gateway = gateway_with([entry_from_transaction("tx_1", 9_000, NOW)])

    report = ReconcilePayments(store, gateway).execute(period_start=START, period_end=END)

    assert report.divergence_count == 1
    divergence = report.divergences[0]
    assert divergence.kind is DivergenceKind.AMOUNT_MISMATCH
    assert divergence.local_amount_cents == 10_000
    assert divergence.provider_amount_cents == 9_000


def test_refunded_and_failed_transactions_are_ignored() -> None:
    store = SQLiteEventStore(":memory:")
    for status in (PaymentStatus.REFUNDED, PaymentStatus.FAILED, PaymentStatus.AUTHORIZED):
        store.save_transaction(
            PaymentTransaction(
                transaction_id=f"tx_{status.value}",
                status=status,
                amount_cents=1_000,
                version=1,
                occurred_at=NOW,
                updated_at=NOW,
                event_id=f"evt_{status.value}",
            )
        )
    refunded_entry = StatementEntry(
        transaction_id="tx_refunded",
        amount_cents=1_000,
        status=PaymentStatus.REFUNDED,
        occurred_at=NOW,
    )
    gateway = gateway_with([refunded_entry])

    report = ReconcilePayments(store, gateway).execute(period_start=START, period_end=END)

    assert report.local_count == 0
    assert report.provider_count == 0
    assert report.divergences == ()


def test_multiple_divergences_are_sorted() -> None:
    store = SQLiteEventStore(":memory:")
    save(store, "tx_b", 5_000)
    save(store, "tx_a", 1_000)
    gateway = gateway_with(
        [
            entry_from_transaction("tx_a", 900, NOW),
            entry_from_transaction("tx_c", 300, NOW),
        ]
    )

    report = ReconcilePayments(store, gateway).execute(period_start=START, period_end=END)

    assert [item.transaction_id for item in report.divergences] == ["tx_a", "tx_b", "tx_c"]
    assert report.divergence_count == 3
