"""Logs JSON estruturados e mascaramento de PII reutilizavel."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_CPF_RE = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def mask_pii(value: str) -> str:
    """Mascara e-mail, CPF e numero de cartao em texto livre."""
    masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", value)
    masked = _CPF_RE.sub("[REDACTED_CPF]", masked)
    return _CARD_RE.sub("[REDACTED_CARD]", masked)


class JsonLogFormatter(logging.Formatter):
    """Serializa cada registro em uma linha JSON, mascarando strings."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": mask_pii(record.getMessage()),
        }
        for key in ("request_id", "trace_id", "span_id", "method", "path", "status", "latency_ms"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = mask_pii(value) if isinstance(value, str) else value
        if record.exc_info:
            payload["exception"] = mask_pii(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
