"""SQLite для подписок, счетов Telegram и событий синхронизации после оплаты."""

import sqlite3
import time
import os
import logging
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager

logger = logging.getLogger("subscriptions_db")

DB_PATH = os.path.join(os.environ.get("MUSCULATA_DATA_DIR", os.path.dirname(__file__)), "subscriptions.db")
SUBSCRIPTION_DAYS = 365
MAX_FREEZE_DAYS = 30  # ТЗ по подпискам, п. 3.5: "заморозка до 30 дней"
TELEGRAM_UPDATE_LEASE_SECONDS = 120
TELEGRAM_UPDATE_RETENTION_SECONDS = 3 * 86400


def _init_db():
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS subscriptions (
                telegram_id   INTEGER PRIMARY KEY,
                status        TEXT NOT NULL DEFAULT 'active',
                tier_id       INTEGER,
                tier_name     TEXT,
                site_order_id INTEGER,
                started_at    TEXT NOT NULL,
                expires_at    TEXT NOT NULL,
                frozen_from   TEXT,
                frozen_until  TEXT,
                access_granted INTEGER NOT NULL DEFAULT 0,
                subscription_id TEXT,
                revision      INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(subscriptions)")}
        for name, declaration in (
            ("frozen_until", "TEXT"), ("access_granted", "INTEGER NOT NULL DEFAULT 0"),
            ("frozen_from", "TEXT"), ("subscription_id", "TEXT"), ("revision", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE subscriptions ADD COLUMN {name} {declaration}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_subscriptions (
                telegram_id  INTEGER PRIMARY KEY,
                tier_id      INTEGER NOT NULL,
                requested_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_invoices (
                payload TEXT PRIMARY KEY,
                telegram_id INTEGER NOT NULL,
                tier_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT NOT NULL,
                is_upgrade INTEGER NOT NULL,
                telegram_charge_id TEXT UNIQUE,
                provider_charge_id TEXT UNIQUE
            )
            """
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS paid_site_subscriptions (order_id TEXT NOT NULL PRIMARY KEY)"
        )
        order_id_type = conn.execute("PRAGMA table_info(paid_site_subscriptions)").fetchone()["type"]
        if order_id_type.upper() == "INTEGER":
            conn.execute("ALTER TABLE paid_site_subscriptions RENAME TO paid_site_subscriptions_integer")
            conn.execute("CREATE TABLE paid_site_subscriptions (order_id TEXT NOT NULL PRIMARY KEY)")
            conn.execute(
                """
                INSERT INTO paid_site_subscriptions (order_id)
                SELECT CAST(order_id AS TEXT) FROM paid_site_subscriptions_integer
                """
            )
            conn.execute("DROP TABLE paid_site_subscriptions_integer")
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(paid_site_subscriptions)")}
        for name in ("telegram_id", "tier_id", "amount_kopeks"):
            if name not in columns:
                conn.execute(f"ALTER TABLE paid_site_subscriptions ADD COLUMN {name} INTEGER")
        conn.execute(
            """
            INSERT OR IGNORE INTO paid_site_subscriptions (order_id)
            SELECT CAST(site_order_id AS TEXT) FROM subscriptions WHERE site_order_id IS NOT NULL
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS legacy_telegram_payments (
                telegram_charge_id TEXT NOT NULL PRIMARY KEY,
                provider_charge_id TEXT NOT NULL,
                invoice_payload TEXT NOT NULL,
                payer_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                currency TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_updates (
                update_id INTEGER PRIMARY KEY,
                owner TEXT,
                expires_at INTEGER NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS telegram_updates_expiry ON telegram_updates (expires_at)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS payment_oath_events (
                payment_id TEXT PRIMARY KEY,
                telegram_id INTEGER NOT NULL,
                tier_id INTEGER NOT NULL,
                is_upgrade INTEGER NOT NULL,
                subscription_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                starts_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                occurred_at TEXT NOT NULL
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


def _now() -> datetime:
    return datetime.now(timezone.utc)


def claim_telegram_update(update_id: int, owner: str) -> str:
    now = int(time.time())
    with _connect() as conn:
        conn.execute("DELETE FROM telegram_updates WHERE expires_at <= ?", (now,))
        inserted = conn.execute(
            """
            INSERT INTO telegram_updates (update_id, owner, expires_at) VALUES (?, ?, ?)
            ON CONFLICT (update_id) DO NOTHING
            """,
            (update_id, owner, now + TELEGRAM_UPDATE_LEASE_SECONDS),
        )
        if inserted.rowcount:
            return "claimed"
        row = conn.execute("SELECT owner FROM telegram_updates WHERE update_id = ?", (update_id,)).fetchone()
        return "busy" if row["owner"] is not None else "processed"


def finish_telegram_update(update_id: int, owner: str, *, processed: bool) -> bool:
    with _connect() as conn:
        if processed:
            result = conn.execute(
                "UPDATE telegram_updates SET owner = NULL, expires_at = ? WHERE update_id = ? AND owner = ?",
                (int(time.time()) + TELEGRAM_UPDATE_RETENTION_SECONDS, update_id, owner),
            )
        else:
            result = conn.execute(
                "DELETE FROM telegram_updates WHERE update_id = ? AND owner = ?", (update_id, owner),
            )
        return bool(result.rowcount)


def has_active_subscription(telegram_id: int) -> bool:
    """Проверяет срок подписки и отсутствие текущей заморозки."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT expires_at, frozen_until FROM subscriptions WHERE telegram_id = ? AND status = 'active'",
            (telegram_id,),
        ).fetchone()
    return _subscription_is_active(row)


def _subscription_is_active(row: sqlite3.Row | None) -> bool:
    if not row:
        return False
    now = _now()
    expires_at = datetime.fromisoformat(row["expires_at"])
    if expires_at <= now:
        return False
    if row["frozen_until"]:
        frozen_until = datetime.fromisoformat(row["frozen_until"])
        if frozen_until > now:
            return False
    return True


def get_subscription(telegram_id: int) -> dict | None:
    """Возвращает запись подписки для пользователя."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM subscriptions WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
    return dict(row) if row else None


def record_pending_subscription(telegram_id: int, tier_id: int) -> None:
    """Сохраняет выбранный тариф до подтверждения оплаты."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO pending_subscriptions (telegram_id, tier_id, requested_at)
            VALUES (?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                tier_id = excluded.tier_id,
                requested_at = excluded.requested_at
            """,
            (telegram_id, tier_id, _now().isoformat()),
        )


def _pending_tier_id(conn, telegram_id: int) -> int | None:
    row = conn.execute(
        "SELECT tier_id FROM pending_subscriptions WHERE telegram_id = ?",
        (telegram_id,),
    ).fetchone()
    return row["tier_id"] if row else None


def activate_subscription(telegram_id: int, site_order_id: int | None = None,
                            tier_id: int | None = None) -> None:
    """Активирует членство. Если tier_id не передан, берёт выбранный тариф из pending_subscriptions."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _activate_subscription(conn, telegram_id, site_order_id, tier_id)


def _activate_subscription(conn: sqlite3.Connection, telegram_id: int,
                           site_order_id: int | None, tier_id: int | None) -> None:
    import subscription_tiers

    if tier_id is None:
        tier_id = _pending_tier_id(conn, telegram_id)
    conn.execute("DELETE FROM pending_subscriptions WHERE telegram_id = ?", (telegram_id,))

    tier = subscription_tiers.get_tier(tier_id) if tier_id else None
    tier_name = tier["name"] if tier else "Неизвестный уровень"

    now = _now()
    previous = conn.execute(
        "SELECT started_at, expires_at FROM subscriptions WHERE telegram_id = ? AND tier_id = ? AND status = 'active'",
        (telegram_id, tier_id),
    ).fetchone()
    started = now.isoformat()
    base = now
    if previous and datetime.fromisoformat(previous["expires_at"]) > now:
        started = previous["started_at"]
        base = datetime.fromisoformat(previous["expires_at"])
    expires = base + timedelta(days=SUBSCRIPTION_DAYS)

    # Сохраняем постоянный subscription_id при повторной активации.
    conn.execute(
        """
            INSERT INTO subscriptions (telegram_id, status, tier_id, tier_name, site_order_id, started_at, expires_at, subscription_id)
            VALUES (?, 'active', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                status = 'active',
                tier_id = excluded.tier_id,
                tier_name = excluded.tier_name,
                site_order_id = excluded.site_order_id,
                started_at = excluded.started_at,
                expires_at = excluded.expires_at,
                subscription_id = COALESCE(NULLIF(subscriptions.subscription_id, ''), excluded.subscription_id)
        """,
        (telegram_id, tier_id, tier_name, site_order_id, started, expires.isoformat(), f"sub-{telegram_id}"),
    )
    logger.info(
        "Подписка активирована: telegram_id=%s уровень=%s до %s",
        telegram_id, tier_name, expires.isoformat(),
    )


def apply_site_subscription_payment(order_id: int, telegram_id: int, tier_id: int | None,
                                    amount_kopeks: int) -> str:
    import referrals_db
    import subscription_tiers

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute(
            "SELECT telegram_id, tier_id, amount_kopeks FROM paid_site_subscriptions WHERE order_id = ?",
            (str(order_id),),
        ).fetchone()
        if previous:
            if previous["telegram_id"] is not None and (
                previous["telegram_id"] != telegram_id or previous["amount_kopeks"] != amount_kopeks
                or (tier_id is not None and previous["tier_id"] != tier_id)
            ):
                return "conflict"
            return "duplicate"
        chosen_tier = _pending_tier_id(conn, telegram_id) if tier_id is None else tier_id
        tier = subscription_tiers.get_tier(chosen_tier)
        if not tier:
            conn.rollback()
            return "invalid"
        if amount_kopeks != subscription_tiers.membership_price(tier) * 100:
            discounted = subscription_tiers.membership_price(tier, referrals_db.INVITEE_DISCOUNT_PERCENT)
            if (amount_kopeks != discounted * 100
                    or conn.execute("SELECT 1 FROM subscriptions WHERE telegram_id = ?", (telegram_id,)).fetchone()
                    or not referrals_db.has_pending_invitee_discount(telegram_id)):
                conn.rollback()
                return "wrong_amount"
        conn.execute(
            "INSERT INTO paid_site_subscriptions (order_id, telegram_id, tier_id, amount_kopeks) VALUES (?, ?, ?, ?)",
            (str(order_id), telegram_id, chosen_tier, amount_kopeks),
        )
        _activate_subscription(conn, telegram_id, order_id, chosen_tier)
        return "applied"


def save_telegram_invoice(payload: str, telegram_id: int, tier_id: int, amount: int,
                          currency: str, is_upgrade: bool) -> None:
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO telegram_invoices (payload, telegram_id, tier_id, amount, currency, is_upgrade)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (payload, telegram_id, tier_id, amount, currency, is_upgrade),
        )


def get_telegram_invoice(payload: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM telegram_invoices WHERE payload = ?", (payload,)).fetchone()
    return dict(row) if row else None


def record_telegram_payment_for_review(telegram_charge_id: str, provider_charge_id: str,
                                       payload: str, payer_id: int, amount: int, currency: str) -> bool:
    """Сохраняет неприменённое списание в существующий реестр сверки."""
    with _connect() as conn:
        inserted = conn.execute(
            """
            INSERT INTO legacy_telegram_payments
                (telegram_charge_id, provider_charge_id, invoice_payload, payer_id, amount, currency, recorded_at)
            SELECT ?, ?, ?, ?, ?, ?, ?
            WHERE NOT EXISTS (SELECT 1 FROM telegram_invoices WHERE telegram_charge_id = ?)
            ON CONFLICT (telegram_charge_id) DO NOTHING
            """,
            (telegram_charge_id, provider_charge_id, payload, payer_id, amount, currency,
             _now().isoformat(), telegram_charge_id),
        )
        return bool(inserted.rowcount)


def apply_telegram_payment(invoice: dict, telegram_charge_id: str, provider_charge_id: str) -> bool:
    import subscription_tiers

    telegram_id = invoice["telegram_id"]
    tier_id = invoice["tier_id"]
    with _connect() as conn:
        claimed = conn.execute(
            """
            UPDATE OR IGNORE telegram_invoices
            SET telegram_charge_id = ?, provider_charge_id = ?
            WHERE payload = ? AND telegram_charge_id IS NULL
            """,
            (telegram_charge_id, provider_charge_id, invoice["payload"]),
        )
        if not claimed.rowcount:
            recorded = conn.execute(
                "SELECT telegram_charge_id, provider_charge_id FROM telegram_invoices WHERE payload = ?",
                (invoice["payload"],),
            ).fetchone()
            if recorded is None or tuple(recorded) != (telegram_charge_id, provider_charge_id):
                logger.error("Конфликт идентификаторов оплаты Telegram: charge_id=%s", telegram_charge_id)
            return False
        if invoice["is_upgrade"]:
            tier = subscription_tiers.get_tier(tier_id)
            current = conn.execute(
                "SELECT tier_id FROM subscriptions WHERE telegram_id = ?", (telegram_id,),
            ).fetchone()
            if (
                current is None
                or subscription_tiers.tier_rank(current["tier_id"]) >= subscription_tiers.tier_rank(tier_id)
            ):
                conn.rollback()
                logger.error("Оплаченная смена тарифа требует сверки: charge_id=%s", telegram_charge_id)
                return False
            conn.execute(
                "UPDATE subscriptions SET tier_id = ?, tier_name = ? WHERE telegram_id = ?",
                (tier_id, tier["name"], telegram_id),
            )
        else:
            _activate_subscription(conn, telegram_id, None, tier_id)
        conn.execute("UPDATE subscriptions SET revision = revision + 1 WHERE telegram_id = ?", (telegram_id,))
        conn.execute(
            """
            INSERT INTO payment_oath_events (
                payment_id, telegram_id, tier_id, is_upgrade, subscription_id, revision,
                starts_at, expires_at, occurred_at
            )
            SELECT ?, telegram_id, tier_id, ?, COALESCE(NULLIF(subscription_id, ''), ?), revision,
                   started_at, expires_at, ?
            FROM subscriptions WHERE telegram_id = ?
            """,
            (telegram_charge_id, invoice["is_upgrade"], f"sub-{telegram_id}", _now().isoformat(), telegram_id),
        )
        conn.execute("DELETE FROM legacy_telegram_payments WHERE telegram_charge_id = ?", (telegram_charge_id,))
        return True


def get_payment_oath_events() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM payment_oath_events ORDER BY rowid LIMIT 100").fetchall()
    return [dict(row) for row in rows]


def remove_payment_oath_event(payment_id: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM payment_oath_events WHERE payment_id = ?", (payment_id,))


def get_active_tier_id(telegram_id: int) -> int | None:
    """ID активного уровня подписки, либо None. Нужен для расчёта скидки на паки."""
    if not has_active_subscription(telegram_id):
        return None
    sub = get_subscription(telegram_id)
    return sub["tier_id"] if sub else None


def extend_subscription(telegram_id: int, extra_days: int) -> dict | None:
    """Продлевает активную подписку и возвращает её состояние для синхронизации."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM subscriptions WHERE telegram_id = ? AND status = 'active'",
            (telegram_id,),
        ).fetchone()
        if not _subscription_is_active(row):
            return None
        sub = dict(row)
        current_expires = datetime.fromisoformat(sub["expires_at"])
        sub["expires_at"] = (current_expires + timedelta(days=extra_days)).isoformat()
        sub["revision"] += 1
        conn.execute(
            "UPDATE subscriptions SET expires_at = ?, revision = ? WHERE telegram_id = ?",
            (sub["expires_at"], sub["revision"], telegram_id),
        )
    logger.info(
        "Подписка продлена: telegram_id=%s +%s дней, новая дата окончания %s",
        telegram_id, extra_days, sub["expires_at"],
    )
    return sub


def is_frozen(telegram_id: int) -> bool:
    """True, если подписка прямо сейчас стоит на паузе (заморожена)."""
    sub = get_subscription(telegram_id)
    if not sub or not sub.get("frozen_until"):
        return False
    return datetime.fromisoformat(sub["frozen_until"]) > _now()


def freeze_subscription(telegram_id: int, days: int) -> dict:
    """Приостанавливает доступ на срок до MAX_FREEZE_DAYS и сдвигает дату окончания на столько же дней."""
    if not (1 <= days <= MAX_FREEZE_DAYS):
        return {"ok": False, "reason": "invalid_days"}

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sub = conn.execute(
            "SELECT expires_at, frozen_until FROM subscriptions WHERE telegram_id = ? AND status = 'active'",
            (telegram_id,),
        ).fetchone()
        now = _now()
        if not sub or datetime.fromisoformat(sub["expires_at"]) <= now:
            return {"ok": False, "reason": "no_subscription"}
        if sub["frozen_until"] and datetime.fromisoformat(sub["frozen_until"]) > now:
            return {"ok": False, "reason": "already_frozen"}
        frozen_until = now + timedelta(days=days)
        new_expires = datetime.fromisoformat(sub["expires_at"]) + timedelta(days=days)
        conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?, expires_at = ? WHERE telegram_id = ?",
            (now.isoformat(), frozen_until.isoformat(), new_expires.isoformat(), telegram_id),
        )
    logger.info(
        "Подписка заморожена: telegram_id=%s на %s дней, до %s, новая дата окончания %s",
        telegram_id, days, frozen_until.isoformat(), new_expires.isoformat(),
    )
    return {"ok": True, "frozen_until": frozen_until.isoformat(), "new_expires_at": new_expires.isoformat()}


def get_access_mismatches() -> list[dict]:
    """Находит пользователей, у которых право доступа расходится с отметкой в базе."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT telegram_id, access_granted FROM subscriptions WHERE status = 'active'"
        ).fetchall()

    mismatches = []
    for row in rows:
        telegram_id = row["telegram_id"]
        should = has_active_subscription(telegram_id)
        granted = bool(row["access_granted"])
        if should != granted:
            mismatches.append({
                "telegram_id": telegram_id,
                "should_have_access": should,
                "currently_granted": granted,
            })
    return mismatches


def set_access_granted(telegram_id: int, granted: bool) -> None:
    """Сохраняет результат выдачи или отзыва доступа в Telegram."""
    with _connect() as conn:
        conn.execute(
            "UPDATE subscriptions SET access_granted = ? WHERE telegram_id = ?",
            (1 if granted else 0, telegram_id),
        )


def change_tier(telegram_id: int, new_tier_id: int, new_tier_name: str) -> None:
    """Меняет уровень членства, сохраняя срок."""
    with _connect() as conn:
        conn.execute(
            "UPDATE subscriptions SET tier_id = ?, tier_name = ? WHERE telegram_id = ?",
            (new_tier_id, new_tier_name, telegram_id),
        )
    logger.info("Уровень изменён (без сброса срока): telegram_id=%s новый уровень=%s", telegram_id, new_tier_name)


def count_active_members() -> int:
    """Считает действующие подписки для /stats, включая замороженные."""
    with _connect() as conn:
        rows = conn.execute("SELECT expires_at FROM subscriptions WHERE status = 'active'").fetchall()
    now = _now()
    return sum(1 for row in rows if datetime.fromisoformat(row["expires_at"]) > now)


def bump_revision(telegram_id: int) -> int:
    """Атомарно увеличивает revision перед отправкой события на сайт."""
    with _connect() as conn:
        row = conn.execute(
            "UPDATE subscriptions SET revision = revision + 1 WHERE telegram_id = ? RETURNING revision",
            (telegram_id,),
        ).fetchone()
    return row["revision"] if row else 0


def set_freeze_dates(telegram_id: int, frozen_from: str | None, frozen_until: str | None) -> None:
    """Записывает или сбрасывает frozen_from и frozen_until."""
    with _connect() as conn:
        conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE telegram_id = ?",
            (frozen_from, frozen_until, telegram_id),
        )


def get_expired_freezes() -> list[dict]:
    """Возвращает подписки с истёкшей заморозкой, даты которой ещё не сброшены."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM subscriptions WHERE frozen_until IS NOT NULL"
        ).fetchall()
    now = _now()
    return [dict(row) for row in rows if datetime.fromisoformat(row["frozen_until"]) <= now]


_init_db()
