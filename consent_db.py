"""Согласие на обработку персональных данных и его отзыв хранятся в SQLite."""

import sqlite3
import os
import logging
from datetime import datetime, timezone
from contextlib import contextmanager

logger = logging.getLogger("consent_db")

DB_PATH = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "consent.db")


def _init_db():
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS consent (
                telegram_id  INTEGER PRIMARY KEY,
                status       TEXT NOT NULL,
                accepted_at  TEXT,
                revoked_at   TEXT
            )
            """
        )


@contextmanager
def _connect():
    # WAL и busy_timeout снижают риск ошибки при конкурентной записи.
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def has_consent(telegram_id: int) -> bool:
    """Проверяет, действует ли согласие пользователя."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT status FROM consent WHERE telegram_id = ?", (telegram_id,)
        ).fetchone()
    return bool(row) and row["status"] == "accepted"


def give_consent(telegram_id: int) -> None:
    """Сохраняет новое или повторное согласие."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO consent (telegram_id, status, accepted_at, revoked_at)
            VALUES (?, 'accepted', ?, NULL)
            ON CONFLICT(telegram_id) DO UPDATE SET
                status = 'accepted',
                accepted_at = excluded.accepted_at
            """,
            (telegram_id, _now()),
        )
    logger.info("Согласие на ОПД дано: telegram_id=%s", telegram_id)


def revoke_consent(telegram_id: int) -> None:
    """Отмечает отзыв согласия."""
    with _connect() as conn:
        conn.execute(
            """
            UPDATE consent SET status = 'revoked', revoked_at = ?
            WHERE telegram_id = ?
            """,
            (_now(), telegram_id),
        )
    logger.info("Согласие на ОПД отозвано: telegram_id=%s", telegram_id)


def count_users() -> int:
    """Считает пользователей, когда-либо давших согласие, для /stats."""
    with _connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM consent").fetchone()
    return row["c"]


_init_db()
