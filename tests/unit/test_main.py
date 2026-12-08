"""Teste do composition root e da configuracao de logging."""

from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path

from fastapi.testclient import TestClient

MODULE = "idempotent_webhooks.main"


def test_build_app_from_environment(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOJA01_WEBHOOK_SECRET", "env-webhook-secret-0123456789")
    monkeypatch.setenv("LOJA01_ADMIN_API_KEY", "env-admin-key-0123456789")
    monkeypatch.setenv("LOJA01_DATABASE_PATH", str(tmp_path / "webhooks.db"))
    monkeypatch.setenv("LOJA01_LOG_LEVEL", "WARNING")
    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level

    try:
        sys.modules.pop(MODULE, None)
        module = importlib.import_module(MODULE)
        with TestClient(module.app) as client:
            assert client.get("/health/live").status_code == 200
        assert module.app.title == "loja_01 idempotent webhooks"
        assert root.level == logging.WARNING
        assert logging.getLogger().handlers
    finally:
        root.handlers[:] = previous_handlers
        root.setLevel(previous_level)
        sys.modules.pop(MODULE, None)
