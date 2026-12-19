"""Хранит историю заказов бота в SQLite. Заказ сайта связывается с пользователем по site_order_id и telegram_id."""

import sqlite3
import json
import os
import logging
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from contextlib import contextmanager

logger = logging.getLogger("orders_db")

DB_PATH = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "orders.db")


def _init_db():
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pending_checkouts (
                telegram_id INTEGER PRIMARY KEY,
                request_id TEXT NOT NULL,
                cart_json TEXT NOT NULL
            )
        """)
        if "woo_ids" not in {r["name"] for r in conn.execute("PRAGMA table_info(pending_checkouts)")}:
            conn.execute("ALTER TABLE pending_checkouts ADD COLUMN woo_ids INTEGER NOT NULL DEFAULT 0")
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
        if "missing_reported" not in {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}:
            conn.execute("ALTER TABLE orders ADD COLUMN missing_reported INTEGER")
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


def pending_checkout(telegram_id: int):
    with _connect() as conn:
        row = conn.execute("SELECT request_id, cart_json, woo_ids FROM pending_checkouts WHERE telegram_id = ?",
                           (telegram_id,)).fetchone()
    if row:
        items = dict(json.loads(row["cart_json"]))
        if not row["woo_ids"]:
            # Отрицательный ключ отличает старую позицию от нового WooCommerce ID с тем же номером.
            items = {-abs(pid): qty for pid, qty in items.items()}
        return row["request_id"], items


def reserve_checkout(telegram_id: int, request_id: str, items: dict[int, int]) -> str:
    snapshot = json.dumps(list(items.items()))
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT request_id, cart_json, woo_ids FROM pending_checkouts WHERE telegram_id = ?",
                           (telegram_id,)).fetchone()
        if row and not row["woo_ids"]:
            raise ValueError("Legacy checkout requires review")
        if row and dict(json.loads(row["cart_json"])) == items:
            return row["request_id"]
        conn.execute("INSERT OR REPLACE INTO pending_checkouts (telegram_id, request_id, cart_json, woo_ids) VALUES (?, ?, ?, 1)",
                     (telegram_id, request_id, snapshot))
        return request_id


def discard_checkout(telegram_id: int, request_id: str):
    with _connect() as conn:
        conn.execute("DELETE FROM pending_checkouts WHERE telegram_id = ? AND request_id = ?",
                     (telegram_id, request_id))


def create_order_record(telegram_id: int, site_order_id: int | None,
                          checkout_url: str | None, items: list[int],
                          status: str = "pending", *, missing_reported: bool | None = None) -> int:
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
            INSERT INTO orders (telegram_id, site_order_id, status, checkout_url, items_json, created_at, missing_reported)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (telegram_id, site_order_id, status, checkout_url, json.dumps(items), _now(), missing_reported),
        )
        return cur.lastrowid


def mark_order_paid(site_order_id: int, telegram_id: int, total: str) -> str:
    """Фиксирует оплату один раз для заказа указанного покупателя."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT id, status, paid_at, total FROM orders WHERE site_order_id = ? AND telegram_id = ? LIMIT 2",
            (site_order_id, telegram_id),
        ).fetchall()
        if not rows:
            return "unknown"
        if len(rows) != 1:
            return "conflict"
        row = rows[0]
        if row["paid_at"] is not None or row["status"] == "paid":
            try:
                return "duplicate" if Decimal(str(row["total"])) == Decimal(total) else "conflict"
            except InvalidOperation:
                return "conflict"
        conn.execute("UPDATE orders SET status = 'paid', total = ?, paid_at = ? WHERE id = ?",
                     (total, _now(), row["id"]))
        return "applied"


def mark_order_missing_items(site_order_id: int | None, telegram_id: int, missing_items: list[int]) -> str:
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sql = "SELECT id, status, items_json FROM orders WHERE telegram_id = ?"
        params = [telegram_id]
        if site_order_id is not None:
            sql += " AND site_order_id = ?"
            params.append(site_order_id)
        else:
            sql += " AND missing_reported IS NOT 0"

        missing = set(missing_items)
        matches = []
        for candidate in conn.execute(sql, params):
            try:
                items = json.loads(candidate["items_json"] or "[]")
                if isinstance(items, list) and missing.issubset(int(item) for item in items):
                    matches.append(candidate)
            except (TypeError, ValueError, OverflowError):
                return "ambiguous"
        if not matches:
            return "unknown"
        if len(matches) > 1:
            return "ambiguous"
        row = matches[0]
        if row["status"] != "pending":
            return "duplicate"
        conn.execute("UPDATE orders SET status = 'missing_items', missing_reported = 1 WHERE id = ?", (row["id"],))
        return "applied"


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
