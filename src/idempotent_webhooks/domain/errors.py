"""Erros de dominio do processamento de webhooks."""


class DomainError(Exception):
    """Erro base de dominio."""


class InvalidSignatureError(DomainError):
    """Assinatura HMAC ausente, malformada ou invalida."""


class TimestampOutsideWindowError(DomainError):
    """Timestamp do webhook fora da janela anti-replay."""


class InvalidTransitionError(DomainError):
    """Transicao de status de pagamento nao permitida."""

    def __init__(self, current: str, target: str) -> None:
        self.current = current
        self.target = target
        super().__init__(f"transicao proibida: {current} -> {target}")


class InvalidEventError(DomainError):
    """Evento semanticamente invalido (valor negativo, versao invalida)."""
