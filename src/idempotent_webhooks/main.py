"""Composition root: monta settings, adaptadores e app FastAPI."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from .config import Settings
from .infrastructure.clock import SystemClock
from .infrastructure.sandbox_gateway import SandboxPaymentGateway
from .infrastructure.sqlite_store import SQLiteEventStore
from .interfaces.api import create_app
from .observability import JsonLogFormatter


def configure_logging(level: str = "INFO") -> None:
    """Logs JSON em stdout, sem PII, com nivel configuravel."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())


def build_app() -> FastAPI:
    settings = Settings()  # type: ignore[call-arg]
    configure_logging(settings.log_level)
    store = SQLiteEventStore(settings.database_path)
    gateway = SandboxPaymentGateway()
    return create_app(
        settings=settings,
        store=store,
        gateway=gateway,
        clock=SystemClock(),
    )


app = build_app()
