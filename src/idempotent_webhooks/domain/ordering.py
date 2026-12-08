"""Regras de ordenacao de eventos entregues fora de ordem."""

from __future__ import annotations

from .models import PaymentEvent, PaymentTransaction


def is_newer_than(event: PaymentEvent, current: PaymentTransaction | None) -> bool:
    """Diz se o evento deve sobrescrever o estado local.

    A comparacao primaria e a `version` (monotonica por transacao). Em empate
    usa-se `occurred_at`, e o desempate final e o `event_id` para manter a
    decisao deterministica entre replicas.
    """
    if current is None:
        return True
    if event.version != current.version:
        return event.version > current.version
    if event.occurred_at != current.occurred_at:
        return event.occurred_at > current.occurred_at
    return event.event_id > current.event_id


def is_stale(event: PaymentEvent, current: PaymentTransaction | None) -> bool:
    """Evento antigo/duplicado em relacao ao estado materializado."""
    return not is_newer_than(event, current)
