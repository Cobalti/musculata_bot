"""Хранит историю заказов бота в SQLite. Заказ сайта связывается с пользователем по site_order_id и telegram_id."""

import sqlite3
import json
import os
import logging
from datetime import datetime, timezone
from contextlib import contextmanager

logger = logging.getLogger("orders_db")

DB_PATH = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "orders.db")


def _init_db():
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id   INTEGER NOT NULL,
                site_order_id INTEGER,
                status        TEXT NOT NULL DEFAULT 'pending',
                total         TEXT,
                checkout_url  TEXT,
                items_json    TEXT,
                created_at    TEXT NOT NULL,
                paid_at       TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orders_telegram_id ON orders(telegram_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orders_site_order_id ON orders(site_order_id)"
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


def create_order_record(telegram_id: int, site_order_id: int | None,
                          checkout_url: str | None, items: list[int],
                          status: str = "pending") -> int:
    """
    Сохраняет заказ сразу после ответа от сайта (create_order в integrations.py).
    Возвращает внутренний id записи.
    """
    with _connect() as conn:
        if site_order_id is not None:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM orders WHERE telegram_id = ? AND site_order_id = ? ORDER BY id LIMIT 1",
                (telegram_id, site_order_id),
            ).fetchone()
            if existing:
                return existing["id"]
        cur = conn.execute(
            """
            INSERT INTO orders (telegram_id, site_order_id, status, checkout_url, items_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (telegram_id, site_order_id, status, checkout_url, json.dumps(items), _now()),
        )
        return cur.lastrowid


def mark_order_paid(site_order_id: int, telegram_id: int, total: str) -> str:
    """Фиксирует оплату один раз для заказа указанного покупателя."""
    with _connect() as conn:
        cur = conn.execute(
            """
            UPDATE orders
            SET status = 'paid', total = ?, paid_at = ?
            WHERE site_order_id = ? AND telegram_id = ? AND paid_at IS NULL AND status != 'paid'
            """,
            (total, _now(), site_order_id, telegram_id),
        )
        if cur.rowcount:
            return "applied"
        row = conn.execute(
            "SELECT 1 FROM orders WHERE site_order_id = ? AND telegram_id = ?",
            (site_order_id, telegram_id),
        ).fetchone()
        return "duplicate" if row else "unknown"


def mark_order_missing_items(site_order_id: int | None, telegram_id: int, missing_items: list[int]) -> None:
    """Помечает последний ожидающий заказ пользователя как заказ с недоступными товарами."""
    with _connect() as conn:
        cur = conn.execute(
            """
            SELECT id FROM orders
            WHERE telegram_id = ? AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
            """,
            (telegram_id,),
        )
        row = cur.fetchone()
        if not row:
            logger.warning("mark_order_missing_items: нет pending-заказа для telegram_id=%s", telegram_id)
            return
        conn.execute(
            "UPDATE orders SET status = 'missing_items' WHERE id = ? AND status = 'pending'",
            (row["id"],),
        )


def get_user_orders(telegram_id: int, limit: int = 10) -> list[dict]:
    """Возвращает последние заказы пользователя."""
    with _connect() as conn:
        cur = conn.execute(
            """
            SELECT * FROM orders
            WHERE telegram_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (telegram_id, limit),
        )
        return [dict(row) for row in cur.fetchall()]


def get_stats() -> dict:
    """Считает статусы заказов и сумму оплат для /stats."""
    with _connect() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM orders").fetchone()["c"]
        paid = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'paid'").fetchone()["c"]
        pending = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'pending'").fetchone()["c"]
        missing = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'missing_items'").fetchone()["c"]
        totals = conn.execute("SELECT total FROM orders WHERE status = 'paid'").fetchall()

    revenue = 0.0
    for row in totals:
        try:
            revenue += float(row["total"])
        except (TypeError, ValueError):
            continue

    return {
        "total": total,
        "paid": paid,
        "pending": pending,
        "missing_items": missing,
        "revenue": round(revenue),
    }


# При импорте создаём недостающие таблицы.
_init_db()
