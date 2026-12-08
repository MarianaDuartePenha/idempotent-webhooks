"""Caso de uso: conciliacao entre transacoes locais e extrato do provedor."""

from __future__ import annotations

from datetime import datetime

from ..domain.models import (
    Divergence,
    DivergenceKind,
    PaymentStatus,
    ReconciliationReport,
    StatementEntry,
)
from .ports import EventStore, PaymentGateway


class ReconcilePayments:
    """Compara o estado local com o extrato do provedor ficticio.

    Somente transacoes `captured` sao comparadas: autorizacoes e falhas nao
    geram liquidacao financeira. Cada divergencia carrega valores dos dois
    lados para facilitar a investigacao manual.
    """

    def __init__(self, store: EventStore, gateway: PaymentGateway) -> None:
        self._store = store
        self._gateway = gateway

    def execute(
        self, *, period_start: datetime, period_end: datetime
    ) -> ReconciliationReport:
        local = {
            tx.transaction_id: tx
            for tx in self._store.list_transactions()
            if tx.status is PaymentStatus.CAPTURED
        }
        provider = {
            entry.transaction_id: entry
            for entry in self._gateway.fetch_statement(
                period_start=period_start, period_end=period_end
            )
            if entry.status is PaymentStatus.CAPTURED
        }

        divergences: list[Divergence] = []
        for transaction_id, entry in provider.items():
            matched = local.get(transaction_id)
            if matched is None:
                divergences.append(
                    Divergence(
                        kind=DivergenceKind.MISSING_LOCAL,
                        transaction_id=transaction_id,
                        local_amount_cents=None,
                        provider_amount_cents=entry.amount_cents,
                        detail="provedor liquidou transacao ausente no estado local",
                    )
                )
            elif matched.amount_cents != entry.amount_cents:
                divergences.append(
                    Divergence(
                        kind=DivergenceKind.AMOUNT_MISMATCH,
                        transaction_id=transaction_id,
                        local_amount_cents=matched.amount_cents,
                        provider_amount_cents=entry.amount_cents,
                        detail="valor capturado difere do extrato",
                    )
                )

        for transaction_id, matched in local.items():
            provider_entry = provider.get(transaction_id)
            if provider_entry is None:
                divergences.append(
                    Divergence(
                        kind=DivergenceKind.MISSING_PROVIDER,
                        transaction_id=transaction_id,
                        local_amount_cents=matched.amount_cents,
                        provider_amount_cents=None,
                        detail="transacao local sem liquidacao no provedor",
                    )
                )

        return ReconciliationReport(
            period_start=period_start,
            period_end=period_end,
            local_count=len(local),
            provider_count=len(provider),
            divergences=tuple(
                sorted(divergences, key=lambda item: (item.transaction_id, item.kind.value))
            ),
        )


def entry_from_transaction(
    transaction_id: str, amount_cents: int, occurred_at: datetime
) -> StatementEntry:
    """Helper para construir linhas de extrato em testes/fakes."""
    return StatementEntry(
        transaction_id=transaction_id,
        amount_cents=amount_cents,
        status=PaymentStatus.CAPTURED,
        occurred_at=occurred_at,
    )
