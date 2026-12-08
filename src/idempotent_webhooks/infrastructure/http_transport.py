"""Transporte HTTP de saida com timeout e sem seguir redirecionamentos."""

from __future__ import annotations

import httpx


class HttpxWebhookTransport:
    """Implementa `WebhookTransport` com limites explicitos.

    Redirecionamentos nao sao seguidos para nao enviar o corpo assinado a um
    destino diferente do cadastrado. O timeout evita thread presa.
    """

    def __init__(self, *, timeout_seconds: float = 5.0) -> None:
        self._client = httpx.Client(
            timeout=timeout_seconds, follow_redirects=False, max_redirects=0
        )

    def post(self, url: str, headers: dict[str, str], body: bytes) -> int:
        response = self._client.post(
            url, headers=headers, content=body, timeout=self._client.timeout
        )
        return response.status_code

    def close(self) -> None:
        self._client.close()
