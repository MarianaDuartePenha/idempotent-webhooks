"""Assinatura HMAC-SHA256 e janela anti-replay do corpo cru."""

from __future__ import annotations

import hashlib
import hmac

from .errors import InvalidSignatureError, TimestampOutsideWindowError


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    """Calcula `hex(HMAC-SHA256(secret, timestamp + "." + body))`.

    O timestamp entra no material assinado: mudar o header invalida a
    assinatura, o que impede reaproveitar uma assinatura antiga com um
    timestamp novo.
    """
    signed_payload = timestamp.encode("utf-8") + b"." + body
    return hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()


def verify_timestamp(timestamp: str, now_epoch: int, window_seconds: int = 300) -> None:
    """Rejeita timestamp nao numerico ou fora da janela (passado/futuro)."""
    try:
        sent = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise TimestampOutsideWindowError("timestamp malformado") from exc
    if abs(now_epoch - sent) > window_seconds:
        raise TimestampOutsideWindowError("timestamp fora da janela anti-replay")


def verify_signature(secret: str, timestamp: str, signature: str, body: bytes) -> None:
    """Compara assinaturas em tempo constante."""
    if not signature:
        raise InvalidSignatureError("assinatura ausente")
    expected = compute_signature(secret, timestamp, body)
    if not hmac.compare_digest(expected, signature):
        raise InvalidSignatureError("assinatura invalida")


def verify_webhook(
    *,
    secret: str,
    timestamp: str,
    signature: str,
    body: bytes,
    now_epoch: int,
    window_seconds: int = 300,
) -> None:
    """Verifica janela temporal e assinatura; levanta erro de dominio."""
    verify_timestamp(timestamp, now_epoch, window_seconds)
    verify_signature(secret, timestamp, signature, body)
