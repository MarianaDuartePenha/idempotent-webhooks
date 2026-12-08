"""Adaptador sandbox do provedor ficticio de pagamentos da loja_01."""

from __future__ import annotations

import threading
from datetime import datetime

from ..application.ports import Clock
from ..domain.models import PaymentStatus, StatementEntry


class SandboxPaymentGateway:
    """Gateway em memoria usado para desenvolvimento e testes.

    A cobranca e idempotente pela `idempotency_key`: repetir a mesma chave
    retorna sem criar uma segunda cobranca. O extrato pode receber entradas
    manuais para simular divergencias de conciliacao.
    """

    def __init__(self, clock: Clock | None = None) -> None:
        self._lock = threading.Lock()
        self._charges: dict[str, tuple[str, int]] = {}
        self._statement: dict[str, StatementEntry] = {}
        self._clock = clock

    def charge(self, *, idempotency_key: str, transaction_id: str, amount_cents: int) -> None:
        if amount_cents < 0:
            raise ValueError("amount_cents nao pode ser negativo")
        with self._lock:
            if idempotency_key in self._charges:
                return
            self._charges[idempotency_key] = (transaction_id, amount_cents)
            occurred_at = (
                self._clock.now() if self._clock is not None else datetime.now().astimezone()
            )
            self._statement.setdefault(
                transaction_id,
                StatementEntry(
                    transaction_id=transaction_id,
                    amount_cents=amount_cents,
                    status=PaymentStatus.CAPTURED,
                    occurred_at=occurred_at,
                ),
            )

    def fetch_statement(
        self, *, period_start: datetime, period_end: datetime
    ) -> list[StatementEntry]:
        with self._lock:
            entries = list(self._statement.values())
        return [
            entry
            for entry in entries
            if period_start <= entry.occurred_at <= period_end
        ]

    def charge_count(self) -> int:
        with self._lock:
            return len(self._charges)

    def upsert_statement_entry(self, entry: StatementEntry) -> None:
        """Injeta/ajusta uma linha do extrato (simulacao de divergencia)."""
        with self._lock:
            self._statement[entry.transaction_id] = entry
