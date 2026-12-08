"""Testes do mascaramento de PII e do formatter JSON."""

from __future__ import annotations

import json
import logging

from idempotent_webhooks.observability import JsonLogFormatter, mask_pii


def test_masks_email() -> None:
    masked = mask_pii("contato maria.silva@example.com para suporte")
    assert "maria.silva@example.com" not in masked
    assert "[REDACTED_EMAIL]" in masked


def test_masks_formatted_and_raw_cpf() -> None:
    assert "123.456.789-00" not in mask_pii("cpf 123.456.789-00")
    assert "12345678900" not in mask_pii("cpf 12345678900")
    assert "[REDACTED_CPF]" in mask_pii("cpf 12345678900")


def test_masks_card_with_spaces_and_dashes() -> None:
    assert "4111 1111 1111 1111" not in mask_pii("cartao 4111 1111 1111 1111")
    assert "4111-1111-1111-1111" not in mask_pii("cartao 4111-1111-1111-1111")
    assert "[REDACTED_CARD]" in mask_pii("cartao 4111111111111111")


def test_masks_multiple_pii_types_at_once() -> None:
    text = "ana@example.com 123.456.789-00 4111111111111111"
    masked = mask_pii(text)
    assert "ana@example.com" not in masked
    assert "123.456.789-00" not in masked
    assert "4111111111111111" not in masked


def test_clean_text_is_unchanged() -> None:
    assert mask_pii("pedido 42 capturado") == "pedido 42 capturado"


def test_formatter_emits_single_line_json_with_extras() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="cliente %s",
        args=("maria@example.com",),
        exc_info=None,
    )
    record.request_id = "req-1"  # type: ignore[attr-defined]
    record.latency_ms = 12.5  # type: ignore[attr-defined]

    line = formatter.format(record)
    payload = json.loads(line)

    assert "\n" not in line
    assert payload["level"] == "INFO"
    assert payload["request_id"] == "req-1"
    assert payload["latency_ms"] == 12.5
    assert "maria@example.com" not in line
    assert "[REDACTED_EMAIL]" in payload["message"]


def test_formatter_masks_exception_text() -> None:
    formatter = JsonLogFormatter()
    try:
        raise ValueError("falha para 123.456.789-00")
    except ValueError:
        import sys

        exc_info = sys.exc_info()
        record = logging.LogRecord(
            name="test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="erro",
            args=(),
            exc_info=exc_info,
        )
    line = formatter.format(record)
    assert "123.456.789-00" not in line
    assert "[REDACTED_CPF]" in line
