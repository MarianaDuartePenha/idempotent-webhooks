"""Envio de webhooks de saida com backoff exponencial e jitter."""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ..domain.models import SIGNATURE_HEADER, TIMESTAMP_HEADER
from ..domain.signatures import compute_signature
from .dto import DeliveryResult
from .ports import Clock, WebhookTransport


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Politica de retry exponencial com jitter proporcional.

    `delay = min(max_delay, base_delay * 2**attempt) * (1 - jitter + 2*jitter*u)`
    onde `u` e uniforme em [0, 1). O jitter evita thundering herd quando
    muitos consumidores falham ao mesmo tempo.
    """

    base_delay: float = 0.5
    max_delay: float = 30.0
    max_attempts: int = 6
    jitter_ratio: float = 0.5

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts deve ser >= 1")
        if not 0 <= self.jitter_ratio <= 1:
            raise ValueError("jitter_ratio deve estar em [0, 1]")
        if self.base_delay <= 0 or self.max_delay <= 0:
            raise ValueError("delays devem ser positivos")

    def delay_for(self, attempt: int, random_value: float) -> float:
        """Delay antes da proxima tentativa (attempt comeca em 0)."""
        exponential = min(self.max_delay, self.base_delay * (2**attempt))
        low = 1.0 - self.jitter_ratio
        high = 1.0 + self.jitter_ratio
        factor = low + (high - low) * random_value
        return float(exponential * factor)


class WebhookDispatcher:
    """Entrega webhooks assinados, com retry apenas em falhas transitorias."""

    RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})

    def __init__(
        self,
        transport: WebhookTransport,
        clock: Clock,
        policy: RetryPolicy | None = None,
        *,
        sleep: Callable[[float], None] | None = None,
        random_source: Callable[[], float] | None = None,
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._policy = policy or RetryPolicy()
        self._sleep = sleep or _default_sleep
        self._random = random_source or random.random

    def dispatch(self, *, url: str, secret: str, payload: dict[str, object]) -> DeliveryResult:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        total_delay = 0.0
        last_status: int | None = None

        for attempt in range(self._policy.max_attempts):
            if attempt > 0:
                delay = self._policy.delay_for(attempt - 1, self._random())
                total_delay += delay
                self._sleep(delay)
            timestamp = str(self._clock.epoch())
            signature = compute_signature(secret, timestamp, body)
            last_status = self._transport.post(
                url,
                {
                    "Content-Type": "application/json",
                    TIMESTAMP_HEADER: timestamp,
                    SIGNATURE_HEADER: signature,
                    "Idempotency-Key": signature[:32],
                },
                body,
            )
            if 200 <= last_status < 300:
                return DeliveryResult(
                    delivered=True,
                    attempts=attempt + 1,
                    last_status=last_status,
                    total_delay_seconds=round(total_delay, 6),
                )
            if last_status not in self.RETRYABLE_STATUSES:
                break

        return DeliveryResult(
            delivered=False,
            attempts=attempt + 1,
            last_status=last_status,
            total_delay_seconds=round(total_delay, 6),
        )


def _default_sleep(seconds: float) -> None:
    import time

    time.sleep(seconds)


def build_payload(
    *,
    event_id: str,
    event_type: str,
    transaction_id: str,
    amount_cents: int,
    occurred_at: datetime,
) -> dict[str, object]:
    """Payload canonico de saida (JSON estavel para assinatura)."""
    return {
        "event_id": event_id,
        "event_type": event_type,
        "transaction_id": transaction_id,
        "amount_cents": amount_cents,
        "occurred_at": occurred_at.isoformat(),
    }
