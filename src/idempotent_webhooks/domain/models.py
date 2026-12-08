"""Entidades e value objects do dominio de pagamentos da loja_01."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from .errors import InvalidEventError, InvalidTransitionError

SIGNATURE_HEADER = "X-Loja01-Signature"
TIMESTAMP_HEADER = "X-Loja01-Timestamp"


class PaymentStatus(StrEnum):
    """Estados possiveis de uma transacao de pagamento."""

    PENDING = "pending"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    FAILED = "failed"
    REFUNDED = "refunded"


class EventType(StrEnum):
    """Tipos de evento aceitos do provedor de pagamento."""

    AUTHORIZED = "payment.authorized"
    CAPTURED = "payment.captured"
    FAILED = "payment.failed"
    REFUNDED = "payment.refunded"


_EVENT_TARGET: dict[EventType, PaymentStatus] = {
    EventType.AUTHORIZED: PaymentStatus.AUTHORIZED,
    EventType.CAPTURED: PaymentStatus.CAPTURED,
    EventType.FAILED: PaymentStatus.FAILED,
    EventType.REFUNDED: PaymentStatus.REFUNDED,
}

# Transicoes permitidas. Chave None representa transacao inexistente.
# A criacao aceita qualquer status para tolerar a primeira entrega chegando
# fora de ordem; a versao impede que um evento antigo sobrescreva o estado.
ALLOWED_TRANSITIONS: dict[PaymentStatus | None, frozenset[PaymentStatus]] = {
    None: frozenset(
        {
            PaymentStatus.AUTHORIZED,
            PaymentStatus.CAPTURED,
            PaymentStatus.FAILED,
            PaymentStatus.REFUNDED,
        }
    ),
    PaymentStatus.PENDING: frozenset({PaymentStatus.AUTHORIZED, PaymentStatus.FAILED}),
    PaymentStatus.AUTHORIZED: frozenset({PaymentStatus.CAPTURED, PaymentStatus.FAILED}),
    PaymentStatus.CAPTURED: frozenset({PaymentStatus.REFUNDED}),
    PaymentStatus.FAILED: frozenset(),
    PaymentStatus.REFUNDED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class PaymentEvent:
    """Evento recebido do provedor, ja validado na borda.

    `version` e monotonico por `transaction_id` e `occurred_at` vem do
    provedor; os dois juntos definem se o evento e mais novo que o estado
    local (tolerancia a entrega fora de ordem).
    """

    event_id: str
    event_type: EventType
    transaction_id: str
    amount_cents: int
    occurred_at: datetime
    version: int

    def __post_init__(self) -> None:
        if not self.event_id or len(self.event_id) > 80:
            raise InvalidEventError("event_id invalido")
        if len(self.transaction_id) > 80 or not self.transaction_id:
            raise InvalidEventError("transaction_id invalido")
        if self.amount_cents < 0:
            raise InvalidEventError("amount_cents nao pode ser negativo")
        if self.version < 1:
            raise InvalidEventError("version deve ser >= 1")

    @property
    def target_status(self) -> PaymentStatus:
        return _EVENT_TARGET[self.event_type]


@dataclass(frozen=True, slots=True)
class PaymentTransaction:
    """Estado materializado de uma transacao."""

    transaction_id: str
    status: PaymentStatus
    amount_cents: int
    version: int
    occurred_at: datetime
    updated_at: datetime
    event_id: str

    def with_event(self, event: PaymentEvent, now: datetime) -> PaymentTransaction:
        """Aplica um evento mais novo, validando a transicao."""
        allowed = ALLOWED_TRANSITIONS[self.status]
        if event.target_status not in allowed:
            raise InvalidTransitionError(self.status.value, event.target_status.value)
        return replace(
            self,
            status=event.target_status,
            amount_cents=event.amount_cents,
            version=event.version,
            occurred_at=event.occurred_at,
            updated_at=now,
            event_id=event.event_id,
        )

    @classmethod
    def from_event(cls, event: PaymentEvent, now: datetime) -> PaymentTransaction:
        allowed = ALLOWED_TRANSITIONS[None]
        if event.target_status not in allowed:
            raise InvalidTransitionError("none", event.target_status.value)
        return cls(
            transaction_id=event.transaction_id,
            status=event.target_status,
            amount_cents=event.amount_cents,
            version=event.version,
            occurred_at=event.occurred_at,
            updated_at=now,
            event_id=event.event_id,
        )


@dataclass(frozen=True, slots=True)
class StatementEntry:
    """Linha do extrato do provedor ficticio de pagamentos."""

    transaction_id: str
    amount_cents: int
    status: PaymentStatus
    occurred_at: datetime


class DivergenceKind(StrEnum):
    """Tipos de divergencia encontrados na conciliacao."""

    MISSING_LOCAL = "missing_local"
    MISSING_PROVIDER = "missing_provider"
    AMOUNT_MISMATCH = "amount_mismatch"
    STATUS_MISMATCH = "status_mismatch"


@dataclass(frozen=True, slots=True)
class Divergence:
    """Uma divergencia entre estado local e extrato do provedor."""

    kind: DivergenceKind
    transaction_id: str
    local_amount_cents: int | None
    provider_amount_cents: int | None
    detail: str


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    """Resultado da rotina de conciliacao."""

    period_start: datetime
    period_end: datetime
    local_count: int
    provider_count: int
    divergences: tuple[Divergence, ...]

    @property
    def is_balanced(self) -> bool:
        return not self.divergences

    @property
    def divergence_count(self) -> int:
        return len(self.divergences)
