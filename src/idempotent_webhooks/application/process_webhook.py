"""Caso de uso: processar webhook de pagamento com dedupe e ordenacao."""

from __future__ import annotations

import logging

from ..domain.errors import InvalidTransitionError
from ..domain.models import EventType, PaymentEvent, PaymentTransaction
from ..domain.ordering import is_stale
from .dto import ProcessOutcome, ProcessResult
from .ports import Clock, EventStore, PaymentGateway

logger = logging.getLogger(__name__)


class ProcessPaymentWebhook:
    """Orquestra dedupe, ordenacao, transicao e efeito de cobranca.

    Garantias:
    - o mesmo `event_id` nunca cobra duas vezes;
    - evento antigo nao sobrescreve estado novo;
    - a reserva do evento e liberada se o gateway falhar, permitindo retry.
    """

    def __init__(self, store: EventStore, gateway: PaymentGateway, clock: Clock) -> None:
        self._store = store
        self._gateway = gateway
        self._clock = clock

    def execute(self, event: PaymentEvent) -> ProcessResult:
        if self._store.is_processed(event.event_id):
            return self._duplicate(event)

        current = self._store.get_transaction(event.transaction_id)
        if is_stale(event, current):
            self._store.claim_event(event.event_id, self._clock.now())
            logger.info(
                "evento antigo ignorado event_id=%s transaction_id=%s",
                event.event_id,
                event.transaction_id,
            )
            return ProcessResult(
                outcome=ProcessOutcome.STALE,
                event_id=event.event_id,
                transaction_id=event.transaction_id,
                status=current.status.value if current else None,
                charged=False,
            )

        try:
            if current is None:
                transaction = PaymentTransaction.from_event(event, self._clock.now())
            else:
                transaction = current.with_event(event, self._clock.now())
        except InvalidTransitionError:
            self._store.claim_event(event.event_id, self._clock.now())
            logger.warning(
                "transicao invalida ignorada event_id=%s transaction_id=%s",
                event.event_id,
                event.transaction_id,
            )
            return ProcessResult(
                outcome=ProcessOutcome.INVALID_TRANSITION,
                event_id=event.event_id,
                transaction_id=event.transaction_id,
                status=current.status.value if current else None,
                charged=False,
            )

        claimed = self._store.claim_event(event.event_id, self._clock.now())
        if not claimed:
            return self._duplicate(event)

        charged = False
        if event.event_type is EventType.CAPTURED:
            try:
                self._gateway.charge(
                    idempotency_key=f"evt:{event.event_id}",
                    transaction_id=event.transaction_id,
                    amount_cents=event.amount_cents,
                )
            except Exception:
                self._store.release_event(event.event_id)
                logger.exception(
                    "falha no gateway, reserva liberada event_id=%s", event.event_id
                )
                raise
            charged = True

        self._store.save_transaction(transaction)
        logger.info(
            "evento processado event_id=%s transaction_id=%s status=%s",
            event.event_id,
            event.transaction_id,
            transaction.status.value,
        )
        return ProcessResult(
            outcome=ProcessOutcome.PROCESSED,
            event_id=event.event_id,
            transaction_id=event.transaction_id,
            status=transaction.status.value,
            charged=charged,
        )

    def _duplicate(self, event: PaymentEvent) -> ProcessResult:
        logger.info("evento duplicado event_id=%s", event.event_id)
        current = self._store.get_transaction(event.transaction_id)
        return ProcessResult(
            outcome=ProcessOutcome.DUPLICATE,
            event_id=event.event_id,
            transaction_id=event.transaction_id,
            status=current.status.value if current else None,
            charged=False,
        )
