"""Testes de assinatura HMAC e janela anti-replay."""

from __future__ import annotations

import pytest

from idempotent_webhooks.domain.errors import (
    InvalidSignatureError,
    TimestampOutsideWindowError,
)
from idempotent_webhooks.domain.signatures import (
    compute_signature,
    verify_signature,
    verify_timestamp,
    verify_webhook,
)

BODY = b'{"event_id":"evt_1","amount_cents":100}'
SECRET = "unit-secret-0123456789"
NOW = 1_800_000_000


def test_signature_roundtrip() -> None:
    timestamp = str(NOW)
    signature = compute_signature(SECRET, timestamp, BODY)
    verify_signature(SECRET, timestamp, signature, BODY)


def test_signature_changes_with_body_timestamp_and_secret() -> None:
    base = compute_signature(SECRET, str(NOW), BODY)
    assert base != compute_signature(SECRET, str(NOW), BODY + b" ")
    assert base != compute_signature(SECRET, str(NOW + 1), BODY)
    assert base != compute_signature(SECRET + "x", str(NOW), BODY)


def test_tampered_body_is_rejected() -> None:
    signature = compute_signature(SECRET, str(NOW), BODY)
    with pytest.raises(InvalidSignatureError):
        verify_signature(SECRET, str(NOW), signature, BODY.replace(b"100", b"999"))


def test_missing_signature_is_rejected() -> None:
    with pytest.raises(InvalidSignatureError):
        verify_signature(SECRET, str(NOW), "", BODY)


def test_signature_is_hex_sha256() -> None:
    signature = compute_signature(SECRET, str(NOW), BODY)
    assert len(signature) == 64
    assert int(signature, 16) >= 0


@pytest.mark.parametrize("delta", [-301, 301, 10_000, -10_000])
def test_timestamp_outside_window_is_rejected(delta: int) -> None:
    with pytest.raises(TimestampOutsideWindowError):
        verify_timestamp(str(NOW + delta), NOW, 300)


@pytest.mark.parametrize("delta", [-300, -1, 0, 1, 300])
def test_timestamp_inside_window_is_accepted(delta: int) -> None:
    verify_timestamp(str(NOW + delta), NOW, 300)


@pytest.mark.parametrize("value", ["", "abc", "1.5", "None"])
def test_malformed_timestamp_is_rejected(value: str) -> None:
    with pytest.raises(TimestampOutsideWindowError):
        verify_timestamp(value, NOW, 300)


def test_verify_webhook_checks_order_timestamp_then_signature() -> None:
    with pytest.raises(TimestampOutsideWindowError):
        verify_webhook(
            secret=SECRET,
            timestamp=str(NOW - 1_000),
            signature="deadbeef",
            body=BODY,
            now_epoch=NOW,
        )


def test_verify_webhook_accepts_valid_combination() -> None:
    timestamp = str(NOW)
    verify_webhook(
        secret=SECRET,
        timestamp=timestamp,
        signature=compute_signature(SECRET, timestamp, BODY),
        body=BODY,
        now_epoch=NOW,
    )
