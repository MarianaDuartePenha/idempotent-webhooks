"""Event store em SQLite com SQL parametrizado e escrita concorrente segura."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from ..domain.models import PaymentStatus, PaymentTransaction


class SQLiteEventStore:
    """Implementa `EventStore` com duas tabelas e indice unico por evento.

    O dedupe e garantido pela PRIMARY KEY de `processed_events`: mesmo com
    duas replicas concorrentes, apenas uma insercao vence. A gravacao da
    transacao usa `WHERE excluded.version >= version` como segunda barreira
    contra sobrescrita por evento antigo.
    """

    def __init__(self, database_path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        if str(database_path) != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            str(database_path), check_same_thread=False, isolation_level=None
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    def _create_schema(self) -> None:
        with self._lock:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS processed_events (
                    event_id TEXT PRIMARY KEY,
                    processed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    transaction_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
                    version INTEGER NOT NULL CHECK (version >= 1),
                    occurred_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    event_id TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_transactions_status
                    ON transactions(status);
                """
            )

    def is_processed(self, event_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM processed_events WHERE event_id = ?", (event_id,)
            ).fetchone()
        return row is not None

    def claim_event(self, event_id: str, processed_at: datetime) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "INSERT OR IGNORE INTO processed_events (event_id, processed_at) VALUES (?, ?)",
                (event_id, processed_at.isoformat()),
            )
        return cursor.rowcount == 1

    def release_event(self, event_id: str) -> None:
        with self._lock:
            self._connection.execute(
                "DELETE FROM processed_events WHERE event_id = ?", (event_id,)
            )

    def save_transaction(self, transaction: PaymentTransaction) -> None:
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO transactions (
                    transaction_id, status, amount_cents, version,
                    occurred_at, updated_at, event_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(transaction_id) DO UPDATE SET
                    status = excluded.status,
                    amount_cents = excluded.amount_cents,
                    version = excluded.version,
                    occurred_at = excluded.occurred_at,
                    updated_at = excluded.updated_at,
                    event_id = excluded.event_id
                WHERE excluded.version >= transactions.version
                """,
                (
                    transaction.transaction_id,
                    transaction.status.value,
                    transaction.amount_cents,
                    transaction.version,
                    transaction.occurred_at.isoformat(),
                    transaction.updated_at.isoformat(),
                    transaction.event_id,
                ),
            )

    def get_transaction(self, transaction_id: str) -> PaymentTransaction | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
            ).fetchone()
        return _row_to_transaction(row) if row is not None else None

    def list_transactions(self) -> list[PaymentTransaction]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM transactions ORDER BY transaction_id"
            ).fetchall()
        return [_row_to_transaction(row) for row in rows]

    def processed_event_count(self) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) AS total FROM processed_events"
            ).fetchone()
        return int(row["total"])

    def close(self) -> None:
        with self._lock:
            self._connection.close()


def _row_to_transaction(row: sqlite3.Row) -> PaymentTransaction:
    return PaymentTransaction(
        transaction_id=str(row["transaction_id"]),
        status=PaymentStatus(str(row["status"])),
        amount_cents=int(row["amount_cents"]),
        version=int(row["version"]),
        occurred_at=datetime.fromisoformat(str(row["occurred_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
        event_id=str(row["event_id"]),
    )
