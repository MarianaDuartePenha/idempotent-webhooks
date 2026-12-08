"""Portas (interfaces) que a infraestrutura implementa."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ..domain.models import PaymentTransaction, StatementEntry


class Clock(Protocol):
    """Relogio injetavel para testar janelas, backoff e expiracao."""

    def now(self) -> datetime: ...

    def epoch(self) -> int: ...


class EventStore(Protocol):
    """Persistencia de eventos processados e transacoes materializadas."""

    def is_processed(self, event_id: str) -> bool: ...

    def claim_event(self, event_id: str, processed_at: datetime) -> bool:
        """Registra o evento de forma atomica; False se ja existia."""
        ...

    def release_event(self, event_id: str) -> None:
        """Remove a reserva quando o efeito colateral falha (permite retry)."""
        ...

    def save_transaction(self, transaction: PaymentTransaction) -> None: ...

    def get_transaction(self, transaction_id: str) -> PaymentTransaction | None: ...

    def list_transactions(self) -> list[PaymentTransaction]: ...

    def processed_event_count(self) -> int: ...


class PaymentGateway(Protocol):
    """Provedor ficticio: cobranca idempotente e extrato para conciliacao."""

    def charge(self, *, idempotency_key: str, transaction_id: str, amount_cents: int) -> None:
        """Efetiva a cobranca; deve ser idempotente pela chave informada."""
        ...

    def fetch_statement(
        self, *, period_start: datetime, period_end: datetime
    ) -> list[StatementEntry]: ...

    def charge_count(self) -> int:
        """Quantidade de cobrancas efetivadas (usada em testes e metricas)."""
        ...


class WebhookTransport(Protocol):
    """Cliente HTTP de saida para entregar webhooks assinados."""

    def post(self, url: str, headers: dict[str, str], body: bytes) -> int:
        """Retorna o status HTTP da entrega."""
        ...
