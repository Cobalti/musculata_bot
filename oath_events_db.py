"""Очередь событий присяги для /oath-events. SQLite сохраняет event_id и исходное тело для повторной отправки после сбоя или перезапуска."""

import sqlite3
from redaction import redact_secrets
import os
import json
import logging
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager

logger = logging.getLogger("oath_events_db")

DB_PATH = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "oath_events.db")

# Интервалы повторов взяты из документации интеграции.
RETRY_DELAYS_SECONDS = [60, 300, 900]
MAX_ATTEMPTS = len(RETRY_DELAYS_SECONDS)


def _init_db():
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS oath_events (
                event_id        TEXT PRIMARY KEY,
                telegram_id     INTEGER NOT NULL,
                payload_json    TEXT NOT NULL,
                status          TEXT NOT NULL DEFAULT 'pending',
                attempts        INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                last_error      TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_oath_events_status ON oath_events(status)")


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(event_id: str, telegram_id: int, payload: dict) -> None:
    """Сохраняет событие для отправки. Повторный event_id не перезаписывает запись."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO oath_events
                (event_id, telegram_id, payload_json, status, attempts, next_attempt_at, created_at)
            VALUES (?, ?, ?, 'pending', 0, ?, ?)
            """,
            (event_id, telegram_id, json.dumps(payload, ensure_ascii=False), _now().isoformat(), _now().isoformat()),
        )


def mark_sent(event_id: str) -> None:
    """Отмечает событие, которое сайт принял как processed или duplicate."""
    with _connect() as conn:
        conn.execute("UPDATE oath_events SET status = 'sent' WHERE event_id = ?", (event_id,))


def mark_ignored(event_id: str) -> None:
    """Закрывает событие после ответа processing_status="ignored"."""
    with _connect() as conn:
        conn.execute("UPDATE oath_events SET status = 'sent' WHERE event_id = ?", (event_id,))


def record_failure(event_id: str, error_text: str) -> None:
    """Записывает сбой и назначает повтор. После исчерпания попыток ставит статус failed."""
    error_text = redact_secrets(error_text)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT attempts FROM oath_events WHERE event_id = ? AND status = 'pending'",
            (event_id,),
        ).fetchone()
        if not row:
            return
        attempts = row["attempts"] + 1

        if attempts >= MAX_ATTEMPTS:
            conn.execute(
                "UPDATE oath_events SET status = 'failed', attempts = ?, last_error = ? WHERE event_id = ?",
                (attempts, error_text, event_id),
            )
            logger.error("Событие %s окончательно не доставлено после %s попыток: %s", event_id, attempts, error_text)
        else:
            delay = RETRY_DELAYS_SECONDS[attempts - 1]
            next_attempt = _now() + timedelta(seconds=delay)
            conn.execute(
                "UPDATE oath_events SET attempts = ?, next_attempt_at = ?, last_error = ? WHERE event_id = ?",
                (attempts, next_attempt.isoformat(), error_text, event_id),
            )
            logger.warning(
                "Событие %s не доставлено (попытка %s/%s), повтор через %s сек: %s",
                event_id, attempts, MAX_ATTEMPTS, delay, error_text,
            )


def get_due_events() -> list[dict]:
    """Возвращает события с наступившим временем отправки."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM oath_events WHERE status = 'pending' AND next_attempt_at <= ? ORDER BY created_at",
            (_now().isoformat(),),
        ).fetchall()
    return [
        {**dict(row), "payload": json.loads(row["payload_json"])}
        for row in rows
    ]


def get_failed_events() -> list[dict]:
    """Возвращает события со статусом failed для ручной проверки."""
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM oath_events WHERE status = 'failed' ORDER BY created_at").fetchall()
    return [{**dict(row), "payload": json.loads(row["payload_json"])} for row in rows]


def count_pending() -> int:
    with _connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM oath_events WHERE status = 'pending'").fetchone()
    return row["c"]


def count_failed() -> int:
    with _connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM oath_events WHERE status = 'failed'").fetchone()
    return row["c"]


_init_db()
