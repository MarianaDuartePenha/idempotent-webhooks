"""Relogio de producao baseado em UTC."""

from __future__ import annotations

from datetime import UTC, datetime


class SystemClock:
    """Implementacao padrao da porta `Clock`."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def epoch(self) -> int:
        return int(self.now().timestamp())
