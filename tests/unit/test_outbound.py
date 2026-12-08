"""Testes de retry/backoff, jitter e assinatura de saida."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from idempotent_webhooks.application.outbound import (
    RetryPolicy,
    WebhookDispatcher,
    build_payload,
)
from idempotent_webhooks.domain.signatures import compute_signature

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
SECRET = "outbound-secret-0123456789"


class FixedClock:
    def now(self) -> datetime:
        return NOW

    def epoch(self) -> int:
        return int(NOW.timestamp())


class RecordingTransport:
    def __init__(self, statuses: list[int]) -> None:
        self._statuses = statuses
        self.calls: list[dict[str, object]] = []

    def post(self, url: str, headers: dict[str, str], body: bytes) -> int:
        self.calls.append({"url": url, "headers": headers, "body": body})
        index = min(len(self.calls) - 1, len(self._statuses) - 1)
        return self._statuses[index]


def test_delay_grows_exponentially_and_respects_cap() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=10.0, jitter_ratio=0.5)
    assert policy.delay_for(0, 0.5) == pytest.approx(1.0)
    assert policy.delay_for(1, 0.5) == pytest.approx(2.0)
    assert policy.delay_for(2, 0.5) == pytest.approx(4.0)
    assert policy.delay_for(10, 0.5) == pytest.approx(10.0)


def test_jitter_bounds() -> None:
    policy = RetryPolicy(base_delay=2.0, jitter_ratio=0.5)
    assert policy.delay_for(0, 0.0) == pytest.approx(1.0)
    assert policy.delay_for(0, 1.0) == pytest.approx(3.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"jitter_ratio": -0.1},
        {"jitter_ratio": 1.1},
        {"base_delay": 0},
        {"max_delay": -1},
    ],
)
def test_invalid_policy_is_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)  # type: ignore[arg-type]


def test_success_on_first_attempt_and_valid_signature() -> None:
    transport = RecordingTransport([200])
    sleeps: list[float] = []
    dispatcher = WebhookDispatcher(
        transport, FixedClock(), sleep=sleeps.append, random_source=lambda: 0.5
    )
    payload = build_payload(
        event_id="evt_1",
        event_type="payment.captured",
        transaction_id="tx_1",
        amount_cents=1_500,
        occurred_at=NOW,
    )

    result = dispatcher.dispatch(
        url="https://cliente.loja01.test/hook", secret=SECRET, payload=payload
    )

    assert result.delivered is True
    assert result.attempts == 1
    assert result.last_status == 200
    assert sleeps == []
    call = transport.calls[0]
    headers = call["headers"]
    body = call["body"]
    assert isinstance(headers, dict)
    assert isinstance(body, bytes)
    assert headers["X-Loja01-Signature"] == compute_signature(
        SECRET, headers["X-Loja01-Timestamp"], body
    )


def test_retries_until_success_with_backoff() -> None:
    transport = RecordingTransport([503, 429, 200])
    sleeps: list[float] = []
    dispatcher = WebhookDispatcher(
        transport,
        FixedClock(),
        RetryPolicy(base_delay=1.0, max_delay=30.0, max_attempts=5),
        sleep=sleeps.append,
        random_source=lambda: 0.5,
    )

    result = dispatcher.dispatch(url="https://x.test", secret=SECRET, payload={"a": 1})

    assert result.delivered is True
    assert result.attempts == 3
    assert result.last_status == 200
    assert sleeps == [1.0, 2.0]
    assert result.total_delay_seconds == 3.0


def test_non_retryable_client_error_stops_immediately() -> None:
    transport = RecordingTransport([400, 200])
    sleeps: list[float] = []
    dispatcher = WebhookDispatcher(transport, FixedClock(), sleep=sleeps.append)

    result = dispatcher.dispatch(url="https://x.test", secret=SECRET, payload={"a": 1})

    assert result.delivered is False
    assert result.attempts == 1
    assert result.last_status == 400
    assert sleeps == []


def test_exhausted_retryable_errors() -> None:
    transport = RecordingTransport([500])
    sleeps: list[float] = []
    dispatcher = WebhookDispatcher(
        transport,
        FixedClock(),
        RetryPolicy(base_delay=0.1, max_attempts=3),
        sleep=sleeps.append,
        random_source=lambda: 0.0,
    )

    result = dispatcher.dispatch(url="https://x.test", secret=SECRET, payload={"a": 1})

    assert result.delivered is False
    assert result.attempts == 3
    assert len(sleeps) == 2
    assert transport.calls[0]["headers"] is not None


def test_dispatcher_uses_default_sleep_and_random() -> None:
    transport = RecordingTransport([200])
    dispatcher = WebhookDispatcher(transport, FixedClock())
    result = dispatcher.dispatch(url="https://x.test", secret=SECRET, payload={"a": 1})
    assert result.delivered is True


def test_build_payload_contains_canonical_fields() -> None:
    payload = build_payload(
        event_id="evt_1",
        event_type="payment.captured",
        transaction_id="tx_1",
        amount_cents=100,
        occurred_at=NOW,
    )
    assert payload["event_id"] == "evt_1"
    assert payload["occurred_at"] == NOW.isoformat()
