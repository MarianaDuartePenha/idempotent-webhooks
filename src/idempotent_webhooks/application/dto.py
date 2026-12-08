"""DTOs de entrada e saida dos casos de uso."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ProcessOutcome(StrEnum):
    """Resultado possivel do processamento de um webhook."""

    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    STALE = "stale"
    INVALID_TRANSITION = "invalid_transition"


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """Resultado serializavel do caso de uso."""

    outcome: ProcessOutcome
    event_id: str
    transaction_id: str
    status: str | None
    charged: bool


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """Resultado de uma tentativa de entrega com retry."""

    delivered: bool
    attempts: int
    last_status: int | None
    total_delay_seconds: float
